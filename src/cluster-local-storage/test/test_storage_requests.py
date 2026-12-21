# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import io
import json
import os
import shlex
import threading
from email.message import Message
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

from service import ClusterLocalStorageService


class StorageRequests(TestCase):
    def setUp(self):
        service = self.service = object.__new__(ClusterLocalStorageService)
        with patch.dict(os.environ, clear=True):
            service.max_request_bytes = service.request_limit()
        service.root = Path("/clstore")
        service._hostfile = "/var/run/hosts"
        service._bin_dir = "/bin"
        service._max_workers = 2
        service.state = "idle"
        service.lock = threading.Lock()
        service._get_node = Mock(return_value=["worker-1"])
        handler = service._handler_factory()
        self.handler = object.__new__(handler)
        self.handler.path = "/storage"
        self.handler.command = "POST"
        self.handler.send_error = Mock()

    def test_blob_source_rejects_invalid_authorities_before_transfer(self):
        for source in ("http://blob.example/data", "https://user@blob.example/data",
                       "https://blob.example:65536/data", "https://blob.example/data?query",
                       "https://localhost/data", "https://127.0.0.1/data", "https://[::1]/data",
                       "https://169.254.1.1/data", "https://[::ffff:127.0.0.1]/data"):
            with self.subTest(source=source), self.assertRaises(ValueError):
                self.service._download_from_blob("dataset", source, "test")
        self.service._get_node.assert_not_called()
        source = "https://blob.example:443/container/data%20set"
        self.assertEqual(self.service._blob_source(source, "?sig=test"), source + "?sig=test")

    def test_rejected_requests_do_not_start_or_clean_up_transfers(self):
        for data, status in [([], 400), ({"path": "."}, 400), ({"path": "dataset"}, 400),
                             ("x" * self.service.max_request_bytes, 413)]:
            body = json.dumps(data).encode()
            self.handler.headers = Message()
            self.handler.headers["Content-Length"] = str(len(body))
            self.handler.rfile = io.BytesIO(body)
            self.handler.do_POST()
            self.assertEqual(self.handler.send_error.call_args.args[0], status)
            if status == 413:
                self.assertEqual(self.handler.rfile.tell(), 0)
        self.service._get_node.assert_not_called()

    def test_portal_writes_accept_same_origin_json_only_for_browser_requests(self):
        for method in ("POST", "DELETE"):
            self.handler.command = method
            data = {"path": "dataset"}
            if method == "POST":
                data.update(blob_dir="https://blob.example/data", blob_token="test")
            body = json.dumps(data).encode()
            for site, content_type, status in (
                ("same-origin", "application/json; charset=UTF-8", None),
                (None, "application/json", None),
                ("cross-site", "application/json", 403),
                ("same-site", "application/json", 403),
                (None, "text/plain", 415),
                ("same-origin", "application/x-www-form-urlencoded", 415),
            ):
                headers = self.handler.headers = Message()
                headers["Origin"] = "https://portal.example"
                if site is not None:
                    headers["Sec-Fetch-Site"] = site
                headers["Content-Type"] = content_type
                headers["Content-Length"] = str(len(body))
                self.handler.rfile = io.BytesIO(body)
                self.handler.send_error.reset_mock()
                if status is None:
                    self.assertEqual(self.handler._parse(), data)
                    self.handler.send_error.assert_not_called()
                else:
                    getattr(self.handler, "do_" + method)()
                    self.handler.send_error.assert_called_once_with(status)
                    self.assertEqual(self.handler.rfile.tell(), 0)
        self.service._get_node.assert_not_called()

    def test_configured_json_boundary(self):
        self.assertEqual(self.service.max_request_bytes, 1 << 20)
        name = "CLUSTER_LOCAL_STORAGE_MAX_REQUEST_BYTES"
        for value in ("", "-1", "0", "1.5", str(2**63)):
            with patch.dict(os.environ, {name: value}), self.assertRaisesRegex(ValueError, name):
                self.service.request_limit()
        for method in ("POST", "DELETE"):
            self.handler.command = method
            data = {"path": "dataset"}
            if method == "POST":
                data.update(blob_dir="https://blob.example/data", blob_token="test")
            body = json.dumps(data).encode()
            with patch.dict(os.environ, {name: str(len(body))}):
                self.service.max_request_bytes = self.service.request_limit()
            self.handler.headers = Message()
            self.handler.headers["Content-Length"] = str(len(body))
            self.handler.rfile = io.BytesIO(body)
            self.assertEqual(self.handler._parse(), data)
            self.handler.headers.replace_header("Content-Length", str(len(body) + 1))
            self.handler.rfile = io.BytesIO(body + b" ")
            self.handler.send_error.reset_mock()
            self.assertIsNone(self.handler._parse())
            self.handler.send_error.assert_called_once_with(413)
            self.assertEqual(self.handler.rfile.tell(), 0)

    @patch("service.subprocess.run")
    def test_storage_argv_and_remote_quoting(self, run):
        self.service._download_from_blob("dataset/a", "https://blob.example/data", "a=1&b=2")
        transfer = run.call_args_list[0]
        self.assertEqual(transfer.args[0], ["ssh", "--", "worker-1", "sh -s"])
        self.assertEqual(shlex.split(transfer.kwargs["input"])[-2:],
                         ["https://blob.example/data?a=1&b=2", "/clstore/dataset/a"])
        run.return_value.returncode = 0
        self.assertTrue(self.service._delete("dataset/a"))
        self.assertEqual(run.call_args.args[0][-1], "rm -rf -- /clstore/dataset/a")
        self.assertTrue(all(not call.kwargs.get("shell") for call in run.call_args_list))
