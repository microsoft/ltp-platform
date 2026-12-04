#!/usr/bin/env python3
# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Download stdout/stderr logs for jobs submitted in a time interval."""

import argparse
from datetime import datetime, timezone
import getpass
import http.client
import json
import math
import os
from pathlib import Path
import re
import socket
import ssl
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class DownloadError(Exception):
    pass


def origin(url):
    parts = urlsplit(url)
    return parts.scheme.lower(), parts.hostname, parts.port or (
        443 if parts.scheme == 'https' else 80
    )


class SafeRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(req.full_url).scheme == 'https' and urlsplit(newurl).scheme != 'https':
            raise DownloadError('Refusing HTTPS downgrade redirect')
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None and origin(req.full_url) != origin(newurl):
            redirected.remove_header('Authorization')
        return redirected


def parse_time(value):
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.utcoffset() is None:
            raise ValueError()
        return parsed.astimezone(timezone.utc)
    except ValueError:
        raise argparse.ArgumentTypeError(
            'Use an ISO-8601 timestamp with timezone, e.g. 2026-12-01T00:00:00+08:00'
        ) from None


def component(value):
    return quote(str(value), safe='').replace('.', '%2E') or '_'


def network_error(error):
    cause = error.reason if isinstance(error, URLError) else error
    if isinstance(cause, ssl.SSLCertVerificationError):
        return 'TLS certificate verification failed; check the Python/WSL CA trust store'
    if isinstance(cause, ssl.SSLError):
        return 'TLS handshake failed; check HTTPS/proxy configuration'
    if isinstance(cause, socket.gaierror):
        return 'DNS lookup failed; check DNS resolution inside WSL or your current environment'
    if isinstance(cause, (TimeoutError, socket.timeout)):
        return 'Connection/read timed out; check network, VPN and proxy connectivity'
    if isinstance(cause, ConnectionRefusedError):
        return 'Connection refused; check the server or configured proxy address/port'
    if isinstance(cause, http.client.IncompleteRead):
        return 'Incomplete response; the connection closed before the transfer finished'
    if isinstance(cause, (ConnectionResetError, http.client.RemoteDisconnected)):
        return 'Connection closed/reset by the server or proxy'
    if isinstance(cause, str) and 'Tunnel connection failed' in cause:
        return 'Proxy tunnel failed; check proxy access and proxy authentication'
    # Exception messages can contain signed URLs, so report only the error type.
    return 'Network failure ({}); check network/proxy connectivity'.format(type(cause).__name__)


class Client:
    def __init__(self, url, token, timeout=60, retries=3):
        parts = urlsplit(url)
        if (parts.scheme not in ('http', 'https') or not parts.netloc
                or parts.username or parts.password or parts.query or parts.fragment):
            raise DownloadError('URL must be an HTTP(S) LTP instance or REST API URL')
        self.root = '{}://{}'.format(parts.scheme, parts.netloc)
        path = parts.path.rstrip('/')
        if path not in ('', '/rest-server', '/rest-server/api', '/rest-server/api/v2',
                        '/api', '/api/v2'):
            raise DownloadError('Unsupported URL path; use the portal root or REST API URL')
        self.api = self.root + ('/api/v2' if path.startswith('/api')
                                else '/rest-server/api/v2')
        self.token = token
        self.timeout = timeout
        self.retries = retries
        self.opener = build_opener(SafeRedirect())

    def read(self, url, destination=None):
        headers = {'Accept-Encoding': 'identity'}
        if origin(url) == origin(self.root):
            headers['Authorization'] = 'Bearer ' + self.token
        temporary = destination.with_name(destination.name + '.part') if destination else None
        if destination:
            destination.parent.mkdir(parents=True, exist_ok=True)
        for attempt in range(self.retries + 1):
            retryable = True
            try:
                with self.opener.open(Request(url, headers=headers), timeout=self.timeout) as response:
                    if destination is None:
                        return json.load(response)
                    size = 0
                    with temporary.open('wb') as output:
                        while True:
                            chunk = response.read(1024 * 1024)
                            if not chunk:
                                break
                            output.write(chunk)
                            size += len(chunk)
                    length = response.headers.get('Content-Length')
                    if length is not None and size != int(length):
                        raise http.client.IncompleteRead(b'', int(length) - size)
                temporary.replace(destination)
                return size
            except HTTPError as error:
                reason = 'HTTP {}'.format(error.code)
                retryable = error.code in (408, 429, 500, 502, 503, 504)
                error.close()
            except (URLError, TimeoutError, ConnectionError, ssl.SSLError,
                    http.client.HTTPException) as error:
                reason = '{} (host: {})'.format(network_error(error), urlsplit(url).hostname)
                cause = error.reason if isinstance(error, URLError) else error
                retryable = not isinstance(cause, ssl.SSLCertVerificationError)
            except (ValueError, UnicodeError):
                reason = 'Invalid API response'
                retryable = False
            finally:
                if temporary is not None and temporary.exists():
                    temporary.unlink()
            if not retryable or attempt == self.retries:
                raise DownloadError(reason)
            time.sleep(min(2 ** attempt, 30))

    def get(self, path, **params):
        url = self.api + path
        if params:
            url += '?' + urlencode(params)
        return self.read(url)

    def download(self, uri, destination):
        url = urljoin(self.root + '/', uri)
        if urlsplit(url).scheme not in ('http', 'https'):
            raise DownloadError('Unsupported log URL scheme')
        return self.read(url, destination)


