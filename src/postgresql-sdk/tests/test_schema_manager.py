# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import io
import os
import runpy
import sys
from contextlib import redirect_stderr
from pathlib import Path
from unittest import TestCase
from unittest.mock import MagicMock, patch
from urllib.parse import quote

from alembic.config import Config
from sqlalchemy.engine import make_url

from src import schema_manager


class AlembicUrlTests(TestCase):
    def setUp(self):
        self.password = "sample!%:@/value"
        self.uri = f"postgresql://user:{quote(self.password, safe='')}@example.invalid/db"
        env = patch.dict(os.environ, POSTGRES_CONNECTION_STR=self.uri)
        env.start()
        self.addCleanup(env.stop)
        with patch.object(schema_manager, "create_engine") as engine:
            self.manager = schema_manager.SchemaManager()
            engine.assert_called_once_with(self.uri, pool_pre_ping=True)

    def test_migration_and_revision_paths_preserve_encoded_uri(self):
        with patch.object(schema_manager, "command") as command, \
                patch("alembic.script.ScriptDirectory.from_config") as scripts, \
                patch("alembic.runtime.migration.MigrationContext.configure"):
            self.assertTrue(self.manager.stamp_head())
            self.assertTrue(self.manager.upgrade())
            self.assertTrue(self.manager.downgrade("base"))
            self.assertTrue(self.manager.generate_migration("test"))
            self.assertIsNotNone(self.manager.get_current_revision())
            self.manager.get_migration_history()
            self.assertEqual(scripts.call_count, 2)
            for operation in (command.stamp, command.upgrade, command.downgrade, command.revision, scripts):
                for call in operation.call_args_list:
                    config = call.args[0]
                    self.assertEqual(config.get_main_option("sqlalchemy.url"), self.uri)
                    self.assertEqual(config.get_section("alembic")["sqlalchemy.url"], self.uri)

    def test_environment_override_round_trips_offline(self):
        context = MagicMock()
        context.config = Config()
        context.config.set_main_option("sqlalchemy.url", "sqlite://")
        context.is_offline_mode.return_value = True
        with patch("alembic.context", context), patch.object(sys, "path", sys.path.copy()):
            runpy.run_path(str(Path(schema_manager.__file__).parent / "alembic/env.py"))
        url = context.configure.call_args.kwargs["url"]
        self.assertEqual(url, self.uri)
        self.assertEqual(make_url(url).password, self.password)

    def test_failed_migrations_do_not_log_the_uri_or_report_success(self):
        errors = io.StringIO()
        with patch.object(schema_manager, "DatabaseManager"), \
                patch.object(schema_manager, "command") as command, \
                redirect_stderr(errors), self.assertLogs(schema_manager.logger, "ERROR") as logs:
            command.stamp.side_effect = ValueError(self.uri)
            command.upgrade.side_effect = ValueError(self.uri)
            self.assertFalse(self.manager.init_schema())
            self.assertFalse(self.manager.upgrade())
        output = errors.getvalue() + "\n".join(logs.output)
        self.assertIn("ValueError", output)
        self.assertNotIn("sample", output)
