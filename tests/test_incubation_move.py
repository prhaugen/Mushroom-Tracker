"""Tests for B-010: new blocks go to incubation, "Move to fruiting", and the
app coping with batches whose chamber_id is NULL. Temp DB only; all data made up."""
import json
import re
import sqlite3
import unittest
from datetime import date, timedelta
from unittest import mock

from tests.helpers import query
# Reuse the mushroom_app that test_quick_entry imported with the scheduler stubbed.
from tests.test_quick_entry import INCUBATOR_ID, QuickEntryBase, mushroom_app

import mushroom_tracker
import quick_entry

TODAY = date.today()
BLOCK = {"code": "KO", "sourcing": "own", "wet_weight_g": "1400", "count": "1"}


def pill_ids(html):
    return [int(x) for x in re.findall(r'href="/\?chamber_id=(\d+)"', html)]


class Base(QuickEntryBase):
    WITH_INCUBATOR = True

    def sql(self, statement, params=()):
        conn = sqlite3.connect(self.db)
        conn.execute(statement, params)
        conn.commit()
        conn.close()

    def colonizing(self, label="KO-001", days_ago=20, **cols):
        start = str(TODAY - timedelta(days=days_ago))
        return self.add_batch(label, "King Oyster", "colonizing", chamber_id=None,
                              colonization_chamber_id=INCUBATOR_ID, inoculation_date=start,
                              colonization_start_date=start, **cols)


class TestHelpers(Base):
    def setUp(self):
        super().setUp()
        self._conns = []

    def tearDown(self):
        for c in self._conns:   # close before the base class removes the temp dir
            c.close()
        super().tearDown()

    def conn(self):
        c = sqlite3.connect(self.db)
        c.row_factory = sqlite3.Row
        self._conns.append(c)
        return c

    def test_is_incubation(self):
        for t in ("Incubation", "incubation", " INCUBATION ", "Incubation Chamber"):
            self.assertTrue(mushroom_tracker.is_incubation({"chamber_type": t}), t)
        for t in (None, "", "Martha Tent", "Pre-incubation shelf"):
            self.assertFalse(mushroom_tracker.is_incubation({"chamber_type": t}), t)
        self.assertFalse(mushroom_tracker.is_incubation({"name": "no column"}))

    def test_default_chamber_prefers_first_non_incubation(self):
        self.sql("UPDATE chambers SET chamber_type='Incubation' WHERE id=1")
        self.assertEqual(mushroom_tracker.default_chamber(self.conn())["id"], 2)
        self.sql("UPDATE chambers SET retired_at='2026-01-01' WHERE id=2")
        # Only incubators left active: still returns one rather than nothing.
        self.assertEqual(mushroom_tracker.default_chamber(self.conn())["id"], 1)

    def test_fruiting_and_incubation_lists(self):
        c = self.conn()
        self.assertEqual([r["id"] for r in mushroom_tracker.incubation_chambers(c)], [INCUBATOR_ID])
        self.assertEqual([r["id"] for r in mushroom_tracker.fruiting_chambers(c)], [1, 2])


