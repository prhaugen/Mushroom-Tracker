"""B-014: blank targets on /batch/add and the chamber forms are never a silent 72/90.

Temp DB only (QuickEntryBase). All data here is made up.
"""
import sqlite3
import unittest
from datetime import datetime, timedelta
from unittest import mock

from tests.helpers import query
# Reuse the mushroom_app that test_quick_entry imported with the scheduler stubbed.
from tests.test_quick_entry import QuickEntryBase, mushroom_app  # noqa: F401

import mushroom_tracker
from species_targets import resolve_targets

UNKNOWN = "Test Species"     # matches nothing in SPECIES_TIMELINES / species_db
KNOWN = "King Oyster"        # SPECIES_TIMELINES: fruiting 60 F / 90 %, colonizing 70 F


class BlankTargetsBase(QuickEntryBase):
    def setUp(self):
        super().setUp()
        conn = sqlite3.connect(self.db)
        # Distinct chamber targets so a chamber fallback is recognisable; chamber 3 has none.
        conn.execute("UPDATE chambers SET target_temp_f=68, target_humidity_rh=85 WHERE id=2")
        conn.execute("INSERT INTO chambers (id, name, target_temp_f, target_humidity_rh) "
                     "VALUES (3, 'Test Tent C', NULL, NULL)")
        conn.commit(); conn.close()

    def post_batch(self, label, species, **form):
        data = {"label": label, "species": species, "chamber_id": "1",
                "inoculation_date": "2026-01-05", "target_temp": "", "target_humidity": "", **form}
        r = self.client.post("/batch/add", data=data)
        self.assertEqual(r.status_code, 302)
        return query(self.db, "SELECT target_temp_f, target_humidity_rh, targets_source, "
                              "colonization_target_temp_f FROM batches WHERE label=?", (label,))[0]

    def chamber(self, cid):
        return query(self.db, "SELECT target_temp_f, target_humidity_rh FROM chambers WHERE id=?", (cid,))[0]

    def null_temp_chamber(self, cid=1, humidity=None):
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE chambers SET target_temp_f=NULL, target_humidity_rh=? WHERE id=?", (humidity, cid))
        conn.commit(); conn.close()


class TestBatchAddBlankTargets(BlankTargetsBase):
    def test_known_species_gives_species_targets(self):
        self.assertEqual(self.post_batch("BL-001", KNOWN), (60.0, 90.0, "species", 70.0))

    def test_unknown_species_falls_back_to_chosen_chamber(self):
        self.assertEqual(self.post_batch("BL-002", UNKNOWN, chamber_id="2"), (68.0, 85.0, "chamber", None))

    def test_unknown_species_chamber_without_targets_gives_null_not_72_90(self):
        self.assertEqual(self.post_batch("BL-003", UNKNOWN, chamber_id="3"), (None, None, None, None))

    def test_unknown_species_chamber_with_null_temp_only_gives_null(self):
        self.null_temp_chamber(2, humidity=85)
        self.assertEqual(self.post_batch("BL-004", UNKNOWN, chamber_id="2"), (None, None, None, None))

    def test_colonizing_no_fruiting_chamber_unknown_species_is_null(self):
        row = self.post_batch("BL-005", UNKNOWN, chamber_id="", status="colonizing")
        self.assertEqual(row, (None, None, None, None))
        # Location unchanged: the block still gets the primary chamber as before.
        self.assertEqual(query(self.db, "SELECT chamber_id FROM batches WHERE label='BL-005'")[0][0], 1)

    def test_colonizing_no_fruiting_chamber_known_species_is_species(self):
        row = self.post_batch("BL-006", KNOWN, chamber_id="", status="colonizing")
        self.assertEqual(row, (60.0, 90.0, "species", 70.0))

    def test_no_chamber_posted_but_not_colonizing_uses_primary_chamber(self):
        # Status other than colonizing: the primary chamber (1, DDL default 72/90) is the tent.
        row = self.post_batch("BL-007", UNKNOWN, chamber_id="", status="fruiting")
        self.assertEqual(row, (72.0, 90.0, "chamber", None))

    def test_typed_values_are_manual_and_blank_partner_stays_null(self):
        self.assertEqual(self.post_batch("BL-010", UNKNOWN, target_temp="65"), (65.0, None, "manual", None))
        self.assertEqual(self.post_batch("BL-011", KNOWN, target_humidity="88"), (None, 88.0, "manual", 70.0))
        self.assertEqual(self.post_batch("BL-012", KNOWN, target_temp="61", target_humidity="92"),
                         (61.0, 92.0, "manual", 70.0))

    def test_values_equal_to_species_prefill_count_as_species(self):
        self.assertEqual(self.post_batch("BL-013", KNOWN, target_temp="60", target_humidity="90"),
                         (60.0, 90.0, "species", 70.0))
        self.assertEqual(self.post_batch("BL-014", KNOWN, target_temp="60.0", target_humidity="90.0"),
                         (60.0, 90.0, "species", 70.0))
        # One value off: Paul changed it.
        self.assertEqual(self.post_batch("BL-015", KNOWN, target_temp="60", target_humidity="91"),
                         (60.0, 91.0, "manual", 70.0))
        # Equal to the chamber's targets is still Paul's typing ('manual'): not detectable.
        self.assertEqual(self.post_batch("BL-016", UNKNOWN, chamber_id="2", target_temp="68",
                                         target_humidity="85"), (68.0, 85.0, "manual", None))

    def test_add_form_does_not_prefill_chamber_targets(self):
        html = self.client.get("/batch/add").get_data(as_text=True)
        for name in ("target_temp", "target_humidity"):
            tag = html.split(f'name="{name}"', 1)[1].split(">", 1)[0]
            self.assertIn('value=""', tag)
            self.assertIn("blank = species, else chamber", tag)
        self.assertIn("autoTargets", html)

    def test_add_form_renders_with_null_temp_primary_chamber(self):
        self.null_temp_chamber(1)
        html = self.client.get("/batch/add").get_data(as_text=True)
        self.assertNotIn('value="None"', html)


