# Key Vault / ESO foundation

This optional service installs External Secrets Operator (ESO) and generates
reference-only SecretStore/ExternalSecret manifests. It is **disabled by default**.
Existing services, credentials, SSH authentication and deployment ordering are
unchanged. No service is automatically migrated in this change.

## Configuration

Add this section to `services-configuration.yaml` only when preparing ESO:

```yaml
keyvault-secrets:
  configured: true
  cluster-name: my-cluster
  tenant-id: "<tenant GUID>"
  managed-identity-client-id: "<deployment-reader MI client GUID>"
  vault-url: https://<deployment-vault>.vault.azure.net/
  # Optional references; omit until a consumer is ready.
  secrets:
    example-service-secrets:
      api_key:
        secret-name: my-cluster-example-api-key
```

All environment identifiers are supplied by the operator. Cluster names support
1-63 lowercase letters, digits or hyphens, beginning and ending with a letter or
digit; new clusters are not limited to existing names. Remote object names must
start with `<cluster-name>-`. The prefix prevents accidental misconfiguration;
it is not an Azure authorization boundary.

`secrets` maps Kubernetes Secret names to key/reference mappings. Literal values,
private-key contents and client secrets are not accepted here. Secret values are
read by ESO, never by the deployment CLI. Keep object-level Azure authorization
limited to the intended consumers; do not grant SSH-private-key or ICM access.
Do not target an existing Secret until its consumer's migration is approved.

## Prerequisites and operation

- Helm 3 and kubectl on the deployment machine; Kubernetes RBAC enabled.
- Cluster OIDC issuer and Workload Identity webhook enabled.
- Assign the configured MI a federated credential with the cluster issuer,
  audience `api://AzureADTokenExchange` and subject
  `system:serviceaccount:ltp-secrets-system:ltp-secrets-reader`.
- Give that MI `Key Vault Secrets User` scoped to the required Secret objects.
  Ensure cluster-to-Vault connectivity, including Private Endpoint/DNS when
  public network access is disabled. This code does not configure Azure resources.

Push the configuration using the existing workflow, then explicitly start
`keyvault-secrets`. The service installs pinned chart **2.15.0**, waits for its
controller and CRDs, and applies the reference manifests. The chart version can
only be a fixed stable version; compatibility is checked against 2.15.0.

The controller runs in `ltp-secrets-system` and watches only `default`, using
namespace-scoped RBAC and its own Workload Identity service account. Cluster-store,
cluster-external-secret, push-secret and cluster-generator processing are disabled,
as are service-account-token creation and RBAC aggregation. This foundation does
not deploy a second controller or grant business Pods the reader identity.
Only deployment administrators should be able to modify these resources.

Refresh reapplies the chart and configured references. ESO polls every five
minutes. This change does not wait for Secret synchronization or restart consumers;
those lifecycle gates and per-service migrations follow in separate PRs.
Removing a reference from configuration does not delete the previous resource.
Stop/delete uninstall the controller; CRDs are marked `helm.sh/resource-policy:
keep`. Reference objects, synchronized Secrets and Vault objects are not deleted.
Coordinate cleanup separately, and stop the service before setting it disabled.

Leaving this service unconfigured makes all four lifecycle scripts no-ops; it
does not require Helm, Kubernetes access or Azure credentials.
