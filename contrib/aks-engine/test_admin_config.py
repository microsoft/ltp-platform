# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import contextlib
import importlib.util
import io
from pathlib import Path
import unittest
from unittest.mock import patch

import yaml


ROOT = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("aks_engine", ROOT / "azure.py")
engine = importlib.util.module_from_spec(spec)
spec.loader.exec_module(engine)


class TestAdminConfig(unittest.TestCase):
    def test_invalid_config_stops_before_provisioning(self):
        sample = yaml.safe_load((ROOT / "config.yaml").read_text())
        fields = ("admin_account", "admin_password", "jwt_secret", "log_manager_password",
                  "log_manager_jwt_secret", "postgresql_password")
        for key in fields:
            self.assertFalse(sample["openpai_config"].get(key))
            for invalid in (None, "  ", 123):
                config = dict.fromkeys(fields, "test-only")
                config[key] = invalid
                errors = io.StringIO()
                with self.subTest(key=key, invalid=invalid), \
                        patch.object(engine.sys, "argv", ["azure.py", "-c", "private.yaml"]), \
                        patch.object(engine, "load_yaml_config", return_value={"openpai_config": config}), \
                        patch.object(engine, "create_folder_if_not_exist") as create, \
                        patch.object(engine, "generate_aks_engine_script", side_effect=AssertionError), \
                        contextlib.redirect_stderr(errors), self.assertRaises(SystemExit):
                    engine.main()
                create.assert_not_called()
                self.assertIn("openpai_config." + key, errors.getvalue())
                self.assertNotIn("test-only", errors.getvalue())

    def test_supplied_strings_survive_rendering_without_startup_output(self):
        cfg = {"openpai_config": {"admin_account": "0012", "admin_password": 'quoted: "a" # test',
                                  "jwt_secret": '  test: "key" #  ', "log_manager_password": "test-a",
                                  "log_manager_jwt_secret": "test-b", "postgresql_password": "test-c"},
               "openpai_worker_vmss": {"max_vm_count": 1}}
        context = {"cfg": cfg, "k8s": {"sku": {"cpu_resource": 1}, "master_ip": "192.0.2.1"}}
        templates = ROOT / "templates"
        rendered = engine.generate_from_template_dict(
            (templates / "services-configuration.yaml.j2").read_text(), context)
        services = yaml.safe_load(rendered)
        rest = services["rest-server"]
        self.assertEqual(services["log-manager"], {"admin_password": "test-a", "jwt_secret": "test-b"})
        self.assertEqual(services["postgresql"]["passwd"], "test-c")
        script = engine.generate_from_template_dict((templates / "start-openpai.sh.j2").read_text(), context)
        self.assertEqual(rest["default-pai-admin-username"], cfg["openpai_config"]["admin_account"])
        self.assertEqual(rest["default-pai-admin-password"], cfg["openpai_config"]["admin_password"])
        self.assertEqual(rest["jwt-secret"], cfg["openpai_config"]["jwt_secret"])
        deployment = (ROOT.parents[1] / "src/rest-server/deploy/rest-server.yaml.template").read_text()
        credentials = deployment[deployment.index("- name: DEFAULT_PAI_ADMIN_USERNAME"):].split("{% else %}", 1)[0]
        env = engine.generate_from_template_dict("        " + credentials, {"cluster_cfg": {"rest-server": rest}})
        self.assertEqual([item["value"] for item in yaml.safe_load(env)],
                         [cfg["openpai_config"][key] for key in ("admin_account", "admin_password")])
        for value in cfg["openpai_config"].values():
            self.assertNotIn(value, script)
