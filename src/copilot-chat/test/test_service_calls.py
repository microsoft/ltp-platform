# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import importlib
import sys
from pathlib import Path
from types import ModuleType
from unittest import TestCase
from unittest.mock import Mock, patch


# Avoid the package initializer, which eagerly creates LLM sessions.
utils = ModuleType("copilot_agent.utils")
utils.__path__ = [str(Path(__file__).resolve().parents[1] / "src/copilot_agent/utils")]
with patch.dict(sys.modules, {
    "copilot_agent.utils": utils,
    "copilot_agent.config": Mock(AGENT_MODE_LOCAL=False),
    "copilot_agent.utils.logger": Mock(),
    "azure.kusto.ingest": Mock(),
}):
    auth = importlib.import_module("copilot_agent.utils.authentication")
    kql = importlib.import_module("copilot_agent.utils.kql_executor")


class ServiceCalls(TestCase):
    @patch.object(auth.requests, "get")
    def test_identity_checked_for_each_question(self, get):
        manager = auth.AuthenticationManager()
        manager.restserver_url = "https://rest.example"
        manager.valid_vcs = ["readers"]
        get.side_effect = [
            Mock(status_code=200, **{"json.return_value": {"username": "user"}}),
            Mock(status_code=200, **{"json.return_value": {"username": "user", "virtualCluster": ["readers"]}}),
            Mock(status_code=200, **{"json.return_value": {"username": "another"}}),
            Mock(status_code=401),
        ]
        self.assertTrue(manager.authorize_question("user", "first"))
        self.assertFalse(manager.authorize_question("user", "second"))
        self.assertFalse(manager.authorize_question("user", "third"))
        self.assertEqual([call.args[0].split("/api/v2/")[1] for call in get.call_args_list],
                         ["tokens/check", "users/user", "tokens/check", "tokens/check"])
        self.assertTrue(all(call.kwargs["allow_redirects"] is False for call in get.call_args_list))

    def test_dashboard_normalizes_only_local_qualifiers(self):
        query = ("let src = cluster('{cluster_url}')\n"
                 "    .database('{database_name}')\n"
                 "    .table('NodeActionRecord')\n"
                 "| join cluster ( '{cluster_url}' ) . database( '{database_name}' ) . Events on Id")
        self.assertEqual(kql.localize_dashboard_query(query),
                         "let src = table('NodeActionRecord')\n| join Events on Id")
        self.assertEqual(kql.localize_dashboard_query("cluster('{cluster_url}').database('{database_name}').T"), "T")
        for other in ("cluster('other').database('{database_name}').T",
                      "cluster('{cluster_url}').database('other').T",
                      "cluster('other').database('other').T"):
            self.assertEqual(kql.localize_dashboard_query(other), other)

    @patch.object(kql, "KustoConnectionStringBuilder")
    @patch.object(kql, "KustoClient")
    def test_dashboard_uses_readonly_query_endpoint(self, client, builder):
        executor = kql.KustoExecutor("https://cluster.example", "db", "")
        executor.execute_query("Table | count", dashboard=True)
        client.return_value.execute.assert_not_called()
        properties = client.return_value.execute_query.call_args.args[2]
        for option in ("request_readonly", "request_remote_entities_disabled",
                       "request_external_data_disabled", "request_external_table_disabled",
                       "request_sandboxed_execution_disabled"):
            self.assertTrue(properties.get_option(option, False))
        client.return_value.execute_query.side_effect = kql.KustoServiceError("private detail")
        self.assertEqual(executor.execute_return_data("Table | count", dashboard=True),
                         ({"result": "Dashboard query failed"}, -4))
        client.return_value.execute.assert_not_called()
