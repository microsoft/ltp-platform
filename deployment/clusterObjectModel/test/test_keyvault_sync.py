# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import yaml

from ..cluster_object_model import cluster_object_model
from ...paiLibrary.paiService.service_template_generate import service_template_generate
from ...paiLibrary.paiService import service_secret
from ...paiLibrary.paiService import service_management_start, service_management_refresh


ROOT = Path(__file__).resolve().parents[3]
SERVICE = ROOT / 'src/keyvault-sync'
START_COMMANDS = [
    'wait --for=condition=Established --timeout=120s crd/secretstores.external-secrets.io crd/externalsecrets.external-secrets.io',
    'get crd secretstores.external-secrets.io -o jsonpath={.spec.versions[?(@.name=="v1")].served}',
    'get crd externalsecrets.external-secrets.io -o jsonpath={.spec.versions[?(@.name=="v1")].served}',
    'apply -f rbac.yaml',
    'apply -f controller.yaml',
    '--namespace service-secrets rollout status deployment/service-secrets --timeout=300s',
    'apply -f secrets.yaml',
    'python3 ../../../deployment/paiLibrary/paiService/service_secret.py --manifest secrets.yaml --timeout 300',
]


class TestKeyvaultSyncFoundation(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.config = {
            'configured': True,
            'tenant-id': '11111111-1111-4111-8111-111111111111',
            'managed-identity-client-id': '22222222-2222-4222-8222-222222222222',
            'vault-url': 'https://example.vault.azure.net/',
            'secrets': {'example-service-secrets': {'api_key': {'secret-name': 'secret-1'}}},
        }

    def parser(self, config):
        model = cluster_object_model(str(self.root))
        model.layout = {}
        model.overwrite_service_configuration = {'keyvault-sync': config}
        return model.get_service_parser('keyvault-sync', 'k8s')

    def render(self, config):
        parser = self.parser(config)
        self.assertEqual(parser.validation_pre(), (True, None))
        cluster = {'keyvault-sync': parser.run(),
                   'cluster': {'common': {'cluster-type': 'k8s', 'k8s-rbac': 'true'}}}
        self.assertEqual(parser.validation_post(cluster), (True, None))
        service = yaml.safe_load((SERVICE / 'deploy/service.yaml').read_text())
        shutil.copytree(SERVICE, self.root / 'src/keyvault-sync')
        helper = self.root / 'deployment/paiLibrary/paiService/service_secret.py'
        helper.parent.mkdir(parents=True)
        shutil.copyfile(ROOT / 'deployment/paiLibrary/paiService/service_secret.py', helper)
        generator = service_template_generate(cluster, 'keyvault-sync', service)
        generator.src_path = str(self.root / 'src')
        generator.run()
        return self.root / 'src/keyvault-sync/deploy'

    def tools(self):
        directory = self.root / 'bin'
        directory.mkdir()
        log = self.root / 'tool.log'
        script = directory / 'kubectl'
        script.write_text('#!/bin/sh\n'
                          'printf "%s\\n" "$*" >> "$TOOL_LOG"\n'
                          'if [ "$*" = "${FAIL_COMMAND:-}" ]; then exit 1; fi\n'
                          'if [ "$1" = get ]; then\n'
                          '  if [ "$3" = "${UNSUPPORTED_CRD:-}" ]; then\n'
                          '    printf "%s" "${CRD_V1_SERVED-false}"\n'
                          '  else printf true; fi\n'
                          'fi\n')
        script.chmod(0o700)
        python = directory / 'python3'
        python.write_text('#!/bin/sh\n'
                          '[ -f "$1" ] || exit 2\n'
                          'printf "%s\\n" "python3 $*" >> "$TOOL_LOG"\n'
                          'exit "${FAIL_SYNC:-0}"\n')
        python.chmod(0o700)
        return log, dict(os.environ, PATH=str(directory) + os.pathsep + os.defpath, TOOL_LOG=str(log))

    def test_existing_configuration_discovers_disabled_service_without_new_requirements(self):
        parser = self.parser({})
        self.assertEqual(parser.validation_pre(), (True, None))
        self.assertEqual(parser.validation_post({}), (True, None))
        self.assertFalse(parser.run()['configured'])
        self.assertEqual(parser.run()['secret-manifest'], '')
        self.assertIn('keyvault-sync', cluster_object_model(str(self.root)).get_service_model_list())

    def test_disabled_lifecycle_performs_no_external_operations(self):
        deploy = self.render({})
        log, environment = self.tools()
        for action in ('start', 'refresh', 'stop', 'delete'):
            with self.subTest(action=action):
                result = subprocess.run(['bash', str(deploy / (action + '.sh'))],
                                        env=environment, capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(log.exists())
        for manifest in ('secrets.yaml', 'controller.yaml', 'rbac.yaml'):
            self.assertFalse(list(yaml.safe_load_all((deploy / manifest).read_text())))

    def test_invalid_configuration_is_rejected_without_echoing_credentials(self):
        for field, value in (
                ('configured', 'true'),
                ('tenant-id', 'not-a-guid'), ('managed-identity-client-id', ''),
                ('vault-url', 'http://example.vault.azure.net/'), ('vault-url', ''),
                ('eso-version', 'latest'), ('eso-version', '2.15.0;command'), ('eso-version', '2.16.0'),
                ('sync-timeout-seconds', 0), ('sync-timeout-seconds', -1),
                ('sync-timeout-seconds', True), ('sync-timeout-seconds', '300'),
                ('client-secret', 'synthetic-do-not-echo'),
                ('secrets', {'example': {'api_key': 'synthetic-do-not-echo'}}),
                ('secrets', {'example': {'api_key': {'secret-name': '../invalid'}}}),
                ('secrets', {'example': {'api_key': {'secret-name': ''}}}),
                ('secrets', {'example': {'api_key': {'secret-name': 'a' * 128}}}),
                ('secrets', {'example': {'api_key': {'secret-name': 'research-gpu-key', 'value': 'synthetic-do-not-echo'}}}),
                ('secrets', {'../name': {'api_key': {'secret-name': 'research-gpu-key'}}}),
                ('secrets', {'example': {}})):
            with self.subTest(field=field, value=value):
                config = dict(self.config, **{field: value})
                valid, message = self.parser(config).validation_pre()
                self.assertFalse(valid)
                self.assertNotIn('synthetic-do-not-echo', message)

    def test_enabled_service_requires_kubernetes_rbac(self):
        for cluster_type, rbac in (('yarn', 'true'), ('k8s', 'false')):
            with self.subTest(cluster_type=cluster_type, rbac=rbac):
                cluster = {'cluster': {'common': {'cluster-type': cluster_type, 'k8s-rbac': rbac}}}
                self.assertFalse(self.parser(self.config).validation_post(cluster)[0])

    def test_rendered_manifests_use_references_and_namespace_scoped_identity(self):
        original = copy.deepcopy(self.config)
        deploy = self.render(self.config)
        self.assertEqual(self.config, original)
        objects = list(yaml.safe_load_all((deploy / 'secrets.yaml').read_text()))
        self.assertEqual([item['kind'] for item in objects], ['SecretStore', 'ExternalSecret'])
        self.assertTrue(all(item['metadata']['namespace'] == 'default' for item in objects))
        store, external = objects
        self.assertEqual(external['spec']['secretStoreRef'],
                         {'name': store['metadata']['name'], 'kind': store['kind']})
        self.assertEqual(store['spec']['provider']['azurekv']['authType'], 'WorkloadIdentity')
        self.assertEqual(store['spec']['provider']['azurekv']['vaultUrl'], self.config['vault-url'])
        self.assertEqual(external['spec']['data'], [
            {'secretKey': 'api_key', 'remoteRef': {'key': 'secret-1'}}])
        self.assertNotIn('data', external['spec']['target'])
        self.assertNotIn('stringData', external)
        controller = yaml.safe_load((deploy / 'controller.yaml').read_text())
        pod = controller['spec']['template']
        args = pod['spec']['containers'][0]['args']
        self.assertIn('--namespace=default', args)
        self.assertIn('--controller-class=' + store['spec']['controller'], args)
        for feature in ('cluster-store-reconciler', 'cluster-external-secret-reconciler',
                        'cluster-push-secret-reconciler', 'push-secret-reconciler', 'generator-state'):
            self.assertIn('--enable-' + feature + '=false', args)
        self.assertEqual(pod['metadata']['labels']['azure.workload.identity/use'], 'true')
        permissions = list(yaml.safe_load_all((deploy / 'rbac.yaml').read_text()))
        account = next(item for item in permissions if item['kind'] == 'ServiceAccount')
        self.assertEqual(account['metadata']['name'], pod['spec']['serviceAccountName'])
        self.assertEqual(account['metadata']['namespace'], controller['metadata']['namespace'])
        self.assertEqual(account['metadata']['annotations']['azure.workload.identity/client-id'],
                         self.config['managed-identity-client-id'])
        roles = {(item['metadata']['namespace'], item['metadata']['name']): item
                 for item in permissions if item['kind'] == 'Role'}
        self.assertFalse(any(item['kind'] in ('ClusterRole', 'ClusterRoleBinding') for item in permissions))
        for binding in (item for item in permissions if item['kind'] == 'RoleBinding'):
            self.assertEqual(binding['subjects'], [{'kind': 'ServiceAccount',
                              'name': account['metadata']['name'], 'namespace': account['metadata']['namespace']}])
            role = roles[binding['metadata']['namespace'], binding['roleRef']['name']]
            for rule in role['rules']:
                self.assertNotIn('*', rule['resources'])
                self.assertNotIn('serviceaccounts/token', rule['resources'])
                if 'secrets' in rule['resources']:
                    self.assertEqual(role['metadata']['namespace'], store['metadata']['namespace'])

    def test_vendored_crds_support_the_generated_resource_versions(self):
        deploy = self.render(self.config)
        definitions = [yaml.safe_load(path.read_text()) for path in (deploy / 'crds').glob('*.yaml')]
        manifests = list(yaml.safe_load_all((deploy / 'secrets.yaml').read_text()))
        self.assertEqual(len(definitions), len(manifests))
        for resource in manifests:
            crd = next(item for item in definitions if item['spec']['names']['kind'] == resource['kind'])
            group, version = resource['apiVersion'].split('/')
            self.assertEqual(crd['spec']['group'], group)
            self.assertTrue(next(item for item in crd['spec']['versions'] if item['name'] == version)['served'])
            self.assertEqual(crd['spec'].get('conversion', {}).get('strategy', 'None'), 'None')

    def test_service_accepts_no_consumer_references(self):
        config = dict(self.config, secrets={})
        result = self.parser(config).run()
        objects = list(yaml.safe_load_all(result['secret-manifest']))
        self.assertEqual([item['kind'] for item in objects], ['SecretStore'])

    def test_secret_names_are_preserved_without_prefix_or_suffix_rules(self):
        names = ('secret-1', 'secret-2', 'secret-3', 'api-key-production', 'TEAM2-key', 'a' * 127)
        config = dict(self.config, secrets={'example-service-secrets': {
            'key_' + str(index): {'secret-name': name} for index, name in enumerate(names)}})
        deploy = self.render(config)
        objects = list(yaml.safe_load_all((deploy / 'secrets.yaml').read_text()))
        external = next(item for item in objects if item['kind'] == 'ExternalSecret')
        self.assertEqual([item['remoteRef']['key'] for item in external['spec']['data']], list(names))

    def test_start_waits_for_crds_and_controller_before_applying_references(self):
        deploy = self.render(self.config)
        log, environment = self.tools()
        for action in ('start', 'refresh'):
            with self.subTest(action=action):
                result = subprocess.run(['bash', str(deploy / (action + '.sh'))],
                                        env=environment, capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(log.read_text().splitlines()[-len(START_COMMANDS):], START_COMMANDS)

    def test_each_startup_failure_prevents_subsequent_steps(self):
        deploy = self.render(self.config)
        log, environment = self.tools()
        for index, failure in enumerate(START_COMMANDS[:-1]):
            with self.subTest(failure=failure):
                log.unlink(missing_ok=True)
                result = subprocess.run(['bash', str(deploy / 'start.sh')],
                                        env=dict(environment, FAIL_COMMAND=failure),
                                        capture_output=True, text=True, timeout=10)
                self.assertNotEqual(result.returncode, 0)
                calls = log.read_text().splitlines()
                self.assertEqual(calls, START_COMMANDS[:index + 1])
                self.assertNotIn(START_COMMANDS[-1], calls)
                if index < 3:
                    self.assertIn('src/keyvault-sync/config/keyvault-sync.md', result.stderr)

    def test_each_crd_must_serve_v1_before_any_resources_are_applied(self):
        deploy = self.render(self.config)
        log, environment = self.tools()
        for index, crd in enumerate(('secretstores.external-secrets.io', 'externalsecrets.external-secrets.io')):
            for served in ('false', ''):
                with self.subTest(crd=crd, served=served):
                    log.unlink(missing_ok=True)
                    result = subprocess.run(['bash', str(deploy / 'start.sh')],
                                            env=dict(environment, UNSUPPORTED_CRD=crd, CRD_V1_SERVED=served),
                                            capture_output=True, text=True, timeout=10)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(log.read_text().splitlines(), START_COMMANDS[:index + 2])
                    self.assertIn(crd + ' must serve v1', result.stderr)

    def test_synchronization_failure_fails_start_and_refresh(self):
        deploy = self.render(self.config)
        log, environment = self.tools()
        for action in ('start', 'refresh'):
            with self.subTest(action=action):
                log.unlink(missing_ok=True)
                result = subprocess.run(['bash', str(deploy / (action + '.sh'))],
                                        env=dict(environment, FAIL_SYNC='1'),
                                        capture_output=True, text=True, timeout=10)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(log.read_text().splitlines(), START_COMMANDS)

    def test_stop_and_delete_only_remove_the_controller(self):
        deploy = self.render(self.config)
        log, environment = self.tools()
        for action in ('stop', 'delete'):
            with self.subTest(action=action):
                result = subprocess.run(['bash', str(deploy / (action + '.sh'))],
                                        env=environment, capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(log.read_text().splitlines(), [
            '--namespace service-secrets delete deployment service-secrets --ignore-not-found --wait=true'] * 2)


class TestServiceSecretReadiness(unittest.TestCase):
    def setUp(self):
        self.store = {'kind': 'SecretStore', 'metadata': {'name': 'service-secret-store', 'namespace': 'default'}}
        self.external = {'kind': 'ExternalSecret', 'metadata': {
            'name': 'example-service-secrets', 'namespace': 'default', 'uid': 'fixture-uid',
            'generation': 2, 'annotations': {}}}
        self.clock = 0
        monotonic = mock.patch.object(service_secret.time, 'monotonic', side_effect=lambda: self.clock)
        sleep = mock.patch.object(service_secret.time, 'sleep', side_effect=self.advance)
        monotonic.start()
        sleep.start()
        self.addCleanup(monotonic.stop)
        self.addCleanup(sleep.stop)

    def advance(self, seconds):
        self.clock += seconds

    def ready(self, resource, version='2-old', refresh='old'):
        result = copy.deepcopy(resource)
        result['status'] = {'conditions': [{'type': 'Ready', 'status': 'True'}],
                            'syncedResourceVersion': version, 'refreshTime': refresh}
        return result

    def test_stale_ready_waits_for_annotation_acknowledgement_and_all_references(self):
        second = copy.deepcopy(self.external)
        second['metadata']['name'] = 'another-service-secrets'
        reads = {}
        acknowledged = {}

        def kubectl(resource, operation, deadline, extra=()):
            if resource['kind'] == 'SecretStore':
                return self.ready(resource)
            name = resource['metadata']['name']
            if operation == 'annotate':
                obj = self.ready(resource)
                obj['metadata']['annotations']['force-sync'] = extra[0].split('=', 1)[1]
                acknowledged[name] = obj
                return copy.deepcopy(obj)
            reads[name] = reads.get(name, 0) + 1
            obj = copy.deepcopy(acknowledged[name])
            if reads[name] > (2 if name == second['metadata']['name'] else 1):
                obj['status'].update(syncedResourceVersion='2-new', refreshTime='new')
            return obj

        with mock.patch.object(service_secret, '_kubectl', side_effect=kubectl):
            service_secret.wait_for_resources([self.store, self.external, second], timeout=10)
        self.assertEqual(reads, {self.external['metadata']['name']: 2, second['metadata']['name']: 3})

    def test_old_ready_never_satisfies_a_new_sync(self):
        current = self.ready(self.external)

        def kubectl(resource, operation, deadline, extra=()):
            if operation == 'annotate':
                current['metadata']['annotations']['force-sync'] = extra[0].split('=', 1)[1]
            return copy.deepcopy(current)

        with mock.patch.object(service_secret, '_kubectl', side_effect=kubectl):
            with self.assertRaisesRegex(service_secret.SecretSyncError, 'Timed out.*example-service-secrets'):
                service_secret.wait_for_resources([self.external], timeout=3)

    def test_unready_store_and_previous_generation_block_without_reading_secrets(self):
        for resource, response in ((self.store, dict(self.store, status={})),
                                   (self.external, self.ready(self.external, version='1-old'))):
            with self.subTest(kind=resource['kind']):
                self.clock = 0
                with mock.patch.object(service_secret, '_kubectl', return_value=response):
                    with self.assertRaises(service_secret.SecretSyncError):
                        service_secret.wait_for_resources([resource], timeout=3, force_sync=False)
        with mock.patch.object(service_secret, '_kubectl') as kubectl:
            with self.assertRaisesRegex(service_secret.SecretSyncError, 'Only SecretStore and ExternalSecret'):
                service_secret.wait_for_resources([{'kind': 'Secret'}])
            kubectl.assert_not_called()

    def test_replaced_or_changed_resource_aborts_the_wait(self):
        for field in ('uid', 'generation', 'annotations'):
            with self.subTest(field=field):
                current = self.ready(self.external)

                def kubectl(resource, operation, deadline, extra=()):
                    if operation == 'annotate':
                        current['metadata']['annotations']['force-sync'] = extra[0].split('=', 1)[1]
                        return copy.deepcopy(current)
                    current['metadata'][field] = {'force-sync': 'another-request'} if field == 'annotations' else 'changed'
                    return current

                with mock.patch.object(service_secret, '_kubectl', side_effect=kubectl):
                    with self.assertRaisesRegex(service_secret.SecretSyncError, 'Resource changed'):
                        service_secret.wait_for_resources([self.external], timeout=3)

    def test_kubectl_queries_only_eso_resources_and_redacts_failure_output(self):
        failure = subprocess.CompletedProcess([], 1, 'synthetic-secret-value', 'synthetic-secret-value')
        with mock.patch.object(service_secret.subprocess, 'run', return_value=failure) as run:
            with self.assertRaises(service_secret.SecretSyncError) as error:
                service_secret.wait_for_resources([self.store], timeout=3)
        command = run.call_args.args[0]
        self.assertIn('secretstores.external-secrets.io', command)
        self.assertNotIn('synthetic-secret-value', str(error.exception))
        self.assertLessEqual(run.call_args.kwargs['timeout'], 3)

    def test_cli_propagates_sync_failure_without_dumping_manifest_contents(self):
        with tempfile.TemporaryDirectory() as directory:
            manifest = Path(directory) / 'references.yaml'
            manifest.write_text(yaml.safe_dump(self.external))
            with mock.patch.object(service_secret, 'wait_for_resources', side_effect=service_secret.SecretSyncError('sync failed')):
                with mock.patch.object(service_secret.sys, 'stderr') as stderr:
                    self.assertEqual(service_secret.main(['--manifest', str(manifest), '--timeout', '7']), 1)
            self.assertIn(mock.call('sync failed'), stderr.write.call_args_list)

    def test_real_cli_accepts_a_new_sync_with_the_same_second_refresh_timestamp(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = root / 'references.yaml'
            manifest.write_text(yaml.safe_dump_all([self.store, self.external]))
            state = root / 'state.json'
            state.write_text(json.dumps({'store': self.ready(self.store), 'external': self.ready(self.external)}))
            kubectl = root / 'kubectl'
            kubectl.write_text('#!' + sys.executable + '\n' + '''
import copy, json, os, sys
from pathlib import Path
path = Path(os.environ['FAKE_ESO_STATE'])
state = json.loads(path.read_text())
args = sys.argv[1:]
assert args[0].startswith('--request-timeout=')
assert args[1:3] == ['--namespace', 'default']
operation, kind, name = args[3:6]
assert kind in ('secretstores.external-secrets.io', 'externalsecrets.external-secrets.io')
key = 'store' if kind.startswith('secretstores.') else 'external'
obj = state[key]
if operation == 'annotate':
    assert key == 'external'
    obj['metadata']['annotations']['force-sync'] = args[6].split('=', 1)[1]
    response = copy.deepcopy(obj)
    obj['status']['syncedResourceVersion'] = '2-' + obj['metadata']['annotations']['force-sync']
    path.write_text(json.dumps(state))
else:
    assert operation == 'get'
    response = obj
print(json.dumps(response))
''')
            kubectl.chmod(0o700)
            result = subprocess.run([sys.executable, service_secret.__file__, '--manifest', str(manifest),
                                     '--timeout', '3'], capture_output=True, text=True, timeout=10,
                                    env=dict(os.environ, PATH=str(root) + os.pathsep + os.defpath,
                                             FAKE_ESO_STATE=str(state)))
            self.assertEqual(result.returncode, 0, result.stderr)


class TestServiceSecretLifecycle(unittest.TestCase):
    def setUp(self):
        names = ('example-service-secrets', 'unrelated-service-secrets')
        self.resources = [
            {'kind': 'SecretStore', 'metadata': {'name': 'service-secret-store', 'namespace': 'default'}}
        ] + [{'kind': 'ExternalSecret', 'metadata': {'name': name, 'namespace': 'default'}} for name in names]
        self.config = {'keyvault-sync': {
            'configured': True, 'sync-timeout-seconds': 7,
            'secrets': {name: {'api_key': {'secret-name': 'secret-1'}} for name in names},
            'secret-manifest': yaml.safe_dump_all(self.resources),
        }}

    def exercise(self, module, class_name, script_method, failure=False, configured=True, declared=True):
        manager = getattr(module, class_name).__new__(getattr(module, class_name))
        manager.cluster_object_model = copy.deepcopy(self.config)
        manager.cluster_object_model['keyvault-sync']['configured'] = configured
        manager.service_list = ['consumer']
        manager.done_dict = {}
        manager.retry_times = 1
        manager.label_map = {}
        manager.logger = mock.Mock()
        events = []
        setattr(manager, script_method, lambda config, name, *args: events.append(('script', name)))
        requirements = {'required-secrets': ['example-service-secrets']} if declared else {}

        def metadata(path):
            return requirements if path.split('/')[1] == 'consumer' else {}

        def wait(resources, **kwargs):
            events.append(('wait', tuple(resource['metadata']['name'] for resource in resources
                                         if resource['kind'] == 'ExternalSecret')))
            if failure:
                raise service_secret.SecretSyncError('sync failed')

        with mock.patch.object(module.file_handler, 'load_yaml_config', side_effect=metadata), \
                mock.patch.object(module.service_template_generate, 'service_template_generate') as generator, \
                mock.patch.object(module.service_template_clean, 'service_template_clean'), \
                mock.patch.object(service_secret, 'wait_for_resources', side_effect=wait):
            generator.side_effect = lambda config, name, metadata: mock.Mock(
                run=lambda: events.append(('render', name)))
            if failure:
                with self.assertRaises(SystemExit) as error:
                    manager.start('consumer')
                self.assertEqual(error.exception.code, 1)
            else:
                manager.start('consumer')
                manager.start('consumer')
        return events, manager

    def test_selected_service_bootstraps_sync_before_render_and_checks_its_own_references(self):
        for module, name, method in (
                (service_management_start, 'serivce_management_start', 'start_service'),
                (service_management_refresh, 'service_management_refresh', 'refresh_service')):
            with self.subTest(operation=method):
                events, manager = self.exercise(module, name, method)
                self.assertEqual(events, [('render', 'keyvault-sync'), ('script', 'keyvault-sync'),
                                         ('wait', ('example-service-secrets',)),
                                         ('render', 'consumer'), ('script', 'consumer')])
                self.assertTrue(manager.done_dict['consumer'])

    def test_failed_gate_prevents_consumer_rendering_and_execution(self):
        for module, name, method in (
                (service_management_start, 'serivce_management_start', 'start_service'),
                (service_management_refresh, 'service_management_refresh', 'refresh_service')):
            with self.subTest(operation=method):
                events, manager = self.exercise(module, name, method, failure=True)
                self.assertNotIn(('render', 'consumer'), events)
                self.assertNotIn(('script', 'consumer'), events)
                self.assertNotIn('consumer', manager.done_dict)

    def test_disabled_or_undeclared_services_keep_the_existing_lifecycle(self):
        for module, name, method in (
                (service_management_start, 'serivce_management_start', 'start_service'),
                (service_management_refresh, 'service_management_refresh', 'refresh_service')):
            for configured, declared in ((False, True), (True, False)):
                with self.subTest(operation=method, configured=configured, declared=declared):
                    events, _ = self.exercise(module, name, method, configured=configured, declared=declared)
                    self.assertEqual(events, [('render', 'consumer'), ('script', 'consumer')])

    def test_invalid_or_unmapped_requirements_fail_before_bootstrap(self):
        for required in ('example-service-secrets', ['unknown-secret'], [{}]):
            with self.subTest(required=required):
                bootstrap = mock.Mock()
                with self.assertRaises(service_secret.SecretSyncError):
                    service_secret.ensure_service_secrets(
                        self.config, 'consumer', {'required-secrets': required}, bootstrap)
                bootstrap.assert_not_called()
