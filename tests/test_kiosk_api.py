"""Tests for the grow-room kiosk API (B-032) on a temp DB. All data here is made up."""
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import types
import unittest
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from tests.helpers import init_temp_db, query

import mushroom_tracker
import labels  # noqa: F401  (same reason as test_quick_entry: import before patch.dict)
import kiosk_api
import lifecycle

_fake_agent = types.ModuleType("mushroom_agent")
_fake_agent.init_scheduler = lambda app: None
with mock.patch.dict(sys.modules, {"mushroom_agent": _fake_agent}):
    import mushroom_app  # noqa: E402

TOKEN = "k" * 32
SENSOR_TOKEN = "s" * 32
AUTH = {"Authorization": f"Bearer {TOKEN}"}
INCUBATOR_ID = 9
TODAY = date.today()


def utc(delta=timedelta(0)):
    return (datetime.now(timezone.utc) + delta).strftime("%Y-%m-%dT%H:%M:%SZ")


class KioskBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "kiosk_test.db"
        init_temp_db(self.db)
        env = {"MUSHROOM_DEVICE_TOKENS": f"kiosk-1={TOKEN}, esp-mt1-top={SENSOR_TOKEN}, bad=short"}
        for patcher in (
            mock.patch.object(mushroom_app, "DB_PATH_PROD", self.db),
            mock.patch.object(mushroom_app, "DB_PATH_SANDBOX", self.db),
            mock.patch.object(mushroom_tracker, "DB_PATH", self.db),
            mock.patch.object(mushroom_tracker, "_seed_species_db", lambda c: None),
            mock.patch.dict(os.environ, env, clear=False),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        # Each test file imports its own mushroom_app; point the kiosk at this one.
        saved_hooks = dict(kiosk_api._hooks)
        self.addCleanup(kiosk_api._hooks.update, saved_hooks)
        kiosk_api.configure(prod_db=lambda: mushroom_app.DB_PATH_PROD,
                            harvest_forecast=lambda c: mushroom_app._build_harvest_forecast(c),
                            timeline=lambda sp, c: mushroom_app._lookup_timeline(sp, c))
        os.environ.pop("MUSHROOM_KIOSK_FIRMWARE_DIR", None)
        os.environ.pop("MUSHROOM_OPS_DIR", None)
        kiosk_api._rate.clear()
        self.assertEqual(kiosk_api.db_path(), self.db)       # never the live DB
        conn = sqlite3.connect(self.db)
        conn.execute("INSERT INTO chambers (id, name) VALUES (1, 'Tent A'), (2, 'Tent B')")
        conn.execute("INSERT INTO chambers (id, name, chamber_type) VALUES (?, 'Incubator', 'Incubation')",
                     (INCUBATOR_ID,))
        conn.execute("INSERT INTO chambers (id, name, retired_at) VALUES (5, 'Old Tent', '2026-01-01')")
        conn.commit()
        conn.close()
        mushroom_app.app.config["TESTING"] = True
        self.client = mushroom_app.app.test_client()

    def add_batch(self, label, status="fruiting", species="Test Species", **cols):
        cols = {"chamber_id": 1, "label": label, "species": species, "status": status, **cols}
        conn = sqlite3.connect(self.db)
        cur = conn.execute(f"INSERT INTO batches ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                           tuple(cols.values()))
        conn.commit()
        conn.close()
        return cur.lastrowid

    def batch(self, bid):
        conn = sqlite3.connect(self.db)
        conn.row_factory = sqlite3.Row
        row = dict(conn.execute("SELECT * FROM batches WHERE id=?", (bid,)).fetchone())
        conn.close()
        return row

    def count(self, table):
        return query(self.db, f"SELECT COUNT(*) FROM {table}")[0][0]

    def post(self, *events, raw=None):
        body = raw if raw is not None else json.dumps({"events": list(events)})
        return self.client.post("/api/kiosk/events", data=body, headers=AUTH,
                                content_type="application/json")

    @staticmethod
    def ev(batch_id, action, uid=None, ts=None, **params):
        return {"uuid": uid or str(uuid.uuid4()), "ts": ts or utc(), "batch_id": batch_id,
                "action": action, "params": params}

    def one(self, resp):
        self.assertEqual(resp.status_code, 200, resp.data)
        results = resp.get_json()["results"]
        self.assertEqual(len(results), 1)
        return results[0]


class AuthTests(KioskBase):
    def test_missing_token(self):
        r = self.client.get("/api/kiosk/home")
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r.get_json()["error"]["code"], "unauthorized")

    def test_bad_token(self):
        r = self.client.get("/api/kiosk/home", headers={"Authorization": "Bearer " + "x" * 32})
        self.assertEqual(r.status_code, 401)

    def test_short_token_in_setting_is_ignored(self):
        r = self.client.get("/api/kiosk/home", headers={"Authorization": "Bearer short"})
        self.assertEqual(r.status_code, 401)

    def test_sensor_token_cannot_use_kiosk(self):
        r = self.client.get("/api/kiosk/home", headers={"Authorization": f"Bearer {SENSOR_TOKEN}"})
        self.assertEqual(r.status_code, 403)

    def test_no_tokens_configured(self):
        with mock.patch.object(kiosk_api, "_token_setting", lambda: ""):
            self.assertEqual(self.client.get("/api/kiosk/home", headers=AUTH).status_code, 401)

    def test_rate_limit(self):
        with mock.patch.object(kiosk_api, "RATE_PER_MIN", 3):
            codes = [self.client.get("/api/kiosk/batches", headers=AUTH).status_code for _ in range(4)]
        self.assertEqual(codes, [200, 200, 200, 429])

    def test_sandbox_cookie_is_ignored(self):
        other = Path(self.tmp.name) / "sandbox.db"
        init_temp_db(other)
        with mock.patch.object(mushroom_app, "DB_PATH_SANDBOX", other):
            self.client.get("/switch-db/sandbox")
            self.add_batch("PROD-1")
            names = [b["label"] for b in
                     self.client.get("/api/kiosk/batches", headers=AUTH).get_json()["batches"]]
        self.assertEqual(names, ["PROD-1"])


class ReadTests(KioskBase):
    def test_home_shape_and_briefing_cut(self):
        bid = self.add_batch("KO-001", pinning_started_at=str(TODAY - timedelta(days=2)))
        long_summary = ("Caps are flattening \u2014 harvest soon. " * 40).strip()
        raw = {"summary": long_summary, "attention_required": [
            {"batch_id": bid, "severity": "critical", "issue": "x",
             "suggested_action": "Harvest KO-001 today \u2013 caps flattening"},
            {"batch_id": 999, "severity": "warning", "suggested_action": "closed or unknown"}]}
        conn = sqlite3.connect(self.db)
        conn.execute("INSERT INTO daily_briefings (briefing_date, raw_json) VALUES (?,?)",
                     (str(TODAY), json.dumps(raw)))
        conn.commit()
        conn.close()
        r = self.client.get("/api/kiosk/home", headers=AUTH)
        self.assertEqual(r.status_code, 200)
        d = r.get_json()
        self.assertEqual(d["v"], 1)
        self.assertLessEqual(len(d["briefing"]["summary"]), 600)
        self.assertTrue(d["briefing"]["summary"].endswith("."))
        self.assertEqual(d["briefing"]["critical"], 1)
        self.assertEqual(d["active_count"], 1)
        self.assertEqual(len(d["due"]), 1)
        self.assertEqual(d["due"][0], {"batch_id": bid, "label": "KO-001", "sev": "critical",
                                       "text": "Harvest KO-001 today - caps flattening"})
        self.assertEqual([q["id"] for q in d["quick_actions"]], ["misted", "fae_check", "observed"])
        r.data.decode("ascii")   # ASCII only

    def test_old_briefing_not_shown(self):
        conn = sqlite3.connect(self.db)
        conn.execute("INSERT INTO daily_briefings (briefing_date, raw_json) VALUES (?,?)",
                     (str(TODAY - timedelta(days=5)), json.dumps({"summary": "old"})))
        conn.commit()
        conn.close()
        self.assertIsNone(self.client.get("/api/kiosk/home", headers=AUTH).get_json()["briefing"])

    def test_due_colonizing_overdue(self):
        bid = self.add_batch("LM-009", status="colonizing", chamber_id=None,
                             colonization_chamber_id=INCUBATOR_ID,
                             colonization_start_date=str(TODAY - timedelta(days=90)))
        due = self.client.get("/api/kiosk/home", headers=AUTH).get_json()["due"]
        self.assertEqual([(d["batch_id"], d["sev"]) for d in due], [(bid, "info")])
        self.assertIn("Colonizing 90 d", due[0]["text"])

    def test_batches_list_and_days(self):
        self.add_batch("B-2", status="pinning", pinning_started_at=str(TODAY - timedelta(days=3)))
        self.add_batch("B-1", status="colonizing", chamber_id=None, colonization_chamber_id=INCUBATOR_ID,
                       colonization_start_date=str(TODAY - timedelta(days=10)))
        self.add_batch("B-0", status="done")
        d = self.client.get("/api/kiosk/batches", headers=AUTH).get_json()
        self.assertEqual([(b["label"], b["state"], b["days"], b["loc"]) for b in d["batches"]],
                         [("B-1", "colonizing", 10, "Incubator"), ("B-2", "pinning", 3, "Tent A")])

    def test_payloads_stay_small(self):
        for i in range(45):
            self.add_batch(f"LONGLABEL-{i:03d}", species="Golden Oyster " * 5)
        r = self.client.get("/api/kiosk/batches", headers=AUTH)
        self.assertLess(len(r.data), 8192)
        self.assertEqual(len(r.get_json()["batches"]), 40)
        self.assertEqual(r.get_json()["more"], 5)
        self.assertLess(len(self.client.get("/api/kiosk/home", headers=AUTH).data), 8192)

    def test_detail_actions_follow_table(self):
        expect = {
            "colonizing": ["move_to_fruiting", "end:contaminated", "end:aborted"],
            "colonized": ["set:pinning", "end:contaminated", "end:aborted"],
            "pinning": ["set:fruiting", "harvest", "end:contaminated"],
            "fruiting": ["harvest", "end:contaminated"],
            "resting": ["set:pinning", "end:done", "end:contaminated"],
            "done": [],
        }
        for state, ids in expect.items():
            bid = self.add_batch(f"S-{state}", status=state)
            d = self.client.get(f"/api/kiosk/batches/{bid}", headers=AUTH).get_json()
            self.assertEqual([a["id"] for a in d["actions"]], ids, state)

    def test_detail_move_options_and_confirm(self):
        bid = self.add_batch("C-1", status="colonizing", chamber_id=None,
                             colonization_chamber_id=INCUBATOR_ID)
        acts = {a["id"]: a for a in
                self.client.get(f"/api/kiosk/batches/{bid}", headers=AUTH).get_json()["actions"]}
        opts = acts["move_to_fruiting"]["input"]["options"]
        self.assertEqual([o["label"] for o in opts], ["Tent A", "Tent B"])   # no incubator, no retired
        self.assertTrue(acts["end:aborted"]["confirm"])
        self.assertEqual(acts["end:aborted"]["label"], "Discard")

    def test_detail_404(self):
        r = self.client.get("/api/kiosk/batches/12345", headers=AUTH)
        self.assertEqual((r.status_code, r.get_json()["error"]["code"]), (404, "not_found"))


class EventTests(KioskBase):
    def test_harvest_writes_and_logs(self):
        bid = self.add_batch("KO-1", status="fruiting", total_flushes=1, total_yield_g=100)
        res = self.one(self.post(self.ev(bid, "harvest", grams=312)))
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["message"], "KO-1 flush #2: 312 g")
        b = self.batch(bid)
        self.assertEqual((b["status"], b["total_flushes"], b["total_yield_g"]), ("resting", 2, 412))
        row = query(self.db, "SELECT source, form_token, values_json FROM entry_log")[0]
        self.assertEqual(row[0], "kiosk")
        self.assertEqual(row[1], f"kiosk:{res['uuid']}")
        self.assertEqual(json.loads(row[2])["before"],
                         {"total_flushes": 1, "total_yield_g": 100, "status": "fruiting"})

    def test_duplicate_uuid_saves_once(self):
        bid = self.add_batch("KO-2")
        e = self.ev(bid, "harvest", grams=50)
        self.assertEqual(self.one(self.post(e))["status"], "ok")
        self.assertEqual(self.one(self.post(e))["status"], "duplicate")
        r = self.post(e, e)   # same uuid twice in one post
        self.assertEqual([x["status"] for x in r.get_json()["results"]], ["duplicate", "duplicate"])
        self.assertEqual(self.count("flushes"), 1)
        self.assertEqual(self.count("entry_log"), 1)

    def test_uuid_case_is_normalised(self):
        bid = self.add_batch("KO-3")
        uid = str(uuid.uuid4())
        self.one(self.post(self.ev(bid, "harvest", uid=uid, grams=5)))
        self.assertEqual(self.one(self.post(self.ev(bid, "harvest", uid=uid.upper(), grams=5)))["status"],
                         "duplicate")

    def test_invalid_transition_rejected(self):
        bid = self.add_batch("C-2", status="colonizing", chamber_id=None,
                             colonization_chamber_id=INCUBATOR_ID)
        res = self.one(self.post(self.ev(bid, "harvest", grams=50)))
        self.assertEqual(res["status"], "rejected")
        self.assertEqual(res["error"]["code"], "invalid_transition")
        self.assertEqual(self.count("flushes"), 0)
        self.assertEqual(self.count("entry_log"), 0)

    def test_closed_batch_rejected(self):
        bid = self.add_batch("D-1", status="done")
        res = self.one(self.post(self.ev(bid, "misted")))
        self.assertEqual(res["error"]["code"], "batch_closed")

    def test_unknown_batch(self):
        self.assertEqual(self.one(self.post(self.ev(999, "misted")))["error"]["code"], "not_found")

    def test_malformed_bodies(self):
        for raw, code in (("not json", "bad_json"), ("[]", "bad_json"), ('{"events": []}', "bad_json"),
                          ('{"events": "x"}', "bad_json")):
            r = self.post(raw=raw)
            self.assertEqual((r.status_code, r.get_json()["error"]["code"]), (400, code), raw)
        r = self.post(*[self.ev(1, "misted") for _ in range(51)])
        self.assertEqual(r.status_code, 413)
        r = self.post(raw=json.dumps({"events": [{"pad": "x" * 20000}]}))
        self.assertEqual(r.status_code, 413)

    def test_malformed_events_rejected_one_by_one(self):
        bid = self.add_batch("KO-4")
        good = self.ev(bid, "misted")
        bad = [
            "not an object",
            {**self.ev(bid, "misted"), "uuid": "nope"},
            {**self.ev(bid, "misted"), "ts": "2026-12-21 10:00:00"},
            {**self.ev(bid, "misted"), "batch_id": "abc"},
            {**self.ev(bid, "misted"), "action": "DROP TABLE"},
            {**self.ev(bid, "misted"), "params": [1]},
            self.ev(bid, "harvest", grams="lots"),
            self.ev(bid, "harvest", grams=-5),
            self.ev(bid, "harvest", grams=999999),
            self.ev(bid, "fly_away"),
        ]
        results = self.post(good, *bad).get_json()["results"]
        self.assertEqual(results[0]["status"], "ok")
        for ev, res in zip(bad, results[1:]):
            self.assertEqual(res["status"], "rejected", ev)
            self.assertIn(res["error"]["code"], ("invalid_field", "invalid_transition"), ev)
        self.assertEqual(self.count("entry_log"), 1)
        self.assertEqual(self.count("flushes"), 0)

    def test_set_pinning_then_fruiting(self):
        bid = self.add_batch("R-1", status="resting", pinning_started_at="2026-01-01",
                             fruiting_start_date="2026-01-03")
        self.assertEqual(self.one(self.post(self.ev(bid, "set:pinning")))["status"], "ok")
        self.assertEqual(self.batch(bid)["pinning_started_at"], str(TODAY))
        self.assertEqual(self.one(self.post(self.ev(bid, "set:fruiting")))["status"], "ok")
        b = self.batch(bid)
        self.assertEqual((b["status"], b["fruiting_start_date"]), ("fruiting", "2026-01-03"))  # kept

    def test_status_step_needs_a_tent(self):
        bid = self.add_batch("X-1", status="colonized", chamber_id=None)
        res = self.one(self.post(self.ev(bid, "set:pinning")))
        self.assertEqual(res["error"]["code"], "invalid_transition")
        self.assertEqual(self.batch(bid)["status"], "colonized")

    def test_move_to_fruiting(self):
        bid = self.add_batch("C-3", status="colonizing", chamber_id=None,
                             colonization_chamber_id=INCUBATOR_ID,
                             colonization_start_date=str(TODAY - timedelta(days=12)))
        res = self.one(self.post(self.ev(bid, "move_to_fruiting", chamber_id=2)))
        self.assertEqual(res["status"], "ok", res)
        b = self.batch(bid)
        self.assertEqual((b["status"], b["chamber_id"], b["fruiting_start_date"]),
                         ("colonized", 2, str(TODAY)))
        res = self.one(self.post(self.ev(self.add_batch("C-4", status="colonizing", chamber_id=None),
                                         "move_to_fruiting", chamber_id=INCUBATOR_ID)))
        self.assertEqual(res["status"], "rejected")

    def test_end_block(self):
        bid = self.add_batch("E-1", status="fruiting")
        self.assertEqual(self.one(self.post(self.ev(bid, "end:contaminated")))["status"], "ok")
        b = self.batch(bid)
        self.assertEqual((b["status"], b["contamination_flag"]), ("contaminated", 1))

    def test_care_note(self):
        bid = self.add_batch("M-1", status="pinning")
        res = self.one(self.post(self.ev(bid, "misted")))
        self.assertEqual(res["message"], "M-1: misted")
        self.assertEqual(query(self.db, "SELECT body FROM batch_notes")[0][0], f"Misted (kiosk, {TODAY})")
        self.assertEqual(self.batch(bid)["status"], "pinning")

    def test_event_date_is_local_date_of_ts(self):
        bid = self.add_batch("T-1")
        ts = utc(-timedelta(days=2))
        local_day = datetime.fromisoformat(ts[:-1] + "+00:00").astimezone().date().isoformat()
        self.one(self.post(self.ev(bid, "harvest", ts=ts, grams=10)))
        self.assertEqual(query(self.db, "SELECT harvest_date FROM flushes")[0][0], local_day)

    def test_replay_in_order(self):
        bid = self.add_batch("Q-1", status="resting")
        r = self.post(self.ev(bid, "set:pinning"), self.ev(bid, "set:fruiting"),
                      self.ev(bid, "harvest", grams=20))
        self.assertEqual([x["status"] for x in r.get_json()["results"]], ["ok", "ok", "ok"])
        self.assertEqual(self.batch(bid)["status"], "resting")


