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

pushd $(dirname "$0") > /dev/null

if kubectl --namespace=ltp get configmap | grep -q "runtime-exit-spec-configuration"; then
  kubectl --namespace=ltp delete configmap runtime-exit-spec-configuration || exit $?
fi

if kubectl --namespace=ltp get serviceaccount | grep -q "runtime-account"; then
    kubectl --namespace=ltp delete serviceaccount runtime-account || exit $?
fi

if kubectl --namespace=ltp get clusterrolebinding | grep -q "runtime-framework-role-binding"; then
    kubectl --namespace=ltp delete clusterrolebinding runtime-framework-role-binding || exit $?
fi

if kubectl --namespace=pai-storage get rolebinding | grep -q "runtime-storage-role-binding"; then
    kubectl --namespace=pai-storage delete rolebinding runtime-storage-role-binding || exit $?
fi

if kubectl --namespace=ltp get clusterrole | grep -q "runtime-framework-role"; then
    kubectl --namespace=ltp delete clusterrole runtime-framework-role || exit $?
fi

if kubectl --namespace=pai-storage get role | grep -q "runtime-storage-role"; then
    kubectl --namespace=pai-storage delete role runtime-storage-role || exit $?
fi

popd > /dev/null