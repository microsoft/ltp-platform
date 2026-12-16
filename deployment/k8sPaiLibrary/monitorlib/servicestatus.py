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

import yaml
import os
import sys
from kubernetes import client, config
from kubernetes.client.rest import ApiException


# To check a service ready or not.
# Note that service name should be same as the app-name in
#     labels:
#        app: app-name
def is_service_ready(servicename):

    label_selector_str = "app={0}".format(servicename)

    config.load_kube_config()
    v1 = client.CoreV1Api()

    try:
        pod_list = v1.list_namespaced_pod(
            namespace="ltp",
            label_selector=label_selector_str, watch=False)
    except ApiException as e:
        print("Exception when calling CoreV1Api->list_namespaced_pod: %s\n" % e)
        sys.exit(1)

    if len(pod_list.items) == 0:
        return False

    for pod in pod_list.items:
        if pod.status.container_statuses is None:
            return False
        for container in pod.status.container_statuses:
            if container.ready != True:
                return False

    return True


# To check a service ready or not.
# Note that service name should be same as the app-name in
#     labels:
#        key : value
def pod_is_ready_or_not(label_key, label_value):

    label_selector_str = "{0}={1}".format(label_key, label_value)

    config.load_kube_config()
    v1 = client.CoreV1Api()

    try:
        pod_list = v1.list_namespaced_pod(
            namespace="ltp",
            label_selector=label_selector_str, watch=False)
    except ApiException as e:
        print("Exception when calling CoreV1Api->list_namespaced_pod: %s\n" % e)
        return False

    if len(pod_list.items) == 0:
        return False

    for pod in pod_list.items:
        if pod.status.container_statuses is None:
            return False
        for container in pod.status.container_statuses:
            if not container.ready:
                # Check if the container get failed
                container_state = container.state
                if container_state and container_state.waiting and container_state.waiting.message:
                    # there would be an error
                    print("{pod.metadata.name}: Container {container.name} might fail"
                          f"due to {container_state.waiting.reason}.\n"
                          f"Error message: {container_state.waiting.message}")
                if container_state and container_state.terminated and container_state.terminated.message:
                    # there would be an error
                    print(f"{pod.metadata.name}: Container {container.name} might fail"
                          f"due to {container_state.terminated.reason}.\n"
                        f"Error message: {container_state.terminated.message}")
                return False

    return True