class ReviewFixTests(KioskBase):
    """Reviewer findings 2026-12-21 (items 1-9)."""

    def test_ts_future_is_retry_and_too_old_is_final(self):
        bid = self.add_batch("TS-1")
        r = self.post(self.ev(bid, "misted", ts=utc(timedelta(hours=1))),
                      self.ev(bid, "misted", ts=utc(-timedelta(days=31)))).get_json()["results"]
        self.assertEqual([(x["status"], x["error"]["code"]) for x in r],
                         [("retry", "ts_future"), ("rejected", "ts_too_old")])
        self.assertEqual(self.count("entry_log"), 0)

    def test_locked_db_gives_retry(self):
        bid = self.add_batch("BUSY-1")
        locker = sqlite3.connect(self.db, isolation_level=None)
        locker.execute("BEGIN IMMEDIATE")
        try:
            with mock.patch.object(kiosk_api, "BUSY_MS", 100):
                res = self.one(self.post(self.ev(bid, "harvest", grams=10)))
                u = self.client.delete(f"/api/kiosk/events/{uuid.uuid4()}", headers=AUTH)
        finally:
            locker.execute("ROLLBACK")
            locker.close()
        self.assertEqual((res["status"], res["error"]["code"]), ("retry", "busy"))
        self.assertEqual(self.count("flushes"), 0)
        self.assertIn(u.status_code, (404, 503))
        self.assertTrue(u.is_json)

    def test_unexpected_error_is_json(self):
        with mock.patch.object(kiosk_api, "_batch_summary", side_effect=RuntimeError("boom")):
            r = self.client.get("/api/kiosk/batches", headers=AUTH) if self.add_batch("Z-1") else None
        self.assertEqual((r.status_code, r.get_json()["error"]["code"]), (500, "server_error"))

    def test_end_block_uses_event_day(self):
        bid = self.add_batch("END-1", status="resting")
        ts = utc(-timedelta(days=3))
        day = datetime.fromisoformat(ts[:-1] + "+00:00").astimezone().date().isoformat()
        self.one(self.post(self.ev(bid, "end:done", ts=ts)))
        self.assertEqual(self.batch(bid)["block_end_date"], day)
        self.one(self.post(self.ev(self.add_batch("END-2", status="colonized"), "end:aborted", ts=ts)))
        self.assertEqual(query(self.db, "SELECT abort_date FROM batches WHERE label='END-2'")[0][0], day)

    def test_log_keeps_device_ts_and_after(self):
        bid = self.add_batch("LOG-1", total_flushes=0, total_yield_g=0)
        ts = utc(-timedelta(minutes=1))
        self.one(self.post(self.ev(bid, "harvest", ts=ts, grams=25)))
        values = json.loads(query(self.db, "SELECT values_json FROM entry_log")[0][0])
        self.assertEqual(values["device_ts"], ts)
        self.assertEqual(values["after"], {"total_flushes": 1, "total_yield_g": 25, "status": "resting"})

    def test_replayed_harvest_matching_a_flush_is_refused(self):
        bid = self.add_batch("REP-1", status="fruiting")
        ts = utc(-timedelta(days=1))
        day = datetime.fromisoformat(ts[:-1] + "+00:00").astimezone().date().isoformat()
        conn = sqlite3.connect(self.db)
        conn.execute("INSERT INTO flushes (batch_id, flush_number, harvest_date, fresh_weight_g) "
                     "VALUES (?, 1, ?, 250)", (bid,  day))   # logged on the PC meanwhile
        conn.commit()
        conn.close()
        res = self.one(self.post(self.ev(bid, "harvest", ts=ts, grams=250)))
        self.assertEqual(res["error"]["code"], "possible_duplicate")
        self.assertEqual(self.count("flushes"), 1)
        # A live (not replayed) harvest of the same weight is allowed.
        self.assertEqual(self.one(self.post(self.ev(bid, "harvest", grams=250)))["status"], "ok")

    def test_undo_refused_after_pc_flush_edit(self):
        bid = self.add_batch("PC-1", status="fruiting", total_flushes=0, total_yield_g=0)
        uid = self.one(self.post(self.ev(bid, "harvest", grams=300)))["uuid"]
        conn = sqlite3.connect(self.db)   # what /flush/<id>/edit does: weight + totals, no entry_log
        conn.execute("UPDATE flushes SET fresh_weight_g=320")
        conn.execute("UPDATE batches SET total_yield_g=320 WHERE id=?", (bid,))
        conn.commit()
        conn.close()
        r = self.client.delete(f"/api/kiosk/events/{uid}", headers=AUTH)
        self.assertEqual((r.status_code, r.get_json()["error"]["code"]), (409, "undo_refused"))
        b = self.batch(bid)
        self.assertEqual((b["total_flushes"], b["total_yield_g"]), (1, 320))

    def test_undo_refused_after_pc_flush_delete(self):
        bid = self.add_batch("PC-2", status="fruiting")
        uid = self.one(self.post(self.ev(bid, "harvest", grams=40)))["uuid"]
        conn = sqlite3.connect(self.db)
        conn.execute("DELETE FROM flushes")
        conn.commit()
        conn.close()
        self.assertEqual(self.client.delete(f"/api/kiosk/events/{uid}", headers=AUTH).status_code, 409)

    def test_undo_refused_after_pc_date_edit(self):
        bid = self.add_batch("PC-3", status="resting")
        uid = self.one(self.post(self.ev(bid, "set:pinning")))["uuid"]
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE batches SET pinning_started_at='2026-01-02' WHERE id=?", (bid,))
        conn.commit()
        conn.close()
        self.assertEqual(self.client.delete(f"/api/kiosk/events/{uid}", headers=AUTH).status_code, 409)

    def test_chamber_options_ascii_and_capped(self):
        conn = sqlite3.connect(self.db)
        for i in range(12):
            conn.execute("INSERT INTO chambers (name) VALUES (?)", (f"Tent \u00e9t\u00e9 \u2013 {i} " + "x" * 40,))
        conn.commit()
        conn.close()
        bid = self.add_batch("CH-1", status="colonizing", chamber_id=None)
        r = self.client.get(f"/api/kiosk/batches/{bid}", headers=AUTH)
        self.assertLess(len(r.data), 8192)
        opts = r.get_json()["actions"][0]["input"]["options"]
        self.assertEqual(len(opts), 8)
        self.assertTrue(opts[2]["label"].startswith("Tent ete - 0"))
        self.assertLessEqual(max(len(o["label"]) for o in opts), 16)
        self.assertNotIn(b"\\u", r.data)

    def test_writes_need_a_token(self):
        self.assertEqual(self.client.post("/api/kiosk/events", json={"events": []}).status_code, 401)
        self.assertEqual(self.client.delete(f"/api/kiosk/events/{uuid.uuid4()}").status_code, 401)

    def test_write_rate_limit(self):
        with mock.patch.object(kiosk_api, "RATE_PER_MIN", 1):
            self.post(raw='{"events": []}')
            self.assertEqual(self.post(raw='{"events": []}').status_code, 429)


