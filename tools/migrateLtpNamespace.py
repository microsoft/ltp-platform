#!/usr/bin/env python3
# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.
"""One-shot default -> ltp migration. Run from the namespace-ltp checkout."""
import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import yaml


ROOT = Path(__file__).resolve().parents[1]
SRC, DST = "default", "ltp"
APPS = {"Deployment": "deployments", "DaemonSet": "daemonsets", "StatefulSet": "statefulsets"}
PVC = "persistentvolumeclaims"
PV = "persistentvolumes"
CM = "configmaps"
RUNTIME = "runtime-exit-spec-configuration"
AZCOPY = "blob-access-pod-identity"
ACR_SA = "azure-acr-identity"
BLOB_SA = "blob-access-pod-sa"
CLIENT_ID = "azure.workload.identity/client-id"
AUDIENCE = "api://AzureADTokenExchange"
ALERT_JOBS = {"abnormal-detector", "cert-expiration-checker", "cluster-utilization"}
STORAGE_KEYS = {"postgresql": ("db-remote-disk",), "prometheus": ("disk", "blob"),
                "model-proxy": ("log_pvc",), "log-manager": ("remote_storage_pvc",)}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def name(obj):
    return obj["metadata"]["name"]


def uid(obj):
    return obj["metadata"]["uid"]


def phase(obj):
    return obj.get("status", {}).get("phase")


def wait(description, check, timeout):
    end = time.monotonic() + timeout
    while True:
        result = check()
        if result:
            return result
        require(time.monotonic() < end, "Timed out: " + description)
        time.sleep(3)


def run(argv, stdin=None, timeout=60):
    result = subprocess.run(argv, cwd=ROOT, input=stdin, text=True, capture_output=True,
                            timeout=timeout, check=False)
    # Do not put rendered configuration or client error bodies in the journal.
    if result.returncode:
        command = argv[:argv.index("-p")] if "-p" in argv else argv
        raise RuntimeError(f"{' '.join(command)} failed (exit {result.returncode})")
    return result.stdout.strip()


def summary(obj):
    meta = obj["metadata"]
    result = {k: meta[k] for k in ("uid", "generation", "creationTimestamp", "deletionTimestamp",
                                  "ownerReferences") if k in meta}
    if isinstance(obj.get("status"), dict) and isinstance(phase(obj), str):
        result["phase"] = phase(obj)
    if obj["kind"] == "Framework":
        result["state"] = (obj.get("status") or {}).get("state")
    spec = obj.get("spec") or {}
    if obj["kind"] in APPS or obj["kind"] in ("Pod", "Job", "CronJob", "ReplicaSet"):
        pod = spec.get("jobTemplate", {}).get("spec", spec).get("template", {}).get("spec", spec)
        result.update(account=pod.get("serviceAccountName", "default"), claims=sorted(mount_names(pod)))
    if obj["kind"] == "PersistentVolumeClaim":
        result["volume"] = spec.get("volumeName")
    if obj["kind"] == "RoleBinding":
        result.update(role=obj["roleRef"]["name"], accounts=[
            s["name"] for s in obj.get("subjects", []) if s["kind"] == "ServiceAccount"])
    return result


