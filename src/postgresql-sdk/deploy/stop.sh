#!/bin/bash

# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

pushd $(dirname "$0") > /dev/null

echo "Stopping PostgreSQL SDK Service..."

# Note: Database schema and tables are NOT modified or deleted

# Delete sync job if it exists
kubectl --namespace=ltp delete job postgresql-sdk-sync --ignore-not-found=true

popd > /dev/null
