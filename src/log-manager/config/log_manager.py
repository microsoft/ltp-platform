# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import copy

class LogManager(object):
    def __init__(self, cluster_conf, service_conf, default_service_conf):
        self.cluster_conf = cluster_conf
        self.service_conf = service_conf or {}
        self.default_service_conf = default_service_conf

    def validation_pre(self):
        for field in ("admin_password", "jwt_secret"):
            value = self.service_conf.get(field)
            if not isinstance(value, str) or not value.strip() or "\x00" in value:
                return False, f"log-manager.{field} must be a non-blank string without NUL characters"
        return True, None

    def run(self):
        result = copy.deepcopy(self.default_service_conf)
        result.update(self.service_conf)
        return result

    def validation_post(self, conf):
        port = conf["log-manager"].get("port")
        if type(port) != int:
            msg = "expect port in log-manager to be int but get %s with type %s" % \
                    (port, type(port))
            return False, msg
        return True, None