class Cluster:
    def __init__(self, args):
        self.args = args
        self.config = Path.home() / ".kube" / "config"
        require(Path(os.environ.get("KUBECONFIG", self.config)).resolve() == self.config.resolve(),
                "paictl and kubectl must both use ~/.kube/config")
        self.fingerprint = hashlib.sha256(self.config.read_bytes()).digest()
        self.context = run(["kubectl", "config", "current-context"])
        require(self.context and self.context == args.context, "Unexpected current context")
        namespace = self.k("config", "view", "--minify", "-o", "jsonpath={.contexts[0].context.namespace}")
        require(namespace in ("", SRC), "Legacy paictl requires a default-namespace context")
        self.source_uid = uid(self.get("namespace", SRC))
        self.dest_uid = None
        self.configured = False
        self.api = None

    def k(self, *args, ns=None, body=None):
        require(hashlib.sha256(self.config.read_bytes()).digest() == self.fingerprint,
                "Kubeconfig changed during migration")
        cmd = ["kubectl", "--context", self.context, "--request-timeout=30s"]
        if ns:
            cmd.extend(["-n", ns])
        return run(cmd + list(args), json.dumps(body) if body is not None else None)

    def get(self, resource, key, ns=None):
        raw = self.k("get", resource, key, "--ignore-not-found", "-o", "json", ns=ns)
        return json.loads(raw) if raw else None

    def items(self, resource, ns=None):
        return json.loads(self.k("get", resource, "-o", "json", ns=ns))["items"]

    def inventory(self, ns):
        types = self.k("api-resources", "--verbs=list", "--namespaced=true", "-o", "name")
        result = {}
        for resource in sorted(set(types.split())):
            if "/" not in resource:
                if resource == "secrets":
                    raw = self.k("get", resource, "-o",
                                 'jsonpath={range .items[*]}{.metadata.name}{"\\t"}{.metadata.uid}{"\\n"}{end}',
                                 ns=ns)
                    result[resource] = {key: {"uid": value} for key, value in
                                        (line.split("\t") for line in raw.splitlines())}
                else:
                    result[resource] = {name(o): summary(o) for o in self.items(resource, ns)}
        require({PVC, CM, "serviceaccounts", "secrets", "cronjobs.batch"} <= result.keys(),
                "Incomplete API discovery")
        return result

    def guard(self):
        source = self.get("namespace", SRC)
        require(source and uid(source) == self.source_uid and phase(source) == "Active", "Source changed")
        if self.dest_uid:
            dest = self.get("namespace", DST)
            require(dest and uid(dest) == self.dest_uid and phase(dest) == "Active", "Destination changed")
        if self.configured:
            require(self.get(CM, "pai-cluster-id", DST)["data"]["cluster-id"] == self.args.cluster_name,
                    "Target cluster ID mismatch")
        require(self.get(CM, "pai-cluster-id", SRC)["data"]["cluster-id"] == self.args.cluster_name,
                "Source cluster ID mismatch")

    def connect(self):
        from kubernetes import client, config
        self.api = config.new_client_from_config(config_file=str(self.config), context=self.context,
                                                 persist_config=False)
        require(client.CoreV1Api(self.api).read_namespace(SRC).metadata.uid == self.source_uid,
                "Python client and kubectl target different clusters")

    def authorize_storage(self):
        for verb, resource, ns in (("delete", PVC, SRC), ("create", PVC, DST), ("patch", PV, None)):
            require(self.k("auth", "can-i", verb, resource, ns=ns) == "yes",
                    f"Missing permission: {verb} {resource}")
        self.items("volumeattachments.storage.k8s.io")

    def create(self, body, ns=None):
        self.guard()
        return json.loads(self.k("create", "-f", "-", "-o", "json", ns=ns, body=body))

    def delete_claim(self, obj):
        self.guard()
        path = f"/api/v1/namespaces/{SRC}/{PVC}/{name(obj)}"
        pre = {"uid": uid(obj), "resourceVersion": obj["metadata"]["resourceVersion"]}
        self.api.call_api(path, "DELETE", body={"apiVersion": "v1", "kind": "DeleteOptions",
                           "propagationPolicy": "Foreground", "preconditions": pre},
                          header_params={"Content-Type": "application/json"},
                          auth_settings=["BearerToken"], _request_timeout=30)

    def reserve(self, volume, target):
        self.guard()
        # Replace the complete old reference atomically. Never expose an Available PV.
        patch = [{"op": "test", "path": "/metadata/resourceVersion",
                  "value": volume["metadata"]["resourceVersion"]},
                 {"op": "test", "path": "/metadata/uid", "value": uid(volume)},
                 {"op": "test", "path": "/spec/persistentVolumeReclaimPolicy", "value": "Retain"},
                 {"op": "test", "path": "/spec/claimRef", "value": volume["spec"]["claimRef"]},
                 {"op": "replace", "path": "/spec/claimRef",
                  "value": {"apiVersion": "v1", "kind": "PersistentVolumeClaim",
                            "name": name(target), "namespace": DST, "uid": uid(target)}}]
        self.k("patch", PV, name(volume), "--type=json", "-p", json.dumps(patch))

    def pai(self, *args):
        self.guard()
        root = self.args.old_root if args[:2] == ("service", "stop") else ROOT
        # A paictl timeout must not orphan a still-running shell or kubectl process.
        import signal
        process = subprocess.Popen([str(root / "paictl.py"), *args], cwd=root, text=True,
                                   stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            process.communicate(self.args.cluster_name + "\n", timeout=self.args.timeout)
        finally:
            if process.poll() is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                process.wait()
        require(process.returncode == 0, f"paictl {args} failed")


def backing(spec):
    return hashlib.sha256(json.dumps(spec["csi"], sort_keys=True).encode()).hexdigest()


def check_volume(volume, record, ns, claim_uid):
    require(volume and uid(volume) == record["pv_uid"] and not volume["metadata"].get("deletionTimestamp"),
            "PV missing or replaced: " + record["pv"])
    spec = volume["spec"]
    ref = spec.get("claimRef") or {}
    require(spec.get("persistentVolumeReclaimPolicy") == "Retain" and backing(spec) == record["backing"] and
            spec.get("storageClassName", "") == record["spec"].get("storageClassName", "") and
            spec.get("volumeMode", "Filesystem") == record["spec"].get("volumeMode", "Filesystem") and
            (ref.get("namespace"), ref.get("name"), ref.get("uid")) == (ns, record["name"], claim_uid),
            "Unexpected reclaim policy or claimRef: " + record["pv"])


def mount_names(spec):
    return {v["persistentVolumeClaim"]["claimName"] for v in spec.get("volumes", [])
            if "persistentVolumeClaim" in v}


def image_names(pod):
    return {v["image"].rsplit("/", 1)[-1].split("@")[0].split(":")[0] for v in pod["containers"]}


def check_controller(obj, service):
    key, spec = name(obj), obj["spec"]
    app = key if service in ("hivedscheduler", "cluster-local-storage", "alert-manager") else service
    if service == "internal-storage":
        app = "internal-storage-create"
    expected = {"redis": "redis-monitoring", "alertmanager": "alertmanager",
                "log-manager-ds": "log-manager-nginx", "cluster-local-storage-worker-ds": "cluster-local-storage",
                "internal-storage-create-ds": "internal-storage-create"}.get(key, service)
    if key.startswith("hivedscheduler-ds-"):
        expected = "kube-scheduler"
    require(spec["selector"].get("matchLabels", {}).get("app") == app
            and expected in image_names(spec["template"]["spec"]), "Controller ownership mismatch: " + key)


def service_order(services, preferred, dependencies):
    result, visiting = [], set()

    def visit(s):
        if s not in services or s in result:
            return
        require(s not in visiting, "Cyclic service prerequisites: " + s)
        visiting.add(s)
        for dep in dependencies(s):
            visit(dep)
        visiting.remove(s)
        result.append(s)

    for s in preferred:
        visit(s)
    require(set(result) == services, "Unordered service in plan")
    return result


def identity_plan(c, inventory, approved_ids=()):
    accounts = inventory.get("serviceaccounts", {})
    has_map = AZCOPY in inventory[CM]
    require(has_map == (BLOB_SA in accounts), "Incomplete AzCopy account/ConfigMap pair")
    result = []
    for account, credential in ((ACR_SA, "aksacrfc-ltp"), (BLOB_SA, "blob-access-pod-federated-cred-ltp")):
        if account not in accounts:
            continue
        source = c.get("serviceaccounts", account, SRC)
        require(not source["metadata"].get("ownerReferences") and not source["metadata"].get("deletionTimestamp")
                and not source.get("imagePullSecrets"), "Managed or customized account: " + account)
        annotated = source["metadata"].get("annotations", {}).get(CLIENT_ID)
        client = (c.get(CM, AZCOPY, SRC)["data"]["storageIdentityId"]
                  if account == BLOB_SA else annotated)
        require(client and (not annotated or annotated == client), "Invalid identity for " + account)
        issuer = json.loads(c.k("get", "--raw", "/.well-known/openid-configuration"))["issuer"]
        identities = json.loads(run(["az", "identity", "list", "-o", "json"]))
        matches = [i for i in identities if i["clientId"] == client]
        require(len(matches) == 1, "Check Azure subscription and identity for " + account)
        identity = matches[0]
        options = ["--identity-name", identity["name"], "--resource-group", identity["resourceGroup"],
                   "--subscription", identity["id"].split("/")[2]]
        entries = json.loads(run(["az", "identity", "federated-credential", "list", *options, "-o", "json"]))
        subject = f"system:serviceaccount:{DST}:{account}"
        def bound(namespace):
            return any(e["issuer"] == issuer and e["subject"] == f"system:serviceaccount:{namespace}:{account}"
                       and e["audiences"] == [AUDIENCE] for e in entries)
        exists = bound(DST)
        if not exists:
            require(not any(e["name"] == credential or (e["issuer"] == issuer and e["subject"] == subject)
                            for e in entries), "Conflicting target credential for " + account)
            if not bound(SRC):
                require(identity["id"].lower() in {v.lower() for v in approved_ids},
                        "Missing source federation for this issuer; verify and pass --identity-id for " + account)
        if account == ACR_SA or not (exists or bound(SRC)):
            clusters = json.loads(run(["az", "aks", "list", "--subscription", options[-1], "-o", "json"]))
            matches = [cluster for cluster in clusters
                       if (cluster.get("oidcIssuerProfile") or {}).get("issuerUrl") == issuer
                       and cluster["resourceGroup"].lower() == identity["resourceGroup"].lower()]
            require(len(matches) == 1, "Cannot verify AKS issuer in identity resource group")
            if account == ACR_SA:
                kubelet = matches[0].get("identityProfile", {}).get("kubeletidentity", {})
                require(kubelet.get("clientId") == client, "ACR identity differs from AKS kubelet")
        result.append({"account": account, "client": client, "annotated": bool(annotated),
                       "issuer": issuer, "subject": subject, "options": options,
                       "credential": credential, "exists": exists})
    return result


def prepare_identities(c, identities, log):
    for item in identities:
        account = item["account"]
        metadata = {"name": account, "namespace": DST}
        if item["annotated"]:
            metadata["annotations"] = {CLIENT_ID: item["client"]}
        log("create account " + account)
        c.create({"apiVersion": "v1", "kind": "ServiceAccount", "metadata": metadata}, DST)
        if account == BLOB_SA:
            log("create configmap " + AZCOPY)
            c.create({"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": AZCOPY},
                      "data": {"storageIdentityId": item["client"]}}, DST)
        if not item["exists"]:
            c.guard()
            log("create federation " + item["credential"])
            run(["az", "identity", "federated-credential", "create", *item["options"],
                 "--name", item["credential"], "--issuer", item["issuer"],
                 "--subject", item["subject"], "--audiences", AUDIENCE, "-o", "none"])


