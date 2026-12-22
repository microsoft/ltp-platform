# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import base64
import secrets
import unittest
from unittest.mock import Mock

from kubernetes import client
from kubernetes.client.rest import ApiException

from deployment.k8sPaiLibrary.maintaintool.write_merger_secret import NAME, ensure_secret


def stored(value):
    return client.V1Secret(type="Opaque", data={"token": base64.b64encode(value.encode()).decode()})


class WriteMergerSecretTest(unittest.TestCase):
    def setUp(self):
        self.api = Mock(spec=client.CoreV1Api)

    def test_first_start_and_independent_restart(self):
        self.api.read_namespaced_secret.side_effect = ApiException(status=404)

        def create(namespace, secret):
            self.assertEqual(namespace, "default")
            self.assertEqual(secret.metadata.name, NAME)
            self.assertIsNone(secret.metadata.owner_references)
            token = secret.string_data["token"]
            self.assertEqual(len(bytes.fromhex(token)), 32)
            self.api.read_namespaced_secret.side_effect = None
            self.api.read_namespaced_secret.return_value = stored(token)
            return stored(token)

        self.api.create_namespaced_secret.side_effect = create
        ensure_secret(self.api, "default")
        ensure_secret(self.api, "default")
        self.api.create_namespaced_secret.assert_called_once()
        self.api.replace_namespaced_secret.assert_not_called()

    def test_concurrent_start_reads_the_winning_secret(self):
        self.api.read_namespaced_secret.side_effect = [ApiException(status=404), stored(secrets.token_hex(32))]
        self.api.create_namespaced_secret.side_effect = ApiException(status=409)
        ensure_secret(self.api, "default")
        self.assertEqual(self.api.read_namespaced_secret.call_count, 2)

    def test_invalid_or_inaccessible_secret_is_not_replaced(self):
        for secret in (stored(""), stored("invalid"), client.V1Secret(type="Opaque", data={"token": "!"})):
            self.api.read_namespaced_secret.return_value = secret
            with self.assertRaises(ValueError):
                ensure_secret(self.api, "default")
        self.api.read_namespaced_secret.side_effect = ApiException(status=403, reason="private")
        with self.assertRaisesRegex(RuntimeError, "403") as error:
            ensure_secret(self.api, "default")
        self.assertNotIn("private", str(error.exception))
        self.api.create_namespaced_secret.assert_not_called()
        self.api.replace_namespaced_secret.assert_not_called()
