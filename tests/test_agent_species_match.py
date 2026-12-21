"""B-016: mushroom_agent looks species up with the shared matcher (species_targets.match_name).

Temp DB only; the AI client is faked, never called. All data here is made up.
"""
import importlib.util
import json
import shutil
import sqlite3
import tempfile
import types
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from tests.helpers import init_temp_db
from agent_config import DEFAULT_TIMELINE, ENV_GUARDRAILS, SPECIES_TIMELINES


def load_agent():
    """A private copy of mushroom_agent, not registered in sys.modules (test_quick_entry
    stubs that name for mushroom_app). Importing it starts no scheduler."""
    spec = importlib.util.find_spec("mushroom_agent")
    agent = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(agent)
    return agent


AGENT = load_agent()
PIOPPINO = SPECIES_TIMELINES["pioppino"]


class TestLookup(unittest.TestCase):
    def test_word_match(self):
        self.assertEqual(AGENT._species_timeline("Velvet Pioppino"), ("pioppino", PIOPPINO))

    def test_apostrophe_and_case(self):
        for name in ("Lion's Mane", "lion\u2019s  MANE", "lions mane"):
            self.assertEqual(AGENT._species_timeline(name),
                             ("lions mane", SPECIES_TIMELINES["lions mane"]), name)

    def test_unknown_and_blank(self):
        for name in ("Made-up Fungus", "", None):
            self.assertEqual(AGENT._species_timeline(name), (None, None), name)


class TestGuardrails(unittest.TestCase):
    def test_vp_fruiting_uses_pioppino(self):
        temp, hum, co2, hours = AGENT._batch_guardrails("fruiting", "Velvet Pioppino")
        self.assertEqual((temp, hum), (PIOPPINO["fruiting_temp_f"], PIOPPINO["fruiting_humidity_rh"]))
        self.assertEqual(co2, ENV_GUARDRAILS["fruiting"]["co2_ppm"])   # CO2 is never species-specific here

    def test_vp_colonized_in_chamber_uses_pioppino_fruiting(self):
        self.assertEqual(AGENT._batch_guardrails("colonized", "Velvet Pioppino", True)[0],
                         PIOPPINO["fruiting_temp_f"])

    def test_vp_colonizing_uses_pioppino_colonization(self):
        self.assertEqual(AGENT._batch_guardrails("colonizing", "Velvet Pioppino")[0],
                         PIOPPINO["colonization_temp_f"])

    def test_unknown_keeps_env_guardrails(self):
        g = ENV_GUARDRAILS["fruiting"]
        self.assertEqual(AGENT._batch_guardrails("fruiting", "Made-up Fungus")[:3],
                         (g["temp_f"], g["humidity_rh"], g["co2_ppm"]))


class SnapshotBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db = str(Path(self.tmp) / "agent_test.db")
        init_temp_db(self.db)
        conn = sqlite3.connect(self.db)
        conn.execute("INSERT INTO chambers (id, name) VALUES (901, 'Made-up Tent')")
        start = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d")
        ids = {}
        for label, species in (("XV-001", "Velvet Pioppino"), ("XL-001", "Lion's Mane"),
                               ("XU-001", "Made-up Fungus")):
            cur = conn.execute(
                "INSERT INTO batches (label, species, status, chamber_id, inoculation_date) "
                "VALUES (?, ?, 'fruiting', 901, ?)", (label, species, start))
            ids[label] = cur.lastrowid
        # 70 F for the last 5 hours: inside DEFAULT / ENV_GUARDRAILS, outside pioppino 55-65.
        # B-030: flags need one sensor's polls (sensor_key, every 10 min) filling the window.
        for m in range(300, -1, -10):
            # local time, as stored by the poll
            ts = (datetime.now() - timedelta(minutes=m)).strftime("%Y-%m-%d %H:%M:%S")
            conn.execute("INSERT INTO environment_logs (chamber_id, logged_at, temp_f, humidity_rh, "
                         "co2_ppm, sensor_key) VALUES (901, ?, 70, 92, 800, 'test-sensor-1')", (ts,))
        conn.commit()
        conn.close()
        self.ids = ids

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def snapshot(self):
        conn = sqlite3.connect(self.db)
        conn.row_factory = sqlite3.Row
        try:
            # roadmap gates open _mt.DB_PATH themselves, not conn: point it at the temp DB
            with mock.patch.object(AGENT._mt, "DB_PATH", Path(self.db)):
                return AGENT.get_snapshot(conn)
        finally:
            conn.close()


class TestSnapshot(SnapshotBase):
    def test_species_targets_use_matched_timeline(self):
        snap = self.snapshot()
        by_label = {b["label"]: b for b in snap["active_batches"]}
        self.assertEqual(by_label["XV-001"]["species_targets"], PIOPPINO)
        self.assertEqual(by_label["XL-001"]["species_targets"], SPECIES_TIMELINES["lions mane"])
        self.assertEqual(by_label["XU-001"]["species_targets"], DEFAULT_TIMELINE)
        self.assertEqual(set(snap["goals_and_thresholds"]["species_timelines"]), {"pioppino", "lions mane"})

    def test_env_flag_uses_pioppino_range(self):
        flags = self.snapshot()["env_flags"]
        temp_flagged = {f["batch_id"] for f in flags if f["parameter"] == "temp_f"}
        self.assertIn(self.ids["XV-001"], temp_flagged)
        self.assertNotIn(self.ids["XU-001"], temp_flagged)
        self.assertNotIn(self.ids["XL-001"], temp_flagged)


class FakeAnthropic:
    """Stands in for anthropic.Anthropic; records the request, returns a canned briefing."""
    sent = []

    def __init__(self, api_key=None):
        self.messages = self

    def create(self, **kwargs):
        FakeAnthropic.sent.append(kwargs)
        text = json.dumps({"briefing_date": "2026-01-01", "attention_required": []})
        return types.SimpleNamespace(stop_reason="end_turn",
                                     content=[types.SimpleNamespace(text=text)])


class TestBriefingPayload(SnapshotBase):
    def test_payload_sent_to_model_has_pioppino_targets(self):
        FakeAnthropic.sent = []
        fake_mod = types.SimpleNamespace(Anthropic=FakeAnthropic)
        with mock.patch.object(AGENT, "anthropic", fake_mod, create=True), \
                mock.patch.object(AGENT, "_ANTHROPIC_AVAILABLE", True), \
                mock.patch.object(AGENT, "_TRACKER_AVAILABLE", False), \
                mock.patch.object(AGENT, "_get_api_key", lambda: "fake-key"), \
                mock.patch.object(AGENT._mt, "DB_PATH", Path(self.db)):
            AGENT.run_briefing(triggered_by="test")
        self.assertEqual(len(FakeAnthropic.sent), 1)
        payload = json.loads(FakeAnthropic.sent[0]["messages"][0]["content"])
        vp = next(b for b in payload["active_batches"] if b["label"] == "XV-001")
        self.assertEqual(vp["species_targets"]["fruiting_temp_f"], list(PIOPPINO["fruiting_temp_f"]))
        self.assertIn("pioppino", payload["goals_and_thresholds"]["species_timelines"])


if __name__ == "__main__":
    unittest.main()