def validate_config(cfg, service, pod):
    configured = {cfg.get(service, {}).get(k) for k in STORAGE_KEYS.get(service, ())}
    require(mount_names(pod) == {v for v in configured if v}, "Storage config mismatch: " + service)
    if service in ("postgresql", "prometheus"):
        require(cfg.get(service, {}).get(STORAGE_KEYS[service][0]), "Missing data disk: " + service)
    registry = cfg.get("cluster", {}).get("docker-registry", {}).get("secret-name")
    require(all(s["name"] == registry for s in pod.get("imagePullSecrets", [])),
            "Unmanaged image pull secret: " + service)
    for volume in pod.get("volumes", []):
        if "secret" in volume:
            require(service in ("cluster-local-storage", "cluster-local-storage-worker")
                    and volume["secret"]["secretName"] == "cluster-local-storage-ssh-keys",
                    "Unmanaged Secret volume: " + service)
        require(not any("secret" in s for s in volume.get("projected", {}).get("sources", [])),
                "Unmanaged projected Secret: " + service)
    for container in pod.get("containers", []) + pod.get("initContainers", []):
        require(not any("secretKeyRef" in e.get("valueFrom", {}) for e in container.get("env", []))
                and not any("secretRef" in e for e in container.get("envFrom", [])),
                "Unmanaged Secret environment: " + service)


