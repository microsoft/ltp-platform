# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import copy

class ModelProxy(object):
    def __init__(self, cluster_conf, service_conf, default_service_conf):
        self.cluster_conf = cluster_conf
        self.service_conf = service_conf
        self.default_service_conf = default_service_conf

    def get_master_ip(self):
        for host_conf in self.cluster_conf["machine-list"]:
            if "pai-master" in host_conf and host_conf["pai-master"] == "true":
                return host_conf["hostip"]

    def validation_pre(self):
        return True, None

    def run(self):
        result = copy.deepcopy(self.default_service_conf)
        result.update(self.service_conf)
        result["host"] = self.get_master_ip()
        result["url"] = "http://{0}:{1}".format(self.get_master_ip(), result["port"])
        return result

    def validation_post(self, conf):
        settings = conf["model-proxy"]
        for key in ("concurrency", "max-concurrency", "max-request-bytes", "max-discovery-response-bytes"):
            if key not in settings:
                continue
            upper = 2**63 - 2 if key == "max-discovery-response-bytes" else 2**63 - 1
            if type(settings[key]) is not int or not 0 < settings[key] <= upper:
                return False, f"model-proxy.{key} must be an integer between 1 and {upper}"
        if settings.get("concurrency", 10) > settings.get("max-concurrency", 256):
            return False, "model-proxy.concurrency must not exceed model-proxy.max-concurrency"
        port = settings.get("port")
        if type(port) != int:
            msg = "expect port in model-proxy to be int but get %s with type %s" % \
                    (port, type(port))
            return False, msg
        return True, None
