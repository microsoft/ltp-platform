// Copyright (c) Microsoft Corporation.
// Licensed under the MIT License.

package proxy

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net/http"
	"net/http/httputil"
	"net/url"
	"sort"
	"strconv"
	"strings"
	"time"

	"modelproxy/trace"
	"modelproxy/types"
)

// hookWriter is a wrapper of http.ResponseWriter, which can get the response body and status code, and does not dis
type hookWriter struct {
	http.ResponseWriter
	status int
	body   []string
}

// Implement the Write method of http.ResponseWriter. It can record the response body
func (w *hookWriter) Write(data []byte) (int, error) {
	w.body = append(w.body, string(data))
	// Disable nginx buffering (do this before first write)
	if len(w.body) == 1 { // First write
		w.Header().Set("X-Accel-Buffering", "no")
	}

	n, err := w.ResponseWriter.Write(data)
	// Flush the response writer immediately if it implements http.Flusher
	if flusher, ok := w.ResponseWriter.(http.Flusher); ok {
		flusher.Flush()
	}
	return n, err
}

// Implement the WriteHeader method of http.ResponseWriter. It can record the status code
func (w *hookWriter) WriteHeader(statusCode int) {
	w.status = statusCode
	w.ResponseWriter.WriteHeader(statusCode)
}

// ProxyHandler is the key struct for proxy server
type ProxyHandler struct {
	authenticator *RestServerAuthenticator
	port          int
	maxRetries    int
	// traceRelatedKeys is the keys that will be logged in trace, but will be filtered in the api request
	traceRelatedKeys map[string]struct{}
}

// NewProxyHandler create a new ProxyHandler according to the config
func NewProxyHandler(config *types.Config) *ProxyHandler {
	traceRelatedKeys := make(map[string]struct{})
	for _, key := range config.Log.TraceRelatedKeys {
		traceRelatedKeys[key] = struct{}{}
	}

	return &ProxyHandler{
		authenticator:    NewRestServerAuthenticator(),
		port:             config.Server.Port,
		maxRetries:       config.Server.MaxRetries,
		traceRelatedKeys: traceRelatedKeys,
	}
}

// listAllModels list all models from the rest server and return the models in OpenAI style response
func (ph *ProxyHandler) listAllModels(r *http.Request) ([]byte, error) {
	log.Printf("[*] receive a models list request from %s\n", r.RemoteAddr)
	model2Service, internalErr := ListJobModelsMapping(r)
	if internalErr != nil {
		errorMsg := fmt.Sprintf("[-] Error: failed to list models: %v\n", internalErr)
		internalErr = errors.New(errorMsg)
		return nil, internalErr
	}
	// Update the ph.authenticator
	token := r.Header.Get("Authorization")
	token = strings.Replace(token, "Bearer ", "", 1)
	ph.authenticator.UpdateTokenModels(token, model2Service)

	// convert models list to OpenAI style list and write it to w
	ids := make([]string, 0, len(model2Service))
	for id := range model2Service {
		ids = append(ids, id)
	}
	sort.Strings(ids)

	list := map[string]interface{}{
		"object": "list",
		"data":   make([]map[string]interface{}, 0, len(ids)),
	}
	for _, id := range ids {
		item := map[string]interface{}{
			"id":     id,
			"object": "model",
			// intentionally not including created or owned_by
		}
		list["data"] = append(list["data"].([]map[string]interface{}), item)
	}

	out, internalErr := json.Marshal(list)
	if internalErr != nil {
		errorMsg := fmt.Sprintf("[-] Error: failed to marshal models list: %v\n", internalErr)
		internalErr = errors.New(errorMsg)
		return nil, internalErr
	}

	return out, nil
}