def select_jobs(client, start, end, page_size, username=None, vc=None):
    offset = 0
    seen = set()
    while True:
        params = dict(offset=offset, limit=page_size, order='submissionTime,DESC',
                      withTotalCount='true')
        if username:
            params['username'] = username
        if vc:
            params['vc'] = vc
        page = client.get('/jobs', **params)
        jobs = page['data']
        older = False
        for job in jobs:
            submitted = job['submissionTime']
            if not isinstance(submitted, (int, float)) or not math.isfinite(submitted):
                raise DownloadError('Job has an invalid submissionTime')
            if submitted < start:
                older = True
            key = (job['username'], job['name'])
            if start <= submitted < end and key not in seen:
                seen.add(key)
                yield job
        offset += page_size
        if older or offset >= page['totalCount']:
            break


def download_job(client, job, output, report):
    framework = '{}~{}'.format(job['username'], job['name'])
    base = '/jobs/' + quote(framework, safe='')
    directory = Path(component(job['username'])) / component(job['name'])
    entry = dict(username=job['username'], name=job['name'],
                 submissionTime=job['submissionTime'], files=[], failures=[], skipped=[])
    report['jobs'].append(entry)

    def fail(stage, error):
        entry['failures'].append(dict(stage=stage, error=str(error)))
        print('  FAILED {}: {}'.format(stage, error), file=sys.stderr)

    try:
        attempts = client.get(base + '/job-attempts')
    except (DownloadError, OSError) as error:
        fail('job-attempts', error)
        return
    for attempt in attempts:
        job_id = attempt['attemptIndex']
        job_dir = directory / ('job-attempt-' + component(job_id))
        for role, detail in attempt['taskRoles'].items():
            for task in detail['taskStatuses']:
                task_id = task['taskIndex']
                task_path = '{}/attempts/{}/taskRoles/{}/taskIndex/{}/attempts'.format(
                    base, quote(str(job_id), safe=''), quote(role, safe=''),
                    quote(str(task_id), safe=''))
                stage = 'job-attempt/{}/{}/task/{}'.format(job_id, role, task_id)
                try:
                    task_detail = client.get(task_path)
                except (DownloadError, OSError) as error:
                    fail(stage, error)
                    continue
                for task_attempt in task_detail['attempts']:
                    task_attempt_id = task_attempt['attemptId']
                    log_stage = stage + '/attempt/' + str(task_attempt_id)
                    if not task_attempt.get('containerId'):
                        entry['skipped'].append(dict(stage=log_stage, reason='No container created'))
                        continue
                    log_path = task_path + '/' + quote(str(task_attempt_id), safe='') + '/logs'
                    try:
                        locations = client.get(log_path, **{'tail-mode': 'false'})['locations']
                        locations = [location for location in locations
                                     if re.fullmatch(r'(stdout|stderr)(\.\d+)?', location['name'])]
                        if not locations:
                            raise DownloadError('No stdout/stderr log files available')
                    except (DownloadError, OSError) as error:
                        fail(log_stage, error)
                        continue
                    task_dir = (job_dir / component(role) / ('task-' + component(task_id))
                                / ('task-attempt-' + component(task_attempt_id)))
                    for location in locations:
                        relative = task_dir / (component(location['name']) + '.log')
                        try:
                            size = client.download(location['uri'], output / relative)
                            entry['files'].append(dict(path=relative.as_posix(), bytes=size))
                        except (DownloadError, OSError) as error:
                            fail(log_stage + '/' + location['name'], error)


