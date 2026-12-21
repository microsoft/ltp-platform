# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

import yaml
from kubernetes import client
from kubernetes.client.rest import ApiException

from . import conf_storage_util as storage
from .download import download_configuration
from .synchronization import Synchronization
from .upload import UploadConfiguration
from ..paiLibrary.paiService import service_management_configuration as management


class TestConfiguration(unittest.TestCase):
    def setUp(self):
        self.api = Mock(spec=client.CoreV1Api)
        api = patch.object(storage.kubernetes_handler, "get_kubernetes_corev1api", return_value=self.api)
        api.start()
        self.addCleanup(api.stop)
        self.api.read_namespaced_secret.side_effect = ApiException(status=404)
        self.api.read_namespaced_config_map.side_effect = ApiException(status=404)
        self.machine = {"nodename": "node", "hostip": "192.0.2.1", "machine-type": "gpu"}
        self.device = {"type": "nvidia", "count": 8}
        self.files = {
            "config.yaml": "private: value\n",
            "services-configuration.yaml": "rest-server: {jwt-secret: private}\n",
            "layout.yaml": yaml.safe_dump({
                "machine-list": [dict(self.machine, password="private")],
                "machine-sku": {"gpu": {"computing-device": dict(self.device, key="private")}},
                "kubernetes": {"token": "private"},
            }),
        }

    def legacy(self):
        self.api.read_namespaced_config_map.side_effect = None
        self.api.read_namespaced_config_map.return_value = client.V1ConfigMap(
            metadata=client.V1ObjectMeta(resource_version="7"),
            data={**self.files, "services-configuration.yaml.old": "backup"})

    def test_service_config_download_is_private_and_removed_even_on_failure(self):
        self.legacy()
        with patch.object(download_configuration, "check_cluster_id"), \
                patch("deployment.confStorage.download.pai_version.check_cluster_version"), \
                patch.object(management, "cluster_object_model") as model:
            for fail in (False, True):
                paths = []

                def parse():
                    path = Path(model.call_args.kwargs["configuration_path"])
                    paths.append(path)
                    self.assertEqual(path.stat().st_mode & 0o777, 0o700)
                    self.assertEqual((path / "layout.yaml").read_text(), self.files["layout.yaml"])
                    if fail:
                        raise ValueError("invalid configuration")

                model.return_value.service_config.side_effect = parse
                with self.assertRaises(ValueError) if fail else nullcontext():
                    management.get_cluster_object_model_from_k8s("test")
                self.assertFalse(paths[0].exists())

    def use_saved_secret(self):
        self.api.read_namespaced_secret.side_effect = None
        self.api.read_namespaced_secret.return_value = self.api.create_namespaced_secret.call_args[0][1]

    def test_sync_preserves_source_and_never_generates_or_uploads_backups(self):
        with tempfile.TemporaryDirectory() as source:
            for key, text in self.files.items():
                Path(source, key).write_text(text)
            backup = Path(source, "services-configuration.yaml.old")
            sync = Synchronization(pai_cluster_configuration_path=source, config_push_list=list(self.files))
            with patch.object(sync, "get_external_storage_conf", return_value={"type": "local"}), \
                    patch("deployment.confStorage.synchronization.get_external_storage", return_value=nullcontext(source)), \
                    patch.object(UploadConfiguration, "check_cluster_id"), \
                    patch("deployment.confStorage.upload.pai_version.check_cluster_version"):
                sync.sync_data_from_source()
                self.assertFalse(backup.exists())
                self.use_saved_secret()
                backup.write_text("existing backup")
                sync.sync_data_from_source()
                self.assertEqual(backup.read_text(), "existing backup")
                saved = self.api.replace_namespaced_secret.call_args[0][2]
                self.assertEqual(storage._configuration(saved, None), self.files)
                self.assertEqual(Path(source, "services-configuration.yaml").read_text(),
                                 self.files["services-configuration.yaml"])

    def test_first_service_push_and_pull(self):
        with tempfile.TemporaryDirectory() as source, tempfile.TemporaryDirectory() as dest:
            for key, text in self.files.items():
                Path(source, key).write_text(text)
            Path(source, "services-configuration.yaml.old").write_text("backup")
            UploadConfiguration(source, "test", list(self.files)).upload_latest_configuration()
            self.use_saved_secret()
            self.api.read_namespaced_config_map.reset_mock()
            download_configuration(dest, "test").download_cluster_configuration(dest)
            self.api.read_namespaced_config_map.assert_not_called()
            self.assertEqual({p.name: p.read_text() for p in Path(dest).iterdir()}, self.files)
            for p in Path(dest).iterdir():
                self.assertEqual(p.stat().st_mode & 0o777, 0o600)

    def test_legacy_layout_update_keeps_private_files(self):
        self.legacy()
        self.assertEqual(storage.get_configuration("test"), self.files)
        self.api.read_namespaced_config_map.return_value.data["kubernetes-configuration.yaml"] = "private"
        storage.update_configuration("test", {"layout.yaml": self.files["layout.yaml"]})
        public = self.api.replace_namespaced_config_map.call_args[0][2]
        self.assertEqual(public.metadata.resource_version, "7")
        self.assertIn(storage.PROJECTION, public.metadata.annotations)
        self.assertEqual(list(public.data), ["layout.yaml"])
        self.assertEqual(yaml.safe_load(public.data["layout.yaml"]), {
            "machine-list": [self.machine], "machine-sku": {"gpu": {"computing-device": self.device}}})
        self.use_saved_secret()
        expected = {**self.files, "kubernetes-configuration.yaml": "private"}
        self.assertEqual(storage.get_configuration("test"), expected)
        storage.update_configuration("test", {"layout.yaml": "machine-list: []"})
        saved = self.api.replace_namespaced_secret.call_args[0][2]
        self.assertEqual(storage._configuration(saved, None), {**expected, "layout.yaml": "machine-list: []"})

    def test_no_fallback_on_denial_or_missing_private_copy(self):
        self.legacy()
        self.api.read_namespaced_secret.side_effect = ApiException(status=403)
        with self.assertRaisesRegex(RuntimeError, "403"):
            storage.get_configuration("test")
        self.api.read_namespaced_config_map.assert_not_called()
        self.api.read_namespaced_secret.side_effect = ApiException(status=404)
        self.api.read_namespaced_config_map.return_value.metadata.annotations = {storage.PROJECTION: "v1"}
        with self.assertRaisesRegex(RuntimeError, "restore"):
            storage.get_configuration("test")
        with self.assertRaisesRegex(RuntimeError, "restore"):
            storage.update_configuration("test", self.files)
        self.api.create_namespaced_secret.assert_not_called()

    def test_failed_migration_is_recoverable(self):
        self.legacy()
        self.api.create_namespaced_secret.side_effect = ApiException(status=403)
        with self.assertRaisesRegex(RuntimeError, "403"):
            storage.update_configuration("test", self.files)
        self.api.replace_namespaced_config_map.assert_not_called()
        self.api.create_namespaced_secret.side_effect = None
        self.api.replace_namespaced_config_map.side_effect = ApiException(status=409)
        with self.assertRaisesRegex(RuntimeError, "plaintext"):
            storage.update_configuration("test", {"config.yaml": "updated"})
        self.use_saved_secret()
        self.assertEqual(storage.get_configuration("test")["config.yaml"], "updated")
        self.api.replace_namespaced_config_map.side_effect = None
        storage.update_configuration("test", {"layout.yaml": self.files["layout.yaml"]})
        self.assertEqual(self.api.replace_namespaced_config_map.call_count, 2)

    def test_reject_invalid_upload_before_writes(self):
        for change in ({"config.yaml": "é" * 524288}, {"layout.yaml": "machine-list: ["},
                       {"config.yaml.old": "backup"}, {"layout.yaml": "machine-list: [{hostip: {key: value}}]"}):
            with self.assertRaises(ValueError):
                storage.update_configuration("test", {**self.files, **change})
        with self.assertRaises(ValueError):
            storage.update_configuration("test", {"layout.yaml": "machine-list: []"})
        self.api.create_namespaced_secret.assert_not_called()
        self.api.create_namespaced_config_map.assert_not_called()
