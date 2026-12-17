# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import migrateLtpNamespace as m


def resource(key, spec, kind="", state="Bound"):
    return {"kind": kind, "metadata": {"name": key, "uid": key + "-id", "generation": 1,
                                      "resourceVersion": "7"},
            "spec": spec, "status": {"phase": state, "readyReplicas": 1}}


class IdentityTests(unittest.TestCase):
    def test_existing_acr_and_new_blob_binding(self):
        c = Mock()
        c.k.return_value = '{"issuer":"aks"}'
        c.get.side_effect = lambda res, key, ns: {
            m.ACR_SA: {"metadata": {"annotations": {m.CLIENT_ID: "acr", "unrelated": "skip"}}},
            m.BLOB_SA: {"metadata": {}}, m.AZCOPY: {"data": {"storageIdentityId": "blob"}},
        }[key]
        inventory = {"serviceaccounts": [m.ACR_SA, m.BLOB_SA, "default"], m.CM: [m.AZCOPY]}
        ids = json.dumps([{"clientId": key, "name": key, "resourceGroup": "rg",
                           "id": "/subscriptions/sub/resourceGroups/rg"} for key in ("acr", "blob")])
        def federation(ns, sa):
            return json.dumps([{"issuer": "aks", "subject": f"system:serviceaccount:{ns}:{sa}",
                                "name": "existing", "audiences": [m.AUDIENCE]}])
        aks = json.dumps([{"resourceGroup": "rg", "oidcIssuerProfile": {"issuerUrl": "aks"},
                           "identityProfile": {"kubeletidentity": {"clientId": "acr"}}}])
        with patch.object(m, "run", side_effect=[ids, federation("ltp", m.ACR_SA), aks,
                                                 ids, federation("default", m.BLOB_SA), ""]) as az:
            plan = m.identity_plan(c, inventory)
            c.create.assert_not_called()
            m.prepare_identities(c, plan, Mock())
            objects = [call.args[0] for call in c.create.call_args_list]
            self.assertEqual([m.name(obj) for obj in objects], [m.ACR_SA, m.BLOB_SA, m.AZCOPY])
            self.assertTrue(all(call.args[1] == "ltp" for call in c.create.call_args_list))
            self.assertEqual(objects[0]["metadata"]["annotations"], {m.CLIENT_ID: "acr"})
            self.assertEqual(objects[2]["data"], {"storageIdentityId": "blob"})
            self.assertIn("system:serviceaccount:ltp:blob-access-pod-sa", az.call_args.args[0])
        with patch.object(m, "run", side_effect=[ids, federation("default", "another-account")]):
            with self.assertRaisesRegex(RuntimeError, "Missing source federation"):
                m.identity_plan(c, inventory)

    def test_incomplete_azcopy_fails_before_writes(self):
        with self.assertRaisesRegex(RuntimeError, "Incomplete AzCopy"):
            m.identity_plan(Mock(), {m.CM: [m.AZCOPY]})

    def test_stale_issuer_needs_verified_identity_and_matching_aks(self):
        c = Mock()
        c.k.return_value = '{"issuer":"current"}'
        c.get.return_value = {"metadata": {"annotations": {m.CLIENT_ID: "acr"}}}
        inventory = {"serviceaccounts": [m.ACR_SA], m.CM: []}
        arm = "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.ManagedIdentity/userAssignedIdentities/acr"
        ids = json.dumps([{"clientId": "acr", "name": "acr", "resourceGroup": "rg", "id": arm}])
        old = json.dumps([{"issuer": "old", "subject": "system:serviceaccount:default:azure-acr-identity",
                           "audiences": [m.AUDIENCE], "name": "aksacrfc"}])
        with patch.object(m, "run", side_effect=[ids, old, "[]"]):
            with self.assertRaisesRegex(RuntimeError, "Cannot verify AKS"):
                m.identity_plan(c, inventory, [arm])
        aks = json.dumps([{"resourceGroup": "rg", "oidcIssuerProfile": {"issuerUrl": "current"},
                           "identityProfile": {"kubeletidentity": {"clientId": "acr"}}}])
        with patch.object(m, "run", side_effect=[ids, old, aks]):
            item, = m.identity_plan(c, inventory, [arm])
            self.assertEqual(item["issuer"], "current")
            self.assertFalse(item["exists"])
        with patch.object(m, "run", side_effect=[ids, old, aks.replace('"acr"', '"other"')]):
            with self.assertRaisesRegex(RuntimeError, "kubelet"):
                m.identity_plan(c, inventory, [arm])
        c.create.assert_not_called()