def check_rbac(c, service, namespace):
    path = ROOT / "src" / service / "deploy/rbac.yaml"
    if not path.exists():
        return []
    accounts = []
    for obj in yaml.safe_load_all(path.read_text()):
        kind, key = obj["kind"], name(obj)
        if kind == "ServiceAccount":
            require(c.get("serviceaccounts", key, namespace), "Missing ServiceAccount: " + key)
            accounts.append(key)
        elif kind in ("ClusterRoleBinding", "RoleBinding"):
            scope = obj["metadata"]["namespace"] if kind == "RoleBinding" else None
            binding = c.get(kind.lower() + "s", key, scope)
            subjects = [dict(s, namespace=namespace) for s in obj["subjects"]]
            require(binding and binding.get("subjects") == subjects and binding["roleRef"] == obj["roleRef"],
                    "Unexpected RBAC binding: " + key)
    return accounts


def discover(c, args, inventory, updater, deps):
    c.guard()
    target = c.get("namespace", DST)
    if target:
        require(phase(target) == "Active", "Destination is terminating")
        for resource, rows in c.inventory(DST).items():
            for key in rows:
                require((resource, key) in {("serviceaccounts", "default"), (CM, "kube-root-ca.crt")}
                        or resource.split(".")[0] == "events", f"Destination occupied: {resource}/{key}")
    controllers, services, selected = [], set(), set(args.pvc)
    for obj in c.items(",".join(APPS.values()), SRC):
        kind, key = obj["kind"], name(obj)
        spec = obj["spec"]
        svc = updater.CONTROLLERS.get((kind, key))
        if kind == "StatefulSet" and spec["selector"].get("matchLabels", {}).get("app") == key:
            for prefix, owner in (("cluster-local-storage-sts-", "cluster-local-storage"),
                                  ("hivedscheduler-ds-", "hivedscheduler")):
                if key.startswith(prefix) and key != prefix:
                    svc = owner
        require(svc, f"Unmapped controller {kind}/{key}; review before migrating")
        check_controller(obj, svc)
        require(not obj["metadata"].get("deletionTimestamp") and not spec.get("volumeClaimTemplates")
                and not obj["metadata"].get("ownerReferences"), "Unsupported controller: " + key)
        require(kind == "DaemonSet" or spec.get("replicas", 1) > 0, "Scaled-down controller: " + key)
        pod = spec["template"]["spec"]
        validate_config(args.settings, svc, pod)
        services.add(svc)
        selected.update(mount_names(pod))
        controllers.append({"service": svc, "resource": APPS[kind], "name": key, "uid": uid(obj),
                            "account": pod.get("serviceAccountName", "default"),
                            "generation": obj["metadata"]["generation"],
                            "images": [v["image"].split("@")[0] for v in spec["template"]["spec"]["containers"]]})
    for key in inventory.get("cronjobs.batch", {}):
        if key not in ALERT_JOBS:
            continue
        job = c.get("cronjobs", key, SRC)
        pod = job["spec"]["jobTemplate"]["spec"]["template"]["spec"]
        require(key in image_names(pod), "CronJob ownership mismatch: " + key)
        validate_config(args.settings, "alert-manager", pod)
        require("alert-manager" in services and not job["spec"].get("suspend")
                and not job.get("status", {}).get("active") and not job["metadata"].get("ownerReferences"),
                "Review alert CronJob before cutover: " + key)
        controllers.append({"service": "alert-manager", "resource": "cronjobs", "name": key,
                            "uid": uid(job), "generation": job["metadata"]["generation"]})
    require(services - updater.STOP_ONLY_SERVICES, "No restartable LTP controllers")
    maps = set(inventory[CM])
    require({"pai-configuration", "pai-cluster-id"} <= maps, "Source configuration not found")
    if {"pai-version", "host-configuration"} <= maps:
        services.add("cluster-configuration")
    else:
        require(not {"pai-version", "host-configuration"} & maps, "Incomplete cluster-configuration")
    require("cluster-configuration" in services or not args.settings.get("cluster", {}).get(
        "docker-registry", {}).get("secret-name"), "Missing registry secret provider")
    if RUNTIME in maps:
        services.add("openpai-runtime")
    require("cluster-local-storage" not in services or "cluster-local-storage-worker" in services,
            "Missing SSH key provider: cluster-local-storage-worker")
    require("rest-server" not in services or "openpai-runtime" in services, "Runtime config missing")
    if "rest-server" in services:
        require(BLOB_SA in inventory["serviceaccounts"], "Missing AzCopy identity; prepare before migration")
        for key in ("storage-server", "storage-config"):
            require(c.k("get", "secret", key, "-o", "name", ns="pai-storage"), "Missing " + key)
    preferred = ("cluster-configuration", *updater.SERVICE_ORDER, "openpai-runtime")
    order = service_order(services, preferred, deps)
    accounts = {s: check_rbac(c, s, SRC) for s in order}
    for obj in controllers:
        require(obj.get("account", "default") in ["default", *accounts[obj["service"]]],
                "Unexpected service account: " + obj["name"])
    claims = {name(p): p for p in c.items(PVC, SRC)}
    require(selected <= claims.keys(), "Missing PVC: " + str(sorted(selected - claims.keys())))
    volumes = c.items(PV) if selected else []
    records = []
    data_disks = [args.settings[s][STORAGE_KEYS[s][0]] for s in services & {"postgresql", "prometheus"}]
    require(len(data_disks) == len(set(data_disks)), "PostgreSQL and Prometheus cannot share a data disk")
    for key in sorted(selected):
        claim = claims[key]
        spec = claim["spec"]
        require(phase(claim) == "Bound" and not claim["metadata"].get("deletionTimestamp")
                and not claim["metadata"].get("ownerReferences") and spec.get("volumeName")
                and not any(spec.get(k) for k in ("dataSource", "dataSourceRef", "volumeAttributesClassName")),
                "Not an independent, stable Bound claim: " + key)
        matches = [v for v in volumes if (v["spec"].get("claimRef") or {}).get("name") == key
                   and v["spec"]["claimRef"].get("namespace") in (SRC, DST)]
        require(len(matches) == 1 and name(matches[0]) == spec["volumeName"] and phase(matches[0]) == "Bound"
                and not claim["status"].get("conditions"), "Unstable or ambiguous binding: " + key)
        pv = matches[0]
        driver = pv["spec"].get("csi", {})
        require(driver.get("driver") in ("disk.csi.azure.com", "blob.csi.azure.com")
                and driver.get("volumeHandle") and not any(v for k, v in driver.items() if k.endswith("SecretRef")),
                "Unsupported CSI driver or secret reference: " + key)
        require(key not in data_disks or driver["driver"] == "disk.csi.azure.com",
                "Expected Azure Disk: " + key)
        require(sum(v["spec"].get("csi", {}).get("volumeHandle") == driver["volumeHandle"]
                    for v in volumes) == 1, "Duplicate CSI volume handle: " + key)
        record = {"name": key, "uid": uid(claim), "pv": name(pv), "pv_uid": uid(pv),
                  "driver": driver["driver"], "backing": backing(pv["spec"]), "target": DST + "/" + key,
                  "spec": spec, "labels": claim["metadata"].get("labels", {})}
        check_volume(pv, record, SRC, uid(claim))
        records.append(record)
    owned = {o["uid"] for o in controllers}
    for replica in inventory.get("replicasets.apps", {}).values():
        if any(ref["uid"] in owned for ref in replica.get("ownerReferences", [])):
            owned.add(replica["uid"])
    for pod in c.items("pods", SRC):
        if mount_names(pod["spec"]) & selected:
            require(any(ref["uid"] in owned for ref in pod["metadata"].get("ownerReferences", [])),
                    "Unmanaged PVC consumer: " + name(pod))
    return {"context": c.context, "cluster": args.cluster_name, "source_uid": c.source_uid,
            "accounts": accounts, "legacy_tools": str(args.old_root),
            "destination_uid": uid(target) if target else None,
            "controllers": sorted(controllers, key=lambda item: (item["resource"], item["name"])),
            "stop": [s for s in reversed(order) if any(o["service"] == s for o in controllers)],
            "restore": [s for s in order if s not in updater.STOP_ONLY_SERVICES],
            "volumes": records, "unselected": sorted(claims.keys() - selected),
            "source_claims": {key: {"volume": obj["spec"].get("volumeName"), "phase": phase(obj),
                                    "uid": uid(obj)} for key, obj in claims.items()},
            "identities": identity_plan(c, inventory, getattr(args, "identity_id", []))}