class TestChamberFormsBlankTargets(BlankTargetsBase):
    def test_chamber_add_blank_is_null(self):
        self.client.post("/chambers/new", data={"name": "Test Tent D", "target_temp": "", "target_humidity": ""})
        self.assertEqual(query(self.db, "SELECT target_temp_f, target_humidity_rh FROM chambers "
                                        "WHERE name='Test Tent D'")[0], (None, None))

    def test_chamber_add_typed_and_partial(self):
        self.client.post("/chambers/new", data={"name": "Test Tent E", "target_temp": "70", "target_humidity": ""})
        self.assertEqual(query(self.db, "SELECT target_temp_f, target_humidity_rh FROM chambers "
                                        "WHERE name='Test Tent E'")[0], (70.0, None))

    def test_chamber_edit_blank_is_null(self):
        self.client.post("/chambers/2/edit", data={"name": "Test Tent B", "target_temp": "", "target_humidity": ""})
        self.assertEqual(self.chamber(2), (None, None))
        self.client.post("/chambers/2/edit", data={"name": "Test Tent B", "target_temp": "66", "target_humidity": "88"})
        self.assertEqual(self.chamber(2), (66.0, 88.0))

    def test_chamber_add_form_has_no_72_90_prefill(self):
        html = self.client.get("/chambers/new").get_data(as_text=True)
        self.assertNotIn('value="72"', html)
        self.assertNotIn('value="90"', html)

    def test_chamber_edit_form_renders_null_targets_blank(self):
        self.null_temp_chamber(1)
        html = self.client.get("/chambers/1/edit").get_data(as_text=True)
        self.assertNotIn("None", html.split('name="target_temp"', 1)[1].split(">", 1)[0])


class TestNullTemperatureReaders(BlankTargetsBase):
    def setUp(self):
        super().setUp()
        self.null_temp_chamber(1)
        now = datetime.now()
        conn = sqlite3.connect(self.db)
        for i in range(3):
            conn.execute("INSERT INTO environment_logs (chamber_id, logged_at, temp_f, humidity_rh) "
                         "VALUES (1, ?, ?, ?)", ((now - timedelta(hours=i)).strftime("%Y-%m-%d %H:%M:%S"),
                                                 70 + i, 88))
        conn.commit(); conn.close()

    def get_ok(self, url):
        r = self.client.get(url)
        self.assertEqual(r.status_code, 200, url)
        return r.get_data(as_text=True)

    def test_env_history_chamber_null_temp(self):
        html = self.get_ok("/env/history?chamber_id=1")
        self.assertIn('"target_temp": null', html)

    def test_env_history_recent_batch_null_targets(self):
        bid = self.add_batch("NT-001", target_temp_f=None, target_humidity_rh=None)
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE environment_logs SET batch_id=?", (bid,))
        conn.commit(); conn.close()
        self.get_ok("/env/history?chamber_id=1")

    def test_env_log_dashboard_chambers_list(self):
        self.add_batch("NT-002", target_temp_f=None, target_humidity_rh=None)
        self.assertIn("const TGT_TEMP = null", self.get_ok("/env/log?chamber_id=1"))
        self.get_ok("/?chamber_id=1")
        self.get_ok("/chambers")
        self.get_ok(f"/batch/{self.last_id()}")

    def last_id(self):
        return query(self.db, "SELECT MAX(id) FROM batches")[0][0]

    def test_resolve_targets_null_temp_chamber_does_not_crash(self):
        conn = sqlite3.connect(self.db); conn.row_factory = sqlite3.Row
        ch = conn.execute("SELECT * FROM chambers WHERE id=1").fetchone(); conn.close()
        t = resolve_targets(UNKNOWN, ch, ())
        self.assertEqual(t["targets_source"], "default")     # the quick-entry move keeps its default

    def run_cli_env_log(self):
        answers = {"Temperature F": "71", "Humidity % RH": "88"}
        infos, oks = [], []
        patches = [mock.patch.object(mushroom_tracker, "_ask", lambda p, d="": answers.get(p, d)),
                   mock.patch.object(mushroom_tracker, "_hdr", lambda *a, **k: None),
                   mock.patch.object(mushroom_tracker, "_err", lambda *a, **k: None),
                   mock.patch.object(mushroom_tracker, "_info", lambda m, *a, **k: infos.append(m)),
                   mock.patch.object(mushroom_tracker, "_ok", lambda m, *a, **k: oks.append(m)),
                   mock.patch("builtins.input", lambda p="": "1")]
        for p in patches:
            p.start(); self.addCleanup(p.stop)
        mushroom_tracker.cmd_env_log(None)
        return infos, oks

    def test_cli_env_log_chamber_null_temp(self):
        infos, oks = self.run_cli_env_log()
        self.assertTrue(any("Targets: - |" in m for m in infos))
        self.assertTrue(oks and "[CHECK TEMP]" not in oks[-1])

    def test_cli_env_log_batch_null_temp(self):
        self.add_batch("NT-003", target_temp_f=None, target_humidity_rh=88.0)
        infos, oks = self.run_cli_env_log()
        self.assertTrue(any("NT-003" in m and "Targets: - | 88.0% RH" in m for m in infos))
        self.assertTrue(oks and "[CHECK TEMP]" not in oks[-1])


if __name__ == "__main__":
    unittest.main()
