"""B-027: importing the app modules must never create a database file.

Importing mushroom_app used to start the scheduler, whose light-schedule load
called sqlite3.connect on the prod DB path and created an empty
mushroom_data.db in fresh checkouts and worktrees. Temp dirs only; the live DB
is never touched. Device ids and times are made up.
"""
import os
import runpy
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import ROOT, init_temp_db

import mushroom_tracker

# Every module mushroom_app pulls in at module level, plus the app itself.
MODULES = ["mushroom_tracker", "env_window", "species_targets", "agent_config", "roadmap_gates",
           "quick_entry", "labels", "qr_encode", "mushroom_agent", "mushroom_app"]


def db_files(folder):
    return sorted(p.name for p in Path(folder).rglob("*")
                  if p.name.endswith((".db", ".db-wal", ".db-shm", ".db-journal")))


class TestImportCreatesNoDb(unittest.TestCase):
    def test_import_in_empty_folder_creates_no_db(self):
        """Copy the app's top-level modules into an empty temp folder (so the
        DB paths, which follow __file__, point there too), import them in a
        fresh interpreter with that folder as cwd, and check no .db appears."""
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as ops:
            for src in list(ROOT.glob("*.py")) + list(ROOT.glob("*.json")):
                shutil.copy2(src, tmp)
            self.assertEqual(db_files(tmp), [])
            env = dict(os.environ, MUSHROOM_OPS_DIR=ops, PYTHONDONTWRITEBYTECODE="1")
            env.pop("WERKZEUG_RUN_MAIN", None)
            code = "import " + ", ".join(MODULES) + "; print('imported')"
            proc = subprocess.run([sys.executable, "-c", code], cwd=tmp, env=env,
                                  capture_output=True, text=True, timeout=120)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("imported", proc.stdout)
            self.assertEqual(db_files(tmp), [], "an import created a database file")
            self.assertEqual(db_files(ops), [])

    def test_repo_import_does_not_start_scheduler(self):
        """In this process: importing mushroom_app leaves _scheduler unset."""
        import mushroom_app
        self.assertTrue(callable(mushroom_app.start_background_jobs))
        self.assertIsNone(getattr(mushroom_app, "_scheduler", None))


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


def load_agent():
    """A private copy of mushroom_agent (not in sys.modules)."""
    import importlib.util
    spec = importlib.util.find_spec("mushroom_agent")
    agent = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(agent)
    return agent


class TestSchedulerLightLoad(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        FakeScheduler.instances = []
        bg = types.ModuleType("apscheduler.schedulers.background")
        bg.BackgroundScheduler = FakeScheduler
        for patcher in (
            mock.patch.dict(sys.modules, {"apscheduler": types.ModuleType("apscheduler"),
                                          "apscheduler.schedulers": types.ModuleType("apscheduler.schedulers"),
                                          "apscheduler.schedulers.background": bg}),
            mock.patch("atexit.register"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_missing_db_is_not_created(self):
        missing = Path(self.tmp.name) / "mushroom_data.db"
        with mock.patch.object(mushroom_tracker, "DB_PATH", missing):
            sched = load_agent().init_scheduler(object())
        self.assertIsNotNone(sched)
        self.assertFalse(missing.exists())
        self.assertEqual(db_files(self.tmp.name), [])
        self.assertEqual(sched.jobs.count("govee_poll"), 1)
        self.assertEqual(sched.jobs.count("daily_briefing"), 1)

    def test_existing_db_still_loads_light_schedules(self):
        db = Path(self.tmp.name) / "lights_test.db"
        init_temp_db(db)
        conn = sqlite3.connect(db)
        conn.execute("INSERT INTO govee_devices (device_id, sku, device_name, enabled) "
                     "VALUES ('light-x', 'H6159', 'Test Light', 1)")
        conn.execute("INSERT INTO light_schedules (device_id, on_time, off_time, enabled) "
                     "VALUES ('light-x', '07:00', '19:00', 1)")
        conn.commit()
        conn.close()
        with mock.patch.object(mushroom_tracker, "DB_PATH", db):
            sched = load_agent().init_scheduler(object())
        self.assertIn("light_on_light-x", sched.jobs)
        self.assertIn("light_off_light-x", sched.jobs)
        self.assertEqual(sched.started, 1)


class TestStartupOrder(unittest.TestCase):
    def test_main_runs_init_db_before_scheduler_once(self):
        """'python mushroom_app.py': init_db, then the scheduler, exactly once,
        then waitress."""
        calls = []
        agent = types.ModuleType("mushroom_agent")
        agent.init_scheduler = lambda app: calls.append("scheduler") or "sched"
        waitress = types.ModuleType("waitress")
        waitress.serve = lambda *a, **kw: calls.append("serve")
        mods = {k: v for k, v in sys.modules.items() if k != "mushroom_app"}
        mods.update({"mushroom_agent": agent, "waitress": waitress})
        with mock.patch.dict(sys.modules, mods, clear=True), \
                mock.patch.object(mushroom_tracker, "init_db", lambda: calls.append("init_db")), \
                mock.patch.dict(os.environ, {"WERKZEUG_RUN_MAIN": ""}):
            g = runpy.run_path(str(ROOT / "mushroom_app.py"), run_name="__main__")
            import mushroom_app as again
            self.assertIs(again.app, g["app"])
            self.assertEqual(again._scheduler, "sched")
        self.assertEqual(calls, ["init_db", "scheduler", "serve"])


if __name__ == "__main__":
    unittest.main()