// ReverseProxyHandler act as a reverse proxy, it will redirect the request to the destination website and return the response
func (ph *ProxyHandler) ReverseProxyHandler(w http.ResponseWriter, r *http.Request) (string, []string, bool) {
	log.Printf("[*] receive a request: %s %s\n", r.Method, r.URL.Path)
	// handle /healthz
	if r.URL.Path == "/healthz" {
		log.Printf("[*] receive a healthz request from %s\n", r.RemoteAddr)
		w.WriteHeader(http.StatusOK)
		if _, err := w.Write([]byte("ok")); err != nil {
			log.Printf("[-] Error: failed to write healthz response: %v\n", err)
		}
		return "", nil, false
	}

	if strings.TrimSpace(strings.TrimPrefix(r.Header.Get("Authorization"), "Bearer ")) == "" {
		http.Error(w, "Unauthorized", http.StatusUnauthorized)
		return "", nil, false
	}
	// handle /v1/models
	if r.URL.Path == "/v1/models" {
		output, err := ph.listAllModels(r)
		if err != nil {
			http.Error(w, "Model discovery failed", http.StatusBadGateway)
			return "", nil, false
		}

		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(http.StatusOK)
		if _, err := w.Write(output); err != nil {
			log.Printf("[-] Error: failed to write response: %v\n", err)
		}
		// We've handled the response, do not continue proxying this request
		return "", nil, false
	}
	log.Printf("[*] receive a request from %s\n", r.RemoteAddr)

	// filter the request body and check whether the request should be traced
	if r.Method != http.MethodPost || !strings.HasSuffix(r.URL.Path, "/completions") {
		http.NotFound(w, r)
		return "", nil, false
	}
	r.Body = http.MaxBytesReader(w, r.Body, limits.requestBytes)
	reqBody, err := io.ReadAll(r.Body)
	if err != nil {
		var tooLarge *http.MaxBytesError
		if errors.As(err, &tooLarge) {
			http.Error(w, "Request too large", http.StatusRequestEntityTooLarge)
		} else {
			http.Error(w, "Invalid request body", http.StatusBadRequest)
		}
		return "", nil, false
	}
	rawReqBody, newReqBody, data, shouldTraced := ph.requestBodyFilter(reqBody)

	// check the key of the request
	ok, modelServices := ph.authenticator.AuthenticateReq(r, data)

	if !ok {
		log.Printf("[-] Error: unauthorized request from %s\n", r.RemoteAddr)
		http.Error(w, "Unauthorized", http.StatusUnauthorized)
		return "", nil, false
	}

	// get the url poller to generate and poll the destination url
	urlPoller := NewUrlPollerWithKey(r.URL.String(), modelServices)
	if urlPoller == nil {
		http.Error(w, "No model destination", http.StatusBadGateway)
		return rawReqBody, nil, false
	}

	responseWriter := &hookWriter{ResponseWriter: w, body: make([]string, 0, 1)}
	director := func(req *http.Request) {
		// get the new destination url and the related key
		newUrl, curkey := urlPoller.GetUrlAndKey()
		if newUrl == nil {
			// Never send a failed rewrite to the incoming request's authority.
			req.URL = &url.URL{}
			return
		}
		req.Header.Set("Content-Length", strconv.Itoa(len(newReqBody)))
		// key setting for openai spec endpoints
		req.Header.Set("Authorization", "Bearer "+curkey)
		// key setting for azure spec endpoints
		req.Header.Set("Api-key", curkey)

		req.Host = newUrl.Host
		req.URL = newUrl

		// the request body has been read out, so we need to reset the request body
		req.Body = io.NopCloser(bytes.NewBufferString(newReqBody))
		req.ContentLength = int64(len(newReqBody))
	}

	// create the reverse proxy
	proxy := &httputil.ReverseProxy{Director: director}
	retries := 0
	errRetry := errors.New("retry")
	modifyResponse := func(resp *http.Response) error {
		// Handle error response here
		// If the response is an error response, we will retry the request to another destination url
		if resp.StatusCode >= 400 && retries < ph.maxRetries {
			log.Printf("[-] receive error response %s\n", resp.Status)
			retries++
			time.Sleep(100 * time.Millisecond)
			// clear the response body and status code in the responseWriter
			responseWriter.body = make([]string, 0, 1)
			proxy.ServeHTTP(responseWriter, r)
			return errRetry
		} else {
			return nil
		}

	}
	proxy.ModifyResponse = modifyResponse
	proxy.ErrorHandler = func(w http.ResponseWriter, _ *http.Request, err error) {
		if !errors.Is(err, errRetry) {
			http.Error(w, "Model request failed", http.StatusBadGateway)
		}
	}
	proxy.ServeHTTP(responseWriter, r)

	log.Printf("[*] receive the destination website response\n")

	return rawReqBody, responseWriter.body, shouldTraced
}

// requestBodyFilter filter the request body, return the original request body, the filtered request body and whether the request should be traced (only trace chat request)
func (ph *ProxyHandler) requestBodyFilter(reqBody []byte) (string, string, map[string]interface{}, bool) {
	var data map[string]interface{}

	// parse request body
	if err := json.Unmarshal(reqBody, &data); err != nil {
		log.Printf("[-] Filter Error: %s\n", err)
		return string(reqBody), string(reqBody), nil, false
	}
	for k := range data {
		if _, ok := ph.traceRelatedKeys[k]; ok {
			delete(data, k)
		}
	}
	filtedBody, _ := json.Marshal(data)

	// check whether the request is a chat request
	_, ok := data["messages"]
	return string(reqBody), string(filtedBody), data, ok
}

// ProxyHandlerWithLogger return a http.HandlerFunc, which can be used to start the proxy server and call the logger.Record method
func (ph *ProxyHandler) ProxyHandlerWithLogger(logger trace.TraceLogger) http.HandlerFunc {
	res := func(w http.ResponseWriter, r *http.Request) {
		log.Println("-----------------------------------------------")
		req, resp, shouldTraced := ph.ReverseProxyHandler(w, r)
		if shouldTraced {
			logger.Record(req, resp)
		}
	}
	return res
}

// StartProxy start the proxy server
func (ph *ProxyHandler) StartProxy(logger trace.TraceLogger) {
	log.Printf("[*] Start proxy at port %d\n", ph.port)
	handler := ph.ProxyHandlerWithLogger(logger)
	if err := http.ListenAndServe(":"+strconv.Itoa(ph.port), handler); err != nil {
		log.Fatal("[*] Server error: " + err.Error())
	}
}
