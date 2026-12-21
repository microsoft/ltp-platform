// Copyright (c) Microsoft Corporation.
// Licensed under the MIT License.

package proxy

import (
	"net/http"
	"net/url"
	"path"
	"strings"

	"modelproxy/types"
)

// parse the RESTFul-style url and get the value of the given key
// e.g. .../deployments/abc/predictions -> GetArgsFromRestfulUrl(url, "deployments") -> abc
func GetArgsFromRestfulUrl(url, key string) string {
	splitURL := strings.Split(url, "/")
	for i, part := range splitURL {
		if part == key && i+1 < len(splitURL) {
			return splitURL[i+1]
		}
	}
	return ""
}

// ReplaceBaseURL will replace the base url of the original url with the new base url
// e.g. original url: http://localhost:8999/openai/deployments/gpt-4-32k/chat/completions?api-version=placeholder
// new base url: https://XXX.openai.azure.com/openai/deployments/gpt-4-32k/chat/completions?api-version=2023-08-01-preview
func ReplaceBaseURL(originalURL string, baseSpec *types.BaseSpec) *url.URL {
	parsedURL, err := url.Parse(originalURL)
	if err != nil || baseSpec == nil || parsedURL.IsAbs() || parsedURL.Host != "" ||
		!strings.HasPrefix(parsedURL.Path, "/") || path.Clean(parsedURL.Path) != parsedURL.Path ||
		strings.ContainsAny(parsedURL.Path, "\\\x00") || parsedURL.Fragment != "" {
		return nil
	}

	newURL, err := url.Parse(baseSpec.URL)
	if err != nil || (newURL.Scheme != "http" && newURL.Scheme != "https") ||
		newURL.Hostname() == "" || newURL.User != nil || newURL.Fragment != "" {
		return nil
	}
	newURL.Path = path.Join(newURL.Path, parsedURL.Path)
	newURL.RawPath = ""
	//replace the api-version
	queryParams := newURL.Query()
	if baseSpec.Version != "" {
		queryParams.Set("api-version", baseSpec.Version)
		// update into newURL
		newURL.RawQuery = queryParams.Encode()
	}
	return newURL
}

func GetKeyFromRequest(request *http.Request) string {
	azureKey := request.Header.Get("Authorization")
	azureKey = strings.Replace(azureKey, "Bearer ", "", 1)
	if azureKey != "" {
		return azureKey
	}
	openaiKey := request.Header.Get("Api-key")
	openaiKey = strings.Replace(openaiKey, "Bearer ", "", 1)
	return openaiKey
}
