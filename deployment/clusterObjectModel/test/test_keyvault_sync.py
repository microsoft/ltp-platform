# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import copy
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml

from ..cluster_object_model import cluster_object_model
from ...paiLibrary.paiService.service_template_generate import service_template_generate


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
        shutil.copytree(SERVICE, self.root / 'keyvault-sync')
        generator = service_template_generate(cluster, 'keyvault-sync', service)
        generator.src_path = str(self.root)
        generator.run()
        return self.root / 'keyvault-sync/deploy'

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
                self.assertNotIn('apply -f secrets.yaml', calls)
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