class UndoTests(KioskBase):
    def undo(self, uid):
        return self.client.delete(f"/api/kiosk/events/{uid}", headers=AUTH)

    def test_undo_harvest_restores(self):
        bid = self.add_batch("U-1", status="fruiting", total_flushes=1, total_yield_g=100)
        uid = self.one(self.post(self.ev(bid, "harvest", grams=40)))["uuid"]
        r = self.undo(uid)
        self.assertEqual((r.status_code, r.get_json()["status"]), (200, "undone"))
        b = self.batch(bid)
        self.assertEqual((b["status"], b["total_flushes"], b["total_yield_g"]), ("fruiting", 1, 100))
        self.assertEqual(self.count("flushes"), 0)
        self.assertEqual(query(self.db, "SELECT action FROM entry_log ORDER BY id"), [("harvest",), ("undo",)])
        self.assertEqual(self.undo(uid).get_json()["status"], "duplicate")
        self.assertEqual(self.count("entry_log"), 2)

    def test_undo_move_and_end_and_care(self):
        bid = self.add_batch("U-2", status="colonizing", chamber_id=None,
                             colonization_chamber_id=INCUBATOR_ID)
        before = self.batch(bid)
        uid = self.one(self.post(self.ev(bid, "move_to_fruiting", chamber_id=1)))["uuid"]
        self.assertEqual(self.undo(uid).status_code, 200)
        after = self.batch(bid)
        for col in quick_entry_cols():
            self.assertEqual(after[col], before[col], col)
        uid = self.one(self.post(self.ev(bid, "end:aborted")))["uuid"]
        self.assertEqual(self.undo(uid).status_code, 200)
        self.assertEqual((self.batch(bid)["status"], self.batch(bid)["abort_flag"]), ("colonizing", 0))
        uid = self.one(self.post(self.ev(bid, "observed")))["uuid"]
        self.assertEqual(self.undo(uid).status_code, 200)
        self.assertEqual(self.count("batch_notes"), 0)

    def test_undo_refused_after_later_entry(self):
        bid = self.add_batch("U-3")
        first = self.one(self.post(self.ev(bid, "harvest", grams=10)))["uuid"]
        self.one(self.post(self.ev(bid, "misted")))
        r = self.undo(first)
        self.assertEqual((r.status_code, r.get_json()["error"]["code"]), (409, "undo_refused"))
        self.assertEqual(self.count("flushes"), 1)

    def test_undo_refused_when_status_changed_elsewhere(self):
        bid = self.add_batch("U-4")
        uid = self.one(self.post(self.ev(bid, "harvest", grams=10)))["uuid"]
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE batches SET status='done' WHERE id=?", (bid,))   # a PC-page edit
        conn.commit()
        conn.close()
        self.assertEqual(self.undo(uid).status_code, 409)

    def test_undo_window(self):
        bid = self.add_batch("U-5")
        uid = self.one(self.post(self.ev(bid, "misted")))["uuid"]
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE entry_log SET logged_at=datetime('now','localtime','-10 minutes')")
        conn.commit()
        conn.close()
        r = self.undo(uid)
        self.assertEqual((r.status_code, r.get_json()["error"]["code"]), (409, "undo_expired"))

    def test_undo_unknown_and_bad(self):
        self.assertEqual(self.undo(uuid.uuid4()).status_code, 404)
        self.assertEqual(self.undo("nope").status_code, 400)

    def test_cannot_undo_quick_page_entry(self):
        bid = self.add_batch("U-6")
        conn = sqlite3.connect(self.db)
        uid = str(uuid.uuid4())
        conn.execute("INSERT INTO entry_log (action, batch_label, values_json, row_ids_json, source, form_token) "
                     "VALUES ('harvest','U-6','{}','{}','quick',?)", (uid,))
        conn.commit()
        conn.close()
        self.assertEqual(self.undo(uid).status_code, 404)


