import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

from tests.helpers import ROOT, init_temp_db, query
import apply_changeset as ac

HEADER = {"id": "test-cs", "approval": "A-9999", "author": "test",
          "created": "2026-01-01", "description": "made-up test change set"}


class ApplyChangesetTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.db, self.backups = d / "t.db", d / "backups"
        init_temp_db(self.db)  # fresh DB: 20 seeded milestones, roadmap_seeded=1
        self.out = []

    def tearDown(self):
        self.tmp.cleanup()

    def cs(self, ops, **over):
        data = dict(HEADER, ops=ops, **over)
        path = Path(self.tmp.name) / "cs.yaml"
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
        return path

    def run_cs(self, ops, dry_run=False, **over):
        return ac.run(self.cs(ops, **over), self.db, dry_run=dry_run,
                      backup_dir=self.backups, out=self.out.append)

    def milestones(self):
        return query(self.db, "SELECT COUNT(*) FROM roadmap_milestones")[0][0]

    def snapshot(self):
        return self.db.read_bytes()

    def test_dry_run_writes_nothing(self):
        before = self.snapshot()
        rc = self.run_cs([{"op": "delete", "table": "roadmap_milestones",
                           "all": True, "expect_rows": 20}], dry_run=True)
        self.assertEqual(rc, 0)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(self.backups.exists())
        self.assertIn("would touch 20", self.out[0])

    def test_dry_run_reports_mismatch(self):
        rc = self.run_cs([{"op": "delete", "table": "roadmap_milestones",
                           "all": True, "expect_rows": 21}], dry_run=True)
        self.assertEqual(rc, 1)
        self.assertEqual(self.milestones(), 20)

    def test_delete_with_right_count_commits(self):
        rc = self.run_cs([{"op": "delete", "table": "roadmap_milestones",
                           "where": {"phase": 1}, "expect_rows": 4}])
        self.assertEqual(rc, 0)
        self.assertEqual(self.milestones(), 16)
        log = (self.backups / "changeset.log").read_text(encoding="utf-8")
        self.assertIn("test-cs\tA-9999\tapplied", log)

    def test_mismatch_in_op2_rolls_back_op1(self):
        rc = self.run_cs([
            {"op": "delete", "table": "roadmap_milestones", "all": True, "expect_rows": 20},
            {"op": "update", "table": "_meta", "where": {"key": "nope"},
             "values": {"value": "x"}, "expect_rows": 1},
        ])
        self.assertEqual(rc, 1)
        self.assertEqual(self.milestones(), 20)
        self.assertTrue(any("rolled back" in line for line in self.out))

    def test_sql_error_rolls_back(self):
        # op 2 violates the _meta primary key
        rc = self.run_cs([
            {"op": "delete", "table": "roadmap_milestones", "all": True, "expect_rows": 20},
            {"op": "insert", "table": "_meta",
             "values": {"key": "roadmap_seeded", "value": "1"}, "expect_rows": 1},
        ])
        self.assertEqual(rc, 1)
        self.assertEqual(self.milestones(), 20)

    def test_update_and_insert(self):
        rc = self.run_cs([
            {"op": "update", "table": "roadmap_milestones", "where": {"id": 1},
             "values": {"notes": "made-up note"}, "expect_rows": 1},
            {"op": "insert", "table": "_meta", "values": {"key": "k", "value": "v"},
             "expect_rows": 1},
        ])
        self.assertEqual(rc, 0)
        self.assertEqual(query(self.db, "SELECT notes FROM roadmap_milestones WHERE id=1")[0][0],
                         "made-up note")
        self.assertEqual(query(self.db, "SELECT value FROM _meta WHERE key='k'")[0][0], "v")

    def test_upsert_inserts_then_updates(self):
        for value in ("a", "b"):
            rc = self.run_cs([{"op": "upsert", "table": "_meta",
                               "values": {"key": "k", "value": value}, "expect_rows": 1}])
            self.assertEqual(rc, 0)
        self.assertEqual(query(self.db, "SELECT value FROM _meta WHERE key='k'"), [("b",)])

    def test_upsert_needs_primary_key(self):
        with self.assertRaisesRegex(ac.ChangesetError, "primary key"):
            self.run_cs([{"op": "upsert", "table": "_meta", "values": {"value": "x"},
                          "expect_rows": 1}])

    def test_example_changeset(self):
        conn = sqlite3.connect(self.db)
        conn.execute("DELETE FROM _meta WHERE key='roadmap_seeded'")  # pre-flag DB shape
        conn.execute("INSERT INTO roadmap_milestones (phase, phase_label, title, target_date, "
                     "gate_type) VALUES (9,'x','made-up','2026-01-01','manual')")
        conn.commit()
        conn.close()
        example = ROOT / "tools" / "changeset.example.yaml"
        rc = ac.run(example, self.db, backup_dir=self.backups, out=self.out.append)
        self.assertEqual(rc, 0, self.out)
        self.assertEqual(self.milestones(), 0)
        self.assertEqual(query(self.db, "SELECT value FROM _meta WHERE key='roadmap_seeded'"),
                         [("1",)])
        # and init_db() no longer brings the milestones back
        init_temp_db(self.db)
        self.assertEqual(self.milestones(), 0)

    def test_backup_created_and_passes_integrity(self):
        rc = self.run_cs([{"op": "delete", "table": "roadmap_milestones",
                           "all": True, "expect_rows": 20}])
        self.assertEqual(rc, 0)
        files = list(self.backups.glob("mushroom_data-*-pre-test-cs.db"))
        self.assertEqual(len(files), 1)
        b = files[0]
        self.assertEqual(query(b, "PRAGMA integrity_check"), [("ok",)])
        self.assertEqual(query(b, "PRAGMA journal_mode"), [("delete",)])
        self.assertEqual(query(b, "SELECT COUNT(*) FROM roadmap_milestones"), [(20,)])
        self.assertEqual(self.milestones(), 0)

    def test_backup_dir_from_env(self):
        with mock.patch.dict(os.environ, {"MUSHROOM_OPS_DIR": self.tmp.name}):
            rc = ac.run(self.cs([{"op": "delete", "table": "roadmap_milestones",
                                  "where": {"id": 1}, "expect_rows": 1}]),
                        self.db, out=self.out.append)
        self.assertEqual(rc, 0)
        self.assertEqual(len(list(self.backups.glob("*.db"))), 1)

    def test_real_run_without_backup_dir_refused(self):
        env = {k: v for k, v in os.environ.items() if k != "MUSHROOM_OPS_DIR"}
        with mock.patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(ac.ChangesetError, "MUSHROOM_OPS_DIR"):
                ac.run(self.cs([{"op": "delete", "table": "roadmap_milestones",
                                 "where": {"id": 1}, "expect_rows": 1}]),
                       self.db, out=self.out.append)
        self.assertEqual(self.milestones(), 20)

    def assert_refused(self, pattern, ops, **over):
        before = self.snapshot()
        with self.assertRaisesRegex(ac.ChangesetError, pattern):
            self.run_cs(ops, **over)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(self.backups.exists())

    def test_unknown_table_rejected(self):
        self.assert_refused("unknown table", [{"op": "delete", "table": "nope",
                                               "all": True, "expect_rows": 0}])

    def test_unknown_column_rejected(self):
        self.assert_refused("unknown column", [{"op": "delete", "table": "roadmap_milestones",
                                                "where": {"id; DROP TABLE x": 1},
                                                "expect_rows": 0}])
        self.assert_refused("unknown column", [{"op": "update", "table": "_meta",
                                                "where": {"key": "a"}, "values": {"bogus": 1},
                                                "expect_rows": 0}])

    def test_missing_approval_rejected(self):
        ops = [{"op": "delete", "table": "roadmap_milestones", "all": True, "expect_rows": 20}]
        self.assert_refused("approval", ops, approval=None)
        self.assert_refused("approval", ops, approval="yes")

    def test_raw_or_unknown_op_rejected(self):
        self.assert_refused("unknown op", [{"op": "sql", "table": "_meta",
                                            "sql": "DELETE FROM _meta", "expect_rows": 0}])
        self.assert_refused("unknown key", [{"op": "delete", "table": "_meta", "all": True,
                                             "sql": "DROP TABLE _meta", "expect_rows": 0}])

    def test_other_bad_ops_rejected(self):
        self.assert_refused("expect_rows", [{"op": "delete", "table": "_meta", "all": True}])
        self.assert_refused("where", [{"op": "delete", "table": "_meta", "expect_rows": 0}])
        self.assert_refused("all is only allowed", [{"op": "update", "table": "_meta", "all": True,
                                                     "values": {"value": "x"}, "expect_rows": 0}])
        self.assert_refused("scalar", [{"op": "insert", "table": "_meta",
                                        "values": {"key": ["a"], "value": "x"}, "expect_rows": 1}])

    def test_schema_mismatch_refused(self):
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE _meta SET value='1' WHERE key='schema_version'")
        conn.commit()
        conn.close()
        self.assert_refused("schema mismatch", [{"op": "delete", "table": "_meta",
                                                 "where": {"key": "x"}, "expect_rows": 0}])

    def test_cli_exit_codes(self):
        cs = self.cs([{"op": "delete", "table": "nope", "all": True, "expect_rows": 0}])
        with mock.patch("sys.stderr"):
            self.assertEqual(ac.main([str(cs), "--db", str(self.db), "--dry-run"]), 2)


if __name__ == "__main__":
    unittest.main()
