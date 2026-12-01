# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import copy
import re

import yaml


class KeyvaultSync:
    def __init__(self, cluster_conf, service_conf, default_service_conf):
        self.service_conf = dict(default_service_conf, **service_conf)
        self.allowed_fields = set(default_service_conf)

    def validation_pre(self):
        config = self.service_conf
        if set(config) - self.allowed_fields:
            return False, "Unsupported keyvault-sync fields; supply references, not credentials"
        if not isinstance(config.get('configured'), bool):
            return False, "keyvault-sync->configured must be a boolean"
        if not config['configured']:
            return True, None
        guid = r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}'
        for field in ('tenant-id', 'managed-identity-client-id'):
            if not isinstance(config.get(field), str) or not re.fullmatch(guid, config[field]):
                return False, 'keyvault-sync->' + field + ' must be a GUID'
        if not isinstance(config.get('vault-url'), str) or not re.fullmatch(
                r'https://[a-zA-Z][a-zA-Z0-9-]{1,22}[a-zA-Z0-9]\.vault\.azure\.net/?', config['vault-url']):
            return False, "vault-url must be an Azure Key Vault HTTPS URL"
        if config.get('eso-version') != '2.15.0':
            return False, "eso-version must match the bundled CRDs (2.15.0)"
        timeout = config.get('sync-timeout-seconds')
        if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout <= 0:
            return False, "sync-timeout-seconds must be a positive integer"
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
                if not isinstance(remote, str) or not re.fullmatch(r'[a-zA-Z0-9-]{1,127}', remote):
                    return False, "Invalid Key Vault Secret name"
        return True, None

    def validation_post(self, conf):
        if self.service_conf['configured']:
            common = conf['cluster']['common']
            if common.get('cluster-type') != 'k8s' or common.get('k8s-rbac') != 'true':
                return False, "keyvault-sync requires Kubernetes with RBAC enabled"
        return True, None

    def run(self):
        result = copy.deepcopy(self.service_conf)
        objects = []
        if result['configured']:
            store_name = 'service-secret-store'
            objects.append({
                'apiVersion': 'external-secrets.io/v1', 'kind': 'SecretStore',
                'metadata': {'name': store_name, 'namespace': 'default'},
                'spec': {'controller': 'service-secrets', 'provider': {'azurekv': {
                    'authType': 'WorkloadIdentity', 'tenantId': result['tenant-id'],
                    'vaultUrl': result['vault-url']}}},
            })
            for name, fields in result['secrets'].items():
                objects.append({
                    'apiVersion': 'external-secrets.io/v1', 'kind': 'ExternalSecret',
                    'metadata': {'name': name, 'namespace': 'default'},
                    'spec': {'refreshInterval': '5m',
                             'secretStoreRef': {'name': store_name, 'kind': 'SecretStore'},
                             'target': {'name': name, 'creationPolicy': 'Owner', 'deletionPolicy': 'Retain'},
                             'data': [{'secretKey': key, 'remoteRef': {'key': reference['secret-name']}}
                                      for key, reference in fields.items()]},
                })
        result['secret-manifest'] = yaml.safe_dump_all(objects, sort_keys=False)
        return result
