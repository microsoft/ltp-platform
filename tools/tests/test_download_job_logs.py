# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

from collections import Counter
from contextlib import contextmanager, redirect_stdout, redirect_stderr
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit


SPEC = importlib.util.spec_from_file_location(
    'download_job_logs', Path(__file__).resolve().parents[1] / 'downloadJobLogs.py')
logs = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(logs)


@contextmanager
def server(callback):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            callback(self)

        def log_message(self, *args):
            pass

    httpd = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield 'http://127.0.0.1:{}'.format(httpd.server_port)
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join()


def respond(handler, data, status=200, **headers):
    payload = data if isinstance(data, bytes) else json.dumps(data).encode()
    handler.send_response(status)
    for key, value in headers.items():
        handler.send_header(key.replace('_', '-'), value)
    handler.send_header('Content-Length', str(len(payload)))
    handler.end_headers()
    handler.wfile.write(payload)


class DownloadJobLogsTests(unittest.TestCase):
    def test_selection_pagination_boundaries_filters_and_filtered_page(self):
        pages = [
            {'totalCount': 8, 'data': [
                dict(username='u', name='at-end', submissionTime=3000),
                dict(username='u', name='inside', submissionTime=2000)]},
            {'totalCount': 8, 'data': []},
            {'totalCount': 8, 'data': [
                dict(username='u', name='inside', submissionTime=2000),
                dict(username='u', name='at-start', submissionTime=1000)]},
            {'totalCount': 8, 'data': [
                dict(username='u', name='old', submissionTime=999)]},
        ]
        calls = []

        class FakeClient:
            def get(self, path, **params):
                calls.append((path, params))
                return pages.pop(0)

        selected = list(logs.select_jobs(FakeClient(), 1000, 3000, 2, 'u', 'gpu'))
        self.assertEqual([job['name'] for job in selected], ['inside', 'at-start'])
        self.assertEqual([params['offset'] for _, params in calls], [0, 2, 4, 6])
        self.assertTrue(all(params['username'] == 'u' and params['vc'] == 'gpu'
                            and params['order'] == 'submissionTime,DESC'
                            for _, params in calls))

    def run_download(self, missing=False, dry_run=False, missing_file=False):
        calls = []
        blob_auth = []
        count = Counter()
        body = b'first line\n' + b'x' * (1024 * 1024 + 17) + b'\nlast line\n'

        def blob_handler(handler):
            blob_auth.append(handler.headers.get('Authorization'))
            respond(handler, body)

        with server(blob_handler) as blob_url:
            def api_handler(handler):
                self.assertEqual(handler.headers.get('Authorization'), 'Bearer test-token')
                parsed = urlsplit(handler.path)
                path = parsed.path
                query = parse_qs(parsed.query)
                calls.append((path, query))
                count[path] += 1
                if path.endswith('/jobs'):
                    respond(handler, dict(totalCount=1, data=[
                        dict(username='alice', name='job / one', submissionTime=2000)]))
                elif path.endswith('/job-attempts'):
                    respond(handler, [dict(attemptIndex=i, taskRoles={
                        '../worker': dict(taskStatuses=[dict(taskIndex=0), dict(taskIndex=1)])
                    }) for i in [1, 0]])
                elif path.endswith('/attempts'):
                    attempts = ([dict(attemptId=i, containerId='pod-{}'.format(i)) for i in [1, 0]]
                                if '/taskIndex/0/' in path else [dict(attemptId=0, containerId=None)])
                    respond(handler, dict(attempts=attempts))
                elif path.endswith('/logs'):
                    self.assertEqual(query, {'tail-mode': ['false']})
                    if missing and '/attempts/1/taskRoles/' in path and '/attempts/1/logs' in path:
                        respond(handler, {}, 404)
                    else:
                        respond(handler, dict(locations=[
                            dict(name='stdout', uri=blob_url + '/blob?sig=private'),
                            dict(name='stdout.1', uri='/missing-output' if missing_file
                                 else '/log-manager/log?token=private'),
                            dict(name='stderr', uri='/redirect'),
                            dict(name='stderr.12', uri='/log-manager/log?token=private'),
                            dict(name='all', uri='/excluded-all'),
                            dict(name='runtime', uri='/excluded-runtime'),
                            dict(name='init.log', uri='/excluded-init'),
                            dict(name='stdout.invalid', uri='/excluded-invalid'),
                        ]))
                elif path == '/redirect':
                    respond(handler, b'', 302, Location=blob_url + '/redirected')
                elif path == '/log-manager/log':
                    if count[path] == 1:
                        respond(handler, {}, 503)
                    else:
                        respond(handler, body)
                else:
                    respond(handler, {}, 404)

            with server(api_handler) as url, tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / 'logs'
                argv = ['--url', url, '--start', '1970-01-01T00:00:01Z',
                        '--end', '1970-01-01T00:00:03Z', '--output', str(output)]
                if dry_run:
                    argv.append('--dry-run')
                with patch.dict(os.environ, LTP_TOKEN='test-token'), patch.object(logs.time, 'sleep'), \
                        redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    result = logs.main(argv)
                if dry_run:
                    self.assertEqual(result, 0)
                    self.assertFalse(output.exists())
                    self.assertEqual(len(calls), 1)
                    return
                self.assertEqual(result, 1 if missing or missing_file else 0)
                manifest_text = (output / 'manifest.json').read_text()
                manifest = json.loads(manifest_text)
                self.assertEqual(manifest['complete'], not (missing or missing_file))
                self.assertEqual(manifest['logTypes'], ['stdout', 'stderr'])
                self.assertNotIn('private', manifest_text)
                self.assertNotIn('test-token', manifest_text)
                entry = manifest['jobs'][0]
                self.assertEqual(len(entry['files']), 12 if missing or missing_file else 16)
                self.assertEqual(len(entry['failures']), 1 if missing else 4 if missing_file else 0)
                self.assertEqual(len(entry['skipped']), 2)
                self.assertFalse(any(path.startswith('/excluded-') for path, _ in calls))
                self.assertEqual({Path(item['path']).name for item in entry['files']},
                                 {'stdout.log', 'stderr.log', 'stderr%2E12.log'}
                                 if missing_file else
                                 {'stdout.log', 'stdout%2E1.log', 'stderr.log', 'stderr%2E12.log'})
                for item in entry['files']:
                    path = output / item['path']
                    self.assertTrue(path.resolve().is_relative_to(output.resolve()))
                    self.assertEqual(path.read_bytes(), body)
                    self.assertEqual(item['bytes'], len(body))
                self.assertEqual(list(output.rglob('*.part')), [])
                self.assertTrue(blob_auth)
                self.assertTrue(all(auth is None for auth in blob_auth))

    def test_downloads_only_stdout_stderr_and_rotations_for_all_attempts(self):
        self.run_download()

    def test_missing_logs_recorded_while_other_attempts_continue(self):
        self.run_download(missing=True)

    def test_file_404_remains_failure_while_other_files_continue(self):
        self.run_download(missing_file=True)

    def test_no_stdout_stderr_is_reported_instead_of_downloading_runtime(self):
        client = Mock()
        client.get.side_effect = [
            [dict(attemptIndex=0, taskRoles={
                'worker': dict(taskStatuses=[dict(taskIndex=0)])})],
            dict(attempts=[dict(attemptId=0, containerId='pod')]),
            dict(locations=[dict(name='runtime', uri='/runtime')]),
        ]
        report = dict(jobs=[])
        with redirect_stderr(io.StringIO()):
            logs.download_job(client, dict(username='u', name='j', submissionTime=1),
                              Path('unused'), report)
        client.download.assert_not_called()
        self.assertEqual(report['jobs'][0]['files'], [])
        self.assertEqual(report['jobs'][0]['failures'][0]['error'],
                         'No stdout/stderr log files available')

    def test_dry_run_only_lists_jobs(self):
        self.run_download(dry_run=True)

    def test_partial_transfer_is_retried_and_not_published(self):
        calls = []

        def handler(request):
            calls.append(request.path)
            request.send_response(200)
            request.send_header('Content-Length', '6')
            request.end_headers()
            request.wfile.write(b'abc' if len(calls) == 1 else b'abcdef')
            request.close_connection = True

        with server(handler) as url, tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'stdout.log'
            client = logs.Client(url, 'token', retries=1)
            with patch.object(logs.time, 'sleep'):
                self.assertEqual(client.download('/log', target), 6)
            self.assertEqual(target.read_bytes(), b'abcdef')
            self.assertEqual(len(calls), 2)
            self.assertFalse(target.with_suffix('.log.part').exists())

    def test_expired_signed_url_is_not_printed_and_partial_file_removed(self):
        def handler(request):
            respond(request, b'not available', 403)

        with server(handler) as url, tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'stdout.log'
            client = logs.Client(url, 'token')
            with self.assertRaisesRegex(logs.DownloadError, '^HTTP 403$'):
                client.download('/blob?sig=secret', target)
            self.assertFalse(target.exists())
            self.assertFalse(target.with_suffix('.log.part').exists())

    def test_network_errors_explain_cause_without_exposing_credentials(self):
        cases = [
            (logs.socket.gaierror(-2, 'secret'), 'DNS lookup failed'),
            (ConnectionRefusedError('secret'), 'Connection refused'),
            (TimeoutError('secret'), 'Connection/read timed out'),
            (logs.ssl.SSLCertVerificationError(1, 'secret'), 'TLS certificate verification failed'),
            (logs.ssl.SSLError(1, 'secret'), 'TLS handshake failed'),
            (logs.http.client.IncompleteRead(b'secret', 10), 'Incomplete response'),
            (ConnectionResetError('secret'), 'Connection closed/reset'),
            ('Tunnel connection failed: secret', 'Proxy tunnel failed'),
            ('unknown failure with sig=secret', 'Network failure (str)'),
        ]
        for cause, expected in cases:
            with self.subTest(cause=type(cause).__name__):
                client = logs.Client('https://ltp.example', 'secret', retries=0)
                with patch.object(client.opener, 'open', side_effect=logs.URLError(cause)):
                    with self.assertRaises(logs.DownloadError) as error:
                        client.read('https://blob.example/log?sig=secret')
                self.assertIn(expected, str(error.exception))
                self.assertIn('host: blob.example', str(error.exception))
                self.assertNotIn('secret', str(error.exception))

    def test_certificate_failure_is_not_retried(self):
        client = logs.Client('https://ltp.example', 'token', retries=3)
        cause = logs.URLError(logs.ssl.SSLCertVerificationError(1, 'untrusted'))
        with patch.object(client.opener, 'open', side_effect=cause) as request:
            with self.assertRaises(logs.DownloadError):
                client.get('/jobs')
        self.assertEqual(request.call_count, 1)

    def test_invalid_time_and_interval(self):
        for value in ['2026-12-01', '2026-12-01T00:00:00', 'invalid']:
            with self.subTest(value=value), self.assertRaises(logs.argparse.ArgumentTypeError):
                logs.parse_time(value)
        self.assertEqual(logs.parse_time('2026-12-01T08:00:00+08:00'),
                         logs.parse_time('2026-12-01T00:00:00Z'))
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            logs.main(['--url', 'https://ltp.example', '--start', '2026-12-02T00:00:00Z',
                       '--end', '2026-12-01T00:00:00Z'])
        self.assertEqual(error.exception.code, 2)


if __name__ == '__main__':
    unittest.main()
