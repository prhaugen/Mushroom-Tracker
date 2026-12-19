"""B-018: one environment_logs row per sensor per Govee poll.

Temp DB only. The Govee API is never called (_govee_get_state is faked) and no
real scheduler runs. Device ids and readings are made up.
"""
import importlib.util
import os
import runpy
import sqlite3
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from tests.helpers import ROOT, init_temp_db, query

import mushroom_tracker

# Importing mushroom_app starts the APScheduler; stub it so tests never run jobs.
_fake_agent = types.ModuleType("mushroom_agent")
_fake_agent.init_scheduler = lambda app: None
with mock.patch.dict(sys.modules, {"mushroom_agent": _fake_agent}):
    import mushroom_app  # noqa: E402

FMT = "%Y-%m-%d %H:%M:%S"

# Two mapped sensors and two unmapped ones (chamber/shelf NULL), plus a plug that
# returns no temperature and is skipped.
DEVICES = [
    ("dev-a", "H5179", "Test Sensor A", 1, None),
    ("dev-b", "H5179", "Test Sensor B", 2, 3),
    ("dev-c", "H5179", "Test Sensor C", None, None),
    ("dev-d", "H5140", "Test Sensor D", None, None),
    ("dev-p", "H5083", "Test Plug", 1, None),
]
SENSORS = [d for d in DEVICES if d[0] != "dev-p"]


def fake_state(api_key, device_id, sku):
    if device_id == "dev-p":
        return {}
    return {"temp_f": 66.5, "humidity_rh": 88.0, "co2_ppm": 900 if sku == "H5140" else None}


def load_agent():
    """A private copy of mushroom_agent (not in sys.modules); importing it starts nothing."""
    spec = importlib.util.find_spec("mushroom_agent")
    agent = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(agent)
    return agent


class GoveeBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "govee_test.db"
        init_temp_db(self.db)
        self.assertNotEqual(self.db.name, "mushroom_data.db")
        for patcher in (
            mock.patch.object(mushroom_app, "DB_PATH_PROD", self.db),
            mock.patch.object(mushroom_app, "DB_PATH_SANDBOX", self.db),
            mock.patch.object(mushroom_tracker, "DB_PATH", self.db),
            mock.patch.object(mushroom_app, "_get_govee_key", lambda: "test-key"),
            mock.patch.object(mushroom_app, "_govee_get_state", side_effect=fake_state),
        ):
            self.fake = patcher.start()
            self.addCleanup(patcher.stop)
        self.assertEqual(Path(mushroom_app.active_db_path()), self.db)
        conn = sqlite3.connect(self.db)
        conn.execute("INSERT INTO chambers (id, name) VALUES (1, 'Test Tent A'), (2, 'Test Tent B')")
        conn.executemany(
            "INSERT INTO govee_devices (device_id, sku, device_name, chamber_id, shelf, enabled) "
            "VALUES (?,?,?,?,?,1)", DEVICES)
        conn.commit()
        conn.close()

    def rows(self):
        return query(self.db, "SELECT chamber_id, shelf, logged_at FROM environment_logs ORDER BY id")

    def add_row(self, chamber_id, shelf, minutes_ago):
        ts = (datetime.now() - timedelta(minutes=minutes_ago)).strftime(FMT)  # local, like the app
        conn = sqlite3.connect(self.db)
        conn.execute("INSERT INTO environment_logs (chamber_id, shelf, logged_at, temp_f, humidity_rh) "
                     "VALUES (?,?,?,60,80)", (chamber_id, shelf, ts))
        conn.commit()
        conn.close()


class TestRecentSkip(GoveeBase):
    def test_skip_fires_for_row_logged_5_minutes_ago_local(self):
        self.add_row(1, None, 5)
        inserted, skipped, errors = mushroom_app.govee_sync_all()
        self.assertEqual(errors, [])
        polled = {c.args[1] for c in self.fake.call_args_list}
        self.assertNotIn("dev-a", polled)            # not even fetched
        self.assertEqual(inserted, 3)
        self.assertEqual(len([r for r in self.rows() if r[0] == 1]), 1)   # only the old one

    def test_no_skip_for_row_logged_9_minutes_ago_local(self):
        self.add_row(1, None, 9)
        inserted, _, errors = mushroom_app.govee_sync_all()
        self.assertEqual(errors, [])
        self.assertIn("dev-a", {c.args[1] for c in self.fake.call_args_list})
        self.assertEqual(inserted, 4)
        self.assertEqual(len([r for r in self.rows() if r[0] == 1]), 2)


