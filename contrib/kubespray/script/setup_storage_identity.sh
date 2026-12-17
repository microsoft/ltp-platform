#!/bin/bash

# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

set -eo pipefail
if [ $# -lt 2 ]; then
  echo "Usage: $0 <resourceGroup> <storageIndentityName>"
  exit 1
fi
resourceGroup="$1"
storageIndentityName="$2"

echo "Get client ID of the storage identity..."
storageIdentityId=$(az identity show --name "$storageIndentityName" --resource-group "$resourceGroup" --query "clientId" -o tsv)
if [ -z "$storageIdentityId" ]; then
  echo "Error: Failed to get client ID for storage identity '$storageIndentityName' in resource group '$resourceGroup'."
  exit 1
fi

issueUrl=$(az aks show --name aks-openpai --resource-group "$resourceGroup" --query "oidcIssuerProfile.issuerUrl" --output tsv)

if [ -z "$issueUrl" ]; then
  echo "Error: Failed to get OIDC issuer URL for AKS cluster."
  exit 1
fi

kubectl create namespace ltp --dry-run=client -o yaml | kubectl apply -f -
kubectl create serviceaccount blob-access-pod-sa -n ltp --dry-run=client -o yaml |
  kubectl apply -n ltp -f -

echo "Creating federated credential for the service account..."
az identity federated-credential create \
  --name blob-access-pod-federated-cred-ltp \
  --identity-name "$storageIndentityName" \
  --resource-group "$resourceGroup" \
  --issuer "$issueUrl" \
  --subject system:serviceaccount:ltp:blob-access-pod-sa

kubectl create configmap blob-access-pod-identity -n ltp \
  --from-literal=storageIdentityId="$storageIdentityId" --dry-run=client -o yaml |
  kubectl apply -n ltp -f -
