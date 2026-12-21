"""B-013 (Lion's Mane ranges), Lion's aliases and B-017 (species_db fallback for
monitoring ranges). Temp DBs only; every species_db row here is made up for the test."""
import json
import sqlite3
import time
import unittest
from datetime import date, timedelta
from unittest import mock

from tests.helpers import query
from tests.test_quick_entry import QuickEntryBase, mushroom_app
from tests.test_agent_species_match import AGENT, SnapshotBase

import species_targets
from agent_config import DEFAULT_TIMELINE, ENV_GUARDRAILS, SPECIES_ALIASES, SPECIES_TIMELINES
from species_targets import (clear_species_db_cache, resolve_targets, species_db_rows,
                             species_ranges, timeline_for, timeline_index)

LM = SPECIES_TIMELINES["lions mane"]
PAW = SPECIES_TIMELINES["lions paw"]


def sp_row(name, fruit=(None, None), rh=(None, None), col=(None, None)):
    return {"common_name": name, "fruiting_temp_lo_f": fruit[0], "fruiting_temp_hi_f": fruit[1],
            "humidity_lo_rh": rh[0], "humidity_hi_rh": rh[1],
            "colonization_temp_lo_f": col[0], "colonization_temp_hi_f": col[1]}


# Made-up species_db rows. The Lion's rows deliberately disagree with the timeline
# so the tests show the timeline (aliases) wins over them.
ROWS = [
    sp_row("Test Pearl",          (60, 80), (85, 95), (70, 75)),
    sp_row("Test Pearl",          (40, 45), (50, 55), (40, 45)),     # duplicate: first by id wins
    sp_row("Half Known Cap",      (58, 66), (None, None), (None, None)),
    sp_row("Too Wide Cap",        (50, 90), (80, 90), (70, 75)),     # 40 F wide: not used
    sp_row("Blank Cap"),
    sp_row("Lion's Pride",        (60, 75), (85, 95), (70, 75)),
    sp_row("Lion's Paw",          (65, 80), (85, 95), (70, 75)),
    sp_row("Lion's Mane Heat Tolerant", (65, 75), (85, 95), (65, 75)),
    sp_row("Velvet Pioppino",     (50, 60), (80, 90), (60, 70)),
]


def setUpModule():
    clear_species_db_cache()


class TestB013LionsMane(unittest.TestCase):
    def test_new_ranges(self):
        self.assertEqual(LM["fruiting_temp_f"], (60, 72))
        self.assertEqual(LM["colonization_temp_f"], (68, 76))

    def test_other_values_unchanged(self):
        self.assertEqual((LM["colonization_days"], LM["days_to_pin"], LM["days_to_harvest"],
                          LM["target_be_pct"], LM["fruiting_humidity_rh"], LM["fruiting_co2_ppm"]),
                         ((18, 24), (5, 7), (5, 7), (60, 80), (85, 95), (400, 1500)))


