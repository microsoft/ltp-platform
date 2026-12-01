# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml


SCRIPT = Path(__file__).with_name("ci_docker.sh")
NAME = "ltp-ci-123-2-build"
VOLUME = NAME + "-data"
HOST = "unix:///var/run/docker.sock"
ENDPOINT = "tcp://127.0.0.1:2375"

FAKE_DOCKER = r'''#!/usr/bin/env python3
import json
import os
from pathlib import Path
import sys

path = Path(os.environ["DOCKER_TEST_STATE"])
state = json.loads(path.read_text())
args = sys.argv[1:]
if args[0] == "--host":
    host = args[1]
    args = args[2:]
else:
    host = os.environ.get("DOCKER_HOST", "unix:///var/run/docker.sock")
state["calls"].append(["--host", host] + args)
result = 0
output = ""

if args[0] == "info":
    if host.startswith("tcp:") and state.get("readiness_failures", 0):
        state["readiness_failures"] -= 1
        result = 1
elif args[0] == "exec":
    if host != "unix:///var/run/docker.sock" or args[1] != "runner-id":
        result = 1
elif args[:2] == ["container", "inspect"]:
    name = args[2]
    if name == "runner-container":
        output = "runner-id"
    elif name not in state["containers"]:
        result = 1
    else:
        output = state["containers"][name]
elif args[:2] == ["volume", "inspect"]:
    name = args[2]
    if name not in state["volumes"]:
        result = 1
    else:
        output = state["volumes"][name]
elif args[:2] == ["volume", "create"]:
    state["volumes"][args[-1]] = args[args.index("--label") + 1].split("=", 1)[1]
elif args[0] == "run":
    if state.get("fail_run"):
        result = 1
    else:
        name = args[args.index("--name") + 1]
        state["containers"][name] = args[args.index("--label") + 1].split("=", 1)[1]
elif args[0] == "rm":
    state["containers"].pop(args[-1], None)
elif args[:2] == ["volume", "rm"]:
    state["volumes"].pop(args[-1], None)
elif args[0] != "logs":
    result = 2

path.write_text(json.dumps(state))
if output:
    print(output)
sys.exit(result)
'''


class CiDockerTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        self.state_path = root / "state.json"
        self.env_path = root / "github-env"
        self.save_state({"containers": {}, "volumes": {}, "calls": []})
        docker = root / "docker"
        docker.write_text(FAKE_DOCKER)
        docker.chmod(0o755)
        sleep = root / "sleep"
        sleep.write_text("#!/bin/sh\nexit 0\n")
        sleep.chmod(0o755)
        self.env = dict(
            os.environ,
            PATH=str(root) + os.pathsep + os.environ["PATH"],
            DOCKER_TEST_STATE=str(self.state_path),
            GITHUB_RUN_ID="123",
            GITHUB_RUN_ATTEMPT="2",
            GITHUB_JOB="build",
            GITHUB_ENV=str(self.env_path),
            HOSTNAME="runner-container",
            DOCKER_HOST="tcp://other-daemon:2375",
        )

    def save_state(self, state):
        self.state_path.write_text(json.dumps(state))

    def load_state(self):
        return json.loads(self.state_path.read_text())

    def run_script(self, action, script=SCRIPT):
        return subprocess.run(
            ["bash", str(script), action],
            env=self.env, capture_output=True, text=True, timeout=15,
        )

    def test_start_uses_dedicated_volume_and_job_network_after_readiness(self):
        state = self.load_state()
        state["readiness_failures"] = 1
        self.save_state(state)

        result = self.run_script("start")

        self.assertEqual(result.returncode, 0, result.stderr)
        state = self.load_state()
        run = next(call for call in state["calls"] if call[2] == "run")
        self.assertEqual(run[:2], ["--host", HOST])
        self.assertEqual(run[run.index("--network") + 1], "container:runner-id")
        self.assertEqual(
            run[run.index("--mount") + 1],
            "type=volume,source=" + VOLUME + ",target=/var/lib/docker",
        )
        image = run.index("docker:29-dind")
        self.assertEqual(run[image + 1], "dockerd")
        self.assertIn("--host=" + ENDPOINT, run)
        self.assertEqual(state["containers"], {NAME: NAME})
        self.assertEqual(state["volumes"], {VOLUME: NAME})
        self.assertEqual(
            self.env_path.read_text(),
            "CI_DOCKER_HOST=" + ENDPOINT + "\nDOCKER_BUILDKIT=1\n",
        )
        probes = [call for call in state["calls"] if call[:3] == ["--host", ENDPOINT, "info"]]
        self.assertEqual(len(probes), 2)

    def test_exported_endpoint_does_not_redirect_runner_docker_exec(self):
        result = self.run_script("start")
        self.assertEqual(result.returncode, 0, result.stderr)
        runner_env = dict(self.env)
        runner_env.pop("DOCKER_HOST", None)
        runner_env.update(
            line.split("=", 1) for line in self.env_path.read_text().splitlines()
        )

        result = subprocess.run(
            ["docker", "exec", "runner-id", "true"],
            env=runner_env, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(
            result.returncode, 0, "Runner docker exec must use the host daemon",
        )
        self.assertEqual(self.load_state()["calls"][-1][:2], ["--host", HOST])

        result = subprocess.run(
            ["bash", "-c", 'export DOCKER_HOST="${CI_DOCKER_HOST:?}"; docker info'],
            env=runner_env, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.load_state()["calls"][-1][:2], ["--host", ENDPOINT])
        self.assertNotIn("DOCKER_HOST", runner_env)

        result = subprocess.run(
            ["bash", str(SCRIPT), "cleanup"],
            env=runner_env, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.load_state()["containers"], {})
        self.assertEqual(self.load_state()["volumes"], {})

    def test_workflows_scope_docker_host_to_build_and_push_shells(self):
        workflows = SCRIPT.parent.parent / ".github" / "workflows"
        for name in ("build-all.yaml", "build-deploy-changes.yaml"):
            with self.subTest(workflow=name):
                workflow = yaml.safe_load((workflows / name).read_text())
                job = workflow["jobs"]["build"]
                self.assertNotIn("DOCKER_HOST", workflow.get("env", {}))
                self.assertNotIn("DOCKER_HOST", job.get("env", {}))
                for step in job["steps"]:
                    self.assertNotIn("DOCKER_HOST", step.get("env", {}))
                    run = step.get("run", "")
                    export = 'export DOCKER_HOST="${CI_DOCKER_HOST:?}"'
                    if "pai_build.py build" in run or "pai_build.py push" in run:
                        self.assertTrue(run.lstrip().startswith(export), step["name"])
                    else:
                        self.assertNotIn(export, run, step["name"])

    def test_cleanup_removes_only_owned_resources_using_host_daemon(self):
        self.save_state({
            "containers": {NAME: NAME, "jenkins": "other"},
            "volumes": {VOLUME: NAME, "jenkins-data": "other"},
            "calls": [],
        })

        result = self.run_script("cleanup")

        self.assertEqual(result.returncode, 0, result.stderr)
        state = self.load_state()
        self.assertEqual(state["containers"], {"jenkins": "other"})
        self.assertEqual(state["volumes"], {"jenkins-data": "other"})
        self.assertTrue(all(call[:2] == ["--host", HOST] for call in state["calls"]))
        commands = [call[2:] for call in state["calls"]]
        remove_container = ["rm", "--force", "--volumes", NAME]
        remove_volume = ["volume", "rm", VOLUME]
        self.assertLess(commands.index(remove_container), commands.index(remove_volume))

    def test_changed_owner_label_is_used_for_creation_and_cleanup(self):
        label = "org.openpai.ci-owner"
        script = self.state_path.parent / "ci_docker.sh"
        script.write_text(SCRIPT.read_text().replace(
            'OWNER_LABEL="org.openpai.ci-run"',
            'OWNER_LABEL="' + label + '"',
            1,
        ))

        result = self.run_script("start", script)
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.load_state()["calls"]
        labels = [call[call.index("--label") + 1] for call in calls if "--label" in call]
        self.assertEqual(labels, [label + "=" + NAME, label + "=" + NAME])
        start_call_count = len(calls)

        result = self.run_script("cleanup", script)
        self.assertEqual(result.returncode, 0, result.stderr)
        state = self.load_state()
        formats = [
            call[call.index("--format") + 1]
            for call in state["calls"][start_call_count:]
            if "--format" in call
        ]
        self.assertEqual(formats, [
            '{{index .Config.Labels "' + label + '"}}',
            '{{index .Labels "' + label + '"}}',
        ])
        self.assertEqual(state["containers"], {})
        self.assertEqual(state["volumes"], {})

    def test_failed_startup_leaves_volume_for_cleanup_without_exporting_endpoint(self):
        state = self.load_state()
        state["fail_run"] = True
        self.save_state(state)

        result = self.run_script("start")

        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.env_path.exists())
        self.assertEqual(self.load_state()["volumes"], {VOLUME: NAME})
        result = self.run_script("cleanup")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.load_state()["volumes"], {})

    def test_cleanup_is_idempotent_when_resources_are_absent(self):
        for _ in range(2):
            result = self.run_script("cleanup")
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any("rm" in call for call in self.load_state()["calls"]))

    def test_daemon_readiness_timeout_can_clean_up_container_and_volume(self):
        state = self.load_state()
        state["readiness_failures"] = 100
        self.save_state(state)

        result = self.run_script("start")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("did not become ready", result.stderr)
        self.assertFalse(self.env_path.exists())
        self.assertEqual(self.load_state()["containers"], {NAME: NAME})
        result = self.run_script("cleanup")
        self.assertEqual(result.returncode, 0, result.stderr)
        state = self.load_state()
        self.assertEqual(state["containers"], {})
        self.assertEqual(state["volumes"], {})

    def test_cleanup_refuses_foreign_container_or_volume(self):
        for resource in ("containers", "volumes"):
            with self.subTest(resource=resource):
                state = {"containers": {}, "volumes": {}, "calls": []}
                name = NAME if resource == "containers" else VOLUME
                state[resource][name] = "another-run"
                self.save_state(state)

                result = self.run_script("cleanup")

                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Refusing to delete", result.stderr)
                self.assertEqual(self.load_state()[resource], state[resource])
                self.assertFalse(any("rm" in call for call in self.load_state()["calls"]))


if __name__ == "__main__":
    unittest.main()