class Fake:
    context, source_uid, dest_uid = "offline", "src-id", None

    def __init__(self):
        self.changes, self.pods, self.attachments = [], [], []
        self.apps = {}
        for key in ("front", "postgresql"):
            volumes = [{"persistentVolumeClaim": {"claimName": "data"}}] if key == "postgresql" else []
            self.apps[key] = resource(key, {"selector": {"matchLabels": {"app": key}},
                                        "template": {"spec": {"volumes": volumes,
                                        "containers": [{"image": "ltp/" + key}]}}}, "Deployment")
        self.templates = copy.deepcopy(self.apps)
        self.claim = resource("data", {"volumeName": "disk", "storageClassName": "managed-csi"})
        self.disk = resource("disk", {"persistentVolumeReclaimPolicy": "Retain",
                                      "storageClassName": "managed-csi",
                                      "csi": {"driver": "disk.csi.azure.com", "volumeHandle": "original"},
                                      "claimRef": {"namespace": m.SRC, "name": "data", "uid": "data-id"}})
        self.target = None
        self.new = {}

    def guard(self):
        pass

    def get(self, res, key, ns=None):
        if res == "namespace":
            return None
        if res == "deployments":
            return (self.apps if ns == m.SRC else self.new).get(key)
        if res == m.PVC:
            return self.claim if ns == m.SRC else self.target
        if res == m.PV:
            return self.disk
        if res == m.CM:
            return {"data": {"cluster-id": "test", "services-configuration.yaml":
                             "postgresql: {db-remote-disk: data}"}}
        raise AssertionError(res)

    def items(self, res, ns=None):
        if res == ",".join(m.APPS.values()):
            return list(self.apps.values())
        if res == m.PVC:
            return [self.claim, resource("unrelated", {})]
        if res == m.PV:
            return [self.disk]
        if res == "pods":
            return self.pods
        if res == "volumeattachments.storage.k8s.io":
            return self.attachments
        if res == "frameworks.frameworkcontroller.microsoft.com":
            return []
        raise AssertionError(res)

    def create(self, body, ns=None):
        self.changes.append("create " + m.name(body))
        if body["kind"] == "Namespace":
            return resource(m.DST, {})
        assert ns == m.DST and body["spec"]["volumeName"] == "disk"
        self.target = resource("data", body["spec"], state="Pending")
        self.target["metadata"]["uid"] = "new-id"
        return self.target

    def pai(self, *args):
        if args[0] == "config":
            self.changes.append("config")
        elif args[1] == "stop":
            self.changes.append("stop " + args[-1])
            del self.apps[args[-1]]
        else:
            self.changes.append("start " + args[-1])
            self.new[args[-1]] = self.templates[args[-1]]

    def delete_claim(self, obj):
        self.changes.append("delete " + m.name(obj))
        assert self.target and self.claim
        self.claim = None
        self.disk["status"]["phase"] = "Released"

    def reserve(self, volume, target):
        self.changes.append("reserve")
        assert m.phase(volume) == "Released"
        volume["spec"]["claimRef"].update(namespace=m.DST, uid=m.uid(target))
        volume["status"]["phase"] = target["status"]["phase"] = "Bound"


