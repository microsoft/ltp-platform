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


import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import yaml
import logging
import logging.config

from ...clusterObjectModel import cluster_object_model


package_directory_com = os.path.dirname(os.path.abspath(__file__))


class TestClusterObjectModel(unittest.TestCase):

    def setUp(self):

        try:

            os.chdir(package_directory_com)

        except:

            pass

        configuration_path = "data/test_logging.yaml"

        if os.path.exists(configuration_path):
            with open(configuration_path, 'rt') as f:
                logging_configuration = yaml.safe_load(f.read())

            logging.config.dictConfig(logging_configuration)

            logging.getLogger()



    def test_service_cluster_type_defaults_only_when_missing(self):
        with TemporaryDirectory() as directory:
            Path(directory, "layout.yaml").write_text("machine-list: []\n")
            path = Path(directory, "services-configuration.yaml")
            model = cluster_object_model.cluster_object_model(directory)
            for cluster, expected in [({}, "k8s"), ({"cluster": {}}, "k8s"),
                                      ({"cluster": {"common": {"cluster-id": "test"}}}, "k8s"),
                                      ({"cluster": {"common": {"cluster-type": "explicit"}}}, "explicit")]:
                settings = {**cluster, "rest-server": {"server-port": 9186}}
                path.write_text(yaml.safe_dump(settings))
                with self.subTest(cluster=cluster), patch.object(model, "get_service_model_list", return_value=["cluster"]), \
                        patch.object(model, "load_config", side_effect=lambda parsers: parsers):
                    parser = model.service_config()["cluster"]
                    self.assertEqual(parser.service_configuration["common"]["cluster-type"], expected)
                    self.assertEqual(yaml.safe_load(path.read_text()), settings)

    def test_cluster_object_model_cfg_no_overwrite(self):

        no_overwrite_path = "data/configuration-none-overwrite/"
        com_handler = cluster_object_model.cluster_object_model(no_overwrite_path)
        com_handler.kubernetes_config()



    def test_cluster_object_model_cfg_overwrite(self):

        overwrite_path = "data/configuration-overwrite/"
        com_handler = cluster_object_model.cluster_object_model(overwrite_path)
        com_handler.kubernetes_config()


    def test_cluster_object_model_cfg_duplicate_hostname(self):

        duplicate_hostname_path = "data/configuration-duplicate-hostname/"
        com_handler = cluster_object_model.cluster_object_model(duplicate_hostname_path)
        with self.assertRaises(SystemExit) as cm:
            com_handler.kubernetes_config()
        self.assertEqual(cm.exception.code, 1)
