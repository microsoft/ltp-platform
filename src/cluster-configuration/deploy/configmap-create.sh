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

kubectl --namespace=ltp create configmap  host-configuration --from-file=host-configuration/ --dry-run=client -o yaml | kubectl --namespace=ltp apply --overwrite=true -f - || exit $?
kubectl --namespace=ltp create configmap  docker-credentials --from-file=docker-credentials/ --dry-run=client -o yaml | kubectl --namespace=ltp apply --overwrite=true -f - || exit $?
kubectl --namespace=ltp create configmap  gpu-configuration --from-file=gpu-configuration/ --dry-run=client -o yaml | kubectl --namespace=ltp apply --overwrite=true -f - || exit $?
kubectl --namespace=ltp create configmap  pai-version --from-file=../../../version/PAI.VERSION --dry-run=client -o yaml | kubectl --namespace=ltp apply --overwrite=true -f - || exit $?
kubectl --namespace=ltp create configmap  k8s-version --from-file=../../../version/K8S.VERSION --dry-run=client -o yaml | kubectl --namespace=ltp apply --overwrite=true -f - || exit $?

kubectl --namespace=ltp get nodes -o jsonpath='{range .items[*]}{.status.addresses[?(@.type=="InternalIP")].address}{"\t"}{.metadata.name}{"\n"}{end}' \
  | kubectl --namespace=ltp create configmap k8s-etc-hosts --from-file=k8s-etc-hosts.txt=/dev/stdin --dry-run=client -o yaml \
  | kubectl --namespace=ltp apply -f - || exit $?

{
  cat <<'EOF'
apiVersion: v1
kind: ConfigMap
metadata:
  name: coredns-custom
  namespace: kube-system
data:
  hosts.override: |
    hosts {
EOF
  kubectl --namespace=ltp get nodes -o jsonpath='{range .items[*]}{.status.addresses[?(@.type=="InternalIP")].address}{" "}{.metadata.name}{"\n"}{end}' \
    | awk 'NF { printf "        %s\n", $0 }'
  cat <<'EOF'
        fallthrough
    }
EOF
} | kubectl --namespace=kube-system apply -f - || exit $?

# Restart CoreDNS to apply the changes
kubectl --namespace=kube-system rollout restart deployment coredns || exit $?
