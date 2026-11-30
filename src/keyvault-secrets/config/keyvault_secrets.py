# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import copy
import re

import yaml


class KeyvaultSecrets:
    def __init__(self, cluster_conf, service_conf, default_service_conf):
        self.service_conf = dict(default_service_conf, **service_conf)
        self.allowed_fields = set(default_service_conf)

    def validation_pre(self):
        config = self.service_conf
        if set(config) - self.allowed_fields:
            return False, "Unsupported keyvault-secrets fields; supply references, not credentials"
        if not isinstance(config.get('configured'), bool):
            return False, "keyvault-secrets->configured must be a boolean"
        if not config['configured']:
            return True, None
        cluster = config.get('cluster-name')
        if not isinstance(cluster, str) or not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', cluster):
            return False, "cluster-name must be 1-63 lowercase letters, digits or hyphens, beginning and ending with a letter or digit"
        guid = r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}'
        for field in ('tenant-id', 'managed-identity-client-id'):
            if not isinstance(config.get(field), str) or not re.fullmatch(guid, config[field]):
                return False, 'keyvault-secrets->' + field + ' must be a GUID'
        if not isinstance(config.get('vault-url'), str) or not re.fullmatch(
                r'https://[a-zA-Z][a-zA-Z0-9-]{1,22}[a-zA-Z0-9]\.vault\.azure\.net/?', config['vault-url']):
            return False, "vault-url must be an Azure Key Vault HTTPS URL"
        if not isinstance(config.get('chart-version'), str) or not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', config['chart-version']):
            return False, "chart-version must be a fixed stable version"
        secrets = config.get('secrets')
        if not isinstance(secrets, dict):
            return False, "secrets must map Kubernetes Secret names to key/reference mappings"
        for name, fields in secrets.items():
            if not isinstance(name, str) or len(name) > 253 or not re.fullmatch(
                    r'[a-z0-9](?:[-a-z0-9]*[a-z0-9])?(?:\.[a-z0-9](?:[-a-z0-9]*[a-z0-9])?)*', name):
                return False, "Invalid Kubernetes Secret name"
            if not isinstance(fields, dict) or not fields:
                return False, "Each Secret must contain at least one key/reference mapping"
            for key, reference in fields.items():
                if not isinstance(key, str) or not re.fullmatch(r'[-._a-zA-Z0-9]{1,253}', key):
                    return False, "Invalid Kubernetes Secret data key"
                if not isinstance(reference, dict) or set(reference) != {'secret-name'}:
                    return False, "Secret data must contain only secret-name references"
                remote = reference['secret-name']
                if not isinstance(remote, str) or not re.fullmatch(r'[a-zA-Z0-9-]{1,127}', remote) or not remote.startswith(cluster + '-'):
                    return False, "Key Vault references must use the configured cluster-name prefix"
        return True, None

    def validation_post(self, conf):
        if self.service_conf['configured']:
            common = conf['cluster']['common']
            if common.get('cluster-type') != 'k8s' or common.get('k8s-rbac') != 'true':
                return False, "keyvault-secrets requires Kubernetes with RBAC enabled"
        return True, None

    def run(self):
        result = copy.deepcopy(self.service_conf)
        objects = []
        if result['configured']:
            objects.append({
                'apiVersion': 'external-secrets.io/v1', 'kind': 'SecretStore',
                'metadata': {'name': 'ltp-deployment-keyvault', 'namespace': 'default'},
                'spec': {'controller': 'ltp-secrets', 'provider': {'azurekv': {
                    'authType': 'WorkloadIdentity', 'tenantId': result['tenant-id'],
                    'vaultUrl': result['vault-url']}}},
            })
            for name, fields in result['secrets'].items():
                objects.append({
                    'apiVersion': 'external-secrets.io/v1', 'kind': 'ExternalSecret',
                    'metadata': {'name': name, 'namespace': 'default'},
                    'spec': {'refreshInterval': '5m',
                             'secretStoreRef': {'name': 'ltp-deployment-keyvault', 'kind': 'SecretStore'},
                             'target': {'name': name, 'creationPolicy': 'Owner', 'deletionPolicy': 'Retain'},
                             'data': [{'secretKey': key, 'remoteRef': {'key': reference['secret-name']}}
                                      for key, reference in fields.items()]},
                })
        result['secret-manifest'] = yaml.safe_dump_all(objects, sort_keys=False)
        return result
