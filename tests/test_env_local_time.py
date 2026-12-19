"""B-019, B-020, B-021: environment_logs.logged_at is local time everywhere.

Temp DB only (never the live DB). Chambers, batches and readings are made up.

These tests catch the old bugs on any machine whose clock is not set to UTC
(the UTC default/cutoff is then off by the UTC offset). On a UTC machine the
old and new code agree, so the window tests use a margin of a few hours.
"""
import importlib.util
import sqlite3
import sys
import tempfile
import types
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

from tests.helpers import init_temp_db, query

import mushroom_tracker
import roadmap_gates

# Importing mushroom_app starts the APScheduler; stub it so tests never run jobs.
_fake_agent = types.ModuleType("mushroom_agent")
_fake_agent.init_scheduler = lambda app: None
with mock.patch.dict(sys.modules, {"mushroom_agent": _fake_agent}):
    import mushroom_app  # noqa: E402

FMT = "%Y-%m-%d %H:%M:%S"


def load_agent():
    """A private copy of mushroom_agent (not in sys.modules); importing it starts nothing."""
    spec = importlib.util.find_spec("mushroom_agent")
    agent = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(agent)
    return agent


def local_ago(**kw):
    return (datetime.now() - timedelta(**kw)).strftime(FMT)


class EnvBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "env_test.db"
        init_temp_db(self.db)
        self.assertNotEqual(self.db.name, "mushroom_data.db")
        for patcher in (
            mock.patch.object(mushroom_app, "DB_PATH_PROD", self.db),
            mock.patch.object(mushroom_app, "DB_PATH_SANDBOX", self.db),
            mock.patch.object(mushroom_tracker, "DB_PATH", self.db),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        conn = sqlite3.connect(self.db)
        conn.execute("INSERT INTO chambers (id, name) VALUES (1, 'Test Tent A')")
        conn.commit()
        conn.close()

    def write(self, sql, params=()):
        conn = sqlite3.connect(self.db)
        conn.execute(sql, params)
        conn.commit()
        conn.close()

    def add_reading(self, logged_at, chamber_id=1, shelf=None, batch_id=None, temp=60.0):
        self.write("INSERT INTO environment_logs (chamber_id, batch_id, shelf, logged_at, temp_f, humidity_rh) "
                   "VALUES (?,?,?,?,?,85)", (chamber_id, batch_id, shelf, logged_at, temp))

    def assert_local_now(self, ts, before, after):
        got = datetime.strptime(ts, FMT)
        self.assertLessEqual(before.replace(microsecond=0), got)
        self.assertLessEqual(got, after)


# ── B-019 ────────────────────────────────────────────────────────────────────
class TestManualEntriesWriteLocalTime(EnvBase):
    def test_env_form_writes_local_logged_at(self):
        mushroom_app.app.config["TESTING"] = True
        client = mushroom_app.app.test_client()
        before = datetime.now()
        resp = client.post("/env/log", data={"phase": "fruiting", "temp_f": "64.5",
                                             "humidity_rh": "88", "shelf": "2"})
        after = datetime.now()
        self.assertEqual(resp.status_code, 302)
        rows = query(self.db, "SELECT logged_at, temp_f, shelf FROM environment_logs")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][1:], (64.5, 2))
        self.assert_local_now(rows[0][0], before, after)

    def test_cli_env_log_writes_local_logged_at(self):
        answers = iter(["fruiting", "63", "90", "", "", "", "", ""])
        before = datetime.now()
        with mock.patch.object(mushroom_tracker, "_ask", lambda *a, **k: next(answers)), \
             mock.patch("builtins.print"):
            mushroom_tracker.cmd_env_log(None)
        after = datetime.now()
        rows = query(self.db, "SELECT logged_at, temp_f, humidity_rh FROM environment_logs")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][1:], (63.0, 90.0))
        self.assert_local_now(rows[0][0], before, after)


# ── B-020 ────────────────────────────────────────────────────────────────────
class TestChamberSuggestWindow(EnvBase):
    def test_window_is_last_24_local_hours(self):
        self.add_reading(local_ago(hours=1), temp=60.0)
        self.add_reading(local_ago(hours=20), temp=70.0)     # in (UTC cutoff dropped it west of UTC)
        self.add_reading(local_ago(hours=28), temp=99.0)     # out (UTC cutoff kept it east of UTC)
        conn = mushroom_app.get_db()
        try:
            env = mushroom_app._chamber_env_24h(conn, 1)
        finally:
            conn.close()
        self.assertEqual(env["cnt"], 2)
        self.assertEqual(env["avg_temp"], 65.0)

    def test_explicit_now(self):
        self.add_reading("2026-01-10 08:00:00")
        self.add_reading("2026-01-09 07:59:59")
        conn = mushroom_app.get_db()
        try:
            env = mushroom_app._chamber_env_24h(conn, 1, now=datetime(2026, 1, 10, 8, 0, 0))
        finally:
            conn.close()
        self.assertEqual(env["cnt"], 1)
        self.assertEqual(env["last_at"], "2026-01-10 08:00:00")


