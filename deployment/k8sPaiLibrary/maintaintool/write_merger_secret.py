# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import base64
import re
import secrets

from kubernetes import client, config
from kubernetes.client.rest import ApiException


NAME = "write-merger-token"


def _read_or_create(api, namespace):
    try:
        return api.read_namespaced_secret(NAME, namespace)
    except ApiException as error:
        if error.status != 404:
            raise
    try:
        return api.create_namespaced_secret(namespace, client.V1Secret(
            metadata=client.V1ObjectMeta(name=NAME),
            type="Opaque",
            string_data={"token": secrets.token_hex(32)},
        ))
    except ApiException as error:
        if error.status != 409:
            raise
    # Both services may start concurrently; reuse the winner.
    return api.read_namespaced_secret(NAME, namespace)


def ensure_secret(api, namespace):
    try:
        secret = _read_or_create(api, namespace)
    except ApiException as error:
        raise RuntimeError(f"Cannot provision {NAME} (HTTP {error.status})") from None

    try:
        token = base64.b64decode((secret.data or {}).get("token", ""), validate=True)
    except (TypeError, ValueError):
        raise ValueError(f"Invalid {NAME} Secret encoding") from None
    if secret.type != "Opaque" or not re.fullmatch(b"[0-9a-f]{64}", token):
        raise ValueError(f"Invalid {NAME} Secret; expected a 32-byte hex token")


if __name__ == "__main__":
    config.load_kube_config()
    _, current = config.list_kube_config_contexts()
    ensure_secret(client.CoreV1Api(), current["context"].get("namespace") or "default")
