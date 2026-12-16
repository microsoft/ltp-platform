// MIT License
//
// Copyright (c) Microsoft Corporation. All rights reserved.
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE

package watchdog

import (
	"context"
	"net/http"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/stretchr/testify/assert"
)

func TestGarbageCollection(t *testing.T) {
	for _, namespaceEnv := range []string{"", "default", "other"} {
		t.Run("ignored-namespace-env="+namespaceEnv, func(t *testing.T) {
			t.Setenv("PAI_NAMESPACE", namespaceEnv)
			namespace := "ltp"
			m := newMockK8sServer()
			m.addResponseByFile("/apis/scheduling.k8s.io/v1/priorityclasses",
				"../../testdata/priority_class_list.json", http.MethodGet)
			secrets, err := os.ReadFile("../../testdata/secret_list.json")
			assert.NoError(t, err)
			m.addResponse("/api/v1/namespaces/"+namespace+"/secrets",
				strings.ReplaceAll(string(secrets), "default", namespace), http.MethodGet)
			m.addResponseByFile("/apis/frameworkcontroller.microsoft.com/v1/frameworks",
				"../../testdata/framework_list.json", http.MethodGet)
			m.addResponse("/api/v1/namespaces/"+namespace+"/secrets/059cf3d85cb5f6280e9606d47551554c-configcred", "",
				http.MethodDelete)
			m.addResponse("/apis/scheduling.k8s.io/v1/priorityclasses/059cf3d85cb5f6280e9606d47551554c-priority",
				"", http.MethodDelete)
			url := m.start()
			defer m.stop()

			t.Setenv("KUBE_APISERVER_ADDRESS", url)
			c, err := NewK8sClient()
			assert.NoError(t, err)
			gc := NewGarbageCollector(c, time.Minute)
			gc.collect(context.TODO())
			removedPcNum := gc.removeOrphanPriorityClasses(context.TODO())
			removedSecretNum := gc.removeOrphanSecrets(context.TODO())
			assert.Equal(t, 1, removedPcNum)
			assert.Equal(t, 1, removedSecretNum)
		})
	}
}

func TestGarbageCollectionProtectsOtherNamespacePriorityClasses(t *testing.T) {
	t.Setenv("PAI_NAMESPACE", "other")
	m := newMockK8sServer()
	m.addResponseByFile("/apis/scheduling.k8s.io/v1/priorityclasses",
		"../../testdata/priority_class_list.json", http.MethodGet)
	m.addResponse("/api/v1/namespaces/ltp/secrets", `{"apiVersion":"v1","kind":"SecretList","items":[]}`, http.MethodGet)
	m.addResponse("/apis/frameworkcontroller.microsoft.com/v1/frameworks",
		`{"apiVersion":"frameworkcontroller.microsoft.com/v1","kind":"FrameworkList","items":[{"metadata":{"namespace":"default","name":"059cf3d85cb5f6280e9606d47551554c"}}]}`,
		http.MethodGet)
	m.addResponse("/apis/scheduling.k8s.io/v1/priorityclasses/059cf3d85cb5f6280e9606d47551554c-priority",
		"", http.MethodDelete)
	t.Setenv("KUBE_APISERVER_ADDRESS", m.start())
	defer m.stop()

	c, err := NewK8sClient()
	assert.NoError(t, err)
	gc := NewGarbageCollector(c, time.Minute)
	gc.collect(context.Background())
	assert.Equal(t, 0, gc.removeOrphanPriorityClasses(context.Background()))
}