class TestBriefingEnvWindow(EnvBase):
    def setUp(self):
        super().setUp()
        self.agent = load_agent()
        self.write("INSERT INTO batches (id, label, species, status, chamber_id) "
                   "VALUES (1, 'TEST-1', 'Test Oyster', 'fruiting', 1)")

    def summary(self, info):
        conn = sqlite3.connect(self.db)
        conn.row_factory = sqlite3.Row
        try:
            summaries, _flags = self.agent._get_env_summary(conn, info)
        finally:
            conn.close()
        return summaries

    def test_chamber_rows_window_is_local(self):
        self.add_reading(local_ago(hours=1), temp=60.0)
        self.add_reading(local_ago(hours=20), temp=70.0)
        self.add_reading(local_ago(hours=28), temp=99.0)
        s = self.summary({1: {"chamber_id": 1, "status": "fruiting", "species": "Test Oyster"}})
        self.assertEqual(s[1]["reading_count"], 2)
        self.assertEqual(s[1]["max_temp_f"], 70.0)

    def test_batch_rows_window_is_local_without_chamber(self):
        self.add_reading(local_ago(hours=20), chamber_id=None, batch_id=1, temp=70.0)
        self.add_reading(local_ago(hours=28), chamber_id=None, batch_id=1, temp=99.0)
        s = self.summary({1: {"chamber_id": None, "status": "fruiting", "species": "Test Oyster"}})
        self.assertEqual(s[1]["reading_count"], 1)
        self.assertEqual(s[1]["max_temp_f"], 70.0)


class TestContamGateUsesLocalDate(EnvBase):
    def test_boundaries_follow_given_local_date(self):
        today = date(2026, 6, 30)
        rows = [  # (label, inoculation_date, contaminated)
            ("T-A", (today - timedelta(days=90)).isoformat(), 1),   # first day in window
            ("T-B", (today - timedelta(days=91)).isoformat(), 1),   # just outside
            ("T-C", (today - timedelta(days=14)).isoformat(), 0),   # old enough to count
            ("T-D", (today - timedelta(days=13)).isoformat(), 0),   # too young, not counted
        ]
        for label, inoc, flag in rows:
            self.write("INSERT INTO batches (label, species, status, inoculation_date, contamination_flag) "
                       "VALUES (?, 'Test Oyster', 'fruiting', ?, ?)", (label, inoc, flag))
        conn = sqlite3.connect(self.db)
        conn.row_factory = sqlite3.Row
        try:
            res = roadmap_gates._eval_contam_rate(conn, threshold=15.0, today=today)
        finally:
            conn.close()
        self.assertEqual(res["value"], 50.0)   # T-A of (T-A, T-C)


# ── B-021 ────────────────────────────────────────────────────────────────────
CSV = "Timestamp,Temperature_Fahrenheit,Relative_Humidity\n" \
      "2026-01-05 10:00:00,64.0,88.0\n" \
      "2026-01-05 10:01:00,64.2,87.5\n"

CSV_CO2 = "Timestamp,Temperature_Fahrenheit,Relative_Humidity,CO2\n" \
          "2026-01-05 10:00:00,64.0,88.0,950\n"


class TestCsvImportDedupe(EnvBase):
    def parse(self, content, chamber_id, shelf):
        conn = sqlite3.connect(self.db)
        try:
            res = mushroom_app._parse_govee_csv(conn, content, chamber_id, shelf=shelf)
            conn.commit()
        finally:
            conn.close()
        return res

    def count(self, chamber_sql="chamber_id=1", shelf_sql="1=1"):
        return query(self.db, f"SELECT COUNT(*) FROM environment_logs WHERE {chamber_sql} AND {shelf_sql}")[0][0]

    def test_second_shelf_same_timestamps_is_imported(self):
        self.assertEqual(self.parse(CSV, 1, 1), (2, 0, 0))
        self.assertEqual(self.parse(CSV, 1, 2), (2, 0, 0))
        self.assertEqual(self.count(shelf_sql="shelf=1"), 2)
        self.assertEqual(self.count(shelf_sql="shelf=2"), 2)

    def test_same_shelf_reimport_is_skipped(self):
        self.parse(CSV, 1, 2)
        self.assertEqual(self.parse(CSV, 1, 2), (0, 0, 2))
        self.assertEqual(self.count(), 2)

    def test_null_shelf_dedupes_with_is(self):
        self.parse(CSV, 1, None)
        self.assertEqual(self.parse(CSV, 1, None), (0, 0, 2))      # NULL shelf matches NULL
        self.assertEqual(self.parse(CSV, 1, 3), (2, 0, 0))         # shelf 3 is not NULL
        self.assertEqual(self.count(shelf_sql="shelf IS NULL"), 2)

    def test_other_chamber_not_a_duplicate(self):
        self.write("INSERT INTO chambers (id, name) VALUES (2, 'Test Tent B')")
        self.parse(CSV, 1, None)
        self.assertEqual(self.parse(CSV, 2, None), (2, 0, 0))

    def test_ambient_co2_backfill_only_touches_same_shelf(self):
        self.parse(CSV, None, None)
        self.parse(CSV, None, 4)
        self.assertEqual(self.parse(CSV_CO2, None, 4), (0, 1, 0))
        rows = query(self.db, "SELECT shelf, co2_ppm FROM environment_logs "
                              "WHERE chamber_id IS NULL AND logged_at='2026-01-05 10:00:00' ORDER BY shelf")
        self.assertEqual(rows, [(None, None), (4, 950)])


if __name__ == "__main__":
    unittest.main()
