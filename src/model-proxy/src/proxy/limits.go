// Copyright (c) Microsoft Corporation.
// Licensed under the MIT License.

package proxy

import (
	"fmt"
	"math"
	"os"
	"strconv"
)

type resourceLimits struct {
	requestBytes, discoveryBytes int64
	concurrency, maxConcurrency  int64
}

var defaultLimits = resourceLimits{requestBytes: 128 << 20, discoveryBytes: 64 << 20, concurrency: 10, maxConcurrency: 256}
var limits = defaultLimits

// ConfigureLimits runs once before serving requests. Only absent settings use defaults.
func ConfigureLimits() error {
	cfg := defaultLimits
	for _, field := range []struct {
		name string
		max  int64
		dest *int64
	}{
		{"MAX_REQUEST_BYTES", math.MaxInt64, &cfg.requestBytes},
		{"MAX_DISCOVERY_RESPONSE_BYTES", math.MaxInt64 - 1, &cfg.discoveryBytes},
		{"FETCH_JOB_CONCURRENCY", math.MaxInt, &cfg.concurrency},
		{"MAX_FETCH_JOB_CONCURRENCY", math.MaxInt, &cfg.maxConcurrency},
	} {
		raw, ok := os.LookupEnv(field.name)
		if !ok {
			continue
		}
		n, err := strconv.ParseUint(raw, 10, 63)
		if err != nil || n == 0 || n > uint64(field.max) {
			return fmt.Errorf("%s must be an integer between 1 and %d", field.name, field.max)
		}
		*field.dest = int64(n)
	}
	if cfg.concurrency > cfg.maxConcurrency {
		return fmt.Errorf("FETCH_JOB_CONCURRENCY (%d) exceeds MAX_FETCH_JOB_CONCURRENCY (%d)", cfg.concurrency, cfg.maxConcurrency)
	}
	limits = cfg
	return nil
}