class TestNewBlockIncubation(Base):
    def test_new_block_lands_in_incubation_with_chamber_null(self):
        r = self.post("block", {**BLOCK, "date": "2026-01-05"}, follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        self.assertIn("Added KO-001 to Test Incubator.", r.get_data(as_text=True))
        b = self.batch(1)
        self.assertEqual((b["chamber_id"], b["colonization_chamber_id"], b["status"],
                          b["colonization_start_date"], b["inoculation_date"]),
                         (None, INCUBATOR_ID, "colonizing", "2026-01-05", "2026-01-05"))
        self.assertEqual(b["colonization_target_temp_f"], 70.0)
        values = json.loads(self.log_rows()[0]["values_json"])
        self.assertEqual((values["chamber_id"], values["colonization_chamber_id"]), (None, INCUBATOR_ID))

    def test_page_has_no_fruiting_picker_for_new_block(self):
        html = self.client.get("/quick").get_data(as_text=True)
        block_form = re.search(r'action="/quick/block">.*?</form>', html, re.S)[0]
        self.assertNotIn('name="chamber_id"', block_form)
        self.assertIn("Goes to Test Incubator (incubation).", block_form)

    def test_no_incubation_chamber_refuses(self):
        self.sql("UPDATE chambers SET chamber_type=NULL WHERE id=?", (INCUBATOR_ID,))
        html = self.client.get("/quick").get_data(as_text=True)
        self.assertIn('id="q-no-incubator"', html)
        before = self.counts()
        r = self.post("block", BLOCK)
        self.assertEqual(r.status_code, 400)
        text = r.get_data(as_text=True)
        self.assertIn("No incubation chamber", text)
        self.assertIn("Chambers", text)
        self.assertEqual(self.counts(), before)

    def test_several_incubators_show_picker_and_require_a_pick(self):
        self.sql("INSERT INTO chambers (id, name, chamber_type) VALUES (10, 'Test Incubator 2', 'incubation chamber')")
        html = self.client.get("/quick").get_data(as_text=True)
        select = re.search(r'<select id="q-incubator".*?</select>', html, re.S)[0]
        self.assertIn("Test Incubator 2", select)
        self.assertIn("Test Incubator<", select)
        self.assertNotIn("Test Tent", select)
        before = self.counts()
        for bad in ("", "1", "99"):         # nothing, a fruiting tent, unknown
            r = self.post("block", {**BLOCK, "colonization_chamber_id": bad})
            self.assertEqual(r.status_code, 400, bad)
            self.assertIn("Pick the incubation chamber", r.get_data(as_text=True))
        self.assertEqual(self.counts(), before)
        r = self.post("block", {**BLOCK, "colonization_chamber_id": "10"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(query(self.db, "SELECT chamber_id, colonization_chamber_id FROM batches"), [(None, 10)])


class TestMoveToFruiting(Base):
    def setUp(self):
        super().setUp()
        self.sql("UPDATE chambers SET target_temp_f=65, target_humidity_rh=85 WHERE id=2")

    def move(self, bid, chamber_id=2, **extra):
        return self.post("move", {"batch_id": str(bid), "chamber_id": str(chamber_id), **extra})

    def test_move_sets_all_fields_and_writes_entry_log(self):
        bid = self.colonizing(days_ago=20)
        r = self.client.post("/quick/move", data={"batch_id": str(bid), "chamber_id": "2",
                                                  "form_token": self.fresh_token("move")},
                             follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        text = r.get_data(as_text=True)
        self.assertIn(f"KO-001 moved to Test Tent B on {TODAY} after 20 days colonizing. "
                      "Targets 60 F / 90 % RH (species)", text)
        b = self.batch(bid)
        self.assertEqual((b["chamber_id"], b["colonization_chamber_id"], b["status"],
                          b["colonization_end_date"], b["fruiting_start_date"],
                          b["target_temp_f"], b["target_humidity_rh"], b["targets_source"]),
                         (2, INCUBATOR_ID, "colonized", str(TODAY), str(TODAY), 60.0, 90.0, "species"))
        log = self.log_rows()
        self.assertEqual(len(log), 1)
        self.assertEqual((log[0]["action"], log[0]["batch_label"]), ("move_to_fruiting", "KO-001"))
        values = json.loads(log[0]["values_json"])
        self.assertEqual((values["previous_status"], values["previous_chamber_id"], values["chamber_id"],
                          values["colonization_days"]), ("colonizing", None, 2, 20))
        self.assertEqual(json.loads(log[0]["row_ids_json"]), {"batches": [bid]})

    def test_move_date_can_be_given_and_unknown_species_uses_tent(self):
        bid = self.add_batch("ZZ-001", "Made-up Mushroom", "colonizing", chamber_id=None,
                             colonization_chamber_id=INCUBATOR_ID, colonization_start_date="2026-01-01")
        self.assertEqual(self.move(bid, date="2026-01-22").status_code, 302)
        b = self.batch(bid)
        self.assertEqual((b["colonization_end_date"], b["fruiting_start_date"],
                          b["target_temp_f"], b["target_humidity_rh"], b["targets_source"]),
                         ("2026-01-22", "2026-01-22", 65.0, 85.0, "chamber"))
        self.assertEqual(json.loads(self.log_rows()[0]["values_json"])["colonization_days"], 21)

    def test_move_is_one_transaction(self):
        bid = self.colonizing()
        before = self.batch(bid)
        conn = quick_entry._connect()
        try:
            with mock.patch.object(quick_entry, "_log_entry", side_effect=RuntimeError("boom")):
                with self.assertRaises(RuntimeError):
                    quick_entry.move_to_fruiting(conn, {"batch_id": str(bid), "chamber_id": "2",
                                                        "form_token": "direct-move"})
        finally:
            conn.close()
        self.assertEqual(self.batch(bid), before)
        self.assertEqual(self.counts()["entry_log"], 0)

    def test_double_submit_refused(self):
        bid = self.colonizing()
        token = self.fresh_token("move")
        self.assertEqual(self.move(bid, form_token=token).status_code, 302)
        after = self.batch(bid)
        r = self.move(bid, chamber_id=1, form_token=token)
        self.assertEqual(r.status_code, 409)
        self.assertIn("Already saved", r.get_data(as_text=True))
        self.assertEqual(self.batch(bid), after)
        self.assertEqual(self.counts()["entry_log"], 1)
        # A fresh token for the same block is refused too: it is no longer colonizing.
        r = self.move(bid, chamber_id=1)
        self.assertEqual(r.status_code, 400)
        self.assertIn("not colonizing", r.get_data(as_text=True))
        self.assertEqual(self.batch(bid), after)

    def assert_refused(self, bid, chamber_id, needle, **extra):
        before, counts = self.batch(bid), self.counts()
        r = self.move(bid, chamber_id, **extra)
        self.assertEqual(r.status_code, 400)
        self.assertIn(needle, r.get_data(as_text=True))
        self.assertEqual(self.batch(bid), before)
        self.assertEqual(self.counts(), counts)

    def test_refuses_non_colonizing_block(self):
        for status in ("colonized", "fruiting", "resting"):
            bid = self.add_batch(f"KO-{status}", "King Oyster", status, chamber_id=1)
            self.assert_refused(bid, 2, "not colonizing")
        closed = self.add_batch("KO-done", "King Oyster", "contaminated", chamber_id=None,
                                colonization_chamber_id=INCUBATOR_ID)
        self.assert_refused(closed, 2, "already closed")

    def test_refuses_retired_incubation_unknown_chamber_and_early_date(self):
        bid = self.colonizing(days_ago=5)
        self.sql("UPDATE chambers SET retired_at='2026-01-15' WHERE id=1")
        self.assert_refused(bid, 1, "retired")
        self.assert_refused(bid, INCUBATOR_ID, "incubation chamber")
        self.assert_refused(bid, 99, "Pick a fruiting chamber")
        self.assert_refused(bid, 2, "before KO-001 went in",
                            date=str(TODAY - timedelta(days=6)))

    def test_page_lists_colonizing_blocks_and_fruiting_chambers(self):
        self.colonizing("KO-001", days_ago=12)
        self.add_batch("KO-002", "King Oyster", "fruiting", chamber_id=2)
        html = self.client.get("/quick").get_data(as_text=True)
        blocks = re.search(r'<select id="q-mbatch".*?</select>', html, re.S)[0]
        self.assertIn("KO-001 · King Oyster · day 12 · Test Incubator", blocks)
        self.assertNotIn("KO-002", blocks)
        tents = re.search(r'<select id="q-mchamber".*?</select>', html, re.S)[0]
        self.assertIn("Test Tent A", tents)
        self.assertIn("Test Tent B", tents)
        self.assertNotIn("Test Incubator", tents)


class TestNullChamberBlocks(Base):
    def test_harvest_and_end_lists_name_the_incubator(self):
        self.colonizing("KO-001")
        html = self.client.get("/quick").get_data(as_text=True)
        for sel in ("q-hbatch", "q-ebatch"):
            select = re.search(r'<select id="%s".*?</select>' % sel, html, re.S)[0]
            self.assertIn("KO-001 · King Oyster · colonizing · Test Incubator", select)

    def test_harvest_on_null_chamber_block(self):
        bid = self.colonizing(total_flushes=0, total_yield_g=0.0)
        r = self.post("harvest", {"batch_id": str(bid), "weight_g": "150"})
        self.assertEqual(r.status_code, 302)
        b = self.batch(bid)
        self.assertEqual((b["total_flushes"], b["total_yield_g"], b["chamber_id"]), (1, 150.0, None))

    def test_contaminated_in_incubation(self):
        bid = self.colonizing()
        r = self.post("end", {"batch_id": str(bid), "outcome": "contaminated", "note": "made-up green"})
        self.assertEqual(r.status_code, 302)
        b = self.batch(bid)
        self.assertEqual((b["status"], b["contamination_flag"], b["chamber_id"]), ("contaminated", 1, None))

    def test_dashboard_shows_colonizing_block_under_incubator(self):
        self.colonizing("KO-001")
        self.add_batch("KO-002", "King Oyster", "fruiting", chamber_id=1)
        # Legacy shape (before the VP fix): colonizing, chamber_id set, incubator set.
        legacy = self.add_batch("KO-003", "King Oyster", "colonizing", chamber_id=2,
                                colonization_chamber_id=INCUBATOR_ID, inoculation_date=str(TODAY))
        r = self.client.get(f"/?chamber_id={INCUBATOR_ID}")
        self.assertEqual(r.status_code, 200)
        html = r.get_data(as_text=True)
        self.assertIn('class="page-title">Test Incubator', html)
        self.assertIn("KO-001", html)
        self.assertIn("KO-003", html)
        self.assertNotIn("KO-002", html)
        self.assertNotIn("0% RH", html)                   # incubator has no humidity target
        self.assertIn(INCUBATOR_ID, pill_ids(html))       # still a pill
        tent_b = self.client.get("/?chamber_id=2").get_data(as_text=True)
        self.assertNotIn("KO-003", tent_b)                # colonizing: it is in the incubator
        self.assertNotIn("KO-001", tent_b)
        self.assertEqual(self.batch(legacy)["chamber_id"], 2)

    def test_dashboard_default_is_first_non_incubation_chamber(self):
        self.sql("UPDATE chambers SET chamber_type='Incubation' WHERE id=1")
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn('class="page-title">Test Tent B', html)
        self.assertEqual(pill_ids(html), [1, 2, INCUBATOR_ID])

    def test_batch_add_defaults_to_fruiting_chamber(self):
        self.sql("UPDATE chambers SET chamber_type='Incubation' WHERE id=1")
        html = self.client.get("/batch/add").get_data(as_text=True)
        select = re.search(r'<select name="chamber_id".*?</select>', html, re.S)[0]
        selected = re.search(r'<option value="(\d+)"\s*selected', select)
        self.assertEqual(selected.group(1), "2")

    def test_batch_detail_and_lists_render_with_null_chamber(self):
        bid = self.colonizing("KO-001")
        r = self.client.get(f"/batch/{bid}")
        self.assertEqual(r.status_code, 200)
        self.assertIn("KO-001", r.get_data(as_text=True))
        r = self.client.get("/batches")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Test Incubator", r.get_data(as_text=True))

    def test_forecast_follows_location(self):
        self.colonizing("KO-001")
        conn = sqlite3.connect(self.db)
        conn.row_factory = sqlite3.Row
        try:
            inc = mushroom_app._build_harvest_forecast(conn, chamber_id=INCUBATOR_ID)
            tent = mushroom_app._build_harvest_forecast(conn, chamber_id=1)
            every = mushroom_app._build_harvest_forecast(conn)
        finally:
            conn.close()
        labels = lambda rows: [r.get("label") for r in rows]
        self.assertIn("KO-001", labels(inc))
        self.assertNotIn("KO-001", labels(tent))
        self.assertIn("KO-001", labels(every))

    def test_cli_status_lists_block_under_incubator(self):
        self.colonizing("KO-001")
        lines = []
        with mock.patch.object(mushroom_tracker, "_info", lambda m="": lines.append(m)), \
                mock.patch.object(mushroom_tracker, "_hdr", lambda m="": lines.append("## " + m)):
            mushroom_tracker.cmd_status(None)
        text = "\n".join(lines)
        self.assertIn("KO-001", text.split("## Dashboard - Test Incubator")[1])

    def test_briefing_snapshot_uses_location(self):
        import importlib.util
        bid = self.colonizing("KO-001")
        spec = importlib.util.find_spec("mushroom_agent")
        if spec is None:
            self.skipTest("mushroom_agent not importable")
        agent = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(agent)
        except Exception as exc:   # optional deps missing on this machine
            self.skipTest(f"mushroom_agent import failed: {exc}")
        conn = sqlite3.connect(self.db)
        conn.row_factory = sqlite3.Row
        try:
            rows = agent._get_active_batches(conn)
        finally:
            conn.close()
        row = next(r for r in rows if r["id"] == bid)
        self.assertEqual((row["chamber_id"], row["location_chamber_id"], row["chamber_name"]),
                         (None, INCUBATOR_ID, "Test Incubator"))


class TestChamberEditKeepsType(Base):
    def test_unlisted_type_is_preselected(self):
        html = self.client.get(f"/chambers/{INCUBATOR_ID}/edit").get_data(as_text=True)
        self.assertRegex(html, r'<option value="Incubation" selected>Incubation</option>')



# ── Round 2 (reviewer conditions) ─────────────────────────────────────────────

class TestStatusButtonNeedsMove(Base):
    def test_null_chamber_block_cannot_skip_the_move(self):
        bid = self.colonizing()
        for status in ("colonized", "pinning", "fruiting", "resting"):
            r = self.client.post(f"/batch/{bid}/update", data={"status": status}, follow_redirects=True)
            self.assertIn("Move to fruiting", r.get_data(as_text=True), status)
            b = self.batch(bid)
            self.assertEqual((b["status"], b["chamber_id"], b["colonization_end_date"]),
                             ("colonizing", None, None), status)

    def test_ending_states_still_allowed(self):
        for status in ("done", "contaminated", "aborted"):
            bid = self.colonizing(f"KO-{status}")
            self.client.post(f"/batch/{bid}/update", data={"status": status})
            self.assertEqual(self.batch(bid)["status"], status)

    def test_block_with_chamber_still_advances(self):
        bid = self.add_batch("KO-010", "King Oyster", "colonized", chamber_id=2)
        self.client.post(f"/batch/{bid}/update", data={"status": "pinning"})
        self.assertEqual(self.batch(bid)["status"], "pinning")


class TestBatchEditNullChamber(Base):
    FORM = {"species": "King Oyster", "inoculation_date": "2026-01-01"}

    def edit(self, bid, **over):
        data = {"label": self.batch(bid)["label"], **self.FORM, **over}
        return self.client.post(f"/batch/{bid}/edit", data=data)

    def test_form_offers_none_yet_preselected(self):
        bid = self.colonizing()
        html = self.client.get(f"/batch/{bid}/edit").get_data(as_text=True)
        select = re.search(r'<select name="chamber_id".*?</select>', html, re.S)[0]
        self.assertRegex(select, r'<option value="" selected>— none yet \(in incubation\) —</option>')
        self.assertNotRegex(select, r'value="\d+"\s*selected')
        self.assertIn('name="target_temp" id="targetTemp" step="0.5"', html)
        temp = re.search(r'name="target_temp".*?value="([^"]*)"', html, re.S).group(1)
        self.assertEqual(temp, "60.0")          # species targets from the fixture below

    def test_save_keeps_chamber_and_blank_targets_null(self):
        bid = self.colonizing(target_temp_f=None, target_humidity_rh=None, targets_source=None)
        html = self.client.get(f"/batch/{bid}/edit").get_data(as_text=True)
        self.assertNotIn('value="None"', html)
        r = self.edit(bid, chamber_id="", colonization_chamber_id=str(INCUBATOR_ID),
                      target_temp="", target_humidity="", notes="made-up edit")
        self.assertEqual(r.status_code, 302)
        b = self.batch(bid)
        self.assertEqual((b["chamber_id"], b["colonization_chamber_id"], b["target_temp_f"],
                          b["target_humidity_rh"], b["targets_source"], b["notes"]),
                         (None, INCUBATOR_ID, None, None, None, "made-up edit"))

    def test_typed_targets_become_manual(self):
        bid = self.colonizing(target_temp_f=None, target_humidity_rh=None, targets_source=None)
        self.edit(bid, chamber_id="", colonization_chamber_id=str(INCUBATOR_ID),
                  target_temp="61", target_humidity="88")
        b = self.batch(bid)
        self.assertEqual((b["chamber_id"], b["target_temp_f"], b["target_humidity_rh"], b["targets_source"]),
                         (None, 61.0, 88.0, "manual"))

    def test_hidden_input_posts_real_chamber(self):
        # Only one chamber on the list: the form uses hidden inputs.
        self.sql("DELETE FROM chambers WHERE id IN (1, 2)")
        bid = self.colonizing()
        html = self.client.get(f"/batch/{bid}/edit").get_data(as_text=True)
        self.assertIn('<input type="hidden" name="chamber_id" value="">', html)
        self.edit(bid, chamber_id="", colonization_chamber_id=str(INCUBATOR_ID),
                  target_temp="60", target_humidity="90")
        self.assertEqual(self.batch(bid)["chamber_id"], None)

    def test_picking_a_chamber_sets_it(self):
        bid = self.colonizing()
        self.edit(bid, chamber_id="2", colonization_chamber_id=str(INCUBATOR_ID),
                  target_temp="60", target_humidity="90")
        self.assertEqual(self.batch(bid)["chamber_id"], 2)

    def setUp(self):
        super().setUp()
        self.sql("UPDATE chambers SET target_temp_f=NULL WHERE id=?", (INCUBATOR_ID,))

    def colonizing(self, label="KO-001", days_ago=20, **cols):
        cols = {"target_temp_f": 60.0, "target_humidity_rh": 90.0, "targets_source": "species", **cols}
        return super().colonizing(label, days_ago, **cols)


class TestAgentInChamber(Base):
    def load_agent(self):
        import importlib.util
        spec = importlib.util.find_spec("mushroom_agent")
        agent = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(agent)
        except Exception as exc:
            self.skipTest(f"mushroom_agent import failed: {exc}")
        return agent

    def test_in_chamber_follows_status(self):
        agent = self.load_agent()
        inc = self.colonizing("VP-001")
        moved = self.add_batch("PPO-001", "Princess Pearl", "colonized", chamber_id=2)  # no fruiting_start_date
        legacy = self.add_batch("KO-002", "King Oyster", "colonizing", chamber_id=2,
                                fruiting_start_date="2026-01-01")
        conn = sqlite3.connect(self.db)
        conn.row_factory = sqlite3.Row
        try:
            rows = {r["id"]: r for r in agent._get_active_batches(conn)}
        finally:
            conn.close()
        self.assertFalse(rows[inc]["in_chamber"])
        self.assertTrue(rows[moved]["in_chamber"])
        self.assertFalse(rows[legacy]["in_chamber"])
        for status, expected in (("colonizing", False), ("colonized", True), ("pinning", True),
                                 ("fruiting", True), ("resting", True), ("done", False),
                                 ("contaminated", False), ("aborted", False), (None, False)):
            self.assertIs(agent._in_fruiting_chamber(status), expected, status)
        # colonized + in chamber uses fruiting guardrails
        self.assertEqual(agent._batch_guardrails("colonized", "", True),
                         agent._batch_guardrails("fruiting", "", False))


class TestNullHumidityTarget(Base):
    def test_env_log_renders_null_not_none(self):
        self.sql("DELETE FROM chambers WHERE id IN (1, 2)")      # only the incubator left
        html = self.client.get("/env/log").get_data(as_text=True)
        self.assertIn("const TGT_HUM  = null;", html)
        self.assertNotIn("None", html)
        self.assertNotIn("0% RH", html)

    def test_chambers_list_shows_dash(self):
        html = self.client.get("/chambers").get_data(as_text=True)
        self.assertNotIn("None%", html)

    def test_chamber_edit_keeps_blank_humidity_null(self):
        html = self.client.get(f"/chambers/{INCUBATOR_ID}/edit").get_data(as_text=True)
        self.assertNotIn('value="None"', html)
        self.client.post(f"/chambers/{INCUBATOR_ID}/edit",
                         data={"name": "Test Incubator", "chamber_type": "Incubation",
                               "target_temp": "72", "target_humidity": ""})
        self.assertEqual(query(self.db, "SELECT chamber_type, target_temp_f, target_humidity_rh "
                                        "FROM chambers WHERE id=?", (INCUBATOR_ID,)),
                         [("Incubation", 72.0, None)])
        self.client.post("/chambers/2/edit", data={"name": "Test Tent B", "target_temp": "65",
                                                   "target_humidity": "85"})
        self.assertEqual(query(self.db, "SELECT target_humidity_rh FROM chambers WHERE id=2"), [(85.0,)])


class TestRetireGuard(Base):
    def retire_post(self, cid, name):
        return self.client.post(f"/chambers/{cid}/edit", data={"name": name, "target_temp": "70",
                                                               "target_humidity": "90",
                                                               "retired_at": "2026-02-01"},
                                follow_redirects=True)

    def retired_at(self, cid):
        return query(self.db, "SELECT retired_at FROM chambers WHERE id=?", (cid,))[0][0]

    def test_refuses_incubator_with_colonizing_blocks(self):
        self.colonizing("VP-001")
        self.colonizing("VP-002")
        html = self.client.post(f"/chambers/{INCUBATOR_ID}/edit",
                                data={"name": "Test Incubator", "chamber_type": "Incubation",
                                      "target_temp": "72", "retired_at": "2026-02-01"},
                                follow_redirects=True).get_data(as_text=True)
        self.assertIn("still holds open blocks: VP-001, VP-002", html)
        self.assertIsNone(self.retired_at(INCUBATOR_ID))

    def test_refuses_tent_with_fruiting_block_but_not_colonizing_one(self):
        self.add_batch("PPO-001", "Princess Pearl", "colonized", chamber_id=1)
        html = self.retire_post(1, "Test Tent A").get_data(as_text=True)
        self.assertIn("PPO-001", html)
        self.assertIsNone(self.retired_at(1))
        # Colonizing block with a fruiting chamber set but sitting in the incubator: not in tent 2.
        self.add_batch("KO-003", "King Oyster", "colonizing", chamber_id=2,
                       colonization_chamber_id=INCUBATOR_ID)
        self.add_batch("KO-004", "King Oyster", "done", chamber_id=2)
        self.retire_post(2, "Test Tent B")
        self.assertEqual(self.retired_at(2), "2026-02-01")

    def test_chambers_list_counts_by_location(self):
        self.colonizing("VP-001")
        self.add_batch("KO-003", "King Oyster", "colonizing", chamber_id=2,
                       colonization_chamber_id=INCUBATOR_ID)
        self.add_batch("KO-004", "King Oyster", "contaminated", chamber_id=2)
        self.add_batch("PPO-001", "Princess Pearl", "fruiting", chamber_id=2)
        conn = sqlite3.connect(self.db)
        try:
            loc = mushroom_tracker.location_chamber_sql("")
            counts = dict(conn.execute(
                f"SELECT {loc}, COUNT(*) FROM batches WHERE status NOT IN ('done','contaminated','aborted') "
                f"GROUP BY {loc}").fetchall())
        finally:
            conn.close()
        self.assertEqual(counts, {INCUBATOR_ID: 2, 2: 1})
        with mock.patch.object(mushroom_app, "render_template", lambda *a, **k: k) as _:
            ctx = mushroom_app.chambers_list()
        self.assertEqual(ctx["batch_counts"], {INCUBATOR_ID: 2, 2: 1})


class TestMoveKeepsManualTargets(Base):
    def test_manual_targets_kept(self):
        bid = self.colonizing(target_temp_f=63.0, target_humidity_rh=91.0, targets_source="manual")
        r = self.post("move", {"batch_id": str(bid), "chamber_id": "2"}, follow_redirects=True)
        self.assertIn("Kept your manual targets (63 F / 91 % RH)", r.get_data(as_text=True))
        b = self.batch(bid)
        self.assertEqual((b["status"], b["chamber_id"], b["target_temp_f"], b["target_humidity_rh"],
                          b["targets_source"]), ("colonized", 2, 63.0, 91.0, "manual"))
        self.assertIs(json.loads(self.log_rows()[0]["values_json"])["targets"]["kept_manual"], True)

    def test_species_targets_re_resolved(self):
        bid = self.colonizing(target_temp_f=None, target_humidity_rh=None, targets_source=None)
        self.post("move", {"batch_id": str(bid), "chamber_id": "2"})
        b = self.batch(bid)
        self.assertEqual((b["target_temp_f"], b["targets_source"]), (60.0, "species"))


if __name__ == "__main__":
    unittest.main()
