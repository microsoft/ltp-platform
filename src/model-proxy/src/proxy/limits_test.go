// Copyright (c) Microsoft Corporation.
// Licensed under the MIT License.

package proxy

import (
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"

	"modelproxy/types"
)

func TestModelRoutes(t *testing.T) {
	for _, test := range []struct {
		path   string
		status int
	}{
		{"/healthz", http.StatusOK},
		{"/v1/models", http.StatusUnauthorized},
		{"/v1/chat/completions", http.StatusUnauthorized},
	} {
		w := httptest.NewRecorder()
		new(ProxyHandler).ReverseProxyHandler(w, httptest.NewRequest("GET", test.path, nil))
		if w.Code != test.status {
			t.Fatalf("%s: %d", test.path, w.Code)
		}
	}
}

func cleanLimits(t *testing.T) {
	t.Helper()
	previous := limits
	t.Cleanup(func() { limits = previous })
	for _, name := range []string{"MAX_REQUEST_BYTES", "MAX_DISCOVERY_RESPONSE_BYTES", "FETCH_JOB_CONCURRENCY", "MAX_FETCH_JOB_CONCURRENCY"} {
		t.Setenv(name, "")
		if err := os.Unsetenv(name); err != nil {
			t.Fatal(err)
		}
	}
}

func TestLimitConfiguration(t *testing.T) {
	cleanLimits(t)
	if err := ConfigureLimits(); err != nil || limits != (resourceLimits{128 << 20, 64 << 20, 10, 256}) {
		t.Fatal(limits, err)
	}
	for name, value := range map[string]string{
		"MAX_REQUEST_BYTES": "", "MAX_DISCOVERY_RESPONSE_BYTES": "9223372036854775807",
		"FETCH_JOB_CONCURRENCY": "0", "MAX_FETCH_JOB_CONCURRENCY": "-1",
	} {
		t.Run(name, func(t *testing.T) {
			t.Setenv(name, value)
			if err := ConfigureLimits(); err == nil || !strings.Contains(err.Error(), name) {
				t.Fatal(err)
			}
		})
	}
	t.Setenv("FETCH_JOB_CONCURRENCY", "257")
	if err := ConfigureLimits(); err == nil {
		t.Fatal("concurrency was silently capped")
	}
	t.Setenv("MAX_FETCH_JOB_CONCURRENCY", "257")
	if err := ConfigureLimits(); err != nil || limits.concurrency != 257 {
		t.Fatal(limits, err)
	}
}

func TestCompletionBoundary(t *testing.T) {
	cleanLimits(t)
	t.Setenv("MAX_REQUEST_BYTES", "2")
	if err := ConfigureLimits(); err != nil {
		t.Fatal(err)
	}
	ph := &ProxyHandler{authenticator: NewRestServerAuthenticator()}
	for body, status := range map[string]int{"{}": http.StatusUnauthorized, "{} ": http.StatusRequestEntityTooLarge} {
		// Exactly two bytes must reach the missing-model check.
		r := httptest.NewRequest("POST", "/v1/chat/completions", strings.NewReader(body))
		r.Header.Set("Authorization", "Bearer test")
		w := httptest.NewRecorder()
		ph.ReverseProxyHandler(w, r)
		if w.Code != status {
			t.Fatal(w.Code)
		}
	}
}

type discoveryTransport func(*http.Request) (*http.Response, error)

func (f discoveryTransport) RoundTrip(r *http.Request) (*http.Response, error) {
	return f(r)
}

func TestDiscoveryBoundary(t *testing.T) {
	cleanLimits(t)
	t.Setenv("MAX_DISCOVERY_RESPONSE_BYTES", "2")
	if err := ConfigureLimits(); err != nil {
		t.Fatal(err)
	}
	previous := httpClient.Transport
	t.Cleanup(func() { httpClient.Transport = previous })
	for _, body := range []string{"[]", "[] "} {
		httpClient.Transport = discoveryTransport(func(*http.Request) (*http.Response, error) {
			return &http.Response{StatusCode: 200, Body: io.NopCloser(strings.NewReader(body))}, nil
		})
		data, err := GETRequest("https://rest.example", "test")
		if len(body) == 2 && (err != nil || string(data) != body) ||
			len(body) > 2 && (err == nil || data != nil) {
			t.Fatal(data, err)
		}
	}
}

