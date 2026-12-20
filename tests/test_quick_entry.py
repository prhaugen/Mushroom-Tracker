"""Tests for the /quick page (B-005) on a temp DB. All data here is made up."""
import io
import json
import os
import re
import sqlite3
import sys
import tempfile
import types
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from tests.helpers import ROOT, init_temp_db, query

import mushroom_tracker
import quick_entry
import labels  # noqa: F401  B-026: import before the patch.dict below, which drops modules first
               # imported inside it, so tests patch the same labels module the app uses

# Importing mushroom_app starts the APScheduler; stub it so tests never run jobs.
_fake_agent = types.ModuleType("mushroom_agent")
_fake_agent.init_scheduler = lambda app: None
with mock.patch.dict(sys.modules, {"mushroom_agent": _fake_agent}):
    import mushroom_app  # noqa: E402

TODAY = str(date.today())
COUNT_TABLES = ("batches", "flushes", "batch_notes", "entry_log")


INCUBATOR_ID = 9   # made-up incubation chamber added when WITH_INCUBATOR is set


class QuickEntryBase(unittest.TestCase):
    WITH_INCUBATOR = False   # B-010: new blocks need an active incubation chamber

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "quick_test.db"
        init_temp_db(self.db)
        for patcher in (
            mock.patch.object(mushroom_app, "DB_PATH_PROD", self.db),
            mock.patch.object(mushroom_app, "DB_PATH_SANDBOX", self.db),
            mock.patch.object(mushroom_tracker, "DB_PATH", self.db),
            mock.patch.object(mushroom_tracker, "_seed_species_db", lambda c: None),
            mock.patch.dict(os.environ, {}, clear=False),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        os.environ.pop("MUSHROOM_OPS_DIR", None)
        # Never touch the live DB.
        self.assertEqual(Path(mushroom_app.active_db_path()), self.db)
        self.assertNotEqual(self.db.name, "mushroom_data.db")

        conn = sqlite3.connect(self.db)
        conn.execute("INSERT INTO chambers (id, name) VALUES (1, 'Test Tent A'), (2, 'Test Tent B')")
        if self.WITH_INCUBATOR:
            conn.execute("INSERT INTO chambers (id, name, chamber_type, target_temp_f, target_humidity_rh) "
                         "VALUES (?, 'Test Incubator', 'Incubation', 72, NULL)", (INCUBATOR_ID,))
        conn.commit()
        conn.close()
        mushroom_app.app.config["TESTING"] = True
        self.client = mushroom_app.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    # helpers
    def add_batch(self, label, species="Test Species", status="fruiting", **cols):
        cols = {"chamber_id": 1, "label": label, "species": species, "status": status, **cols}
        conn = sqlite3.connect(self.db)
        cur = conn.execute(f"INSERT INTO batches ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                           tuple(cols.values()))
        conn.commit()
        conn.close()
        return cur.lastrowid

    def counts(self):
        return {t: query(self.db, f"SELECT COUNT(*) FROM {t}")[0][0] for t in COUNT_TABLES}

    def batch(self, batch_id):
        conn = sqlite3.connect(self.db)
        conn.row_factory = sqlite3.Row
        row = dict(conn.execute("SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone())
        conn.close()
        return row

    def log_rows(self):
        conn = sqlite3.connect(self.db)
        conn.row_factory = sqlite3.Row
        rows = [dict(r) for r in conn.execute("SELECT * FROM entry_log ORDER BY id")]
        conn.close()
        return rows

    def fresh_token(self, action="block", client=None):
        html = (client or self.client).get("/quick").get_data(as_text=True)
        m = re.search(r'action="/quick/%s">\s*<input type="hidden" name="form_token" value="([^"]+)"' % action, html)
        self.assertIsNotNone(m, "form token not rendered")
        return m.group(1)

    def post(self, action, data, token=True, **kw):
        data = dict(data)
        if token and "form_token" not in data:
            data["form_token"] = self.fresh_token(action)
        return self.client.post(f"/quick/{action}", data=data, **kw)


class TestSchema(QuickEntryBase):
    def test_fresh_db_has_entry_log_and_current_version(self):
        self.assertEqual(mushroom_tracker.SCHEMA_VERSION, "6")
        self.assertEqual(query(self.db, "SELECT value FROM _meta WHERE key='schema_version'")[0][0], "6")
        cols = [r[1] for r in query(self.db, "PRAGMA table_info(entry_log)")]
        self.assertEqual(cols, ["id", "logged_at", "action", "batch_label", "values_json",
                                "row_ids_json", "source", "reviewed_at", "form_token"])
        self.assertIn("wet_weight_g", [r[1] for r in query(self.db, "PRAGMA table_info(batches)")])
        self.assertTrue(query(self.db, "SELECT 1 FROM sqlite_master WHERE name='idx_entry_log_form_token' "
                                       "AND sql LIKE 'CREATE UNIQUE%'"))

    def test_version_2_db_upgrades_and_never_downgrades(self):
        # Build a schema-2 shaped DB: no entry_log, no wet_weight_g, version "2".
        conn = sqlite3.connect(self.db)
        conn.execute("DROP TABLE entry_log")
        conn.execute("ALTER TABLE batches DROP COLUMN wet_weight_g")
        conn.execute("UPDATE _meta SET value='2' WHERE key='schema_version'")
        conn.commit(); conn.close()
        self.add_batch("OLD-001", status="resting", total_flushes=2, total_yield_g=410.0, notes="made-up")
        before = query(self.db, "SELECT * FROM batches ORDER BY id")
        init_temp_db(self.db)
        self.assertEqual(query(self.db, "SELECT value FROM _meta WHERE key='schema_version'")[0][0], "6")
        self.assertTrue(query(self.db, "SELECT 1 FROM sqlite_master WHERE name='entry_log'"))
        cols = [r[1] for r in query(self.db, "PRAGMA table_info(batches)")]
        self.assertEqual(cols[-1], "wet_weight_g")
        after = query(self.db, "SELECT * FROM batches ORDER BY id")
        self.assertEqual([row[:-1] for row in after], before)      # existing rows untouched
        self.assertEqual([row[-1] for row in after], [None])
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE _meta SET value='9' WHERE key='schema_version'")
        conn.commit(); conn.close()
        init_temp_db(self.db)
        self.assertEqual(query(self.db, "SELECT value FROM _meta WHERE key='schema_version'")[0][0], "9")


class TestPages(QuickEntryBase):
    WITH_INCUBATOR = True
    def test_quick_page_lists_codes_chambers_and_open_batches(self):
        self.add_batch("KO-001", "King Oyster", "fruiting")
        self.add_batch("KO-002", "King Oyster", "done")
        r = self.client.get("/quick")
        self.assertEqual(r.status_code, 200)
        html = r.get_data(as_text=True)
        self.assertIn("next KO-003", html)
        self.assertIn("next LPAW-001", html)
        self.assertIn("Test Tent B", html)
        self.assertIn("KO-001 ·", html)
        self.assertNotIn("KO-002 ·", html)       # closed batches are not offered
        self.assertIn("Photos are off", html)
        self.assertIn('name="viewport"', html)

    def test_log_page_is_read_only_and_lists_entries(self):
        self.post("block", {"code": "BO", "sourcing": "own", "wet_weight_g": "1400",
                            "chamber_id": "1", "count": "1"})
        before = self.counts()
        r = self.client.get("/quick/log")
        self.assertEqual(r.status_code, 200)
        self.assertIn("BO-001", r.get_data(as_text=True))
        self.assertEqual(self.counts(), before)
        self.assertIn(self.client.post("/quick/log").status_code, (404, 405))
        self.assertEqual(self.counts(), before)


class TestNewBlock(QuickEntryBase):
    WITH_INCUBATOR = True
    def test_autonumber_single_then_count_of_three(self):
        for n in range(1, 6):
            self.add_batch(f"KO-{n:03d}", "King Oyster")
        self.add_batch("KO-test", "King Oyster")      # non-numeric suffix is ignored
        r = self.post("block", {"code": "KO", "sourcing": "bought", "wet_weight_g": "1450",
                                "chamber_id": "2", "count": "1"})
        self.assertEqual(r.status_code, 302)
        r = self.post("block", {"code": "KO", "sourcing": "own", "wet_weight_g": "1200",
                                "chamber_id": "1", "count": "3", "date": "2026-01-05"})
        self.assertEqual(r.status_code, 302)
        rows = query(self.db, "SELECT label, species, sourced_block, chamber_id, colonization_chamber_id, "
                              "inoculation_date, colonization_start_date, status, target_temp_f, target_humidity_rh "
                              "FROM batches WHERE label IN ('KO-006','KO-007','KO-008','KO-009') ORDER BY label")
        # B-010: chamber_id from the form is ignored; blocks go to the incubator.
        self.assertEqual(rows, [
            ("KO-006", "King Oyster", 1, None, 9, TODAY, TODAY, "colonizing", 60.0, 90.0),
            ("KO-007", "King Oyster", 0, None, 9, "2026-01-05", "2026-01-05", "colonizing", 60.0, 90.0),
            ("KO-008", "King Oyster", 0, None, 9, "2026-01-05", "2026-01-05", "colonizing", 60.0, 90.0),
            ("KO-009", "King Oyster", 0, None, 9, "2026-01-05", "2026-01-05", "colonizing", 60.0, 90.0),
        ])
        log = self.log_rows()
        self.assertEqual(len(log), 2)                 # one row per save, not per block
        self.assertEqual(log[1]["action"], "new_block")
        self.assertEqual(log[1]["batch_label"], "KO-007..KO-009")
        ids = json.loads(log[1]["row_ids_json"])
        self.assertEqual(len(ids["batches"]), 3)
        self.assertEqual(json.loads(log[1]["values_json"])["labels"], ["KO-007", "KO-008", "KO-009"])
        self.assertEqual(query(self.db, "SELECT wet_weight_g FROM batches WHERE id=?", (ids["batches"][0],)),
                         [(1200.0,)])
        notes = query(self.db, "SELECT body FROM batch_notes WHERE batch_id=?", (ids["batches"][0],))
        self.assertEqual(notes, [("Wet weight at logging: 1200 g (quick entry)",)])

    def test_prefixes_do_not_collide(self):
        self.add_batch("LPAW-004", "Lion's Paw")
        self.post("block", {"code": "LP", "sourcing": "own", "wet_weight_g": "1000", "chamber_id": "1"})
        self.post("block", {"code": "LPAW", "sourcing": "own", "wet_weight_g": "1000", "chamber_id": "1"})
        labels = [r[0] for r in query(self.db, "SELECT label FROM batches ORDER BY id")]
        self.assertEqual(labels, ["LPAW-004", "LP-001", "LPAW-005"])


class TestHarvest(QuickEntryBase):
    def test_harvest_matches_existing_flush_route(self):
        common = dict(status="fruiting", total_flushes=1, total_yield_g=300.0,
                      pinning_started_at="2026-01-02")
        quick_id = self.add_batch("BO-001", "Blue Oyster", **common)
        route_id = self.add_batch("BO-002", "Blue Oyster", **common)
        r = self.post("harvest", {"batch_id": str(quick_id), "weight_g": "250"})
        self.assertEqual(r.status_code, 302)
        # Same harvest through the existing form, with the defaults it pre-fills.
        self.client.post(f"/batch/{route_id}/flush/add",
                         data={"flush_number": "2", "weight_g": "250", "pinning_date": "2026-01-02"})
        cols = "flush_number, pinning_date, harvest_date, fresh_weight_g, quality_rating, notes"
        self.assertEqual(query(self.db, f"SELECT {cols} FROM flushes WHERE batch_id=?", (quick_id,)),
                         query(self.db, f"SELECT {cols} FROM flushes WHERE batch_id=?", (route_id,)))
        q, e = self.batch(quick_id), self.batch(route_id)
        for col in ("total_flushes", "total_yield_g", "status"):
            self.assertEqual(q[col], e[col], col)
        self.assertEqual((q["total_flushes"], q["total_yield_g"], q["status"]), (2, 550.0, "resting"))
        self.assertEqual(query(self.db, "SELECT harvest_date FROM flushes WHERE batch_id=?", (quick_id,))[0][0], TODAY)
        log = self.log_rows()
        self.assertEqual(len(log), 1)
        self.assertEqual((log[0]["action"], log[0]["batch_label"]), ("harvest", "BO-001"))

    def test_harvest_date_can_be_given(self):
        bid = self.add_batch("BO-001", "Blue Oyster")
        self.post("harvest", {"batch_id": str(bid), "weight_g": "100", "harvest_date": "2026-01-03"})
        self.assertEqual(query(self.db, "SELECT flush_number, harvest_date FROM flushes")[0], (1, "2026-01-03"))


class TestBlockEnded(QuickEntryBase):
    def test_each_outcome_matches_update_route_and_note_goes_to_batch_notes(self):
        for outcome in ("done", "contaminated", "aborted"):
            quick_id = self.add_batch(f"Q-{outcome}", status="resting")
            route_id = self.add_batch(f"R-{outcome}", status="resting")
            before = len(self.log_rows())
            r = self.post("end", {"batch_id": str(quick_id), "outcome": outcome,
                                  "note": f"made-up note {outcome}"})
            self.assertEqual(r.status_code, 302)
            self.client.post(f"/batch/{route_id}/update", data={"status": outcome})
            q, e = self.batch(quick_id), self.batch(route_id)
            for col in ("status", "block_end_date", "contamination_flag", "abort_flag", "abort_date"):
                self.assertEqual(q[col], e[col], f"{outcome}: {col}")
            self.assertEqual(q["status"], outcome)
            self.assertEqual(query(self.db, "SELECT body FROM batch_notes WHERE batch_id=?", (quick_id,)),
                             [(f"made-up note {outcome}",)])
            self.assertEqual(len(self.log_rows()), before + 1)
            self.assertEqual(self.log_rows()[-1]["action"], "block_ended")

    def test_no_note_writes_no_note_row(self):
        bid = self.add_batch("BO-001")
        self.post("end", {"batch_id": str(bid), "outcome": "done"})
        self.assertEqual(self.counts()["batch_notes"], 0)
        self.assertEqual(self.counts()["entry_log"], 1)


class TestValidation(QuickEntryBase):
    WITH_INCUBATOR = True
    def assert_rejected(self, action, data, **kw):
        before = self.counts()
        snapshot = query(self.db, "SELECT * FROM batches ORDER BY id")
        r = self.post(action, data, **kw)
        self.assertEqual(r.status_code, 400, data)
        self.assertIn("Nothing was saved", r.get_data(as_text=True))
        self.assertEqual(self.counts(), before, data)
        self.assertEqual(query(self.db, "SELECT * FROM batches ORDER BY id"), snapshot)
        return r

    def test_bad_new_block_input_writes_nothing(self):
        ok = {"code": "BO", "sourcing": "own", "wet_weight_g": "1400", "chamber_id": "1", "count": "1"}
        for bad in ({"wet_weight_g": "0"}, {"wet_weight_g": "-5"}, {"wet_weight_g": "20001"},
                    {"wet_weight_g": "abc"}, {"wet_weight_g": "nan"}, {"code": "XX"},
                    {"sourcing": ""}, {"count": "0"}, {"count": "500"},
                    {"date": "18/12/2026"}):
            self.assert_rejected("block", {**ok, **bad})

    def test_bad_harvest_writes_nothing(self):
        open_id = self.add_batch("BO-001", status="fruiting")
        closed_id = self.add_batch("BO-002", status="done")
        r = self.assert_rejected("harvest", {"batch_id": str(closed_id), "weight_g": "200"})
        self.assertIn("already closed", r.get_data(as_text=True))
        self.assert_rejected("harvest", {"batch_id": "9999", "weight_g": "200"})
        self.assert_rejected("harvest", {"batch_id": "", "weight_g": "200"})
        self.assert_rejected("harvest", {"batch_id": str(open_id), "weight_g": "0"})
        self.assert_rejected("harvest", {"batch_id": str(open_id), "weight_g": "25000"})

    def test_bad_block_ended_writes_nothing(self):
        open_id = self.add_batch("BO-001", status="fruiting")
        closed_id = self.add_batch("BO-002", status="contaminated")
        self.assert_rejected("end", {"batch_id": str(open_id), "outcome": "fruiting"})
        self.assert_rejected("end", {"batch_id": str(closed_id), "outcome": "done"})
        self.assert_rejected("end", {"batch_id": "9999", "outcome": "done"})

    def test_failed_log_write_rolls_back_data_rows(self):
        self.add_batch("BO-001")
        before = self.counts()
        conn = quick_entry._connect()
        try:
            with mock.patch.object(quick_entry, "_log_entry", side_effect=RuntimeError("boom")):
                with self.assertRaises(RuntimeError):
                    quick_entry.add_blocks(conn, {"code": "BO", "sourcing": "own",
                                                  "wet_weight_g": "1400", "chamber_id": "1", "count": "3",
                                                  "form_token": "direct-1"})
        finally:
            conn.close()
        self.assertEqual(self.counts(), before)


class TestPhoto(QuickEntryBase):
    def photo_post(self, bid, name="block.jpg"):
        return {"batch_id": str(bid), "outcome": "contaminated", "note": "made-up",
                "photo": (io.BytesIO(b"\xff\xd8\xff fake jpeg"), name)}

    def test_photo_refused_when_env_unset(self):
        bid = self.add_batch("BO-001")
        before = self.counts()
        r = self.post("end", self.photo_post(bid), content_type="multipart/form-data")
        self.assertEqual(r.status_code, 400)
        self.assertIn("MUSHROOM_OPS_DIR", r.get_data(as_text=True))
        self.assertEqual(self.counts(), before)
        self.assertEqual(self.batch(bid)["status"], "fruiting")

    def test_photo_saved_under_ops_inbox_outside_repo(self):
        ops = Path(self.tmp.name) / "ops"
        os.environ["MUSHROOM_OPS_DIR"] = str(ops)
        bid = self.add_batch("BO-001")
        r = self.post("end", self.photo_post(bid), content_type="multipart/form-data")
        self.assertEqual(r.status_code, 302)
        saved = list((ops / "inbox" / "photos").iterdir())
        self.assertEqual(len(saved), 1)
        self.assertTrue(saved[0].name.endswith(".jpg") and "BO-001" in saved[0].name)
        self.assertNotIn(ROOT.resolve(), saved[0].resolve().parents)
        body = query(self.db, "SELECT body FROM batch_notes WHERE batch_id=?", (bid,))[0][0]
        self.assertIn(saved[0].name, body)
        self.assertIn(saved[0].name, self.log_rows()[0]["values_json"])

    def test_photo_refused_when_env_points_inside_repo(self):
        inside = ROOT / "should_not_be_created_ops"
        os.environ["MUSHROOM_OPS_DIR"] = str(inside)
        bid = self.add_batch("BO-001")
        before = self.counts()
        r = self.post("end", self.photo_post(bid), content_type="multipart/form-data")
        self.assertEqual(r.status_code, 400)
        self.assertFalse(inside.exists())
        self.assertEqual(self.counts(), before)

    def test_non_image_refused_and_not_kept(self):
        ops = Path(self.tmp.name) / "ops"
        os.environ["MUSHROOM_OPS_DIR"] = str(ops)
        bid = self.add_batch("BO-001")
        before = self.counts()
        r = self.post("end", self.photo_post(bid, "script.exe"), content_type="multipart/form-data")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.counts(), before)
        photos = ops / "inbox" / "photos"
        self.assertFalse(photos.exists() and any(photos.iterdir()))

    def test_photo_removed_if_db_write_fails(self):
        ops = Path(self.tmp.name) / "ops"
        os.environ["MUSHROOM_OPS_DIR"] = str(ops)
        bid = self.add_batch("BO-001")
        conn = quick_entry._connect()
        photo = mock.Mock(filename="x.jpg", stream=io.BytesIO(b"img"))
        try:
            with mock.patch.object(quick_entry, "_log_entry", side_effect=RuntimeError("boom")):
                with self.assertRaises(RuntimeError):
                    quick_entry.end_block(conn, {"batch_id": str(bid), "outcome": "done",
                                                 "form_token": "direct-2"}, photo)
        finally:
            conn.close()
        self.assertEqual(list((ops / "inbox" / "photos").iterdir()), [])
        self.assertEqual(self.batch(bid)["status"], "fruiting")



class TestFormToken(QuickEntryBase):
    WITH_INCUBATOR = True
    BLOCK = {"code": "BO", "sourcing": "own", "wet_weight_g": "1400", "chamber_id": "1", "count": "2"}

    def test_same_token_twice_saves_once(self):
        token = self.fresh_token("block")
        r1 = self.post("block", {**self.BLOCK, "form_token": token})
        self.assertEqual(r1.status_code, 302)
        before = self.counts()
        r2 = self.post("block", {**self.BLOCK, "form_token": token})
        self.assertEqual(r2.status_code, 409)
        self.assertIn("Already saved", r2.get_data(as_text=True))
        self.assertEqual(self.counts(), before)
        self.assertEqual((before["batches"], before["entry_log"]), (2, 1))

    def test_same_harvest_token_twice_gives_one_flush(self):
        bid = self.add_batch("BO-001", total_flushes=0, total_yield_g=0.0)
        token = self.fresh_token("harvest")
        for _ in range(2):
            self.post("harvest", {"batch_id": str(bid), "weight_g": "300", "form_token": token})
        self.assertEqual(self.counts()["flushes"], 1)
        self.assertEqual(self.counts()["entry_log"], 1)
        b = self.batch(bid)
        self.assertEqual((b["total_flushes"], b["total_yield_g"]), (1, 300.0))

    def test_missing_malformed_or_foreign_token_rejected(self):
        bid = self.add_batch("BO-001")
        before = self.counts()
        other = mushroom_app.app.test_client()
        foreign = self.fresh_token("block", client=other)
        self.client.get("/quick")       # this session has its own key
        for data, action in (({**self.BLOCK}, "block"),
                             ({**self.BLOCK, "form_token": "not-a-token"}, "block"),
                             ({**self.BLOCK, "form_token": foreign}, "block"),
                             ({"batch_id": str(bid), "weight_g": "200"}, "harvest"),
                             ({"batch_id": str(bid), "outcome": "done"}, "end")):
            r = self.post(action, data, token=False)
            self.assertEqual(r.status_code, 400, data)
            self.assertIn("Reload the page", r.get_data(as_text=True))
        self.assertEqual(self.counts(), before)


class TestPhotoSafety(QuickEntryBase):
    def test_label_with_traversal_stays_in_photo_dir(self):
        ops = Path(self.tmp.name) / "ops"
        os.environ["MUSHROOM_OPS_DIR"] = str(ops)
        photos = ops / "inbox" / "photos"
        for label in ("../evil", "..\\evil", "..\\..\\..\\x", "../../ops/inbox/../../y"):
            bid = self.add_batch(label)
            r = self.post("end", {"batch_id": str(bid), "outcome": "done",
                                  "photo": (io.BytesIO(b"img"), "p.jpg")},
                          content_type="multipart/form-data")
            self.assertEqual(r.status_code, 302, label)
        saved = sorted(p.name for p in photos.iterdir())
        self.assertEqual(len(saved), 4)
        for name in saved:
            self.assertRegex(name, r"^\d{4}-\d{2}-\d{2}-b\d+-[A-Za-z0-9_-]+-[0-9a-f]{8}\.jpg$")
        # nothing landed anywhere else
        self.assertEqual(sorted(p.name for p in ops.rglob("*") if p.is_file()), saved)
        stray = [p.name for p in Path(self.tmp.name).iterdir()
                 if p.name != "ops" and not p.name.startswith(self.db.name)]
        self.assertEqual(stray, [])

    def test_photo_target_refuses_escape(self):
        target = Path(self.tmp.name) / "photos"
        target.mkdir()
        ok = quick_entry.photo_target(target, 7, "../..\\a b/c", ".jpg")
        self.assertEqual(ok.parent, target.resolve())
        self.assertIn("-b7-", ok.name)
        with mock.patch.object(quick_entry.re, "sub", return_value="../../../escape"):
            with self.assertRaises(quick_entry.EntryError):
                quick_entry.photo_target(target, 7, "x", ".jpg")

    def test_stream_cap_deletes_partial_file(self):
        path = Path(self.tmp.name) / "big.jpg"
        with self.assertRaises(quick_entry.EntryError):
            quick_entry.save_photo_capped(io.BytesIO(b"x" * 1000), path, limit=100, chunk=64)
        self.assertFalse(path.exists())
        self.assertEqual(quick_entry.save_photo_capped(io.BytesIO(b"x" * 100), path, limit=100), 100)

    def test_oversize_upload_rejected_and_nothing_written(self):
        ops = Path(self.tmp.name) / "ops"
        os.environ["MUSHROOM_OPS_DIR"] = str(ops)
        bid = self.add_batch("BO-001")
        before = self.counts()
        token = self.fresh_token("end")
        with mock.patch.object(quick_entry, "REQUEST_LIMIT", 4096):
            r = self.post("end", {"batch_id": str(bid), "outcome": "done", "form_token": token,
                                  "photo": (io.BytesIO(b"x" * 20000), "p.jpg")},
                          content_type="multipart/form-data")
        self.assertEqual(r.status_code, 413)
        self.assertEqual(self.counts(), before)
        photos = ops / "inbox" / "photos"
        self.assertFalse(photos.exists() and any(photos.iterdir()))


if __name__ == "__main__":
    unittest.main()