class Migration(unittest.TestCase):
    def setUp(self):
        self.c = Fake()
        self.args = SimpleNamespace(cluster_name="test", pvc=[], config="/offline", timeout=0,
                                    old_root="/old", settings={"postgresql": {"db-remote-disk": "data"}})
        self.updater = SimpleNamespace(CONTROLLERS={("Deployment", key): key for key in self.c.apps},
                                       SERVICE_ORDER=("front", "postgresql"), STOP_ONLY_SERVICES=set())
        self.inventory = {m.CM: {"pai-cluster-id": {}, "pai-configuration": {}}}

    def plan(self):
        return m.discover(self.c, self.args, self.inventory, self.updater,
                          lambda s: ["postgresql"] if s == "front" else [])

    def invoke(self, plan_only, confirm):
        self.c.connect = Mock()
        self.c.authorize_storage = Mock()
        self.c.inventory = Mock(return_value=self.inventory)
        self.args.plan = plan_only
        state = {}
        with patch("builtins.print"):
            m.execute(self.c, self.args, self.updater, lambda _: [], state, lambda _: None, confirm)
        return state

    def test_read_only_plan(self):
        confirm = Mock()
        result = self.invoke(True, confirm)
        self.assertEqual(result["default_inventory"], self.inventory)
        self.c.connect.assert_not_called()
        confirm.assert_not_called()
        self.assertEqual(self.c.changes, [])

    def test_alert_schedules_are_owned_and_must_be_idle(self):
        self.inventory["cronjobs.batch"] = {"unrelated": {}, "cluster-utilization": {}}
        self.updater.CONTROLLERS[("Deployment", "front")] = "alert-manager"
        self.updater.SERVICE_ORDER = ("alert-manager", "postgresql")
        self.c.apps["front"]["spec"]["template"]["spec"]["containers"][0]["image"] = "ltp/alert-manager"
        pod = {"containers": [{"image": "ltp/cluster-utilization:stable"}]}
        job = resource("cluster-utilization", {"jobTemplate": {"spec": {"template": {"spec": pod}}}}, "CronJob")
        rbac = patch.object(m, "check_rbac", return_value=[])
        rbac.start()
        self.addCleanup(rbac.stop)
        get = self.c.get
        self.c.get = lambda res, key, ns=None: job if res == "cronjobs" else get(res, key, ns)
        self.assertEqual([v["name"] for v in self.plan()["controllers"] if v["resource"] == "cronjobs"],
                         ["cluster-utilization"])
        job["status"]["active"] = [{"name": "running"}]
        with self.assertRaisesRegex(RuntimeError, "Review alert CronJob"):
            self.plan()

    def test_cancel_before_writes(self):
        with self.assertRaisesRegex(RuntimeError, "Cancelled"):
            self.invoke(False, lambda _: "no")
        self.assertFalse(self.c.changes)

    def test_single_confirmation_for_entire_run(self):
        confirm = Mock(return_value="MIGRATE test default -> ltp")
        result = self.invoke(False, confirm)
        confirm.assert_called_once()
        self.assertIn("reserve", self.c.changes)
        self.assertEqual(set(self.c.new), {"postgresql", "front"})
        self.assertEqual(result["plan"]["volumes"][0]["target_uid"], "new-id")

    def test_one_invocation(self):
        plan = self.plan()
        self.assertEqual(self.c.changes, [])
        self.assertEqual(plan["unselected"], ["unrelated"])
        events = []
        m.migrate(self.c, plan, self.args, events.append)
        self.assertEqual(self.c.changes, ["create ltp", "config", "stop front", "stop postgresql",
                                          "create data", "delete data", "reserve", "start postgresql", "start front"])
        self.assertEqual(events[-1], "complete")
        self.assertEqual(self.c.target["spec"]["volumeName"], "disk")

    def test_unsafe_source_fails_before_writes(self):
        for field, value in (("persistentVolumeReclaimPolicy", "Delete"), ("claimRef", {"uid": "wrong"})):
            self.c = Fake()
            self.c.disk["spec"][field] = value
            with self.assertRaises(RuntimeError):
                self.plan()
            self.assertFalse(self.c.changes)

    def test_mount_or_attachment_prevents_release(self):
        for kind in ("pod", "attachment"):
            self.c = Fake()
            if kind == "pod":
                self.c.pods = [resource("other", {"volumes": [{"persistentVolumeClaim": {"claimName": "data"}}]})]
            else:
                self.c.attachments = [resource("attached", {"source": {"persistentVolumeName": "disk"}})]
            with self.assertRaises(RuntimeError):
                m.migrate(self.c, self.plan(), self.args, lambda _: None)
            self.assertNotIn("delete data", self.c.changes)
            self.assertNotIn("start postgresql", self.c.changes)

    def test_replaced_source_or_destination_aborts(self):
        plan = self.plan()
        self.c.claim["metadata"]["uid"] = "replaced"
        with self.assertRaises(RuntimeError):
            m.rebind(self.c, plan["volumes"][0], lambda _: None, 0)
        self.c = Fake()
        self.c.target = copy.deepcopy(self.c.claim)
        with self.assertRaises(RuntimeError):
            m.rebind(self.c, plan["volumes"][0], lambda _: None, 0)
        self.assertFalse(self.c.changes)

    def test_no_restart_on_wrong_binding(self):
        original = self.c.reserve
        def wrong(pv, target):
            original(pv, target)
            pv["spec"]["claimRef"]["uid"] = "other"
        self.c.reserve = wrong
        with self.assertRaises(RuntimeError):
            m.migrate(self.c, self.plan(), self.args, lambda _: None)
        self.assertFalse(self.c.new)

    def test_reservation_is_single_conditional_patch(self):
        client = Mock()
        m.Cluster.reserve(client, self.c.disk, resource("data", {}))
        args = client.k.call_args.args
        patch = json.loads(args[-1])
        self.assertEqual([item["op"] for item in patch], ["test"] * 4 + ["replace"])
        self.assertEqual(patch[-1]["value"]["namespace"], "ltp")
        self.assertEqual(patch[-1]["path"], "/spec/claimRef")

    def test_delete_has_uid_and_version_preconditions(self):
        client = Mock()
        m.Cluster.delete_claim(client, self.c.claim)
        request = client.api.call_api.call_args
        self.assertEqual(request.args, ("/api/v1/namespaces/default/persistentvolumeclaims/data", "DELETE"))
        self.assertEqual(request.kwargs["body"]["preconditions"], {"uid": "data-id", "resourceVersion": "7"})

    def test_drift_or_unknown_ownership_prevents_any_write(self):
        for field in ("selector", "storage", "secret", "consumer", "duplicate"):
            with self.subTest(field=field):
                self.c = Fake()
                spec = self.c.apps["postgresql"]["spec"]
                if field == "selector":
                    spec["selector"]["matchLabels"]["app"] = "another-team"
                elif field == "storage":
                    spec["template"]["spec"]["volumes"] = []
                elif field == "secret":
                    spec["template"]["spec"]["volumes"].append({"secret": {"secretName": "external"}})
                elif field == "consumer":
                    self.c.pods = [resource("another-job", spec["template"]["spec"])]
                else:
                    items = self.c.items
                    self.c.items = lambda res, ns=None: items(res, ns) * (2 if res == m.PV else 1)
                with self.assertRaises(RuntimeError):
                    self.invoke(False, Mock())
                self.assertFalse(self.c.changes)

    def test_active_framework_and_occupied_destination_prevent_confirmation(self):
        items = self.c.items
        self.c.items = lambda res, ns=None: ([{"metadata": {"name": "active"}, "status": {"state": "Running"}}]
                                              if res.startswith("frameworks.") else items(res, ns))
        confirm = Mock()
        with self.assertRaisesRegex(RuntimeError, "Drain Framework"):
            self.invoke(False, confirm)
        self.c.get = Mock(return_value=resource("ltp", {}, state="Active"))
        with self.assertRaisesRegex(RuntimeError, "Destination occupied"):
            self.invoke(False, confirm)
        confirm.assert_not_called()
        self.assertFalse(self.c.changes)

    def test_failed_legacy_stop_halts_before_storage(self):
        pai = self.c.pai
        def fail(*args):
            if args[1] == "stop":
                raise RuntimeError("old stop failed")
            pai(*args)
        self.c.pai = fail
        events = []
        with self.assertRaisesRegex(RuntimeError, "old stop failed"):
            m.migrate(self.c, self.plan(), self.args, events.append)
        self.assertEqual(events[-1], "stop front")
        self.assertEqual(self.c.changes, ["create ltp", "config"])

    def test_paictl_routes_stop_only_to_previous_checkout(self):
        client = Mock(args=SimpleNamespace(old_root=Path("/old"), cluster_name="test", timeout=60))
        with patch.object(m.subprocess, "Popen") as popen:
            popen.return_value.returncode = 0
            for action, root in (("stop", Path("/old")), ("start", m.ROOT)):
                m.Cluster.pai(client, "service", action, "-n", "postgresql")
                self.assertEqual(popen.call_args.args[0],
                                 [str(root / "paictl.py"), "service", action, "-n", "postgresql"])
                self.assertEqual(popen.call_args.kwargs["cwd"], root)
                popen.return_value.communicate.assert_called_with("test\n", timeout=60)

    def test_inventory_never_exports_config_env_or_secret_payload(self):
        c = Mock()
        c.k.side_effect = ["configmaps serviceaccounts secrets persistentvolumeclaims pods cronjobs.batch",
                           "secret-name\tuid"]
        pod = resource("task", {"containers": [{"env": [{"value": "private"}]}],
                                "volumes": [{"persistentVolumeClaim": {"claimName": "data"}}]}, "Pod")
        cm = dict(resource("settings", {}, "ConfigMap"), data={"config": "private"})
        c.items.side_effect = lambda res, ns: {"configmaps": [cm], "pods": [pod]}.get(res, [])
        result = m.Cluster.inventory(c, m.SRC)
        self.assertNotIn("private", json.dumps(result))
        self.assertEqual(result["pods"]["task"]["claims"], ["data"])
        self.assertEqual(result["secrets"]["secret-name"], {"uid": "uid"})
        self.assertNotIn("secrets", [call.args[0] for call in c.items.call_args_list])

    def test_context_and_cluster_guards(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(Path, "home", return_value=Path(directory)), \
                patch.dict(m.os.environ, {}, clear=True), patch.object(m, "run") as run:
            config = Path(directory) / ".kube" / "config"
            config.parent.mkdir()
            config.write_text("original")
            self.args.context = "expected"
            run.return_value = "other"
            with self.assertRaisesRegex(RuntimeError, "current context"):
                m.Cluster(self.args)
            run.side_effect = ["expected", "ltp"]
            with self.assertRaisesRegex(RuntimeError, "default-namespace"):
                m.Cluster(self.args)
            source = json.dumps(resource(m.SRC, {}, state="Active"))
            run.side_effect = ["expected", "", source, source, '{"data":{"cluster-id":"other"}}']
            client = m.Cluster(self.args)
            with self.assertRaisesRegex(RuntimeError, "Source cluster ID mismatch"):
                client.create({"kind": "Namespace"})
            self.assertEqual(run.call_args.args[0][1:3], ["--context", "expected"])
            config.write_text("changed")
            with self.assertRaisesRegex(RuntimeError, "Kubeconfig changed"):
                client.guard()

    def test_runtime_binding_preserves_storage_scope(self):
        c = Mock()
        def lookup(resource, key, ns):
            if resource == "serviceaccounts":
                return ns == m.DST
            role = "Role" if ns == "pai-storage" else "ClusterRole"
            return {"roleRef": {"kind": role, "apiGroup": "rbac.authorization.k8s.io",
                                "name": key.removesuffix("-binding")},
                    "subjects": [{"kind": "ServiceAccount", "namespace": m.DST, "name": "runtime-account"}]}
        c.get.side_effect = lookup
        self.assertEqual(m.check_rbac(c, "openpai-runtime", m.DST), ["runtime-account"])
        c.get.assert_any_call("rolebindings", "runtime-storage-role-binding", "pai-storage")
        with self.assertRaisesRegex(RuntimeError, "Unexpected RBAC"):
            c.get.side_effect = lambda res, key, ns: True if res == "serviceaccounts" else {"subjects": []}
            m.check_rbac(c, "openpai-runtime", m.DST)


if __name__ == "__main__":
    unittest.main()
