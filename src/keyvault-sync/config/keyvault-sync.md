# Key Vault synchronization

This optional service installs External Secrets Operator (ESO) and generates
reference-only SecretStore/ExternalSecret manifests. It is **disabled by default**.
The Kubernetes SecretStore is named `service-secret-store`, independently of the
Azure Vault's name.
Existing services, credentials, SSH authentication and deployment ordering are
unchanged. No service is automatically migrated in this change.

## Configuration

Add this section to `services-configuration.yaml` only when preparing ESO:

```yaml
keyvault-sync:
  configured: true
  tenant-id: "<tenant GUID>"
  managed-identity-client-id: "<deployment-reader MI client GUID>"
  vault-url: https://<deployment-vault>.vault.azure.net/
  # Optional references; omit until a consumer is ready.
  secrets:
    example-service-secrets:
      secret_1:
        secret-name: secret-1
      secret_2:
        secret-name: secret-2
      secret_3:
        secret-name: secret-3
```

All environment identifiers are supplied by the operator. References use the
exact Key Vault Secret names, with no required prefix, suffix or cluster naming
convention. Only Azure's Secret name syntax is validated: 1-127 letters, digits
or hyphens. Access is controlled by Azure RBAC, not naming conventions.

`secrets` maps Kubernetes Secret names to key/reference mappings. Literal values,
private-key contents and client secrets are not accepted here. Secret values are
read by ESO, never by the deployment CLI. Keep object-level Azure authorization
limited to the intended consumers; do not grant SSH-private-key or ICM access.
Do not target an existing Secret until its consumer's migration is approved.

## Prerequisites and operation

- kubectl on the deployment machine; Kubernetes RBAC enabled. Helm is not required.
- Cluster OIDC issuer and Workload Identity webhook enabled.
- Assign the configured MI a federated credential with the cluster issuer,
  audience `api://AzureADTokenExchange` and subject
  `system:serviceaccount:service-secrets:service-secrets`.
- Give that MI `Key Vault Secrets User` scoped to the required Secret objects.
  Ensure cluster-to-Vault connectivity, including Private Endpoint/DNS when
  public network access is disabled. This code does not configure Azure resources.

### CRD preparation and upgrades

CRDs are cluster-wide infrastructure. Before the first start on each cluster,
an administrator must install them explicitly. From the repository root, with
kubectl targeting that cluster:

```bash
kubectl apply --server-side --field-manager=service-secrets -f src/keyvault-sync/deploy/crds/
kubectl wait --for=condition=Established --timeout=120s \
  crd/secretstores.external-secrets.io crd/externalsecrets.external-secrets.io
```

Do not repeat CRD installation for ordinary start/refresh operations. If ESO
already exists, review its ownership and version compatibility before applying
these cluster-wide definitions; do not overwrite conflicts with force.

The controller image and bundled CRDs are pinned to **v2.15.0**. `eso-version`
must remain `2.15.0`. For an upgrade, review upstream migration requirements,
update the bundled CRDs, default version and validation together, then explicitly
apply the compatible CRDs before starting the new controller. Start/refresh never
install or upgrade CRDs automatically.

### Normal service lifecycle

After CRD preparation, push the configuration using the existing workflow, then
explicitly start `keyvault-sync`. Using only kubectl and local manifests, startup:

1. Checks that both CRDs are Established and serve API version `v1`.
2. Applies the namespace, service account, namespaced RBAC and controller.
3. Waits for the controller Deployment rollout, then applies the references.

Any failed step stops deployment before subsequent steps. Missing/unreadable,
unready or non-v1 CRDs stop startup with a pointer to these preparation steps;
no service resources are applied if CRD preflight fails. Startup requires read
access to these CRDs, but does not create, patch or delete them. The preflight
checks readiness and the required API, not exact ESO release/schema equivalence;
serving `v1` alone is not proof of full version compatibility. Deployment does not
download charts or CRDs; nodes still need access to the controller image registry.

The controller Deployment, namespace, service account, Roles and RoleBindings
are named `service-secrets`. It watches only `default`, with namespaced RBAC;
its own namespace has only leader-election Lease permissions. Cluster-store,
cluster-external-secret, cluster-push-secret, push-secret and GeneratorState
reconciliation are disabled. Generator and service-account-token creation
permissions are not granted, and no ClusterRole or RBAC aggregation is installed.
Business Pods are not granted the reader's Workload Identity.
Only deployment administrators should be able to modify these resources.

Refresh repeats the preflight and reapplies service manifests and configured
references, not CRDs. ESO polls every five
minutes. This change does not wait for Secret synchronization or restart consumers;
those lifecycle gates and per-service migrations follow in separate PRs.
Removing a reference from configuration does not delete the previous resource.
Stop/delete remove only the controller Deployment. CRDs, namespace, service
account, RBAC, reference objects, synchronized Secrets and Vault objects are
retained. Coordinate cleanup separately, and stop the service before setting
it disabled.

Leaving this service unconfigured makes all four lifecycle scripts no-ops; it
does not require kubectl, Kubernetes access or Azure credentials.

## Bundled CRD source

`deploy/crds/externalsecrets.yaml` and `secretstores.yaml` contain the full,
unmodified upstream CRD documents, with source and license comments added. Only
these two CRDs are needed; their upstream definitions require no conversion
webhook.

- Source: [ESO v2.15.0 CRD bundle](https://raw.githubusercontent.com/external-secrets/external-secrets/v2.15.0/deploy/crds/bundle.yaml).
- Source bundle SHA256: `cbde8a1443d958c8a8c3fa76db1a72182440311ba0a3c40d2e07dcb5e78ce1f7`.

Keep the complete schemas when updating from upstream. Server-side apply avoids
the client-side last-applied annotation size limit for the large SecretStore CRD.
CRDs are cluster-wide; an incompatible existing ESO installation or field
ownership conflict must be resolved explicitly, not overwritten with force.

## License scope

The repository root `LICENSE` and LTP-owned integration code, scripts, templates
and tests remain **MIT**. The two imported CRD YAML files retain upstream
**Apache-2.0** licensing; `deploy/crds/LICENSE` is the unchanged official ESO
v2.15.0 license supplied for those files, not a license change for LTP.

Each imported YAML identifies its source, release and Apache-2.0 license. Do not
replace their upstream license with MIT. The pinned upstream root, `deploy` and
`deploy/crds` directories contain no separate NOTICE file. On upgrades, recheck
and preserve applicable upstream copyright, license and NOTICE files.
