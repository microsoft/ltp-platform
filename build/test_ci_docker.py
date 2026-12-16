# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import os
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
                    for invocation in script.replace("\\\n", " ").split("pai_build.py build")[1:]:
                        self.assertIn("-n", invocation.splitlines()[0].split())
                steps = job["steps"]
                cleanup = [i for i, step in enumerate(steps)
                           if step.get("run") == "bash build/ci/cleanup.sh"]
                self.assertEqual(len(cleanup), 2)
                self.assertEqual(steps[0]["id"], "checkout")
                for i, step in enumerate(steps):
                    if step.get("run") in builds:
                        self.assertLess(cleanup[0], i)
                        self.assertGreater(cleanup[1], i)
                self.assertEqual(steps[cleanup[1]]["if"], "always() && steps.checkout.outcome == 'success'")

    @unittest.skipIf(os.geteuid() == 0, "Rootless Docker requires a non-root runner")
    def test_cleanup_is_scoped_and_attempts_both_prunes_on_failure(self):
        script = """
        docker() {
            if [[ $1 == info ]]; then echo '["name=rootless"]'; return; fi
            echo "$*"
            [[ $1 != image ]]
        }
        source build/ci/cleanup.sh
        """
        for name in ("other", "paicicd-build"):
            with self.subTest(runner=name):
                result = subprocess.run(
                    ["bash", "-c", script],
                    env=dict(os.environ, GITHUB_ACTIONS="true", RUNNER_NAME=name),
                    cwd=ROOT, text=True, capture_output=True,
                )
                self.assertNotEqual(result.returncode, 0)
                if name == "other":
                    self.assertEqual(result.stdout, "")
                else:
                    self.assertEqual(result.stdout.splitlines(), [
                        "image prune --all --force", "builder prune --all --force", "system df",
                    ])

    def test_build_refuses_system_docker_and_unavailable_daemon(self):
        for response in ('echo \'["name=seccomp"]\'', "return 1"):
            with self.subTest(response=response):
                result = subprocess.run(
                    ["bash", "-c", "docker() { " + response + "; }; source build/ci/rootless.sh"],
                    cwd=ROOT, text=True, capture_output=True,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("requires a non-root runner", result.stderr)
