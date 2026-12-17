# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import yaml
from kubernetes.client.rest import ApiException

from ...confStorage.upload import UploadConfiguration
from ...paiLibrary.common import kubernetes_handler
from ...k8sPaiLibrary.monitorlib import servicestatus
from . import test_managed_identity_authentication as authentication_tests


ROOT = Path(__file__).resolve().parents[3]


class TestPlatformNamespace(unittest.TestCase):
    def test_aks_bootstrap(self):
        aks = ROOT / 'contrib/aks'
        account = yaml.safe_load((aks / 'k8s-deploy/wi-image-cred-provider.yaml').read_text())['metadata']
        self.assertEqual(account['namespace'], 'ltp')
        template = (aks / 'aks.bicep').read_text()
        self.assertIn("subject: 'system:serviceaccount:ltp:" + account['name'] + "'", template)
        self.assertLess(template.index('kubectl create namespace ltp'),
                        template.index('kubectl apply -f ./wi-image-cred-provider.yaml'))
        kubespray = ROOT / 'contrib/kubespray'
        for claim in yaml.safe_load_all((kubespray / 'aks-pvc.yaml').read_text()):
            self.assertEqual(claim['metadata']['namespace'], 'ltp')
        script = (kubespray / 'script/setup_storage_identity.sh').read_text()
        self.assertIn('serviceaccount blob-access-pod-sa -n ltp', script)
        self.assertIn('system:serviceaccount:ltp:blob-access-pod-sa', script)
        self.assertIn('configmap blob-access-pod-identity -n ltp', script)

    def test_configuration_targets_ltp_and_preserves_explicit_system_namespace(self):
        with patch.dict(os.environ, {'PAI_NAMESPACE': 'default'}), \
                patch.object(kubernetes_handler, 'get_kubernetes_corev1api') as factory:
            api = factory.return_value
            kubernetes_handler.get_configmap('config', 'pai-configuration')
            api.read_namespaced_config_map.assert_called_once_with('pai-configuration', 'ltp')
            kubernetes_handler.update_configmap('config', 'pai-configuration', {'config': 'test'})
            args = api.replace_namespaced_config_map.call_args.args
            self.assertEqual(args[:2], ('pai-configuration', 'ltp'))
            self.assertEqual(args[2].metadata.namespace, 'ltp')
            kubernetes_handler.get_configmap('config', 'pai-node-config', 'kube-system')
            api.read_namespaced_config_map.assert_called_with('pai-node-config', 'kube-system')

    def test_first_upload_creates_namespace_but_does_not_hide_api_errors(self):
        for status in (404, 403):
            with self.subTest(status=status), \
                    patch.object(kubernetes_handler, 'get_kubernetes_corev1api') as factory, \
                    patch('deployment.confStorage.upload.pai_version.check_cluster_version'):
                api = factory.return_value
                api.read_namespace.side_effect = ApiException(status=status)
                upload = UploadConfiguration('/not-read', 'config')
                upload.check_cluster_id = Mock()
                upload.upload_latest_configuration = Mock()
                if status == 404:
                    upload.run()
                    api.read_namespace.assert_called_once_with('ltp')
                    self.assertEqual(api.create_namespace.call_args.args[0].metadata.name, 'ltp')
                    upload.upload_latest_configuration.assert_called_once()
                else:
                    with self.assertRaises(ApiException):
                        upload.run()
                    api.create_namespace.assert_not_called()
                    upload.upload_latest_configuration.assert_not_called()

    def test_rbac_targets_platform_account_and_preserves_storage_scope(self):
        services = ('alert-manager', 'cluster-local-storage', 'database-controller',
                    'frameworkcontroller', 'hivedscheduler', 'openpai-runtime', 'openpai-runtime/src',
                    'prometheus', 'rest-server', 'watchdog')
        for service in services:
            with self.subTest(service=service):
                manifests = yaml.safe_load_all((ROOT / 'src' / service / 'deploy/rbac.yaml').read_text())
                for manifest in manifests:
                    if manifest['kind'] in ('ServiceAccount', 'Role', 'RoleBinding'):
                        expected = 'pai-storage' if manifest['metadata']['name'].startswith('runtime-storage-') else 'ltp'
                        self.assertEqual(manifest['metadata']['namespace'], expected)
                    for subject in manifest.get('subjects', []):
                        if subject['kind'] == 'ServiceAccount':
                            self.assertEqual(subject['namespace'], 'ltp')

    def test_rest_does_not_inject_namespace_environment(self):
        fixture = authentication_tests.TestManagedIdentityAuthentication()
        fixture.setUp()
        manifest = yaml.safe_load(fixture.render('rest-server/deploy/rest-server.yaml.template'))
        env = manifest['spec']['template']['spec']['containers'][0]['env']
        self.assertNotIn('PAI_NAMESPACE', [item['name'] for item in env])

    def test_stop_script_scopes_get_and_delete_without_changing_context(self):
        script = ROOT / 'src/webportal/deploy/stop.sh'
        with tempfile.TemporaryDirectory() as directory:
            trace = Path(directory) / 'trace'
            command = (
                'kubectl() { printf "%s\\n" "$*" >> "$TRACE"; '
                'printf "webportal-ds\\n"; }; export -f kubectl; bash "$1"')
            subprocess.run(['bash', '-c', command, 'test', str(script)], check=True,
                           capture_output=True, env=dict(os.environ, PAI_NAMESPACE='default', TRACE=str(trace)))
            calls = trace.read_text().splitlines()
            self.assertTrue(any('delete' in call for call in calls))
            self.assertTrue(all(call.startswith('--namespace=ltp ') for call in calls))
            self.assertFalse(any('config set-context' in call for call in calls))

    def test_readiness_does_not_accept_old_namespace_pods(self):
        with patch.dict(os.environ, {'PAI_NAMESPACE': 'default'}), \
                patch.object(servicestatus.config, 'load_kube_config'), \
                patch.object(servicestatus.client, 'CoreV1Api') as factory:
            api = factory.return_value
            api.list_namespaced_pod.return_value.items = []
            self.assertFalse(servicestatus.pod_is_ready_or_not('app', 'rest-server'))
            api.list_namespaced_pod.assert_called_once_with(
                namespace='ltp', label_selector='app=rest-server', watch=False)
            api.list_pod_for_all_namespaces.assert_not_called()

    def test_storage_secret_pipeline_stays_in_storage_namespace(self):
        script = ROOT / 'src/rest-server/deploy/secret-create.sh'
        with tempfile.TemporaryDirectory() as directory:
            trace = Path(directory) / 'trace'
            command = (
                'kubectl() { printf "%s\\n" "$*" >> "$TRACE"; '
                'case "$*" in *"get namespace"*) printf "pai-storage\\n";; '
                '*"create secret"*) printf "kind: Secret\\n";; '
                '*"apply"*) cat >/dev/null;; esac; }; '
                'export -f kubectl; bash "$1"')
            subprocess.run(['bash', '-c', command, 'test', str(script)], check=True,
                           capture_output=True, env=dict(os.environ, TRACE=str(trace)))
            calls = [call for call in trace.read_text().splitlines() if 'get namespace' not in call]
            self.assertEqual(len([call for call in calls if 'apply' in call]), 2)
            self.assertTrue(all(call.startswith('--namespace=pai-storage ') for call in calls))

    def test_system_and_storage_rbac_apply_keep_their_own_namespace(self):
        script = (ROOT / 'src/device-plugin/deploy/start.sh.template').read_text()
        self.assertIn('kubectl --namespace=kube-system apply', script)
        script = (ROOT / 'src/openpai-runtime/deploy/start.sh').read_text()
        self.assertIn('kubectl apply --overwrite=true -f rbac.yaml', script)
        script = (ROOT / 'src/cluster-configuration/deploy/configmap-create.sh').read_text()
        self.assertIn('} | kubectl --namespace=kube-system apply', script)