def drained(c):
    for ns in (SRC, DST):
        if ns == DST and not c.dest_uid:
            continue
        for obj in c.items("frameworks.frameworkcontroller.microsoft.com", ns):
            require((obj.get("status") or {}).get("state") == "Completed", "Drain Framework: " + name(obj))
        for obj in c.items("pods", ns):
            if obj["metadata"].get("labels", {}).get("type") == "kube-launcher-task":
                require(phase(obj) in ("Succeeded", "Failed"), "Drain task: " + name(obj))


def detached(c, records):
    claims = {r["name"] for r in records}
    for ns in (SRC, DST):
        if any(mount_names(pod["spec"]) & claims for pod in c.items("pods", ns)):
            return False
    volumes = {r["pv"] for r in records}
    for obj in c.items("volumeattachments.storage.k8s.io"):
        if obj["spec"]["source"].get("persistentVolumeName") in volumes:
            return False
    return True


def verify(c, record):
    target = c.get(PVC, record["name"], DST)
    require(target and uid(target) == record["target_uid"] and
            target["spec"] == {"storageClassName": "", **record["spec"]} and
            not target["metadata"].get("deletionTimestamp"), "Destination claim changed: " + record["name"])
    pv = c.get(PV, record["pv"])
    check_volume(pv, record, DST, uid(target))
    return phase(target) == phase(pv) == "Bound"