class TestAliases(unittest.TestCase):
    def test_alias_map_targets_real_entries(self):
        self.assertEqual(SPECIES_ALIASES, {"lions pride": "lions mane", "lions beard": "lions mane"})
        idx = timeline_index()
        for alias in SPECIES_ALIASES:
            self.assertIs(idx[alias], LM, alias)
            self.assertNotIn(alias, SPECIES_TIMELINES)      # aliases are not extra entries

    def test_lions_paw_is_lions_mane_with_own_fruiting(self):
        self.assertEqual(PAW["fruiting_temp_f"], (65, 80))
        self.assertEqual({k: v for k, v in PAW.items() if k != "fruiting_temp_f"},
                         {k: v for k, v in LM.items() if k != "fruiting_temp_f"})

    def test_every_caller_agrees(self):
        cases = {"Lion's Pride": ("lions pride", LM), "LION\u2019S  pride": ("lions pride", LM),
                 "Lion's Beard": ("lions beard", LM), "Lion's Mane": ("lions mane", LM),
                 "Lion's Paw": ("lions paw", PAW), "lion\u2019s   PAW": ("lions paw", PAW)}
        for name, (key, tl) in cases.items():
            self.assertIs(mushroom_app._lookup_timeline(name), tl, name)
            self.assertEqual(mushroom_app._lookup_species_defaults(name)["temp_lo"],
                             tl["fruiting_temp_f"][0], name)
            self.assertEqual(AGENT._species_timeline(name), (key, tl), name)
            self.assertEqual(species_ranges(name, ROWS), ("agent_config", key, tl), name)
            # resolve_targets (quick entry, /batch/add): the timeline beats the species_db row
            t = resolve_targets(name, None, ROWS)
            self.assertEqual((t["species_match_from"], t["species_match"]), ("agent_config", key), name)
            self.assertEqual(t["target_temp_f"], round(sum(tl["fruiting_temp_f"]) / 2, 1), name)
            self.assertEqual(t["colonization_target_temp_f"], 72.0, name)

    def test_paw_is_not_word_matched_to_mane(self):
        # "lions" alone is no key, so "Lion's Paw ..." can only word-match 'lions paw'
        self.assertEqual(timeline_for("Lion's Paw Heat Tolerant")[1:], ("agent_config", "lions paw"))
        self.assertEqual(timeline_for("Lion's Paw")[0]["fruiting_temp_f"], (65, 80))

    def test_lions_mane_heat_tolerant(self):
        # Monitoring: timeline word-match 'lions mane' (keeps its days for the forecast),
        # even though species_db has an exact row.
        tl, source, key = timeline_for("Lion's Mane Heat Tolerant", ROWS)
        self.assertEqual((source, key), ("agent_config", "lions mane"))
        self.assertIs(tl, LM)
        # New-block targets (unchanged order, B-008): the exact species_db row wins.
        t = resolve_targets("Lion's Mane Heat Tolerant", None, ROWS)
        self.assertEqual((t["species_match_from"], t["target_temp_f"]), ("species_db", 70.0))

    def test_batch_form_defaults_include_aliases(self):
        self.assertIn("lions pride", mushroom_app._SPECIES_DEFAULTS)
        self.assertEqual(mushroom_app._SPECIES_DEFAULTS["lions pride"]["temp"], 66.0)
        self.assertEqual(mushroom_app._SPECIES_DEFAULTS["lions paw"]["temp"], 72.5)


class TestTimelineFor(unittest.TestCase):
    def test_species_db_ranges_with_default_days(self):
        tl, source, key = timeline_for("Test Pearl", ROWS)
        self.assertEqual((source, key), ("species_db", "test pearl"))
        self.assertEqual((tl["fruiting_temp_f"], tl["fruiting_humidity_rh"], tl["colonization_temp_f"]),
                         ((60.0, 80.0), (85.0, 95.0), (70.0, 75.0)))
        for k in ("colonization_days", "days_to_pin", "days_to_harvest", "target_be_pct",
                  "fruiting_co2_ppm"):
            self.assertEqual(tl[k], DEFAULT_TIMELINE[k], k)

    def test_null_ranges_fall_through_per_field(self):
        tl, source, _ = timeline_for("Half Known Cap", ROWS)
        self.assertEqual(source, "species_db")
        self.assertEqual(tl["fruiting_temp_f"], (58.0, 66.0))
        self.assertEqual(tl["fruiting_humidity_rh"], DEFAULT_TIMELINE["fruiting_humidity_rh"])
        self.assertEqual(tl["colonization_temp_f"], DEFAULT_TIMELINE["colonization_temp_f"])

    def test_too_wide_temp_falls_through(self):
        tl, source, _ = timeline_for("Too Wide Cap", ROWS)
        self.assertEqual(source, "species_db")
        self.assertEqual(tl["fruiting_temp_f"], DEFAULT_TIMELINE["fruiting_temp_f"])
        self.assertEqual(tl["fruiting_humidity_rh"], (80.0, 90.0))
        self.assertEqual(tl["colonization_temp_f"], (70.0, 75.0))

    def test_blank_row_and_unknown_are_default(self):
        for name in ("Blank Cap", "Made-up Fungus", "", None):
            self.assertEqual(timeline_for(name, ROWS), (DEFAULT_TIMELINE, "default", None), name)

    def test_species_db_word_match(self):
        self.assertEqual(timeline_for("Big Test Pearl", ROWS)[1:], ("species_db", "test pearl"))

    def test_timeline_word_match_beats_species_db_exact(self):
        # B-016 keeps "Velvet Pioppino" on pioppino (days for the forecast).
        tl, source, key = timeline_for("Velvet Pioppino", ROWS)
        self.assertEqual((source, key), ("agent_config", "pioppino"))
        self.assertIs(tl, SPECIES_TIMELINES["pioppino"])

    def test_no_rows_is_old_behaviour(self):
        self.assertEqual(timeline_for("Test Pearl"), (DEFAULT_TIMELINE, "default", None))
        self.assertIs(mushroom_app._lookup_timeline("Test Pearl"), DEFAULT_TIMELINE)
        self.assertIsNone(mushroom_app._lookup_species_defaults("Test Pearl"))


