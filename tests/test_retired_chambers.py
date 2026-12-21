"""Tests for retired chambers (B-009) on a temp DB. All data here is made up."""
import os
import re
import sqlite3
import sys
import types
import unittest
from unittest import mock

from tests.helpers import init_temp_db, query
# Reuse the mushroom_app that test_quick_entry imported with the scheduler
# stubbed; a plain "import mushroom_app" here would load a second copy.
from tests.test_quick_entry import QuickEntryBase, mushroom_app

import mushroom_tracker


def retire(db, chamber_id, day="2026-01-15"):
    conn = sqlite3.connect(db)
    conn.execute("UPDATE chambers SET retired_at=? WHERE id=?", (day, chamber_id))
    conn.commit()
    conn.close()


def pill_ids(html):
    return [int(x) for x in re.findall(r'href="/\?chamber_id=(\d+)"', html)]


class TestSchema5(QuickEntryBase):
    def version(self):
        return query(self.db, "SELECT value FROM _meta WHERE key='schema_version'")[0][0]

    def chamber_cols(self):
        return [r[1] for r in query(self.db, "PRAGMA table_info(chambers)")]

    def test_upgrade_from_schema_4_is_additive_and_idempotent(self):
        conn = sqlite3.connect(self.db)
        conn.execute("ALTER TABLE chambers DROP COLUMN retired_at")
        conn.execute("UPDATE _meta SET value='4' WHERE key='schema_version'")
        conn.commit(); conn.close()
        self.assertNotIn("retired_at", self.chamber_cols())
        before = query(self.db, "SELECT * FROM chambers ORDER BY id")
        init_temp_db(self.db)
        self.assertEqual(mushroom_tracker.SCHEMA_VERSION, "7")
        self.assertEqual(self.version(), "7")
        self.assertEqual(self.chamber_cols()[-1], "retired_at")
        after = query(self.db, "SELECT * FROM chambers ORDER BY id")
        self.assertEqual([r[:-1] for r in after], before)
        self.assertEqual([r[-1] for r in after], [None, None])   # existing chambers stay active
        init_temp_db(self.db)                                   # second run changes nothing
        self.assertEqual(self.version(), "7")
        self.assertEqual(query(self.db, "SELECT * FROM chambers ORDER BY id"), after)
        self.assertEqual(self.chamber_cols().count("retired_at"), 1)

    def test_never_lowers_version(self):
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE _meta SET value='9' WHERE key='schema_version'")
        conn.commit(); conn.close()
        init_temp_db(self.db)
        self.assertEqual(self.version(), "9")


class TestActiveChamberHelpers(QuickEntryBase):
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

    def test_active_chambers_skips_retired(self):
        retire(self.db, 1)
        self.assertEqual([r["id"] for r in mushroom_tracker.active_chambers(self.conn())], [2])
        rows = mushroom_tracker.active_chambers(self.conn(), "id, name")
        self.assertEqual([tuple(r) for r in rows], [(2, "Test Tent B")])

    def test_default_chamber_is_first_active(self):
        self.assertEqual(mushroom_tracker.default_chamber(self.conn())["id"], 1)
        retire(self.db, 1)
        self.assertEqual(mushroom_tracker.default_chamber(self.conn())["id"], 2)

    def test_default_chamber_falls_back_when_all_retired(self):
        retire(self.db, 1); retire(self.db, 2)
        self.assertEqual(mushroom_tracker.active_chambers(self.conn()), [])
        self.assertEqual(mushroom_tracker.default_chamber(self.conn())["id"], 1)
        self.assertEqual(mushroom_app.get_primary_chamber()["id"], 1)

    def test_get_primary_chamber_skips_retired(self):
        retire(self.db, 1)
        self.assertEqual(mushroom_app.get_primary_chamber()["id"], 2)

    def test_default_chamber_none_without_chambers(self):
        c = self.conn()
        c.execute("DELETE FROM chambers"); c.commit()
        self.assertIsNone(mushroom_tracker.default_chamber(c))

    def test_is_retired(self):
        self.assertTrue(mushroom_tracker.is_retired({"retired_at": "2026-01-15"}))
        self.assertFalse(mushroom_tracker.is_retired({"retired_at": None}))
        self.assertFalse(mushroom_tracker.is_retired({"name": "no column"}))


