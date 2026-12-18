# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import os
from pathlib import Path
import subprocess
import unittest


class NamespaceTest(unittest.TestCase):
    def test_framework_url_prefers_workload_namespace(self):
        source = (Path(__file__).parents[1] / "src" / "init").read_text()
        url = next(
            line.strip().split(" > framework.json")[0]
            for line in source.splitlines()
            if "/apis/frameworkcontroller.microsoft.com/v1/namespaces/" in line
        )
        for workload, platform, expected in [
            ("", "", "ltp"),
            ("", "other", "ltp"),
            ("default", "other", "default"),
            ("historical", "other", "historical"),
        ]:
            with self.subTest(workload=workload, platform=platform):
                env = dict(
                    os.environ,
                    KUBE_APISERVER_ADDRESS="https://kubernetes.test",
                    FC_FRAMEWORK_NAME="job",
                    FC_FRAMEWORK_NAMESPACE=workload,
                    PAI_NAMESPACE=platform,
                )
                actual = subprocess.check_output(
                    ["bash", "-c", "printf %s " + url], env=env, text=True
                )
                self.assertEqual(
                    actual,
                    "https://kubernetes.test/apis/frameworkcontroller.microsoft.com"
                    f"/v1/namespaces/{expected}/frameworks/job",
                )