func TestBoundedDiscovery(t *testing.T) {
	cleanLimits(t)
	t.Setenv("REST_SERVER_URI", "http://rest.example")
	t.Setenv("FETCH_JOB_CONCURRENCY", "1")
	if err := ConfigureLimits(); err != nil {
		t.Fatal(err)
	}
	previous := httpClient.Transport
	t.Cleanup(func() { httpClient.Transport = previous })
	httpClient.Transport = discoveryTransport(func(r *http.Request) (*http.Response, error) {
		var body string
		switch {
		case r.URL.Path == "/api/v2/jobs":
			body = `[{"username":"a","name":"one"},{"username":"a","name":"two"}]`
		case strings.HasSuffix(r.URL.Path, "/config"):
			body = `{"parameters":{"INTERNAL_SERVER_IP":"","INTERNAL_SERVER_PORT":"","API_KEY":"test"}}`
		case r.URL.Path == "/v1/models":
			body = `{"data":[{"id":"model-a"},{"id":"model-b"}]}`
		default:
			body = `{"taskRoles":{"role":{"taskStatuses":[{"taskState":"RUNNING","containerIp":"10.0.0.1","containerPorts":{"http":"8000"}}]}}}`
		}
		return &http.Response{StatusCode: http.StatusOK, Body: io.NopCloser(strings.NewReader(body))}, nil
	})
	models, err := ListJobModelsMapping(httptest.NewRequest("GET", "/v1/models", nil))
	if err != nil || len(models["model-a"]) != 2 || len(models["two@model-b"]) != 1 {
		t.Fatal("incomplete model discovery", err)
	}
}

func TestDiscoveredJobEndpoint(t *testing.T) {
	previous := httpClient.Transport
	t.Cleanup(func() { httpClient.Transport = previous })
	for _, tc := range []struct{ ip, port, want string }{
		{"10.0.0.5", "8000", "http://10.0.0.5:8000"},
		{"fd00::5", "8000", "http://[fd00::5]:8000"},
		{"localhost", "8000", ""},
		{"127.0.0.1", "8000", ""},
		{"169.254.1.1", "8000", ""},
		{"10.0.0.5", "0", ""},
		{"10.0.0.5", "65536", ""},
	} {
		httpClient.Transport = discoveryTransport(func(r *http.Request) (*http.Response, error) {
			body := `{"taskRoles":{"role":{"taskStatuses":[{"taskState":"RUNNING","containerIp":"` + tc.ip + `","containerPorts":{"http":"` + tc.port + `"}}]}}}`
			return &http.Response{StatusCode: 200, Body: io.NopCloser(strings.NewReader(body))}, nil
		})
		got, err := GetJobServerUrl("https://rest.example/api/v2/jobs/user~job", "test", "user~job")
		if got != tc.want || (err != nil) != (tc.want == "") {
			t.Errorf("%s:%s: got %q, %v", tc.ip, tc.port, got, err)
		}
	}
}

func TestDiscoverySkipsStoppedTaskBeforeContactingModel(t *testing.T) {
	cleanLimits(t)
	t.Setenv("REST_SERVER_URI", "http://rest.example")
	previous := httpClient.Transport
	t.Cleanup(func() { httpClient.Transport = previous })
	httpClient.Transport = discoveryTransport(func(r *http.Request) (*http.Response, error) {
		var body string
		switch r.URL.Path {
		case "/api/v2/jobs":
			body = `[{"username":"user","name":"job"}]`
		case "/api/v2/jobs/user~job":
			body = `{"taskRoles":{"role":{"taskStatuses":[{"taskState":"STOPPED","containerIp":"10.0.0.5","containerPorts":{"http":"8000"}}]}}}`
		default:
			t.Errorf("unexpected discovery request: %s", r.URL.Path)
			return nil, io.ErrUnexpectedEOF
		}
		return &http.Response{StatusCode: 200, Body: io.NopCloser(strings.NewReader(body))}, nil
	})
	models, err := ListJobModelsMapping(httptest.NewRequest("GET", "/v1/models", nil))
	if err != nil || len(models) != 0 {
		t.Fatal(models, err)
	}
}

func TestModelDestination(t *testing.T) {
	base := &types.BaseSpec{URL: "https://model.example/base", Version: "v2"}
	u := ReplaceBaseURL("/v1/chat/completions", base)
	if u == nil || u.String() != "https://model.example/base/v1/chat/completions?api-version=v2" {
		t.Fatal(u)
	}
	if ReplaceBaseURL("https://example.org/v1/completions", base) != nil ||
		ReplaceBaseURL("/v1/completions", &types.BaseSpec{URL: "relative"}) != nil {
		t.Fatal("unexpected destination")
	}
}
