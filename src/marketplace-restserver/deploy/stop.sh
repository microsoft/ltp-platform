#!/bin/bash

# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

kubectl --namespace=ltp delete --ignore-not-found --now "daemonset/marketplace-restserver-ds"
