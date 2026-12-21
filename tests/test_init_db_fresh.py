"""B-003: init_db() on a brand-new file, on older schemas, and run twice.

tests/schema_v7.json is the schema a migrated DB has at schema 7 (B-029: the
schema-6 snapshot plus environment_logs.sensor_key, its index and
env_alert_sensor_state.detail; checked against a DB built by d0bf649). A fresh
init_db() must produce exactly that. When SCHEMA_VERSION goes up, regenerate
the snapshot with schema_of() from a migrated temp DB and review the diff.
All data here is made up; every DB lives in a temp dir.
"""
import contextlib
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import ROOT, init_temp_db, query

import mushroom_tracker
# Reuse the mushroom_app that test_quick_entry imported with the scheduler stubbed.
from tests.test_quick_entry import mushroom_app

SNAPSHOT = json.loads((ROOT / "tests" / "schema_v7.json").read_text(encoding="utf-8"))


def schema_of(path):
    """Tables -> PRAGMA table_info rows, indexes -> [table, unique, columns]."""
    tables, indexes = {}, {}
    for (name,) in query(path, "SELECT name FROM sqlite_master WHERE type='table' "
                               "AND name NOT LIKE 'sqlite_%' ORDER BY name"):
        tables[name] = [[r[1], r[2], r[3], r[4], r[5]]
                        for r in query(path, f'PRAGMA table_info("{name}")')]
    for name, tbl in query(path, "SELECT name, tbl_name FROM sqlite_master WHERE type='index' "
                                 "AND name NOT LIKE 'sqlite_%' ORDER BY name"):
        unique = [r[2] for r in query(path, f'PRAGMA index_list("{tbl}")') if r[1] == name][0]
        indexes[name] = [tbl, unique, [r[2] for r in query(path, f'PRAGMA index_info("{name}")')]]
    return {"tables": tables, "indexes": indexes}


def contents(path):
    """Every table's rows plus the stored CREATE statements, for no-op checks."""
    out = {"sql": query(path, "SELECT type, name, sql FROM sqlite_master ORDER BY type, name")}
    for (name,) in query(path, "SELECT name FROM sqlite_master WHERE type='table'"):
        out[name] = query(path, f'SELECT * FROM "{name}" ORDER BY rowid')
    return out


class FreshInitDbTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "fresh.db"
        self.assertNotEqual(self.db.name, "mushroom_data.db")

    def tearDown(self):
        self.tmp.cleanup()

    def run_sql(self, *statements):
        conn = sqlite3.connect(self.db)
        for s in statements:
            conn.execute(s)
        conn.commit()
        conn.close()

    def version(self):
        return query(self.db, "SELECT value FROM _meta WHERE key='schema_version'")[0][0]

    def test_missing_file_builds_full_schema(self):
        self.assertFalse(self.db.exists())
        init_temp_db(self.db, seed_species=True)            # the real seed too
        self.assertEqual(self.version(), "7")
        self.assertEqual(mushroom_tracker.SCHEMA_VERSION, "7")
        self.assertEqual(schema_of(self.db), SNAPSHOT)
        self.assertEqual(query(self.db, "SELECT COUNT(*) FROM roadmap_milestones")[0][0], 20)
        self.assertGreater(query(self.db, "SELECT COUNT(*) FROM species_db")[0][0], 0)
        self.assertGreater(query(self.db, "SELECT COUNT(*) FROM species_db "
                                          "WHERE description IS NOT NULL")[0][0], 0)

    def test_zero_byte_file_builds_full_schema(self):
        self.db.touch()
        init_temp_db(self.db)
        self.assertEqual(self.version(), "7")
        self.assertEqual(schema_of(self.db), SNAPSHOT)

    def test_second_run_is_a_no_op(self):
        init_temp_db(self.db, seed_species=True)
        before = contents(self.db)
        init_temp_db(self.db, seed_species=True)
        self.assertEqual(contents(self.db), before)

    def test_schema_4_db_upgrades_to_7(self):
        init_temp_db(self.db, seed_species=True)
        self.run_sql("INSERT INTO chambers (id, name) VALUES (1, 'Test Tent')",
                     "ALTER TABLE chambers DROP COLUMN retired_at",
                     "DROP TABLE env_alert_sensor_state",
                     "DROP INDEX idx_env_logs_sensor",
                     "ALTER TABLE environment_logs DROP COLUMN sensor_key",
                     "UPDATE _meta SET value='4' WHERE key='schema_version'")
        species = query(self.db, "SELECT * FROM species_db ORDER BY id")
        init_temp_db(self.db, seed_species=True)
        self.assertEqual(self.version(), "7")
        self.assertEqual(schema_of(self.db), SNAPSHOT)
        self.assertEqual(query(self.db, "SELECT id, name, retired_at FROM chambers"),
                         [(1, "Test Tent", None)])
        self.assertEqual(query(self.db, "SELECT * FROM species_db ORDER BY id"), species)

    def test_schema_2_db_upgrades_to_7(self):
        init_temp_db(self.db)
        self.run_sql("DROP TABLE entry_log",
                     "ALTER TABLE batches DROP COLUMN wet_weight_g",
                     "ALTER TABLE batches DROP COLUMN colonization_target_temp_f",
                     "ALTER TABLE batches DROP COLUMN targets_source",
                     "ALTER TABLE chambers DROP COLUMN retired_at",
                     "DROP TABLE env_alert_sensor_state",
                     "DROP INDEX idx_env_logs_sensor",
                     "ALTER TABLE environment_logs DROP COLUMN sensor_key",
                     "UPDATE _meta SET value='2' WHERE key='schema_version'")
        init_temp_db(self.db)
        self.assertEqual(self.version(), "7")
        self.assertEqual(schema_of(self.db), SNAPSHOT)

    def test_db_without_expense_or_species_columns_upgrades(self):
        # The two steps that crashed on a new file also hit an older DB that
        # lacked expense_logs, or had an empty species_db without description.
        init_temp_db(self.db)
        self.run_sql("DROP TABLE expense_logs",
                     "ALTER TABLE species_db DROP COLUMN description")
        init_temp_db(self.db, seed_species=True)
        got = schema_of(self.db)
        self.assertEqual(got["tables"]["expense_logs"], SNAPSHOT["tables"]["expense_logs"])
        # description comes back at the end of species_db, so compare as a set
        self.assertEqual(sorted(got["tables"]["species_db"]), sorted(SNAPSHOT["tables"]["species_db"]))
        self.assertGreater(query(self.db, "SELECT COUNT(*) FROM species_db")[0][0], 0)

    def test_missing_version_is_set_and_higher_version_kept(self):
        init_temp_db(self.db)
        self.run_sql("DELETE FROM _meta WHERE key='schema_version'")
        init_temp_db(self.db)
        self.assertEqual(self.version(), "7")
        self.run_sql("UPDATE _meta SET value='8' WHERE key='schema_version'")
        init_temp_db(self.db)
        self.assertEqual(self.version(), "8")


class FreshDbEntryPointsTest(unittest.TestCase):
    """seed_data.py and the app's first-run redirect to /setup on a new file."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "fresh_sandbox.db"
        self.saved = mushroom_tracker.DB_PATH
        self.addCleanup(setattr, mushroom_tracker, "DB_PATH", self.saved)

    def tearDown(self):
        self.tmp.cleanup()

    def test_seed_data_builds_a_missing_db(self):
        import seed_data
        with mock.patch.object(seed_data, "DB_PATH", self.db), \
             contextlib.redirect_stdout(io.StringIO()):
            seed_data.main()
        self.assertEqual(query(self.db, "SELECT value FROM _meta WHERE key='schema_version'"),
                         [("7",)])
        self.assertEqual(query(self.db, "SELECT COUNT(*) FROM batches")[0][0],
                         len(seed_data.BATCHES))
        self.assertEqual(query(self.db, "SELECT COUNT(*) FROM chambers")[0][0], 1)

    def test_app_redirects_to_setup_then_creates_chamber(self):
        with mock.patch.object(mushroom_app, "DB_PATH_PROD", self.db), \
             mock.patch.object(mushroom_app, "DB_PATH_SANDBOX", self.db):
            mushroom_app.app.config["TESTING"] = True
            client = mushroom_app.app.test_client()
            resp = client.get("/")
            self.assertEqual(resp.status_code, 302)
            self.assertIn("/setup", resp.headers["Location"])
            self.assertEqual(client.get("/setup").status_code, 200)
            resp = client.post("/setup", data={"name": "Test Tent", "location": "Test Room"})
            self.assertEqual(resp.status_code, 302)
            self.assertEqual(client.get("/").status_code, 200)
        self.assertEqual(query(self.db, "SELECT name FROM chambers"), [("Test Tent",)])
        self.assertEqual(schema_of(self.db)["tables"].keys(), SNAPSHOT["tables"].keys())


if __name__ == "__main__":
    unittest.main()