class TestGuardrails(unittest.TestCase):
    def test_species_db_overlays_env_guardrails(self):
        temp, hum, co2, _ = AGENT._batch_guardrails("fruiting", "Test Pearl", False, ROWS)
        self.assertEqual((temp, hum), ((60.0, 80.0), (85.0, 95.0)))
        self.assertEqual(co2, ENV_GUARDRAILS["fruiting"]["co2_ppm"])
        self.assertEqual(AGENT._batch_guardrails("colonized", "Test Pearl", True, ROWS)[0], (60.0, 80.0))
        self.assertEqual(AGENT._batch_guardrails("colonizing", "Test Pearl", False, ROWS)[0], (70.0, 75.0))

    def test_missing_species_db_range_keeps_env_guardrails(self):
        g = ENV_GUARDRAILS["fruiting"]
        temp, hum, _, _ = AGENT._batch_guardrails("fruiting", "Half Known Cap", False, ROWS)
        self.assertEqual((temp, hum), ((58.0, 66.0), g["humidity_rh"]))
        self.assertEqual(AGENT._batch_guardrails("colonizing", "Half Known Cap", False, ROWS)[0],
                         ENV_GUARDRAILS["colonizing"]["temp_f"])

    def test_alias_guardrails(self):
        self.assertEqual(AGENT._batch_guardrails("fruiting", "Lion's Pride", False, ROWS)[:2],
                         ((60, 72), (85, 95)))
        self.assertEqual(AGENT._batch_guardrails("colonizing", "Lion's Pride", False, ROWS)[0], (68, 76))


class TestSnapshotFallback(SnapshotBase):
    def setUp(self):
        super().setUp()
        clear_species_db_cache()
        conn = sqlite3.connect(self.db)
        # Made-up species: 70 F readings are outside 50-60, so the briefing flags it.
        conn.execute("INSERT INTO species_db (common_name, fruiting_temp_lo_f, fruiting_temp_hi_f, "
                     "humidity_lo_rh, humidity_hi_rh) VALUES ('Made-up Fungus', 50, 60, 88, 96)")
        conn.commit(); conn.close()

    def test_species_db_targets_and_flag(self):
        snap = self.snapshot()
        b = {x["label"]: x for x in snap["active_batches"]}["XU-001"]
        self.assertEqual(b["species_targets_source"], "species_db")
        self.assertEqual(b["species_targets"]["fruiting_temp_f"], (50.0, 60.0))
        self.assertEqual(b["species_targets"]["colonization_days"], DEFAULT_TIMELINE["colonization_days"])
        flagged = {f["batch_id"] for f in snap["env_flags"] if f["parameter"] == "temp_f"}
        self.assertIn(self.ids["XU-001"], flagged)
        self.assertEqual(set(snap["goals_and_thresholds"]["species_timelines"]), {"pioppino", "lions mane"})


class AppFallbackBase(QuickEntryBase):
    def setUp(self):
        super().setUp()
        self._conns = []
        clear_species_db_cache()
        self.addCleanup(clear_species_db_cache)
        conn = sqlite3.connect(self.db)
        conn.execute("INSERT INTO species_db (id, common_name, fruiting_temp_lo_f, fruiting_temp_hi_f, "
                     "humidity_lo_rh, humidity_hi_rh, colonization_temp_lo_f, colonization_temp_hi_f) "
                     "VALUES (1, 'Test Pearl', 60, 80, 85, 95, 70, 75)")
        conn.commit(); conn.close()

    def tearDown(self):
        for c in self._conns:
            c.close()                 # before the temp dir goes (Windows file locks)
        super().tearDown()

    def conn(self):
        c = sqlite3.connect(self.db)
        c.row_factory = sqlite3.Row
        self._conns.append(c)
        return c

    def check_alert(self, temp_f, humidity_rh=90.0):
        """B-029: a full 90-min window of this reading (one day later each call,
        so windows never mix), then the check; returns the range rows."""
        from datetime import datetime as _dt, timedelta as _td
        self._day = getattr(self, "_day", 0) + 1
        now = _dt(2026, 1, 1, 12, 0, 0) + _td(days=self._day)
        conn = self.conn()
        conn.executemany(
            "INSERT INTO environment_logs (chamber_id, logged_at, temp_f, humidity_rh) VALUES (1,?,?,?)",
            [((now - _td(minutes=m)).strftime("%Y-%m-%d %H:%M:%S"), temp_f, humidity_rh)
             for m in range(80, -1, -10)])
        with mock.patch.object(mushroom_app, "_get_app_setting", return_value="1"), \
             mock.patch.object(mushroom_app, "_send_ntfy_alert"), \
             mock.patch.object(mushroom_app, "_send_alert_email"):
            mushroom_app._check_env_alerts(conn, 1, temp_f, humidity_rh, now=now)
        conn.commit()                 # B-023: the caller commits, then sends
        return {r[0]: r[1:] for r in query(
            self.db, "SELECT parameter, streak, range_lo, range_hi FROM env_alert_sensor_state "
                     "WHERE parameter IN ('temp', 'humidity', 'co2')")}