def quick_entry_cols():
    import quick_entry
    return quick_entry.MOVE_COLUMNS


class FirmwareTests(KioskBase):
    def setUp(self):
        super().setUp()
        self.fw = Path(self.tmp.name) / "fw"
        self.fw.mkdir()
        os.environ["MUSHROOM_KIOSK_FIRMWARE_DIR"] = str(self.fw)

    def test_no_firmware(self):
        d = self.client.get("/api/kiosk/firmware?current=0.1.0", headers=AUTH).get_json()
        self.assertEqual((d["version"], d["update"]), (None, False))

    def settle(self, *names):
        old = datetime.now().timestamp() - 120
        for n in names:
            os.utime(self.fw / n, (old, old))

    def test_latest_and_download(self):
        (self.fw / "kiosk-0.2.0.bin").write_bytes(b"old")
        (self.fw / "kiosk-0.10.0.bin").write_bytes(b"newest image")
        (self.fw / "notes.txt").write_text("ignored")
        self.settle("kiosk-0.2.0.bin", "kiosk-0.10.0.bin")
        d = self.client.get("/api/kiosk/firmware?current=0.9.3", headers=AUTH).get_json()
        self.assertEqual(d["version"], "0.10.0")
        self.assertTrue(d["update"])
        self.assertEqual(d["sha256"], hashlib.sha256(b"newest image").hexdigest())
        self.assertEqual(d["size"], 12)
        r = self.client.get(d["url"], headers=AUTH)
        self.assertEqual((r.status_code, r.data), (200, b"newest image"))
        r.close()
        self.assertFalse(self.client.get("/api/kiosk/firmware?current=0.10.0",
                                         headers=AUTH).get_json()["update"])

    def test_file_being_copied_is_not_offered(self):
        (self.fw / "kiosk-0.2.0.bin").write_bytes(b"old")
        self.settle("kiosk-0.2.0.bin")
        (self.fw / "kiosk-0.3.0.bin").write_bytes(b"half")       # just written
        d = self.client.get("/api/kiosk/firmware?current=0.1.0", headers=AUTH).get_json()
        self.assertEqual(d["version"], "0.2.0")

    def test_bad_current_never_updates(self):
        (self.fw / "kiosk-0.2.0.bin").write_bytes(b"x")
        self.settle("kiosk-0.2.0.bin")
        for cur in ("", "v1.0", "1.0", "1.0.0.0", "1.0.0\n"):
            d = self.client.get("/api/kiosk/firmware", query_string={"current": cur},
                                headers=AUTH).get_json()
            self.assertFalse(d["update"], cur)

    def test_download_needs_token_and_valid_name(self):
        (self.fw / "kiosk-1.0.0.bin").write_bytes(b"x")
        self.assertEqual(self.client.get("/api/kiosk/firmware/1.0.0.bin").status_code, 401)
        self.assertEqual(self.client.get("/api/kiosk/firmware/..%2Fx.bin", headers=AUTH).status_code, 404)
        self.assertEqual(self.client.get("/api/kiosk/firmware/2.0.0.bin", headers=AUTH).status_code, 404)


class TextTests(unittest.TestCase):
    def test_ascii_text(self):
        t = kiosk_api.ascii_text
        self.assertEqual(t("Lion\u2019s Mane \u2013 68\u00b0F"), "Lion's Mane - 68F")
        self.assertEqual(t("one two three four", 12), "one two...")
        self.assertEqual(t("Short one. Then a much longer sentence here.", 18), "Short one.")
        self.assertEqual(t(None), "")


if __name__ == "__main__":
    unittest.main()
