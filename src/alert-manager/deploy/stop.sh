#!/bin/bash

# Copyright (c) Microsoft Corporation
# All rights reserved.
#
# MIT License
#
# Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
# documentation files (the "Software"), to deal in the Software without restriction, including without limitation
# the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
# to permit persons to whom the Software is furnished to do so, subject to the following conditions:
# The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED *AS IS*, WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING
# BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
# NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM,
# DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.


kubectl --namespace=ltp delete --ignore-not-found --now configmap/alert-templates
kubectl --namespace=ltp delete --ignore-not-found --now configmap/alertmanager
kubectl --namespace=ltp delete --ignore-not-found --now configmap/redis-config
kubectl --namespace=ltp delete --ignore-not-found --now configmap/monitor-specs-config
kubectl --namespace=ltp delete --ignore-not-found --now configmap/detector-patterns-config
kubectl --namespace=ltp delete --ignore-not-found --now deployment/alertmanager
kubectl --namespace=ltp delete --ignore-not-found --now deployment/redis
kubectl --namespace=ltp delete --ignore-not-found --now service/redis
kubectl --namespace=ltp delete --ignore-not-found --now cronjob/cluster-utilization
kubectl --namespace=ltp delete --ignore-not-found --now cronjob/cert-expiration-checker
kubectl --namespace=ltp delete --ignore-not-found --now cronjob/abnormal-detector

if kubectl --namespace=ltp get clusterrolebinding | grep -q "alert-manager-role-binding"; then
    kubectl --namespace=ltp delete clusterrolebinding alert-manager-role-binding || exit $?
fi

if kubectl --namespace=ltp get clusterrole | grep "alert-manager-role"; then
    kubectl --namespace=ltp delete clusterrole alert-manager-role || exit $?
fi

if kubectl --namespace=ltp get serviceaccount | grep -q "alert-manager-account"; then
    kubectl --namespace=ltp delete serviceaccount alert-manager-account || exit $?
fi