def rebind(c, r, log, timeout):
    key = r["name"]
    def source():
        claim = c.get(PVC, key, SRC)
        require(claim and uid(claim) == r["uid"] and phase(claim) == "Bound"
                and claim["spec"] == r["spec"] and not claim["metadata"].get("deletionTimestamp"),
                "Source claim changed: " + key)
        pv = c.get(PV, r["pv"])
        check_volume(pv, r, SRC, r["uid"])
        require(phase(pv) == "Bound", "Source PV changed: " + key)
        return claim

    source()
    require(not c.get(PVC, key, DST), "Target exists: " + key)
    log("prebind " + key)
    spec = dict(r["spec"])
    spec.setdefault("storageClassName", "")
    target = c.create({"apiVersion": "v1", "kind": "PersistentVolumeClaim",
                       "metadata": {"name": key, "namespace": DST, "labels": r["labels"]},
                       "spec": spec}, DST)
    r["target_uid"] = uid(target)
    log("target created " + key)
    current = c.get(PVC, key, DST)
    require(current and uid(current) == uid(target) and current["spec"] == spec
            and not current["metadata"].get("deletionTimestamp"), "Target drift: " + key)
    require(detached(c, [r]), "Volume reattached: " + key)
    log("release " + key)
    drained(c)
    c.delete_claim(source())
    wait("source PVC deletion " + key, lambda: not c.get(PVC, key, SRC), timeout)

    def released():
        volume = c.get(PV, r["pv"])
        check_volume(volume, r, SRC, r["uid"])
        return volume if phase(volume) == "Released" else None

    pv = wait("PV release " + key, released, timeout)
    current = c.get(PVC, key, DST)
    require(current and uid(current) == uid(target) and current["spec"] == spec
            and not current["metadata"].get("deletionTimestamp"), "Target replaced: " + key)
    require(not c.get(PVC, key, SRC) and detached(c, [r]), "Source recreated or volume in use: " + key)
    log("reserve " + key)
    c.reserve(pv, current)
    wait("two-sided binding " + key, lambda: verify(c, r), timeout)
    log("bound " + key)