class TestAlerts(AppFallbackBase):
    def test_species_db_range_used(self):
        self.add_batch("TP-001", species="Test Pearl", status="colonized")
        state = self.check_alert(61.5)                   # inside 60-80, outside DEFAULT 65-75
        self.assertEqual(state.get("temp", (0,))[0], 0)
        state = self.check_alert(82.0)
        self.assertEqual(state["temp"], (1, 60.0, 80.0))

    def test_unknown_species_keeps_default(self):
        self.add_batch("UN-001", species="Made-up Fungus")
        self.assertEqual(self.check_alert(61.5)["temp"], (1, 65, 75))

    def test_alias_species(self):
        self.add_batch("LP-001", species="Lion's Pride", status="colonized")
        self.assertEqual(self.check_alert(61.5).get("temp", (0,))[0], 0)
        self.assertEqual(self.check_alert(73.0)["temp"], (1, 60, 72))


class TestPagesAndForecast(AppFallbackBase):
    def test_batch_page_uses_species_db(self):
        bid = self.add_batch("TP-001", species="Test Pearl", target_temp_f=70.0, target_humidity_rh=90.0)
        html = self.client.get(f"/batch/{bid}").get_data(as_text=True)
        self.assertIn("Species default: 70.0&deg;F", html)
        self.assertIn("Species default: 90.0%", html)
        self.assertEqual(mushroom_app._lookup_species_defaults("Test Pearl", self.conn())["temp_lo"], 60.0)

    def test_harvest_forecast_uses_default_days(self):
        inoc = date.today() - timedelta(days=3)
        self.add_batch("TP-001", species="Test Pearl", status="colonizing", inoculation_date=str(inoc))
        fc = mushroom_app._build_harvest_forecast(self.conn())
        self.assertEqual(len(fc), 1)
        days = sum(sum(DEFAULT_TIMELINE[k]) / 2 for k in ("colonization_days", "days_to_pin",
                                                          "days_to_harvest"))
        self.assertEqual(str(fc[0]["proj_mid"])[:10], str(inoc + timedelta(days=round(days))))


class TestCache(AppFallbackBase):
    def set_lo(self, value):
        c = sqlite3.connect(self.db)
        c.execute("UPDATE species_db SET fruiting_temp_lo_f=? WHERE id=1", (value,))
        c.commit(); c.close()

    def test_cached_until_cleared_or_expired(self):
        conn = self.conn()
        first = species_db_rows(conn)
        self.assertEqual(first[0]["fruiting_temp_lo_f"], 60)
        self.set_lo(55)
        self.assertIs(species_db_rows(conn), first)                       # cached
        self.assertEqual(species_db_rows(conn, max_age=0)[0]["fruiting_temp_lo_f"], 55)
        self.set_lo(57)
        with mock.patch.object(species_targets.time, "monotonic",
                               return_value=time.monotonic() + species_targets.SPECIES_DB_CACHE_SECONDS + 1):
            self.assertEqual(species_db_rows(conn)[0]["fruiting_temp_lo_f"], 57)   # expired
        self.set_lo(58)
        clear_species_db_cache()
        self.assertEqual(species_db_rows(conn)[0]["fruiting_temp_lo_f"], 58)

    def test_species_edit_page_clears_cache(self):
        conn = self.conn()
        species_db_rows(conn)
        form = {"common_name": "Test Pearl", "fruiting_temp_lo_f": "62", "fruiting_temp_hi_f": "80",
                "humidity_lo_rh": "85", "humidity_hi_rh": "95"}
        r = self.client.post("/species/1/edit", data=form)
        self.assertEqual(r.status_code, 302)
        self.assertEqual(mushroom_app._lookup_timeline("Test Pearl", conn)["fruiting_temp_f"], (62.0, 80.0))

    def test_in_memory_and_missing_table(self):
        mem = sqlite3.connect(":memory:")
        self.addCleanup(mem.close)
        self.assertEqual(species_db_rows(mem), [])
        self.assertEqual(species_targets._ROWS_CACHE.get(""), None)


if __name__ == "__main__":
    unittest.main()
