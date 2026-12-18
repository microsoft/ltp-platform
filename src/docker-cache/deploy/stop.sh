#!/bin/bash

# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

kubectl --namespace=ltp delete --ignore-not-found --now service docker-registry-cache-service
kubectl --namespace=ltp delete --ignore-not-found --now deployment.apps/docker-registry-cache
kubectl --namespace=ltp delete --ignore-not-found --now configmap registry-config
kubectl --namespace=ltp delete --ignore-not-found --now secret registry-htpasswd
