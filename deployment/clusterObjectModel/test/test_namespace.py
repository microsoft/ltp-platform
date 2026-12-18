# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import argparse
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import jinja2
import yaml
from kubernetes.client.rest import ApiException

from ...confStorage.upload import UploadConfiguration
from ...paiLibrary.common import kubernetes_handler
from ...k8sPaiLibrary.monitorlib import servicestatus
from ...serviceCmd import ServiceCmd
from ...paiLibrary.paiService import service_management_start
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
        deploy = ROOT / 'src/device-plugin/deploy'
        cfg = {'cluster': {'docker-registry': {'prefix': 'test/', 'tag': 'test', 'secret-name': ''}}}
        for filename in ('device-plugin.yaml.template', 'rdma-devices.yaml'):
            rendered = jinja2.Template((deploy / filename).read_text()).render(cluster_cfg=cfg)
            objects = list(yaml.safe_load_all(rendered))
            self.assertTrue(objects)
            for obj in objects:
                self.assertEqual(obj['metadata']['namespace'], 'kube-system')
        script = (ROOT / 'src/openpai-runtime/deploy/start.sh').read_text()
        self.assertIn('kubectl apply --overwrite=true -f rbac.yaml', script)
        script = (ROOT / 'src/cluster-configuration/deploy/configmap-create.sh').read_text()
        self.assertIn('} | kubectl --namespace=kube-system apply', script)

    def test_namespace_only_is_restricted_to_cluster_configuration_start(self):
        parser = argparse.ArgumentParser()
        ServiceCmd().register(parser)
        args = parser.parse_args(['start', '-n', 'pylon', '--namespace-only'])
        with self.assertRaisesRegex(ValueError, 'cluster-configuration'):
            args.handler(args)
        with patch.object(service_management_start.service_management_configuration,
                          'get_cluster_object_model_from_k8s', return_value={}), \
                patch.object(service_management_start.serivce_management_start, 'run', autospec=True) as run, \
                patch('deployment.paiLibrary.common.linux_shell.execute_shell_raise') as shell:
            for flags in ([], ['--namespace-only']):
                args = parser.parse_args(['start', '-n', 'cluster-configuration', *flags])
                args.handler(args)
                starter = run.call_args.args[0]
                starter.start_service({'start-script': 'start.sh'}, 'cluster-configuration')
                self.assertEqual(shell.call_args.args[0].split(),
                                 ['/bin/bash', 'src/cluster-configuration/deploy/start.sh', *flags])

    def test_namespace_only_uses_normal_config_without_shared_writes(self):
        deploy = ROOT / 'src/cluster-configuration/deploy'
        template = jinja2.Template((deploy / 'start.sh.template').read_text())
        command = r'''
kubectl() {
    printf '%s\n' "$*" >> "$TRACE"
    case "$*" in
        *"get nodes"*) echo node ;;
        *"create configmap"*) if [[ "$4" == k8s-etc-hosts ]]; then cat >/dev/null; fi; echo "$4" ;;
        *"-f -") cat > /dev/null ;;
        *"get namespace"*) echo pai-storage ;;
    esac
}
parallel() { cat > /dev/null; }
export -f kubectl parallel
bash start.sh "$@"
'''
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            trace = root / 'trace'
            (root / 'configmap-create.sh').write_text((deploy / 'configmap-create.sh').read_text())
            (root / 'secret.yaml').write_text('namespace: %NAMESPACE%\n')
            for secret in ('', 'registry'):
                cfg = {'layout': {'machine-list': {'node': {'hostname': 'node'}}},
                       'cluster': {'docker-registry': {'secret-name': secret}}}
                (root / 'start.sh').write_text(template.render(cluster_cfg=cfg))
                for flags in ([], ['--namespace-only']):
                    trace.write_text('')
                    subprocess.run(['bash', '-c', command, 'test', *flags], cwd=root, check=True,
                                   capture_output=True, env=dict(os.environ, TRACE=str(trace)))
                    calls = trace.read_text().splitlines()
                    self.assertEqual({c.split()[3] for c in calls if 'create configmap' in c},
                                     {'host-configuration', 'docker-credentials', 'gpu-configuration',
                                      'pai-version', 'k8s-version', 'k8s-etc-hosts'})
                    if flags:
                        self.assertEqual(calls.count('--namespace=ltp create -f -'), 6 + bool(secret))
                        self.assertTrue(all(c.startswith(('--namespace=ltp get nodes ',
                                                          '--namespace=ltp create configmap ',
                                                          '--namespace=ltp create -f -')) for c in calls))
                    else:
                        self.assertIn('--namespace=kube-system rollout restart deployment coredns', calls)
                        self.assertIn('--namespace=ltp apply --overwrite=true -f priority-class.yaml', calls)
                        self.assertIn('--namespace=ltp apply -f write-etc-hosts.yaml', calls)
                        self.assertEqual(any('secret-system.yaml' in c for c in calls), bool(secret))

    def test_namespace_creation_failure_cleans_rendered_files_without_retry(self):
        manager = service_management_start
        with patch.object(manager.service_management_configuration, 'get_cluster_object_model_from_k8s',
                          return_value={}), \
                patch.object(manager.service_template_generate, 'service_template_generate') as generate, \
                patch.object(manager.service_template_clean, 'service_template_clean') as clean, \
                patch.object(manager.serivce_management_start, 'start_service',
                             side_effect=subprocess.CalledProcessError(1, 'start')) as start, \
                patch.object(manager.file_handler, 'load_yaml_config', return_value={}), \
                self.assertLogs(manager.__name__, level='ERROR'), self.assertRaises(SystemExit):
            starter = manager.serivce_management_start(service_list=['cluster-configuration'], namespace_only=True)
            starter.done_dict = {}
            starter.start('cluster-configuration')
        generate.return_value.run.assert_called_once()
        start.assert_called_once()
        clean.return_value.run.assert_called_once()
