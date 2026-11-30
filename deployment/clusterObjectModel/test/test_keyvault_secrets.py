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
SERVICE = ROOT / 'src/keyvault-secrets'


class TestKeyvaultFoundation(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.config = {
            'configured': True, 'cluster-name': 'research-gpu',
            'tenant-id': '11111111-1111-4111-8111-111111111111',
            'managed-identity-client-id': '22222222-2222-4222-8222-222222222222',
            'vault-url': 'https://example.vault.azure.net/',
            'secrets': {'example-service-secrets': {'api_key': {'secret-name': 'research-gpu-example-api-key'}}},
        }

    def parser(self, config):
        model = cluster_object_model(str(self.root))
        model.layout = {}
        model.overwrite_service_configuration = {'keyvault-secrets': config}
        return model.get_service_parser('keyvault-secrets', 'k8s')

    def render(self, config):
        parser = self.parser(config)
        self.assertEqual(parser.validation_pre(), (True, None))
        cluster = {'keyvault-secrets': parser.run(),
                   'cluster': {'common': {'cluster-type': 'k8s', 'k8s-rbac': 'true'}}}
        self.assertEqual(parser.validation_post(cluster), (True, None))
        service = yaml.safe_load((SERVICE / 'deploy/service.yaml').read_text())
        shutil.copytree(SERVICE, self.root / 'keyvault-secrets')
        generator = service_template_generate(cluster, 'keyvault-secrets', service)
        generator.src_path = str(self.root)
        generator.run()
        return self.root / 'keyvault-secrets/deploy'

    def tools(self):
        directory = self.root / 'bin'
        directory.mkdir()
        log = self.root / 'tool.log'
        for name in ('helm', 'kubectl'):
            script = directory / name
            script.write_text('#!/bin/sh\n'
                              'printf "%s\\n" "' + name + ' $*" >> "$TOOL_LOG"\n'
                              'case "' + name + ' $1" in\n'
                              '  "helm upgrade") exit "${FAIL_INSTALL:-0}";;\n'
                              '  "kubectl wait") exit "${FAIL_WAIT:-0}";;\n'
                              'esac\n')
            script.chmod(0o700)
        return log, dict(os.environ, PATH=str(directory) + os.pathsep + os.defpath, TOOL_LOG=str(log))

    def test_existing_configuration_discovers_disabled_service_without_new_requirements(self):
        parser = self.parser({})
        self.assertEqual(parser.validation_pre(), (True, None))
        self.assertEqual(parser.validation_post({}), (True, None))
        self.assertFalse(parser.run()['configured'])
        self.assertEqual(parser.run()['secret-manifest'], '')
        self.assertIn('keyvault-secrets', cluster_object_model(str(self.root)).get_service_model_list())

    def test_disabled_lifecycle_performs_no_external_operations(self):
        deploy = self.render({})
        log, environment = self.tools()
        for action in ('start', 'refresh', 'stop', 'delete'):
            with self.subTest(action=action):
                result = subprocess.run(['bash', str(deploy / (action + '.sh'))],
                                        env=environment, capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(log.exists())
        self.assertFalse(list(yaml.safe_load_all((deploy / 'secrets.yaml').read_text())))

    def test_invalid_configuration_is_rejected_without_echoing_credentials(self):
        for field, value in (
                ('configured', 'true'), ('cluster-name', '../other'), ('cluster-name', 'a' * 64),
                ('tenant-id', 'not-a-guid'), ('managed-identity-client-id', ''),
                ('vault-url', 'http://example.vault.azure.net/'), ('vault-url', ''),
                ('chart-version', 'latest'), ('chart-version', '2.15.0;command'),
                ('client-secret', 'synthetic-do-not-echo'),
                ('secrets', {'example': {'api_key': 'synthetic-do-not-echo'}}),
                ('secrets', {'example': {'api_key': {'secret-name': 'other-cluster-api-key'}}}),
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
        self.assertEqual(store['spec']['provider']['azurekv']['authType'], 'WorkloadIdentity')
        self.assertEqual(store['spec']['provider']['azurekv']['vaultUrl'], self.config['vault-url'])
        self.assertEqual(external['spec']['data'], [
            {'secretKey': 'api_key', 'remoteRef': {'key': 'research-gpu-example-api-key'}}])
        self.assertNotIn('data', external['spec']['target'])
        self.assertNotIn('stringData', external)
        values = yaml.safe_load((deploy / 'values.yaml').read_text())
        self.assertEqual(values['scopedNamespace'], 'default')
        self.assertTrue(values['scopedRBAC'])
        self.assertFalse(values['processClusterStore'])
        self.assertFalse(values['processPushSecret'])
        self.assertFalse(values['rbac']['serviceAccountTokenCreate'])
        self.assertFalse(values['rbac']['aggregateToAdmin'])
        self.assertEqual(values['crds']['annotations']['helm.sh/resource-policy'], 'keep')
        self.assertEqual(values['serviceAccount']['annotations']['azure.workload.identity/client-id'],
                         self.config['managed-identity-client-id'])

    def test_new_cluster_can_install_with_no_consumer_references(self):
        config = dict(self.config, secrets={})
        result = self.parser(config).run()
        objects = list(yaml.safe_load_all(result['secret-manifest']))
        self.assertEqual([item['kind'] for item in objects], ['SecretStore'])

    def test_start_waits_for_crds_before_applying_references(self):
        deploy = self.render(self.config)
        log, environment = self.tools()
        for action in ('start', 'refresh'):
            with self.subTest(action=action):
                result = subprocess.run(['bash', str(deploy / (action + '.sh'))],
                                        env=environment, capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
                calls = log.read_text().splitlines()[-3:]
                self.assertTrue(calls[0].startswith('helm upgrade --install ltp-secrets '))
                self.assertIn('--version 2.15.0', calls[0])
                self.assertIn('--wait --atomic', calls[0])
                self.assertTrue(calls[1].startswith('kubectl wait --for=condition=Established'))
                self.assertEqual(calls[2], 'kubectl apply -f secrets.yaml')

    def test_install_or_crd_failure_does_not_apply_references(self):
        deploy = self.render(self.config)
        log, environment = self.tools()
        for failure, expected_calls in (('FAIL_INSTALL', 1), ('FAIL_WAIT', 2)):
            with self.subTest(failure=failure):
                log.unlink(missing_ok=True)
                result = subprocess.run(['bash', str(deploy / 'start.sh')],
                                        env=dict(environment, **{failure: '1'}),
                                        capture_output=True, text=True, timeout=10)
                self.assertNotEqual(result.returncode, 0)
                calls = log.read_text().splitlines()
                self.assertEqual(len(calls), expected_calls)
                self.assertFalse(any('kubectl apply' in call for call in calls))

    def test_stop_and_delete_only_uninstall_the_controller(self):
        deploy = self.render(self.config)
        log, environment = self.tools()
        for action in ('stop', 'delete'):
            with self.subTest(action=action):
                result = subprocess.run(['bash', str(deploy / (action + '.sh'))],
                                        env=environment, capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(log.read_text().splitlines(), [
            'helm uninstall ltp-secrets --namespace ltp-secrets-system --ignore-not-found'] * 2)