class TestOneRowPerPoll(GoveeBase):
    def test_single_poll_one_row_per_sensor_including_unmapped(self):
        inserted, skipped, errors = mushroom_app.govee_sync_all()
        self.assertEqual((inserted, skipped, errors), (4, 1, []))
        rows = self.rows()
        self.assertEqual(len(rows), 4)
        self.assertEqual(len({r[2] for r in rows}), 1)                    # one timestamp
        self.assertEqual(sorted((r[0] or 0, r[1] or 0) for r in rows),
                         [(0, 0), (0, 0), (1, 0), (2, 3)])

    def test_two_back_to_back_polls_one_row_per_sensor(self):
        mushroom_app.govee_sync_all()
        inserted, _, errors = mushroom_app.govee_sync_all()
        self.assertEqual((inserted, errors), (0, []))
        self.assertEqual(len(self.rows()), len(SENSORS))

    def test_two_callers_same_second_write_once(self):
        """Both callers pass Phase 1 before either writes (the old double-scheduler
        race): the write guard still lets only one row per sensor through."""
        real_get_db = mushroom_app.get_db
        state = {"calls": 0, "nested": False}

        def racing_get_db():
            state["calls"] += 1
            # Call 1 is the outer Phase 1 read, call 2 its Phase 3 write. Before the
            # write, run a whole second poll (it passes Phase 1 too and writes).
            if state["calls"] == 2:
                state["nested"] = True
                mushroom_app.govee_sync_all()
            return real_get_db()

        frozen = datetime(2026, 1, 2, 3, 4, 5)

        class FrozenDT(datetime):
            @classmethod
            def now(cls, tz=None):
                return frozen

        with mock.patch.object(mushroom_app, "get_db", side_effect=racing_get_db), \
                mock.patch.object(mushroom_app, "datetime", FrozenDT):
            inserted, _, errors = mushroom_app.govee_sync_all()
        self.assertTrue(state["nested"])
        self.assertEqual(errors, [])
        self.assertEqual(inserted, 0)                 # the nested poll wrote them
        rows = self.rows()
        self.assertEqual(len(rows), len(SENSORS))
        self.assertEqual({r[2] for r in rows}, {frozen.strftime(FMT)})

    def test_rows_stay_mapped_as_configured(self):
        mushroom_app.govee_sync_all()
        synced = query(self.db, "SELECT device_id FROM govee_devices WHERE last_synced IS NOT NULL")
        self.assertEqual(sorted(r[0] for r in synced), sorted(d[0] for d in SENSORS))


class TestSameChamberShelf(GoveeBase):
    def setUp(self):
        super().setUp()
        conn = sqlite3.connect(self.db)
        conn.execute("INSERT INTO govee_devices (device_id, sku, device_name, chamber_id, shelf, enabled) "
                     "VALUES ('dev-b2', 'H5179', 'Test Sensor B2', 2, 3, 1)")   # same as dev-b
        conn.commit()
        conn.close()

    def test_two_sensors_same_chamber_shelf_both_logged(self):
        inserted, _, errors = mushroom_app.govee_sync_all()
        self.assertEqual((inserted, errors), (5, []))
        self.assertEqual(len([r for r in self.rows() if (r[0], r[1]) == (2, 3)]), 2)

    def test_repeat_poll_still_writes_none(self):
        mushroom_app.govee_sync_all()
        inserted, _, errors = mushroom_app.govee_sync_all()
        self.assertEqual((inserted, errors), (0, []))
        self.assertEqual(len(self.rows()), 5)


class TestClockMovedBack(GoveeBase):
    def test_future_last_synced_does_not_block(self):
        future = (datetime.now() + timedelta(minutes=30)).strftime(FMT)
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE govee_devices SET last_synced=?", (future,))
        conn.commit()
        conn.close()
        inserted, _, errors = mushroom_app.govee_sync_all()
        self.assertEqual((inserted, errors), (4, []))

    def test_future_reading_does_not_skip(self):
        self.add_row(1, None, -30)     # logged 30 minutes "from now"
        inserted, _, errors = mushroom_app.govee_sync_all()
        self.assertEqual((inserted, errors), (4, []))
        self.assertIn("dev-a", {c.args[1] for c in self.fake.call_args_list})


class FakeScheduler:
    instances = []

    def __init__(self, *a, **kw):
        self.jobs, self.started = [], 0
        FakeScheduler.instances.append(self)

    def add_job(self, func, **kw):
        self.jobs.append(kw.get("id"))

    def start(self):
        self.started += 1

    def shutdown(self, *a, **kw):
        pass


class TestSchedulerStartsOnce(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        db = Path(self.tmp.name) / "sched_test.db"
        init_temp_db(db)
        FakeScheduler.instances = []
        bg = types.ModuleType("apscheduler.schedulers.background")
        bg.BackgroundScheduler = FakeScheduler
        for patcher in (
            mock.patch.dict(sys.modules, {"apscheduler": types.ModuleType("apscheduler"),
                                          "apscheduler.schedulers": types.ModuleType("apscheduler.schedulers"),
                                          "apscheduler.schedulers.background": bg}),
            mock.patch.object(mushroom_tracker, "DB_PATH", db),
            mock.patch("atexit.register"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.agent = load_agent()

    def test_init_scheduler_twice_adds_poll_job_once(self):
        first = self.agent.init_scheduler(object())
        second = self.agent.init_scheduler(object())   # e.g. a second copy of mushroom_app
        self.assertIs(first, second)
        self.assertEqual(len(FakeScheduler.instances), 1)
        sched = FakeScheduler.instances[0]
        self.assertEqual(sched.jobs.count("govee_poll"), 1)
        self.assertEqual(sched.started, 1)


class TestMainModuleAlias(unittest.TestCase):
    def test_running_as_main_registers_mushroom_app(self):
        """'python mushroom_app.py' must make 'import mushroom_app' return the running
        module, so scheduler jobs don't load (and start) a second copy."""
        starts = []
        agent = types.ModuleType("mushroom_agent")
        agent.init_scheduler = lambda app: starts.append(app)
        waitress = types.ModuleType("waitress")
        waitress.serve = lambda *a, **kw: None
        mods = {k: v for k, v in sys.modules.items() if k != "mushroom_app"}
        mods.update({"mushroom_agent": agent, "waitress": waitress})
        with mock.patch.dict(sys.modules, mods, clear=True), \
                mock.patch.object(mushroom_tracker, "init_db", lambda: None), \
                mock.patch.dict(os.environ, {"WERKZEUG_RUN_MAIN": ""}):
            g = runpy.run_path(str(ROOT / "mushroom_app.py"), run_name="__main__")
            import mushroom_app as again
            self.assertIs(again.app, g["app"])
        self.assertEqual(len(starts), 1)


if __name__ == "__main__":
    unittest.main()
