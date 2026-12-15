# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from pathlib import Path
import subprocess
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]


class BuildVerificationTest(unittest.TestCase):
    def test_main_workflows_only_build_local_images(self):
        for name in ("build-all.yaml", "build-changes.yaml"):
            with self.subTest(workflow=name):
                text = (ROOT / ".github" / "workflows" / name).read_text()
                workflow = yaml.safe_load(text)
                self.assertEqual(workflow["permissions"], {"contents": "read"})
                self.assertEqual(set(workflow["jobs"]), {"build"})
                job = workflow["jobs"]["build"]
                self.assertNotIn("container", job)
                self.assertNotIn("environment", job)
                self.assertIn("paicicd-build", job["runs-on"])
                self.assertIn("refs/heads/main", job["if"])
                for forbidden in ("secrets.", "pai_build.py push", "docker push", "/var/run/docker.sock"):
                    self.assertNotIn(forbidden, text)
                builds = [s["run"] for s in job["steps"] if "pai_build.py build" in s.get("run", "")]
                self.assertTrue(builds)
                for script in builds:
                    self.assertTrue(script.startswith("source build/ci/rootless.sh"))

    def test_build_refuses_system_docker_and_unavailable_daemon(self):
        for response in ('echo \'["name=seccomp"]\'', "return 1"):
            with self.subTest(response=response):
                result = subprocess.run(
                    ["bash", "-c", "docker() { " + response + "; }; source build/ci/rootless.sh"],
                    cwd=ROOT, text=True, capture_output=True,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("requires a non-root runner", result.stderr)
