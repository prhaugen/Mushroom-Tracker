"""B-030: briefing environment flags use the failure-only window rule (B-029).

Temp DB only (never the live DB). Chamber, batch, sensor keys and readings are
made up. Times are local naive 'YYYY-MM-DD HH:MM:SS' strings, as the poll
stores them.
"""
import importlib.util
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from tests.helpers import init_temp_db

import env_window

FMT = "%Y-%m-%d %H:%M:%S"
SPECIES = "Zzyx Testfungus"   # matches nothing: ENV_GUARDRAILS fruiting ranges


def load_agent():
    """A private copy of mushroom_agent (not in sys.modules); importing it starts nothing."""
    spec = importlib.util.find_spec("mushroom_agent")
    agent = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(agent)
    return agent


AGENT = load_agent()
TEMP, HUM, CO2, _ = AGENT._batch_guardrails("fruiting", SPECIES)
HUM_LO, HUM_HI = HUM
TEMP_MID = (TEMP[0] + TEMP[1]) / 2
HUM_MID = (HUM_LO + HUM_HI) / 2


class BriefingFlagBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "briefing_flags_test.db"
        init_temp_db(self.db)
        self.assertNotEqual(self.db.name, "mushroom_data.db")
        conn = sqlite3.connect(self.db)
        conn.execute("INSERT INTO chambers (id, name) VALUES (1, 'Test Tent A')")
        cur = conn.execute("INSERT INTO batches (label, species, status, chamber_id) "
                           "VALUES ('T-001', ?, 'fruiting', 1)", (SPECIES,))
        self.bid = cur.lastrowid
        conn.commit()
        conn.close()
        self.now = datetime.now().replace(microsecond=0)

    def add(self, minutes_ago, hum=None, temp=None, sensor="test-sensor-1"):
        ts = (self.now - timedelta(minutes=minutes_ago)).strftime(FMT)
        conn = sqlite3.connect(self.db)
        conn.execute("INSERT INTO environment_logs (chamber_id, logged_at, temp_f, humidity_rh, "
                     "sensor_key) VALUES (1, ?, ?, ?, ?)",
                     (ts, TEMP_MID if temp is None else temp, hum, sensor))
        conn.commit()
        conn.close()

    def env(self):
        conn = sqlite3.connect(self.db)
        conn.row_factory = sqlite3.Row
        try:
            return AGENT._get_env_summary(conn, {self.bid: {
                "chamber_id": 1, "status": "fruiting", "species": SPECIES}})
        finally:
            conn.close()

    def hum_flags(self):
        return [f for f in self.env()[1] if f["parameter"] == "humidity_rh"]


