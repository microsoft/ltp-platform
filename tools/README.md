# Maintenance tools

Image publication and service updates are separate: building/pushing does not
restart services, and the service updater does not build or push images.
Run these examples from the repository root.

## Download job logs for a time interval

`downloadJobLogs.py` requires only Python 3. Supply the LTP portal URL (or
REST API URL) and a Bearer token with access to the intended jobs. The script
reads `LTP_TOKEN`, or securely prompts for the token if it is unset.

```bash
# Preview jobs submitted on December 1 in UTC+8 (end is exclusive).
python3 tools/downloadJobLogs.py --url https://<ltp-host> \
  --start 2026-12-01T00:00:00+08:00 --end 2026-12-02T00:00:00+08:00 --dry-run

# Download stdout/stderr for those jobs, including all retries and rotations.
python3 tools/downloadJobLogs.py --url https://<ltp-host> \
  --start 2026-12-01T00:00:00+08:00 --end 2026-12-02T00:00:00+08:00 \
  --output ./job-logs
```

Selection uses **job submission time**, not log-line timestamps or execution
overlap. Timestamps must include a timezone. Optional `--username alice,bob`
and `--vc gpu-vc` filters narrow selection. Only jobs visible to the token and
the server's VC filtering can be selected; reading other users' logs requires
the corresponding job access (typically a platform or VC administrator).
The API has no submission-time filter, so the script pages newest-first until
it passes the start time. Listing is not a transactional snapshot; avoid
concurrent job deletion while collecting a historical interval.

The script enumerates job attempts, task roles, tasks and task attempts using
the history APIs, then streams only stdout/stderr files and their numbered
rotations (such as `stdout.1` and `stderr.12`) without tail mode. Combined,
runtime, init and barrier logs are not downloaded. Both Azure
Storage URLs and log-manager proxy URLs are supported. History and logs must
still be retained on the server; deleted or expired logs cannot be recovered.
Running jobs are downloaded as currently available, not followed continuously.

Files are stored under
`<output>/<user>/<job>/job-attempt-N/<role>/task-N/task-attempt-N/<log-name>.log`.
Path components are URL-escaped. `manifest.json` records downloaded paths,
byte counts, failures and attempts skipped because no container was created;
it does not store tokens or signed log URLs. Downloads use temporary `.part`
files and replace their destination only after a complete transfer. Rerunning
downloads files again and replaces the manifest; use a separate output directory
for each instance and interval to avoid mixing collections.
Rerunning in an old directory does not remove previously downloaded log types.

A listed stdout/stderr URL can still return HTTP 404: log-manager lists
`user-stdout`/`user-stderr` directories even if their `current` file does not
exist. The runtime creates those directories before precommands, but starts
the user log writers only after precommands complete. Jobs that never reach
the user command can therefore have runtime logs but no stdout/stderr files.
Missing files (including 404s) remain failures, not successful empty downloads.

`--timeout` (default 60 seconds), `--retries` (default 3) and `--page-size`
(default 1000) control requests. Transient failures are retried; individual
missing/inaccessible logs are recorded while other downloads continue. A nonzero
exit code or `complete: false` in the manifest means collection did not finish
successfully. `--dry-run` writes no files and does not check log availability.

## Build and push maintained images

Requires Bash, Git, Docker, and the dependencies of `build/pai_build.py`.
`<config-dir>` must contain `services-configuration.yaml`.

```bash
# Build only, push only, or build everything before pushing.
tools/build_and_push_images.sh build -c <config-dir>
tools/build_and_push_images.sh push -c <config-dir>
tools/build_and_push_images.sh all -c <config-dir>

# Build and push without Cilium.
tools/build_and_push_images.sh all -c <config-dir> --skip-cilium

# Preview tasks or view progress; no configuration directory needed.
tools/build_and_push_images.sh all --list --skip-cilium
tools/build_and_push_images.sh all --status --skip-cilium
```

The script discovers Kubernetes/common Dockerfiles under `src/*/build`.
It excludes `base-image`, `dev-box`, `internal-storage`, and these standalone
images: `cleaning-image`, `kubernetes-dashboard-amd64`, `marketplace-db`,
`postgresql-sdk`, and `prometheus-pushgateway`.