def save_report(output, report):
    temporary = output / 'manifest.json.part'
    temporary.write_text(json.dumps(report, indent=2, ensure_ascii=True) + '\n', encoding='utf-8')
    temporary.replace(output / 'manifest.json')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', required=True, help='LTP portal root or REST API URL')
    parser.add_argument('--start', required=True, type=parse_time, help='Inclusive submission time (ISO-8601 with timezone)')
    parser.add_argument('--end', required=True, type=parse_time, help='Exclusive submission time (ISO-8601 with timezone)')
    parser.add_argument('--output', type=Path, default=Path('job-logs'))
    parser.add_argument('--username', help='Optional comma-separated user filter')
    parser.add_argument('--vc', help='Optional comma-separated virtual cluster filter')
    parser.add_argument('--token-env', default='LTP_TOKEN', help='Token environment variable; prompts if unset')
    parser.add_argument('--page-size', type=int, default=1000)
    parser.add_argument('--timeout', type=float, default=60, help='Per-request socket timeout in seconds')
    parser.add_argument('--retries', type=int, default=3, help='Retries per transient request failure')
    parser.add_argument('--dry-run', action='store_true', help='List selected jobs without downloading or writing files')
    args = parser.parse_args(argv)
    if args.start >= args.end:
        parser.error('--start must be earlier than --end')
    if not 1 <= args.page_size <= 50000:
        parser.error('--page-size must be between 1 and 50000')
    if not math.isfinite(args.timeout) or args.timeout <= 0 or args.retries < 0:
        parser.error('--timeout must be positive and finite; --retries must be nonnegative')
    report = dict(url=args.url, start=args.start.isoformat(), end=args.end.isoformat(),
                  timeField='submissionTime', logTypes=['stdout', 'stderr'],
                  jobs=[], complete=False)
    try:
        token = os.environ.get(args.token_env) or getpass.getpass('LTP Bearer token: ')
        token = token.strip()
        if not token:
            raise DownloadError('Bearer token is empty')
        client = Client(args.url, token, args.timeout, args.retries)
        # Finish pagination before downloads so slow transfers do not extend the listing window.
        jobs = list(select_jobs(client, args.start.timestamp() * 1000,
                                args.end.timestamp() * 1000, args.page_size,
                                args.username, args.vc))
        print('Selected {} job(s).'.format(len(jobs)))
        if args.dry_run:
            for job in jobs:
                print('{}~{}'.format(job['username'], job['name']))
            return 0
        args.output.mkdir(parents=True, exist_ok=True)
        save_report(args.output, report)
        for index, job in enumerate(jobs, 1):
            print('[{}/{}] {}~{}'.format(index, len(jobs), job['username'], job['name']), flush=True)
            try:
                download_job(client, job, args.output, report)
            finally:
                save_report(args.output, report)
        failures = sum(len(job['failures']) for job in report['jobs'])
        files = sum(len(job['files']) for job in report['jobs'])
        report['complete'] = failures == 0
        save_report(args.output, report)
        print('Downloaded {} file(s); {} failure(s). Manifest: {}'.format(
            files, failures, args.output / 'manifest.json'))
        return 1 if failures else 0
    except (DownloadError, OSError, ValueError, KeyError, TypeError) as error:
        print('Error: {}'.format(error), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print('Interrupted.', file=sys.stderr)
        return 130


if __name__ == '__main__':
    sys.exit(main())
