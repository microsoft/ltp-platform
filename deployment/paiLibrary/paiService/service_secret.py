# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import argparse
import json
from pathlib import Path
import subprocess
import sys
import time
import uuid

import yaml


RESOURCE_TYPES = {
    'SecretStore': 'secretstores.external-secrets.io',
    'ExternalSecret': 'externalsecrets.external-secrets.io',
}


class SecretSyncError(RuntimeError):
    pass


def _label(resource):
    metadata = resource['metadata']
    return '{}/{}/{}'.format(metadata.get('namespace', 'default'), resource['kind'], metadata['name'])


def _kubectl(resource, operation, deadline, extra=()):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise SecretSyncError('Timed out waiting for ' + _label(resource))
    metadata = resource['metadata']
    command = ['kubectl', '--request-timeout={}s'.format(min(30, max(1, int(remaining)))),
               '--namespace', metadata.get('namespace', 'default'), operation,
               RESOURCE_TYPES[resource['kind']], metadata['name']]
    command.extend(extra)
    command.extend(['-o', 'json'])
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=remaining)
    except subprocess.TimeoutExpired:
        raise SecretSyncError('Timed out waiting for ' + _label(resource)) from None
    except OSError:
        raise SecretSyncError('Cannot run kubectl for ' + _label(resource)) from None
    if result.returncode:
        raise SecretSyncError('Cannot {} {}; check Kubernetes access and ESO health'.format(
            operation, _label(resource)))
    try:
        obj = json.loads(result.stdout)
    except ValueError:
        raise SecretSyncError('Invalid kubectl response for ' + _label(resource)) from None
    if not isinstance(obj, dict):
        raise SecretSyncError('Invalid kubectl response for ' + _label(resource))
    return obj


def _ready(resource):
    return not resource.get('metadata', {}).get('deletionTimestamp') and any(
        condition.get('type') == 'Ready' and condition.get('status') == 'True'
        for condition in resource.get('status', {}).get('conditions', []))


def _pause(deadline, pending):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise SecretSyncError('Timed out waiting for ESO synchronization: ' +
                              ', '.join(_label(resource) for resource in pending))
    time.sleep(min(2, remaining))


def wait_for_resources(resources, timeout=300, force_sync=True):
    if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout <= 0:
        raise SecretSyncError('sync-timeout-seconds must be a positive integer')
    if any(resource.get('kind') not in RESOURCE_TYPES for resource in resources):
        raise SecretSyncError('Only SecretStore and ExternalSecret readiness can be inspected')
    deadline = time.monotonic() + timeout
    stores = [resource for resource in resources if resource['kind'] == 'SecretStore']
    while stores:
        stores = [resource for resource in stores if not _ready(_kubectl(resource, 'get', deadline))]
        if stores:
            _pause(deadline, stores)

    pending = [resource for resource in resources if resource['kind'] == 'ExternalSecret']
    baselines = {}
    for resource in (pending if force_sync else ()):
        marker = uuid.uuid4().hex
        obj = _kubectl(resource, 'annotate', deadline, ['force-sync=' + marker, '--overwrite'])
        # The patch response is the baseline; older status writes conflict with its new resourceVersion.
        baselines[_label(resource)] = (obj['metadata']['uid'], obj['metadata']['generation'],
                                       obj.get('status', {}).get('syncedResourceVersion'),
                                       marker)

    while pending:
        remaining_resources = []
        for resource in pending:
            obj = _kubectl(resource, 'get', deadline)
            metadata = obj['metadata']
            status = obj.get('status', {})
            version = status.get('syncedResourceVersion', '')
            synchronized = (_ready(obj) and bool(status.get('refreshTime')) and
                            version.startswith(str(metadata['generation']) + '-'))
            if force_sync:
                uid, generation, old_version, marker = baselines[_label(resource)]
                if (metadata['uid'] != uid or metadata['generation'] != generation or
                        metadata.get('annotations', {}).get('force-sync') != marker):
                    raise SecretSyncError('Resource changed during synchronization; retry: ' + _label(resource))
                synchronized = synchronized and version != old_version
            if not synchronized:
                remaining_resources.append(resource)
        pending = remaining_resources
        if pending:
            _pause(deadline, pending)


def ensure_service_secrets(cluster_config, service_name, service_config, start_sync):
    config = cluster_config.get('keyvault-sync', {})
    if not config.get('configured') or 'required-secrets' not in service_config:
        return
    required = service_config['required-secrets']
    if not isinstance(required, list) or any(not isinstance(name, str) for name in required):
        raise SecretSyncError('required-secrets must be a list of Kubernetes Secret names')
    if not required:
        return
    if service_name == 'keyvault-sync':
        raise SecretSyncError('keyvault-sync cannot depend on its own synchronized Secrets')
    if any(name not in config.get('secrets', {}) for name in required):
        raise SecretSyncError('required-secrets must reference configured keyvault-sync Kubernetes Secret names')
    resources = [resource for resource in yaml.safe_load_all(config.get('secret-manifest', '')) if resource]
    external_names = {resource['metadata']['name'] for resource in resources
                      if resource['kind'] == 'ExternalSecret'}
    if not set(required).issubset(external_names):
        raise SecretSyncError('Required ExternalSecret manifests are missing; regenerate cluster configuration')
    selected = [resource for resource in resources if resource['kind'] == 'SecretStore' or
                (resource['kind'] == 'ExternalSecret' and resource['metadata']['name'] in required)]
    start_sync('keyvault-sync')
    wait_for_resources(selected, timeout=config.get('sync-timeout-seconds', 300), force_sync=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Wait for ESO reference resources without reading Secret values')
    parser.add_argument('--manifest', required=True)
    parser.add_argument('--timeout', type=int, default=300)
    arguments = parser.parse_args(argv)
    try:
        resources = [resource for resource in yaml.safe_load_all(Path(arguments.manifest).read_text()) if resource]
        wait_for_resources(resources, timeout=arguments.timeout)
    except (SecretSyncError, OSError, yaml.YAMLError) as error:
        if isinstance(error, SecretSyncError):
            print(str(error), file=sys.stderr)
        else:
            print('Cannot load ESO reference manifest', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