class TestDashboard(QuickEntryBase):
    def setUp(self):
        super().setUp()
        conn = sqlite3.connect(self.db)
        conn.execute("INSERT INTO chambers (id, name) VALUES (3, 'Test Tent C')")
        conn.commit(); conn.close()

    def test_default_skips_retired_first_chamber_and_hides_its_pill(self):
        retire(self.db, 1)
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        html = r.get_data(as_text=True)
        self.assertIn('class="page-title">Test Tent B', html)
        self.assertEqual(pill_ids(html), [2, 3])
        self.assertNotIn("Test Tent A", html)

    def test_explicit_retired_chamber_still_renders(self):
        retire(self.db, 1)
        r = self.client.get("/?chamber_id=1")
        self.assertEqual(r.status_code, 200)
        html = r.get_data(as_text=True)
        self.assertIn('class="page-title">Test Tent A', html)
        self.assertIn("retired 2026-01-15", html)
        self.assertEqual(pill_ids(html), [2, 3])

    def test_all_retired_falls_back_to_first(self):
        for cid in (1, 2, 3):
            retire(self.db, cid)
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn('class="page-title">Test Tent A', r.get_data(as_text=True))


class TestQuickEntryRetired(QuickEntryBase):
    # B-010: new blocks have no fruiting-chamber picker; the retired checks now
    # apply to the incubation chamber (new block) and the move-to-fruiting picker.
    WITH_INCUBATOR = True

    def block(self):
        return self.post("block", {"code": "BO", "sourcing": "own", "wet_weight_g": "1300", "count": "1"})

    def test_retired_incubator_is_not_used_and_writes_nothing(self):
        retire(self.db, 9)
        before = self.counts()
        r = self.block()
        self.assertEqual(r.status_code, 400)
        self.assertIn("No incubation chamber", r.get_data(as_text=True))
        self.assertEqual(self.counts(), before)

    def test_active_incubator_still_accepted(self):
        retire(self.db, 1)
        r = self.block()
        self.assertEqual(r.status_code, 302)
        self.assertEqual(query(self.db, "SELECT chamber_id, colonization_chamber_id FROM batches")[0], (None, 9))

    def test_page_lists_only_active_chambers(self):
        retire(self.db, 1)
        html = self.client.get("/quick").get_data(as_text=True)
        select = re.search(r'<select id="q-mchamber".*?</select>', html, re.S)[0]
        self.assertNotIn("Test Tent A", select)
        self.assertIn("Test Tent B", select)
        self.assertNotIn("Test Incubator", select)


