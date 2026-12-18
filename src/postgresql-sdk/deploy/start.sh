#!/bin/bash

# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

pushd $(dirname "$0") > /dev/null

echo "Starting PostgreSQL SDK Service..."

# Delete old sync job if exists
kubectl --namespace=ltp delete job postgresql-sdk-sync --ignore-not-found=true

# Apply Job template
kubectl --namespace=ltp apply -f postgresql-sdk-service.yaml || exit $?

# Wait for sync to complete
echo "Waiting for schema sync to complete..."
kubectl --namespace=ltp wait --for=condition=complete --timeout=300s job/postgresql-sdk-sync || {
    echo "Schema sync failed or timed out"
    kubectl --namespace=ltp logs job/postgresql-sdk-sync
    exit 1
}

# Ensure CronJob is not suspended
kubectl --namespace=ltp patch cronjob postgresql-sdk-health-check -p '{"spec":{"suspend":false}}' 2>/dev/null || true

echo ""
echo "PostgreSQL SDK Service started successfully"
echo "  - Schema synchronized (initialized or upgraded)"
echo "  - Health checks running every 5 minutes"

popd > /dev/null