class TestBriefingFlags(BriefingFlagBase):
    def test_hourly_oscillation_below_lo_is_not_flagged(self):
        # closed-loop cycle every hour: dips well below lo, peaks back in range
        cycle = [HUM_LO - 15, HUM_LO - 10, HUM_LO - 4, HUM_LO + 1, HUM_LO - 2, HUM_LO - 8]
        for i, m in enumerate(range(360, -1, -10)):
            self.add(m, hum=cycle[i % len(cycle)])
        self.assertEqual(self.hum_flags(), [])

    def test_sustained_two_hour_drop_is_one_flag(self):
        for m in range(360, 181, -10):
            self.add(m, hum=HUM_MID)
        for i, m in enumerate(range(180, 59, -10)):     # 13 polls, 120 min
            self.add(m, hum=HUM_LO - 6 - (i % 3))
        for m in range(50, -1, -10):
            self.add(m, hum=HUM_MID)
        flags = self.hum_flags()
        self.assertEqual(len(flags), 1, flags)
        f = flags[0]
        self.assertEqual(f["batch_id"], self.bid)
        self.assertEqual(f["observed"], HUM_LO - 8)        # extreme (lowest) reading
        self.assertEqual(f["duration_hours"], 2.0)
        self.assertEqual(f["expected_range"], f"{HUM_LO}–{HUM_HI}")
        self.assertEqual(f["sensor_key"], "test-sensor-1")
        self.assertEqual(set(f) - {"sensor_key"},
                         {"batch_id", "parameter", "observed", "expected_range", "duration_hours"})

    def test_drop_shorter_than_window_is_not_flagged(self):
        for m in range(240, -1, -10):
            self.add(m, hum=HUM_LO - 10 if 60 <= m <= 120 else HUM_MID)
        self.assertEqual(self.hum_flags(), [])

    def test_high_side_uses_window_min(self):
        for m in range(240, -1, -10):
            self.add(m, hum=HUM_HI + 3 if m <= 150 else HUM_MID)
        flags = self.hum_flags()
        self.assertEqual(len(flags), 1, flags)
        self.assertEqual(flags[0]["observed"], HUM_HI + 3)

    def test_two_sensors_in_one_chamber_are_not_mixed(self):
        # sensor 1 fails dry for 3 h; sensor 2 in the same chamber reads normal.
        # Mixed into one series, sensor 2's readings would hide sensor 1's failure.
        for m in range(180, -1, -10):
            self.add(m, hum=HUM_LO - 10, sensor="test-sensor-1")
            self.add(m, hum=HUM_MID, sensor="test-sensor-2")
        flags = self.hum_flags()
        self.assertEqual([f["sensor_key"] for f in flags], ["test-sensor-1"])
        self.assertEqual(flags[0]["observed"], HUM_LO - 10)

    def test_sensors_alternating_do_not_combine_into_a_flag(self):
        # each sensor alone touches the range every hour; neither has a failed window
        for i, m in enumerate(range(240, -1, -10)):
            low_phase = (i // 3) % 2 == 0
            self.add(m, hum=HUM_LO - 10 if low_phase else HUM_MID, sensor="test-sensor-1")
            self.add(m + 5, hum=HUM_MID if low_phase else HUM_LO - 10, sensor="test-sensor-2")
        self.assertEqual(self.hum_flags(), [])

    def test_null_sensor_rows_do_not_create_a_flag(self):
        for m in range(240, -1, -10):
            self.add(m, hum=HUM_MID)                          # the polled sensor: fine
            self.add(m + 3, hum=HUM_LO - 20, sensor=None)     # manual/CSV rows: way low
        summaries, flags = self.env()
        self.assertEqual([f for f in flags if f["parameter"] == "humidity_rh"], [])
        # the rows still count in the summary
        self.assertEqual(summaries[self.bid]["min_humidity_rh"], HUM_LO - 20)

    def test_null_sensor_rows_alone_are_not_flagged(self):
        for m in range(240, -1, -10):
            self.add(m, hum=HUM_LO - 20, sensor=None)
        self.assertEqual(self.hum_flags(), [])

    def test_local_naive_times_and_24h_cutoff(self):
        # a failure 26-28 h ago (local) is outside the briefing's 24 h; one in the
        # last 2 h (local, up to now) is inside and is flagged
        for m in range(28 * 60, 26 * 60 - 1, -10):
            self.add(m, hum=HUM_LO - 12)
        for m in range(120, -1, -10):
            self.add(m, hum=HUM_LO - 5)
        flags = self.hum_flags()
        self.assertEqual(len(flags), 1, flags)
        self.assertEqual(flags[0]["observed"], HUM_LO - 5)
        self.assertEqual(flags[0]["duration_hours"], 2.0)

    def test_impossible_values_are_not_judged(self):
        for m in range(180, -1, -10):
            self.add(m, hum=100.0)          # saturated / failed sensor, not "high"
        self.assertEqual(self.hum_flags(), [])


COL_TEMP_LO, COL_TEMP_HI = AGENT._batch_guardrails("colonizing", SPECIES)[0]
MARGIN = env_window.INCUBATION_TEMP_MARGIN_F


class TestIncubationChamberFlags(BriefingFlagBase):
    """B-031: a block in an incubation chamber is flagged on temperature only,
    against the colonizing range widened by INCUBATION_TEMP_MARGIN_F (as the
    alerts, B-023). Fruiting-chamber blocks keep humidity flags."""

    def setUp(self):
        super().setUp()
        conn = sqlite3.connect(self.db)
        conn.execute("INSERT INTO chambers (id, name, chamber_type) "
                     "VALUES (2, 'Test Incubator', 'Incubation')")
        cur = conn.execute("INSERT INTO batches (label, species, status, chamber_id, "
                           "colonization_chamber_id) VALUES ('T-002', ?, 'colonizing', NULL, 2)",
                           (SPECIES,))
        self.inc_bid = cur.lastrowid
        conn.commit()
        conn.close()

    def add_inc(self, minutes_ago, temp, hum):
        ts = (self.now - timedelta(minutes=minutes_ago)).strftime(FMT)
        conn = sqlite3.connect(self.db)
        conn.execute("INSERT INTO environment_logs (chamber_id, logged_at, temp_f, humidity_rh, "
                     "sensor_key) VALUES (2, ?, ?, ?, 'test-sensor-inc')", (ts, temp, hum))
        conn.commit()
        conn.close()

    def snapshot_flags(self):
        """env_flags through get_snapshot, so the incubation flag comes from the
        batch's real location (colonization_chamber_id) and chamber_type."""
        conn = sqlite3.connect(self.db)
        conn.row_factory = sqlite3.Row
        try:
            with mock.patch.object(AGENT._mt, "DB_PATH", self.db):
                return AGENT.get_snapshot(conn)["env_flags"]
        finally:
            conn.close()

    def inc_flags(self):
        return [f for f in self.snapshot_flags() if f["batch_id"] == self.inc_bid]

    def test_margin_is_shared_with_alerts(self):
        self.assertEqual(MARGIN, 2.0)
        self.assertIs(AGENT.INCUBATION_TEMP_MARGIN_F, env_window.INCUBATION_TEMP_MARGIN_F)

    def test_low_humidity_in_incubation_is_not_flagged(self):
        mid = (COL_TEMP_LO + COL_TEMP_HI) / 2
        for m in range(240, -1, -10):
            self.add_inc(m, temp=mid, hum=39.7)
        self.assertEqual(self.inc_flags(), [])

    def test_temp_below_widened_range_is_flagged(self):
        for m in range(180, -1, -10):
            self.add_inc(m, temp=COL_TEMP_LO - MARGIN - 1, hum=39.7)
        flags = self.inc_flags()
        self.assertEqual(len(flags), 1, flags)
        f = flags[0]
        self.assertEqual(f["parameter"], "temp_f")
        self.assertEqual(f["observed"], COL_TEMP_LO - MARGIN - 1)
        self.assertEqual(f["expected_range"],
                         f"{COL_TEMP_LO - MARGIN}–{COL_TEMP_HI + MARGIN}")
        self.assertEqual(f["sensor_key"], "test-sensor-inc")

    def test_temp_just_below_lo_within_margin_is_not_flagged(self):
        for m in range(180, -1, -10):
            self.add_inc(m, temp=COL_TEMP_LO - MARGIN / 2, hum=39.7)
        self.assertEqual(self.inc_flags(), [])

    def test_temp_above_widened_range_is_flagged(self):
        for m in range(180, -1, -10):
            self.add_inc(m, temp=COL_TEMP_HI + MARGIN + 1, hum=39.7)
        self.assertEqual([f["parameter"] for f in self.inc_flags()], ["temp_f"])

    def test_fruiting_chamber_block_still_gets_humidity_flags(self):
        for m in range(180, -1, -10):
            self.add(m, hum=HUM_LO - 10)                      # fruiting tent, dry
            self.add_inc(m, temp=(COL_TEMP_LO + COL_TEMP_HI) / 2, hum=HUM_LO - 10)
        flags = self.snapshot_flags()
        self.assertEqual([(f["batch_id"], f["parameter"]) for f in flags],
                         [(self.bid, "humidity_rh")])

    def test_model_gets_current_flag_rule(self):
        conn = sqlite3.connect(self.db)
        conn.row_factory = sqlite3.Row
        try:
            with mock.patch.object(AGENT._mt, "DB_PATH", self.db):
                g = AGENT.get_snapshot(conn)["goals_and_thresholds"]
        finally:
            conn.close()
        self.assertIn("90-minute window", g["env_flag_rule"])
        self.assertIn("incubation chamber", g["env_flag_rule"])
        for phase in g["env_guardrails"].values():
            self.assertNotIn("consecutive_hours_to_flag", phase)
        self.assertNotIn("4 hours", AGENT.SYSTEM_PROMPT)
        self.assertIn("90-minute window", AGENT.SYSTEM_PROMPT)


class TestFailedSpans(unittest.TestCase):
    def pts(self, values, step=10):
        t0 = datetime(2026, 6, 1, 8, 0, 0)
        return [(t0 + timedelta(minutes=i * step), v) for i, v in enumerate(values)]

    def test_sparse_readings_never_fill_a_window(self):
        # hourly manual readings, all low: a 90-min window never has enough
        self.assertEqual(env_window.failed_spans(self.pts([50] * 8, step=60), 80, 95), [])

    def test_one_in_range_reading_splits_spans(self):
        vals = [70] * 12 + [85] + [70] * 12
        spans = env_window.failed_spans(self.pts(vals), 80, 95)
        self.assertEqual(len(spans), 2)
        self.assertTrue(all(s["side"] == "low" for s in spans))

    def test_span_bounds_are_reading_times(self):
        spans = env_window.failed_spans(self.pts([88] * 3 + [70] * 10 + [88] * 3), 80, 95)
        self.assertEqual(len(spans), 1)
        s = spans[0]
        self.assertEqual((s["start"], s["end"], s["extreme"], s["readings"]),
                         (datetime(2026, 6, 1, 8, 30), datetime(2026, 6, 1, 10, 0), 70, 10))

    def test_parse_ts(self):
        self.assertEqual(env_window.parse_ts("2026-06-01 08:05:00.123"),
                         datetime(2026, 6, 1, 8, 5))
        self.assertIsNone(env_window.parse_ts(None))
        self.assertIsNone(env_window.parse_ts("not a time"))


if __name__ == "__main__":
    unittest.main()
