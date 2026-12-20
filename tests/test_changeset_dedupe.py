"""dedupe op of tools/apply_changeset.py, on temp DBs with made-up readings."""
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

import yaml

from tests.helpers import init_temp_db, query
import apply_changeset as ac

HEADER = {"id": "test-dedupe", "approval": "A-9999", "author": "test",
          "created": "2026-01-01", "description": "made-up dedupe test"}
COLS = ("chamber_id", "batch_id", "logged_at", "phase", "temp_f", "humidity_rh",
        "co2_ppm", "fae_fan_cycles_day", "light_hours", "misting_count", "notes")
BASE = dict(chamber_id=None, batch_id=None, logged_at="2026-01-01 08:00:00",
            phase="fruiting", temp_f=65.0, humidity_rh=90.0, co2_ppm=800.0,
            fae_fan_cycles_day=None, light_hours=None, misting_count=None, notes=None)


def op(**over):
    d = {"op": "dedupe", "table": "environment_logs", "key": "id", "expect_rows": 0}
    d.update(over)
    return d


class DedupeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.db, self.backups = d / "t.db", d / "backups"
        init_temp_db(self.db)
        self.out = []

    def tearDown(self):
        self.tmp.cleanup()

    def add(self, n=1, **over):
        """Insert n identical rows; return their ids."""
        row = dict(BASE, **over)
        conn = sqlite3.connect(self.db)
        ids = []
        for _ in range(n):
            cur = conn.execute(
                f"INSERT INTO environment_logs ({', '.join(COLS)}) "
                f"VALUES ({', '.join('?' * len(COLS))})", [row[c] for c in COLS])
            ids.append(cur.lastrowid)
        conn.commit()
        conn.close()
        return ids

    def ids(self):
        return [r[0] for r in query(self.db, "SELECT id FROM environment_logs ORDER BY id")]

    def run_cs(self, ops, dry_run=False):
        path = Path(self.tmp.name) / "cs.yaml"
        path.write_text(yaml.safe_dump(dict(HEADER, ops=ops)), encoding="utf-8")
        return ac.run(path, self.db, dry_run=dry_run, backup_dir=self.backups,
                      out=self.out.append)

    def test_exact_copies_removed_lowest_id_kept(self):
        a = self.add(2)
        b = self.add(2, logged_at="2026-01-01 08:05:00")
        self.assertEqual(self.run_cs([op(expect_rows=2)]), 0, self.out)
        self.assertEqual(self.ids(), [a[0], b[0]])

    def test_three_and_four_copies_leave_one(self):
        a = self.add(3)
        b = self.add(4, chamber_id=2)
        self.assertEqual(self.run_cs([op(expect_rows=5)]), 0, self.out)
        self.assertEqual(self.ids(), [a[0], b[0]])

    def test_interleaved_copies_keep_lowest(self):
        x1 = self.add(1)[0]
        y1 = self.add(1, temp_f=70.0)[0]
        self.add(1)
        self.add(1, temp_f=70.0)
        self.assertEqual(self.run_cs([op(expect_rows=2)]), 0, self.out)
        self.assertEqual(self.ids(), [x1, y1])

    def test_rows_differing_in_one_column_kept(self):
        keep = []
        keep += self.add(1)
        keep += self.add(1, humidity_rh=91.0)          # one reading differs
        keep += self.add(1, chamber_id=1)              # NULL vs value
        keep += self.add(1, notes="made-up")           # NULL vs text
        keep += self.add(1, notes="Made-up")           # case differs
        keep += self.add(1, logged_at="2026-01-01 08:00:01")
        self.assertEqual(self.run_cs([op(expect_rows=0)]), 0, self.out)
        self.assertEqual(self.ids(), keep)

    def test_null_matches_null(self):
        # every nullable column NULL in both rows: still copies
        ids = self.add(2, chamber_id=None, temp_f=None, humidity_rh=None, co2_ppm=None,
                       phase=None, logged_at=None)
        self.assertEqual(self.run_cs([op(expect_rows=1)]), 0, self.out)
        self.assertEqual(self.ids(), ids[:1])

    def test_same_slot_different_readings_untouched(self):
        # same chamber/time, different sensor readings: not copies
        a = self.add(1, temp_f=64.0, humidity_rh=88.0)
        b = self.add(1, temp_f=66.5, humidity_rh=92.0)
        self.add(2, temp_f=66.5, humidity_rh=92.0)    # copies of b
        self.assertEqual(self.run_cs([op(expect_rows=2)]), 0, self.out)
        self.assertEqual(self.ids(), a + b)

    def test_where_limits_scope(self):
        a = self.add(3, chamber_id=1)
        b = self.add(3, chamber_id=2)
        self.assertEqual(self.run_cs([op(where={"chamber_id": 1}, expect_rows=2)]), 0, self.out)
        self.assertEqual(self.ids(), a[:1] + b)

    def test_where_null_scope(self):
        a = self.add(2, chamber_id=None)
        b = self.add(2, chamber_id=3)
        self.assertEqual(self.run_cs([op(where={"chamber_id": None}, expect_rows=1)]), 0,
                         self.out)
        self.assertEqual(self.ids(), a[:1] + b)

    def test_expect_rows_mismatch_rolls_back(self):
        self.add(3)
        before = self.ids()
        rc = self.run_cs([
            {"op": "delete", "table": "roadmap_milestones", "all": True, "expect_rows": 20},
            op(expect_rows=1),
        ])
        self.assertEqual(rc, 1)
        self.assertEqual(self.ids(), before)
        self.assertEqual(query(self.db, "SELECT COUNT(*) FROM roadmap_milestones"), [(20,)])
        self.assertTrue(any("touched 2, expected 1" in line for line in self.out))

    def test_dry_run_writes_nothing(self):
        self.add(3)
        before = self.db.read_bytes()
        self.assertEqual(self.run_cs([op(expect_rows=2)], dry_run=True), 0)
        self.assertEqual(self.db.read_bytes(), before)
        self.assertFalse(self.backups.exists())
        self.assertIn("would touch 2, expect 2 ok", self.out[0])
        self.assertEqual(self.run_cs([op(expect_rows=5)], dry_run=True), 1)
        self.assertIn("MISMATCH", self.out[2])

    def test_real_run_backs_up_and_logs(self):
        self.add(2)
        self.assertEqual(self.run_cs([op(expect_rows=1)]), 0, self.out)
        files = list(self.backups.glob("mushroom_data-*-pre-test-dedupe.db"))
        self.assertEqual(len(files), 1)
        self.assertEqual(query(files[0], "SELECT COUNT(*) FROM environment_logs"), [(2,)])
        self.assertIn("applied 1 ops, 1 rows",
                      (self.backups / "changeset.log").read_text(encoding="utf-8"))

    def test_new_column_is_compared(self):
        conn = sqlite3.connect(self.db)
        conn.execute("ALTER TABLE environment_logs ADD COLUMN sensor TEXT")
        conn.commit()
        conn.close()
        self.add(2)
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE environment_logs SET sensor='b' WHERE id=(SELECT MAX(id) "
                     "FROM environment_logs)")
        conn.commit()
        conn.close()
        self.assertEqual(self.run_cs([op(expect_rows=0)]), 0, self.out)
        self.assertEqual(len(self.ids()), 2)

    def assert_refused(self, pattern, ops):
        self.add(2)
        before = self.db.read_bytes()
        with self.assertRaisesRegex(ac.ChangesetError, pattern):
            self.run_cs(ops)
        self.assertEqual(self.db.read_bytes(), before)
        self.assertFalse(self.backups.exists())

    def test_bad_key_refused(self):
        self.assert_refused("key must be an existing column", [op(key="nope")])
        self.assert_refused("key must be an existing column", [op(key=None)])
        self.assert_refused("primary key", [op(key="logged_at")])
        self.assert_refused("primary key", [op(table="_meta", key="value")])

    def test_unknown_table_refused(self):
        self.assert_refused("unknown table", [op(table="nope")])

    def test_values_or_all_refused(self):
        self.assert_refused("not values/all", [op(values={"notes": "x"})])
        self.assert_refused("not values/all", [op(all=True)])

    def test_bad_where_refused(self):
        self.assert_refused("unknown column", [op(where={"id; DROP TABLE x": 1})])
        self.assert_refused("non-empty mapping", [op(where={})])

    def test_key_only_on_dedupe(self):
        self.assert_refused("unknown key", [{"op": "delete", "table": "_meta", "all": True,
                                             "key": "key", "expect_rows": 0}])

    def test_fast_on_large_table(self):
        rows = []
        for i in range(60000):
            t = f"2026-01-{1 + i // 2880:02d} {(i // 120) % 24:02d}:{(i // 2) % 60:02d}:00"
            rows.append((i % 3 or None, t, 60 + i % 10, 85 + i % 7))
        conn = sqlite3.connect(self.db)
        conn.executemany("INSERT INTO environment_logs (chamber_id, logged_at, temp_f, "
                         "humidity_rh) VALUES (?,?,?,?)", rows + rows + rows[:30000])
        conn.commit()
        conn.close()
        distinct = query(self.db, "SELECT COUNT(*) FROM (SELECT DISTINCT chamber_id, batch_id, "
                         "logged_at, phase, temp_f, humidity_rh, co2_ppm, fae_fan_cycles_day, "
                         "light_hours, misting_count, notes FROM environment_logs)")[0][0]
        extra = 150000 - distinct
        start = time.monotonic()
        self.assertEqual(self.run_cs([op(expect_rows=extra)]), 0, self.out)
        self.assertLess(time.monotonic() - start, 10)
        self.assertEqual(len(self.ids()), distinct)


if __name__ == "__main__":
    unittest.main()