class TestBatchFormAndChamberEdit(QuickEntryBase):
    def test_batch_add_form_and_post_skip_retired(self):
        retire(self.db, 1)
        conn = sqlite3.connect(self.db)
        conn.execute("INSERT INTO chambers (id, name) VALUES (3, 'Test Tent C')")
        conn.commit(); conn.close()
        html = self.client.get("/batch/add").get_data(as_text=True)
        select = re.search(r'<select name="chamber_id".*?</select>', html, re.S)[0]
        self.assertNotIn("Test Tent A", select)
        r = self.client.post("/batch/add", data={"label": "T-1", "species": "Test Species",
                                                 "chamber_id": "1"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(query(self.db, "SELECT COUNT(*) FROM batches")[0][0], 0)

    def test_chamber_edit_sets_and_clears_retired(self):
        data = {"name": "Test Tent A", "target_temp": "70", "target_humidity": "90"}
        self.client.post("/chambers/1/edit", data={**data, "retired_at": "2026-02-01"})
        self.assertEqual(query(self.db, "SELECT retired_at FROM chambers WHERE id=1")[0][0], "2026-02-01")
        html = self.client.get("/chambers").get_data(as_text=True)
        self.assertIn("retired 2026-02-01", html)
        self.client.post("/chambers/1/edit", data={**data, "retired_at": "not a date"})
        self.assertEqual(query(self.db, "SELECT retired_at FROM chambers WHERE id=1")[0][0], "2026-02-01")
        self.client.post("/chambers/1/edit", data={**data, "retired_at": ""})
        self.assertIsNone(query(self.db, "SELECT retired_at FROM chambers WHERE id=1")[0][0])


class TestAlerts(QuickEntryBase):
    def test_retired_chamber_raises_no_alert(self):
        self.add_batch("T-001", species="Test Species", chamber_id=1)
        retire(self.db, 1)
        conn = sqlite3.connect(self.db); conn.row_factory = sqlite3.Row
        try:
            with mock.patch.object(mushroom_app, "_get_app_setting", return_value="1"), \
                 mock.patch.object(mushroom_app, "_lookup_timeline",
                                   side_effect=AssertionError("retired chamber was checked")):
                mushroom_app._check_env_alerts(conn, 1, 150.0, 5.0)
        finally:
            conn.close()


class TestRetireChangeset(QuickEntryBase):
    """The change-set op the lead will use to retire a chamber applies cleanly."""

    def test_retire_op_applies_and_hides_chamber(self):
        import yaml
        import apply_changeset
        cs = {"id": "test-retire", "approval": "A-9999", "author": "test",
              "created": "2026-01-01", "description": "made-up retire",
              "schema_version": "7",
              "ops": [{"op": "update", "table": "chambers", "where": {"id": 1},
                       "values": {"retired_at": "2026-01-15"}, "expect_rows": 1}]}
        path = self.db.parent / "cs.yaml"
        path.write_text(yaml.safe_dump(cs), encoding="utf-8")
        out = []
        rc = apply_changeset.run(path, self.db, dry_run=False,
                                 backup_dir=self.db.parent / "backups", out=out.append)
        self.assertEqual(rc, 0, out)
        self.assertEqual(query(self.db, "SELECT retired_at FROM chambers WHERE id=1")[0][0], "2026-01-15")
        self.assertEqual(pill_ids(self.client.get("/").get_data(as_text=True)), [])  # one active left: no pills
        self.assertEqual(query(self.db, "SELECT COUNT(*) FROM chambers")[0][0], 2)    # nothing deleted


class TestEnvHistory(QuickEntryBase):
    def test_default_skips_retired_but_retired_still_selectable(self):
        retire(self.db, 1)
        html = self.client.get("/env/history").get_data(as_text=True)
        self.assertIn('class="page-sub">Test Tent B ', html)       # default is first active
        self.assertIn("Test Tent A (retired)", html)                 # still in the picker
        html = self.client.get("/env/history?chamber_id=1").get_data(as_text=True)
        self.assertIn('class="page-sub">Test Tent A ', html)


class TestBatchEdit(QuickEntryBase):
    def setUp(self):
        super().setUp()
        conn = sqlite3.connect(self.db)
        conn.execute("INSERT INTO chambers (id, name) VALUES (3, 'Test Tent C')")
        conn.commit(); conn.close()

    def edit(self, batch_id, **over):
        data = {"label": self.batch(batch_id)["label"], "species": "Test Species",
                "target_temp": "70", "target_humidity": "90", **over}
        return self.client.post(f"/batch/{batch_id}/edit", data=data)

    def form_select(self, batch_id, name):
        html = self.client.get(f"/batch/{batch_id}/edit").get_data(as_text=True)
        return re.search(rf'<select name="{name}".*?</select>', html, re.S)[0]

    def test_batch_in_retired_chamber_keeps_it_and_saves(self):
        bid = self.add_batch("BO-901", chamber_id=1)
        retire(self.db, 1)
        select = self.form_select(bid, "chamber_id")
        self.assertRegex(select, r'value="1"\s*selected')
        self.assertIn("(retired)", select)
        r = self.edit(bid, chamber_id="1", notes="made-up edit")
        self.assertEqual(r.status_code, 302)
        row = self.batch(bid)
        self.assertEqual((row["chamber_id"], row["notes"]), (1, "made-up edit"))

    def test_refuses_moving_active_batch_into_retired_chamber(self):
        bid = self.add_batch("BO-902", chamber_id=2)
        retire(self.db, 1)
        self.assertNotIn("Test Tent A", self.form_select(bid, "chamber_id"))
        r = self.edit(bid, chamber_id="1", notes="should not save")
        self.assertEqual(r.status_code, 302)
        self.assertIn(f"/batch/{bid}/edit", r.headers["Location"])
        row = self.batch(bid)
        self.assertEqual((row["chamber_id"], row["notes"]), (2, None))
        r = self.edit(bid, chamber_id="2", colonization_chamber_id="1")
        self.assertIsNone(self.batch(bid)["colonization_chamber_id"])

    def test_edit_keeps_colonization_chamber_equal_to_primary(self):
        retire(self.db, 1)                       # primary shifts from 1 to 2
        bid = self.add_batch("BO-903", chamber_id=3, colonization_chamber_id=2)
        self.assertEqual(mushroom_app.get_primary_chamber()["id"], 2)
        select = self.form_select(bid, "colonization_chamber_id")
        self.assertRegex(select, r'value="2"\s*selected')
        self.assertEqual(self.edit(bid, chamber_id="3", colonization_chamber_id="2").status_code, 302)
        self.assertEqual(self.batch(bid)["colonization_chamber_id"], 2)

    def test_add_form_hides_default_from_colonization(self):
        retire(self.db, 1)
        html = self.client.get("/batch/add").get_data(as_text=True)
        select = re.search(r'<select name="colonization_chamber_id".*?</select>', html, re.S)[0]
        self.assertNotIn('value="2"', select)    # default fruiting chamber
        self.assertIn('value="3"', select)
        self.assertNotIn('value="1"', select)    # retired


class TestChamberSuggest(QuickEntryBase):
    def test_skips_retired(self):
        retire(self.db, 1)
        prompts = []

        class FakeMessages:
            def create(self, **kw):
                prompts.append(kw["messages"][0]["content"])
                text = '{"recommended_chamber_id": 2, "chamber_scores": []}'
                return types.SimpleNamespace(content=[types.SimpleNamespace(text=text)])

        fake = types.ModuleType("anthropic")
        fake.Anthropic = lambda api_key=None: types.SimpleNamespace(messages=FakeMessages())
        with mock.patch.dict(sys.modules, {"anthropic": fake}), \
             mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test-not-a-key"}), \
             mock.patch.object(mushroom_app, "_TRACKER_AVAILABLE", False):
            r = self.client.post("/api/chamber-suggest", json={"species": "Test Species"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual([c["id"] for c in r.get_json()["chambers"]], [2])
        self.assertNotIn("Test Tent A", prompts[0])


class TestRetiredLabels(QuickEntryBase):
    def test_env_import_marks_retired(self):
        retire(self.db, 1)
        html = self.client.get("/env/import").get_data(as_text=True)
        self.assertIn("Test Tent A (retired)", html)
        self.assertIn("Test Tent B", html)

    def test_govee_setup_marks_retired_mapping(self):
        retire(self.db, 1)
        conn = sqlite3.connect(self.db)
        conn.execute("INSERT INTO govee_devices (device_id, sku, device_name, chamber_id) "
                     "VALUES ('TEST-DEV-1', 'H0000', 'Test Sensor', 1)")
        conn.commit(); conn.close()
        with mock.patch.object(mushroom_app, "_get_govee_key", return_value=None):
            html = self.client.get("/env/govee").get_data(as_text=True)
        self.assertRegex(html, r'value="1" selected>\s*Test Tent A \(retired\)')


if __name__ == "__main__":
    unittest.main()