def migrate(c, plan, args, log):
    drained(c)
    if not plan["destination_uid"]:
        log("create namespace")
        ns = c.create({"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": DST}})
        c.dest_uid = uid(ns)
    else:
        c.dest_uid = plan["destination_uid"]
    plan["destination_uid"] = c.dest_uid
    log("prepare configuration")
    c.pai("config", "push", "-p", str(args.config), "-m", "service")
    c.configured = True
    c.guard()
    uploaded = c.get(CM, "pai-configuration", DST)
    require(uploaded and yaml.safe_load(uploaded["data"]["services-configuration.yaml"]) == args.settings,
            "Unexpected uploaded service configuration")
    if plan["identities"]:
        log("prepare workload identities")
        prepare_identities(c, plan["identities"], log)
        require(identity_plan(c, c.inventory(SRC)) == [dict(i, exists=True) for i in plan["identities"]],
                "Target federation not confirmed; services not stopped")
        for item in plan["identities"]:
            sa = c.get("serviceaccounts", item["account"], DST)
            require(sa and (not item["annotated"] or sa["metadata"]["annotations"][CLIENT_ID] == item["client"]),
                    "Incorrect target account: " + item["account"])
            if item["account"] == BLOB_SA:
                require(c.get(CM, AZCOPY, DST)["data"]["storageIdentityId"] == item["client"],
                        "Incorrect target AzCopy identity")
    for svc in plan["stop"]:
        drained(c)
        objects = [obj for obj in plan["controllers"] if obj["service"] == svc]
        for obj in objects:
            resource, key = obj["resource"], obj["name"]
            current = c.get(resource, key, SRC)
            require(current and uid(current) == obj["uid"] and
                    current["metadata"]["generation"] == obj["generation"], "Controller changed: " + key)
            if resource == "cronjobs":
                require(not current.get("status", {}).get("active"), "Active CronJob: " + key)
        log("stop " + svc)
        c.pai("service", "stop", "-n", svc)
        for obj in objects:
            resource, key = obj["resource"], obj["name"]
            wait("stop " + key, lambda: not c.get(resource, key, SRC), args.timeout)
        log("stopped " + svc)
    drained(c)
    require(not c.items(",".join(APPS.values()), SRC), "Source controllers still present")
    wait("storage detach", lambda: detached(c, plan["volumes"]), args.timeout)
    for record in plan["volumes"]:
        rebind(c, record, log, args.timeout)
    for svc in plan["restore"]:
        c.guard()
        require(all(verify(c, r) for r in plan["volumes"]), "Binding lost before " + svc)
        log("start " + svc)
        for obj in plan["controllers"]:
            if obj["service"] == svc:
                require(not c.get(obj["resource"], obj["name"], DST), "Destination changed: " + obj["name"])
        c.pai("service", "start", "-n", svc)
        require(check_rbac(c, svc, DST) == plan["accounts"][svc], "RBAC drift: " + svc)
        for obj in plan["controllers"]:
            if obj["service"] == svc:
                wait("ready " + obj["name"], lambda: ready(c.get(obj["resource"], obj["name"], DST)),
                     args.timeout)
                if obj["resource"] != "cronjobs":
                    restored = c.get(obj["resource"], obj["name"], DST)
                    check_controller(restored, svc)
                    validate_config(args.settings, svc, restored["spec"]["template"]["spec"])
        for marker in {"cluster-configuration": ["host-configuration", "pai-version"],
                       "openpai-runtime": [RUNTIME]}.get(svc, []):
            require(c.get(CM, marker, DST), "Missing service ConfigMap: " + marker)
        log("restored " + svc)
    c.guard()
    require(all(verify(c, r) for r in plan["volumes"]), "Final binding check failed")
    log("complete")


def ready(obj):
    if not obj or obj["metadata"].get("deletionTimestamp"):
        return False
    status = obj.get("status", {})
    if obj["kind"] == "CronJob":
        return not obj["spec"].get("suspend", False)
    if obj["kind"] == "DaemonSet":
        return status.get("desiredNumberScheduled", 0) > 0 and status.get("numberReady") == status["desiredNumberScheduled"]
    return status.get("readyReplicas", 0) >= obj["spec"].get("replicas", 1) > 0