| Option | Usage |
| --- | --- |
| `-c, --config DIR` | Configuration directory; required for build/push |
| `--list` | List ordered image tasks without executing |
| `--status` | Show saved progress without executing |
| `--reset` | Clear progress for the selected action; `all` resets both phases |
| `--from N` | Start at task N (1-based), rerunning from there; applies to both phases for `all` |
| `--use-cache` | Enable Docker build cache; disabled by default |
| `--skip-cilium` | Exclude Cilium from execution, task lists and status |
| `--cilium-date YYYYMMDD` | Override the Cilium publication date |

On failure, fix the error and rerun the same command to resume. Completed tasks
are recorded in `.git/ltp-image-tools` (or the repository's Git directory).
Source, configuration and local-image changes do not invalidate build or
non-Cilium push progress: use `--reset` to repeat all selected tasks, or
`--from N` to repeat from a task in the current filtered `--list`.
Cilium pushes detect changed local image IDs; `CHECK` status means that this
comparison will happen when pushing.

Do not run overlapping build/push commands or edit publication inputs during
a push; these scripts do not lock shared images, progress or manifests.

### Push Cilium images

The default push requires Python 3 with PyYAML, Azure CLI with ACR login permission, and all four
local images: `cilium-agent:latest`, `cilium-operator:latest`,
`cilium-envoy:latest`, `cilium-certgen:latest`.

```bash
# Publish all four using each group's date in contrib/aks/k8s-deploy/cilium.yaml.
src/cilium/build/push.sh -c <config-dir>

# Publish all four with the same explicit date.
src/cilium/build/push.sh -c <config-dir> -d 20261015
tools/build_and_push_images.sh push -c <config-dir> --cilium-date 20261015
```

To rebuild just certgen and preview the complete publication without pushing:

```bash
build/pai_build.py build -c <config-dir> -s cilium -i cilium-certgen -n
src/cilium/build/push.sh -c <config-dir> --plan-json
```

Both standalone and batch publication preflight all four local images before
login and publish them together. Batch resume skips only a matching four-image
record, never an older three-image record. `--cilium-date` overrides all four
dates in batch mode. A single manifest confirmation follows all four pushes.

The ACR domain comes from the configuration; the image namespace defaults to
`cilium`. For standalone pushes, use `-n <namespace>` to override it or
`-n @config` to use the configured namespace.

All four destination tags use `<version>-<YYYYMMDD>`. Versions come from the
Dockerfiles, with a trailing 40-character lowercase hexadecimal Git hash
removed. Agent and Operator versions must match before hash removal; Envoy
and certgen use their own versions. Without an explicit date, the network
images share one manifest date and certgen uses its own. Dates must agree
within each group, not across groups.
**Reusing a version and date replaces the existing tag**, including when the
source commit changes.

After pushing, the helper asks whether to update the manifest if references
have changed. Answer `y`/`yes` to update it; `n`/`no` or an empty answer leaves
it unchanged. No prompt appears when references already match. If confirmation
input is unavailable or invalid, the command fails even though images have
already been pushed. Partial pushes are not rolled back.
Review any manifest changes and commit them separately; the script does not
commit or deploy automatically.

## Restart running PAI services

Requires Linux procfs, Python 3, Git, kubectl, and paictl's dependencies.
Select the intended Kubernetes context and namespace `default` before running.
`<cluster-name>` must match the ID returned by `./paictl.py config get-id`.
The updater uses the commands' existing kubeconfig behavior without creating a
snapshot, passing a kubeconfig override to paictl, or changing `KUBECONFIG`.
If `KUBECONFIG` is set, ensure its target matches `~/.kube/config`, which paictl
and REST user migration use by default. Do not switch configurations or run
updates concurrently in the same checkout during an update.

```bash
# Preview before executing.
tools/updatePaiService.py --cluster-name <cluster-name> --plan
tools/updatePaiService.py --cluster-name <cluster-name>

# Include optional stages, or change the per-command timeout.
tools/updatePaiService.py --cluster-name <cluster-name> \
  --with-cilium --with-cluster-configuration --with-device-plugin
tools/updatePaiService.py --cluster-name <cluster-name> --timeout 600
```

The updater stops supported deployed services in reverse dependency order and
starts them in forward order, using `paictl.py`. Ordinary services are selected
in `default`; explicit `kube-system` targets remain there.
Internal storage is stop-only.

| Option | Usage |
| --- | --- |
| `--cluster-name NAME` | Required cluster ID; also identifies saved progress |
| `--plan` | Preview the new or resumed plan; contacts the cluster but runs no lifecycle commands |
| `--with-cilium` | Include whole-manifest Cilium delete/apply |
| `--with-cluster-configuration` | Include cluster-configuration stop/start |
| `--with-device-plugin` | Include device-plugin delete/start |
| `--timeout SECONDS` | Per-command timeout; positive number, default 300 |

**`--with-cilium` is disruptive:** it deletes the entire
`contrib/aks/k8s-deploy/cilium.yaml` manifest, including the `cilium-secrets`
namespace and RBAC, before applying it again. Generated Hubble Secrets live
in `kube-system` outside the manifest and survive. There is no automatic rollback.
Complete the [Hubble migration](#hubble-mtls) before using this option on an old cluster.

On failure, fix the cause and rerun with the same cluster name to resume the
saved plan. Completed commands are skipped; omitted optional flags inherit
the unfinished plan. After a completed run, another invocation starts a new
plan. Progress is stored under the common Git directory's `ltp-service-update/`;
do not delete it to bypass recovery errors. A still-running previous operation
or a destructive delete with an unknown outcome requires recovery before retry.

The Cilium apply step also waits for the certificate bootstrap Job. A failed
wait is retried on resume without repeating delete/apply. Other lifecycle
commands require exit zero only; check rollout and application health separately.

### Hubble mTLS

**Before deployment**, publish [all four Cilium images](#push-cilium-images)
and verify that eligible Linux nodes can pull it before CNI starts. The Dockerfile
downloads the [v0.4.13 source](https://github.com/cilium/certgen/tree/v0.4.13)
archive, refreshes vendor for `golang.org/x/net` v0.64.0 and builds
with Go 1.27.5. The scratch image runs as 65532:65532 with a read-only root
filesystem. This is a native-platform build, not the upstream multi-platform
index. Verify architecture coverage and the published digest in ACR; do not
reuse the upstream digest. Use a fresh date for new builds.
Bootstrap needs a schedulable Linux node, host
network access to the API service via kube-proxy, and permission to run the
namespaced Job and RBAC. Kubernetes cannot restrict Secret creation by name;
restrict who can run pods as `hubble-generate-certs` or modify its ConfigMap.

New clusters still use `kubectl apply -f contrib/aks/k8s-deploy/cilium.yaml`.
The agent requires its projected TLS Secret. Applying is asynchronous:
verify Job completion and rollout as below. AKS waits after installing kube-proxy.

**Existing clusters:** treat both historical keys as compromised. Do not use
the old manifest for rollback. Inventory external Hubble clients and any
other users of the old CA. Schedule a coordinated cutover; clients trusting
only the old CA will disconnect. First verify the two `-v2` names are unused
on first migration (or already provisioned by this process). Stage issuance
without changing running agents:

```bash
manifest=contrib/aks/k8s-deploy/cilium.yaml
kubectl apply -f "$manifest" -l app.kubernetes.io/name=hubble-certgen
kubectl -n kube-system wait --for=condition=complete job/hubble-certgen-bootstrap --timeout=15m
kubectl -n kube-system get secret hubble-ca-v2 hubble-server-certs-v2 -o name
```

Stop on any failure. Provision replacement client identities and trust via
your approved PKI process; never distribute the CA private key. This manifest
does not deploy Relay. Switch agents and confirm all nodes have rolled:

```bash
kubectl apply -f "$manifest"
kubectl -n kube-system rollout status ds/cilium --timeout=15m
```

Verify Hubble with the new client credentials. Remove old trust from every
consumer, rotate other credentials signed by the old CA, then retire the
legacy Secrets only after verifying no other workloads depend on them:

```bash
kubectl -n kube-system delete secret cilium-ca hubble-server-certs --ignore-not-found
```

Repeated apply leaves the completed Job alone. Recreating the Job reuses
`hubble-ca-v2` and issues a fresh leaf. Monitor Job failures and the
`hubble-certgen` CronJob's last successful run (monthly renewal, 90-day
leaf, [hot reload](https://docs.cilium.io/en/stable/observability/hubble/configuration/tls/)).
Plan a new versioned CA/leaf cutover **before day 1005** of the 1095-day CA;
renewal refuses to outlive it. A missing CA requires incident recovery, not
blind reapplication: restore it securely or coordinate a fresh trust cutover.
For a failed bootstrap, missing leaf, or immutable Job template change, fix
the cause, verify CA continuity, delete only `job/hubble-certgen-bootstrap`
in `kube-system`, repeat the staged apply and wait, then resume the updater.
