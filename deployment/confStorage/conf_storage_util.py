# Copyright (c) Microsoft Corporation
# All rights reserved.
#
# MIT License
#
# Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
# documentation files (the "Software"), to deal in the Software without restriction, including without limitation
# the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
# to permit persons to whom the Software is furnished to do so, subject to the following conditions:
# The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED *AS IS*, WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING
# BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
# NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM,
# DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.




import base64
import os
import sys
import errno
import logging
import logging.config
import yaml

import kubernetes.client
from kubernetes.client.rest import ApiException
from kubernetes import client, config, watch

from ..paiLibrary.common import kubernetes_handler


logger = logging.getLogger(__name__)


def get_subdirectory_list(path):

    return next(os.walk(path))[1]


def create_path(path):

    if not os.path.exists("{0}".format(path)):
        try:
            os.makedirs(path)

        except OSError as exc:
            if exc.errno == errno.EEXIST and os.path.isdir(path):
                logger.warning("Failed to create path {0}, due to that the path exists.".format(path))
            else:
                sys.exit(1)


def read_file_from_path(file_path):
    with open(file_path, "r") as fin:
        file_data = fin.read()
    return file_data


def load_yaml_config(config_path):

    with open(config_path, "r") as f:
        cluster_data = yaml.load(f, yaml.SafeLoader)

    return cluster_data


def write_generated_file(generated_file, file_path):
    fd = os.open(file_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as fout:
        os.fchmod(fd, 0o600)
        fout.write(generated_file)


def get_cluster_id(PAI_KUBE_CONFIG_DEFAULT_LOCATION):

    resp = kubernetes_handler.get_configmap(PAI_KUBE_CONFIG_DEFAULT_LOCATION, "pai-cluster-id")
    if resp is None:
        return None

    # return a string
    return resp["data"]["cluster-id"]


def update_cluster_id(PAI_KUBE_CONFIG_DEFAULT_LOCATION, cluster_id):

    data_dict = dict()
    data_dict["cluster-id"] = cluster_id
    kubernetes_handler.update_configmap(PAI_KUBE_CONFIG_DEFAULT_LOCATION, "pai-cluster-id", data_dict)


CONFIG_NAME = "pai-configuration"
PROJECTION = "openpai.org/layout-projection"


def _read(read_resource, kind):
    try:
        return read_resource(CONFIG_NAME, "default")
    except ApiException as error:
        if error.status == 404:
            return None
        raise RuntimeError(f"Cannot read {CONFIG_NAME} {kind} (HTTP {error.status})") from None


def _configuration(secret, configmap):
    if secret is not None:
        if secret.type != "Opaque":
            raise ValueError("Unexpected pai-configuration Secret type")
        try:
            files = {key: base64.b64decode(value, validate=True).decode("utf-8")
                     for key, value in (secret.data or {}).items()}
        except (ValueError, TypeError):
            raise ValueError("Invalid pai-configuration Secret encoding") from None
    elif configmap is not None:
        if PROJECTION in (configmap.metadata.annotations or {}):
            raise RuntimeError("Missing pai-configuration Secret; restore it before continuing")
        files = configmap.data or {}
    else:
        return None
    if not files.get("layout.yaml") or not files.get("services-configuration.yaml"):
        raise ValueError("Incomplete pai-configuration: layout.yaml and services-configuration.yaml required")
    return {key: value for key, value in files.items() if not key.endswith(".old")}


def get_configuration(kubeconfig):
    api = kubernetes_handler.get_kubernetes_corev1api(kubeconfig)
    secret = _read(api.read_namespaced_secret, "Secret")
    legacy = _read(api.read_namespaced_config_map, "ConfigMap") if secret is None else None
    return _configuration(secret, legacy)


def _public_layout(text):
    try:
        layout = yaml.safe_load(text)
    except yaml.YAMLError:
        raise ValueError("Cannot parse layout.yaml for the public projection") from None
    if not isinstance(layout, dict) or not isinstance(layout.get("machine-list"), list):
        raise ValueError("layout.yaml requires machine-list")

    def fields(record, names):
        if not isinstance(record, dict):
            raise ValueError("Expected a layout mapping")
        selected = {name: record[name] for name in names if name in record}
        if any(type(value) not in (str, int) for value in selected.values()):
            raise ValueError("Expected scalar layout fields")
        return selected

    machines = [fields(machine, ("nodename", "hostip", "machine-type"))
                for machine in layout["machine-list"]]
    skus = {}
    source = layout.get("machine-sku", {})
    if not isinstance(source, dict):
        raise ValueError("Expected a machine-sku mapping")
    for name, sku in source.items():
        if not isinstance(sku, dict):
            raise ValueError("Expected a machine-sku entry")
        if sku.get("computing-device"):
            skus[name] = {"computing-device": fields(sku["computing-device"], ("type", "count"))}
    return yaml.safe_dump({"machine-list": machines, "machine-sku": skus})


def update_configuration(kubeconfig, changes):
    api = kubernetes_handler.get_kubernetes_corev1api(kubeconfig)
    secret = _read(api.read_namespaced_secret, "Secret")
    configmap = _read(api.read_namespaced_config_map, "ConfigMap")
    # Service and layout-only pushes must preserve files outside the push list.
    files = _configuration(secret, configmap) or {}
    files.update(changes)
    if not files.get("services-configuration.yaml") or not files.get("layout.yaml"):
        raise ValueError("Full configuration requires services-configuration.yaml and layout.yaml")
    if any(name.endswith(".old") for name in files):
        raise ValueError("Configuration backups must not be uploaded")
    projection = _public_layout(files["layout.yaml"])
    if sum(len(value.encode("utf-8")) for value in files.values()) > 1024 * 1024:
        raise ValueError("Configuration exceeds the Kubernetes Secret limit of 1 MiB")
    private = client.V1Secret(
        metadata=client.V1ObjectMeta(name=CONFIG_NAME, resource_version=secret.metadata.resource_version if secret else None),
        type="Opaque", data={key: base64.b64encode(value.encode("utf-8")).decode("ascii")
                             for key, value in files.items()})
    public = client.V1ConfigMap(
        metadata=client.V1ObjectMeta(name=CONFIG_NAME, annotations={PROJECTION: "v1"},
                                     resource_version=configmap.metadata.resource_version if configmap else None),
        data={"layout.yaml": projection})
    try:
        if secret is None:
            api.create_namespaced_secret("default", private)
        else:
            api.replace_namespaced_secret(CONFIG_NAME, "default", private)
    except ApiException as error:
        raise RuntimeError(f"Cannot save pai-configuration Secret (HTTP {error.status}); ConfigMap unchanged") from None
    # Keep the legacy copy until the full Secret has been persisted.
    try:
        if configmap is None:
            api.create_namespaced_config_map("default", public)
        else:
            api.replace_namespaced_config_map(CONFIG_NAME, "default", public)
    except ApiException as error:
        raise RuntimeError(f"Secret saved but ConfigMap projection failed (HTTP {error.status}); "
                           "old plaintext may remain; fix access or conflicts and retry the push") from None
