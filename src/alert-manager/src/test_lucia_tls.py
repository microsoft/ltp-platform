# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import os
from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import Mock, patch


class LuciaTlsTest(unittest.TestCase):
    def setUp(self):
        self.requests = Mock()
        self.enterContext(patch.dict(os.environ, {
            "PROMETHEUS_SCRAPE_INTERVAL": "15",
            "LUCIA_URL": "https://example.test",
            "LUCIA_BEARER_TOKEN": "test",
        }))
        with patch.dict(sys.modules, {"requests": self.requests, "markdown": Mock()}):
            src = Path(__file__).parent
            self.detector = runpy.run_path(str(src / "abnormal_detector" / "detect_abnormal.py"))
            self.report = runpy.run_path(str(src / "cluster-utilization" / "send_alert.py"))

    def test_diagnosis_and_report_propagate_tls_failure_without_retry(self):
        self.requests.post.side_effect = ConnectionError("TLS failure")
        for method, args in [(self.detector["get_diagnose_info"], ()),
                             (self.report["collect_report_from_lucia"], ("https://example.test", "", "trace"))]:
            with self.assertRaises(ConnectionError):
                method(*args)
            self.requests.post.assert_called_once()
            self.assertIs(self.requests.post.call_args.kwargs.get("verify", True), True)
            self.requests.post.reset_mock()

    def test_directory_and_png_use_verified_requests(self):
        self.requests.get.side_effect = [
            Mock(status_code=200, text='<a href="plot.png">plot</a>'),
            Mock(status_code=200, content=b"png"),
        ]
        with patch("builtins.open", unittest.mock.mock_open()) as output:
            self.report["download_png_files_from_nginx"]("https://example.test/", ".")
        output().write.assert_called_once_with(b"png")
        self.assertEqual(self.requests.get.call_count, 2)
        for call in self.requests.get.call_args_list:
            self.assertIs(call.kwargs.get("verify", True), True)
