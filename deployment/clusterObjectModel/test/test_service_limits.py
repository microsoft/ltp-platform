# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import importlib.util
from pathlib import Path
import unittest

import yaml

from ...paiLibrary.common.template_handler import generate_from_template_dict


SRC = Path(__file__).resolve().parents[3] / "src"


class TestServiceLimits(unittest.TestCase):
    def render(self, service, overrides, legacy=False):
        folder = SRC / service
        module = service.replace("-", "_")
        spec = importlib.util.spec_from_file_location(module, folder / "config" / (module + ".py"))
        config = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(config)
        defaults = yaml.safe_load((folder / "config" / (service + ".yaml")).read_text())
        if legacy:
            defaults = {k: v for k, v in defaults.items() if not k.startswith("max-")}
        cluster = {
            "machine-list": [{"pai-master": "true", "hostip": "192.0.2.1"}],
            "cluster": {"common": {"cluster-local-storage": "true", "cluster-id": "test"},
                        "docker-registry": {"prefix": "registry/", "tag": "test", "secret-name": ""}},
            "alert-manager": {"kusto": {}},
            "rest-server": {"uri": "http://rest.example"},
            "hivedscheduler": {"structured-config": {"virtualClusters": {"test": {}}}},
        }
        if service == "cluster-local-storage":
            overrides = dict(overrides, clusters=["test"], clusters_hostname_regex=["worker"])
        handler = getattr(config, service.title().replace("-", ""))(cluster, overrides, defaults)
        valid, error = handler.validation_pre()
        if not valid:
            raise ValueError(error)
        cluster[service] = handler.run()
        valid, error = handler.validation_post(cluster)
        if not valid:
            raise ValueError(error)
        template = (folder / "deploy" / (service + ".yaml.template")).read_text()
        manifest = yaml.safe_load(generate_from_template_dict(template, {"cluster_cfg": cluster}))
        env = manifest["spec"]["template"]["spec"]["containers"][0]["env"]
        return {entry["name"]: entry["value"] for entry in env}

    def test_defaults_and_legacy_templates(self):
        for legacy in (True, False):
            storage = self.render("cluster-local-storage", {}, legacy)
            self.assertEqual(storage["CLUSTER_LOCAL_STORAGE_MAX_REQUEST_BYTES"], "1048576")
            proxy = self.render("model-proxy", {}, legacy)
            self.assertEqual(proxy["MAX_REQUEST_BYTES"], "134217728")
            self.assertEqual(proxy["MAX_DISCOVERY_RESPONSE_BYTES"], "67108864")
            self.assertEqual(proxy["FETCH_JOB_CONCURRENCY"], "10")
            self.assertEqual(proxy["MAX_FETCH_JOB_CONCURRENCY"], "256")

    def test_overrides(self):
        storage = self.render("cluster-local-storage", {"max-request-bytes": 123})
        self.assertEqual(storage["CLUSTER_LOCAL_STORAGE_MAX_REQUEST_BYTES"], "123")
        proxy = self.render("model-proxy", {"max-request-bytes": 321, "max-discovery-response-bytes": 456,
                                            "concurrency": 300, "max-concurrency": 300})
        self.assertEqual(proxy["MAX_REQUEST_BYTES"], "321")
        self.assertEqual(proxy["MAX_DISCOVERY_RESPONSE_BYTES"], "456")
        self.assertEqual(proxy["FETCH_JOB_CONCURRENCY"], "300")
        self.assertEqual(proxy["MAX_FETCH_JOB_CONCURRENCY"], "300")

    def test_invalid_settings(self):
        for service, key, value in [
            ("cluster-local-storage", "max-request-bytes", True),
            ("model-proxy", "max-request-bytes", 0),
            ("model-proxy", "max-discovery-response-bytes", 2**63 - 1),
            ("model-proxy", "max-concurrency", "256"),
            ("model-proxy", "concurrency", 257),
        ]:
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, key):
                self.render(service, {key: value})