def execute(c, args, updater, deps, state, log, confirm):
    inventory = c.inventory(SRC)
    state["default_inventory"] = inventory
    log("inventory")
    plan = discover(c, args, inventory, updater, deps)
    state["plan"] = plan
    log("planned")
    print(json.dumps(plan, indent=2))
    drained(c)
    if args.plan:
        return
    c.connect()
    if plan["volumes"]:
        c.authorize_storage()
    expected = f"MIGRATE {args.cluster_name} default -> ltp"
    require(confirm(f"Backups verified, submissions frozen and ownership confirmed? Type {expected}: ")
            == expected, "Cancelled")
    require(discover(c, args, c.inventory(SRC), updater, deps) == plan, "Plan changed; aborting")
    migrate(c, plan, args, log)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cluster-name", required=True)
    parser.add_argument("--context", required=True, help="Exact current kubectl context (namespace default)")
    parser.add_argument("--old-root", required=True, type=Path, help="Previous default-namespace paictl checkout")
    parser.add_argument("--config", required=True, type=Path, help="Prepared paictl service config directory")
    parser.add_argument("--pvc", action="append", default=[], help="Additional owned job PVC; repeat by name")
    parser.add_argument("--identity-id", action="append", default=[],
                        help="Verified Azure managed identity resource ID when source issuer differs; repeat per identity")
    parser.add_argument("--plan", action="store_true")
    parser.add_argument("--timeout", type=int, default=900)
    parser.add_argument("--journal", type=Path, required=True, help="New private file, outside the checkout")
    args = parser.parse_args()
    import updatePaiService as updater
    os.umask(0o077)
    args.config = args.config.resolve()
    require(args.timeout > 0 and args.cluster_name.strip() and len(args.cluster_name.splitlines()) == 1,
            "Invalid timeout or cluster name")
    require(ROOT not in args.journal.resolve().parents, "Keep journal outside the repository")
    for filename in ("config.yaml", "layout.yaml", "services-configuration.yaml"):
        require((args.config / filename).is_file(), "Missing " + filename)
    args.settings = yaml.safe_load((args.config / "services-configuration.yaml").read_text())
    require(args.settings.get("cluster", {}).get("common", {}).get("cluster-id", "pai") == args.cluster_name,
            "Local configuration cluster ID mismatch")
    args.old_root = args.old_root.resolve()
    legacy = (args.old_root / "deployment/paiLibrary/common/kubernetes_handler.py").read_text()
    require(args.old_root != ROOT and re.search(r'def get_configmap\([^\n]*namespace\s*=\s*"default"', legacy),
            "Use the previous default-namespace checkout for --old-root")
    require("namespace=\"ltp\"" in (ROOT / "deployment/paiLibrary/common/kubernetes_handler.py").read_text(),
            "Use the namespace-ltp paictl checkout")
    def deps(service):
        old = args.old_root / "src" / service / "deploy"
        script = yaml.safe_load((old / "service.yaml").read_text())["stop-script"]
        require((old / script).is_file() or (old / (script + ".template")).is_file(),
                "Missing legacy stop script: " + service)
        return yaml.safe_load((ROOT / "src" / service / "deploy/service.yaml").read_text()).get("prerequisite") or []

    with updater.locked(Path.home() / ".ltp-namespace-migration.lock"):
        c = Cluster(args)
        c.guard()
        result = subprocess.run([str(args.old_root / "paictl.py"), "config", "get-id"], cwd=args.old_root,
                                text=True, capture_output=True, timeout=60)
        ids = re.findall(r"Cluster-id is: ([^\r\n]+)", result.stdout + "\n" + result.stderr)
        require(result.returncode == 0 and {i.strip() for i in ids} == {args.cluster_name},
                "Previous paictl cluster ID mismatch")
        state = {"events": []}
        with args.journal.open("x"):
            pass
        def log(step):
            state["events"].append({"time": time.time(), "step": step})
            updater.atomic_json(args.journal, state)
            print(step, flush=True)
        try:
            execute(c, args, updater, deps, state, log, input)
        except (Exception, KeyboardInterrupt) as error:
            log("halted: " + type(error).__name__)
            raise


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, EOFError, KeyboardInterrupt) as error:
        sys.exit(f"Stopped: {error}. Inspect journal and cluster before recovery; no automatic rollback.")
    except Exception as error:
        # Kubernetes error bodies and YAML parser exceptions may include confidential data.
        sys.exit(f"Stopped: {type(error).__name__}. Inspect journal and cluster before recovery.")
