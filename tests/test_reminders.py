"""B-034: dated reminders from $MUSHROOM_OPS_DIR/reminders.csv.

Temp folders and temp DBs only; the reminder texts are made up.
"""
import os
import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import mushroom_tracker
import reminders
from tests.helpers import init_temp_db
from tests.test_briefing_env_flags import load_agent
from tests.test_quick_entry import QuickEntryBase

TODAY = date(2026, 3, 4)


class ReminderFileBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ops = Path(self.tmp.name)
        p = mock.patch.dict(os.environ, {"MUSHROOM_OPS_DIR": str(self.ops)})
        p.start()
        self.addCleanup(p.stop)

    def write(self, text, encoding="utf-8"):
        (self.ops / "reminders.csv").write_text(text, encoding=encoding)


class TestRemindersDue(ReminderFileBase):
    def test_today_only_in_file_order(self):
        self.write("date,text\n2026-03-03,yesterday\n2026-03-04,check test blocks\n"
                   "2026-03-05,tomorrow\n2026-03-04,second one\n")
        self.assertEqual(reminders.reminders_due(TODAY), ["check test blocks", "second one"])

    def test_no_env_var(self):
        self.write("date,text\n2026-03-04,x\n")
        with mock.patch.dict(os.environ, {"MUSHROOM_OPS_DIR": ""}):
            self.assertIsNone(reminders.reminders_path())
            self.assertEqual(reminders.reminders_due(TODAY), [])
        os.environ.pop("MUSHROOM_OPS_DIR")
        self.assertEqual(reminders.reminders_due(TODAY), [])

    def test_no_file(self):
        self.assertEqual(reminders.reminders_due(TODAY), [])

    def test_bad_rows_skipped(self):
        self.write("date,text\nnot a date,x\n2026-13-01,y\n2026-03-04,\n,z\n"
                   "2026-03-04,good\n")
        self.assertEqual(reminders.reminders_due(TODAY), ["good"])

    def test_bom_spaces_quotes_and_commas(self):
        self.write("Date , Text\n 2026-03-04 , \"quoted, with comma\" \n"
                   "2026-03-04,unquoted, comma too\n", encoding="utf-8-sig")
        self.assertEqual(reminders.reminders_due(TODAY),
                         ["quoted, with comma", "unquoted, comma too"])

    def test_wrong_header_or_binary_is_empty(self):
        self.write("when,what\n2026-03-04,x\n")
        self.assertEqual(reminders.reminders_due(TODAY), [])
        (self.ops / "reminders.csv").write_bytes(b"\xff\xfe\x00\x01\x80\x81")
        self.assertEqual(reminders.reminders_due(TODAY), [])

    def test_defaults_to_today(self):
        self.write(f"date,text\n{date.today()},today's note\n")
        self.assertEqual(reminders.reminders_due(), ["today's note"])


class TestBriefing(ReminderFileBase):
    def setUp(self):
        super().setUp()
        self.db = self.ops / "briefing_test.db"   # temp folder, never the live DB
        init_temp_db(self.db)
        p = mock.patch.object(mushroom_tracker, "DB_PATH", self.db)
        p.start()
        self.addCleanup(p.stop)
        self.agent = load_agent()

    def test_snapshot_and_stored_briefing(self):
        self.write(f"date,text\n{date.today()},look at test block\n2000-01-01,old\n")
        seen = {}

        def fake_claude(snapshot):
            seen.update(snapshot)
            return {"attention_required": [], "summary": "ok", "reminders": ["model text"]}

        with mock.patch.object(self.agent, "call_claude", side_effect=fake_claude):
            result = self.agent.run_briefing("test")
        self.assertEqual(seen["reminders_today"], ["look at test block"])
        self.assertEqual(result["reminders"], ["look at test block"])
        self.assertIn("reminders_today", self.agent.SYSTEM_PROMPT)
        conn = sqlite3.connect(self.db)
        raw = conn.execute("SELECT raw_json FROM daily_briefings").fetchone()[0]
        conn.close()
        self.assertIn("look at test block", raw)

    def test_no_file_empty_list(self):
        conn = mushroom_tracker.get_db()
        try:
            self.assertEqual(self.agent.get_snapshot(conn)["reminders_today"], [])
        finally:
            conn.close()


class TestPages(QuickEntryBase):
    def test_dashboard_and_briefing_show_reminders(self):
        with tempfile.TemporaryDirectory() as ops:
            (Path(ops) / "reminders.csv").write_text(
                f"date,text\n{date.today()},Test reminder 42\n", encoding="utf-8")
            os.environ["MUSHROOM_OPS_DIR"] = ops
            try:
                html = self.client.get("/?chamber_id=1").get_data(as_text=True)
                self.assertIn("Reminders today", html)
                self.assertIn("Test reminder 42", html)
            finally:
                os.environ.pop("MUSHROOM_OPS_DIR", None)
        html = self.client.get("/?chamber_id=1").get_data(as_text=True)
        self.assertNotIn("Reminders today", html)

        conn = sqlite3.connect(self.db)
        conn.execute("INSERT INTO daily_briefings (briefing_date, raw_json, attention_count, "
                     "critical_count, triggered_by, generated_at) VALUES (?, ?, 0, 0, 'test', ?)",
                     (str(date.today()),
                      '{"summary": "s", "attention_required": [], "reminders": ["Test reminder 7"]}',
                      f"{date.today()} 06:00:00"))
        conn.commit(); conn.close()
        html = self.client.get(f"/briefing?briefing_date={date.today()}").get_data(as_text=True)
        self.assertIn("Test reminder 7", html)
