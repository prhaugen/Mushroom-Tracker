"""B-023 rules kept under B-029's checks: incubation-chamber ranges with the
2 F margin, any block out of range counts, state per sensor, sends after
commit, retry on a failed send, stale-row resets; and the schema 7 upgrade.

B-029 replaced "3 readings in a row" with a full-window range check, so these
tests feed a whole 90-min window of readings (feed) and then run the check.
Temp DB only; ntfy / email are always mocked and the Govee API is faked.
Species, chambers, sensors and readings are made up.
"""
import sqlite3
from datetime import datetime, timedelta
from unittest import mock

from species_targets import clear_species_db_cache
from tests.helpers import init_temp_db, query
from tests.test_quick_entry import INCUBATOR_ID, QuickEntryBase, mushroom_app

import mushroom_tracker

REAL_NTFY, REAL_EMAIL = mushroom_app._send_ntfy_alert, mushroom_app._send_alert_email
RANGE = ("temp", "humidity", "co2")
FMT = "%Y-%m-%d %H:%M:%S"


def settings(key, default=None):
    return "1" if key == "alert_enabled" else default


class AlertBase(QuickEntryBase):
    WITH_INCUBATOR = True

    def setUp(self):
        super().setUp()
        clear_species_db_cache()
        self.addCleanup(clear_species_db_cache)
        self.day = 0
        self.offset = timedelta(0)
        mushroom_app._reset_poll_clock()
        conn = sqlite3.connect(self.db)
        # fruiting 60-80 F / 85-95 %; colonizing 70-75 F  (and a second made-up one)
        conn.executemany(
            "INSERT INTO species_db (id, common_name, fruiting_temp_lo_f, fruiting_temp_hi_f, "
            "humidity_lo_rh, humidity_hi_rh, colonization_temp_lo_f, colonization_temp_hi_f) "
            "VALUES (?,?,?,?,?,?,?,?)",
            [(1, "Test Pearl", 60, 80, 85, 95, 70, 75),
             (2, "Test Cold Fungus", 55, 65, 85, 95, 60, 65)])
        conn.commit(); conn.close()
        for p in (mock.patch.object(mushroom_app, "_get_app_setting", side_effect=settings),
                  mock.patch.object(mushroom_app, "_send_ntfy_alert", return_value=True),
                  mock.patch.object(mushroom_app, "_send_alert_email", return_value=True)):
            p.start()
            self.addCleanup(p.stop)

    def sql(self, *statements):
        conn = sqlite3.connect(self.db)
        for s in statements:
            if isinstance(s, tuple):
                conn.execute(*s)
            else:
                conn.execute(s)
        conn.commit(); conn.close()

    def add_device(self, device_id, chamber_id, name=None, enabled=1, last_synced="2026-01-01 00:00:00",
                   device_type="sensor"):
        self.sql(("INSERT INTO govee_devices (device_id, sku, device_name, chamber_id, enabled, "
                  "last_synced, device_type) VALUES (?, 'H5179', ?, ?, ?, ?, ?)",
                  (device_id, name or f"Test {device_id}", chamber_id, enabled, last_synced, device_type)))

    def set_row(self, chamber_id, sensor, param, streak, alerted=0):
        self.sql(("INSERT OR REPLACE INTO env_alert_sensor_state (chamber_id, sensor_key, parameter, "
                  "streak, alerted) VALUES (?,?,?,?,?)", (chamber_id, sensor, param, streak, alerted)))

    def add_colonizing(self, label, species="Test Pearl"):
        return self.add_batch(label, species=species, status="colonizing",
                              chamber_id=1, colonization_chamber_id=INCUBATOR_ID)

    def feed(self, chamber_id, temp_f, humidity_rh=90.0, co2_ppm=None, sensor_key=None,
             sensor_name=None, same_window=False, later_min=None):
        """A full window (9 readings, 0-80 min old) of one reading for one
        sensor, then the check at the newest. Each call is a day later unless
        same_window (same time) or later_min (that many minutes later), so
        windows never mix unless asked."""
        if later_min is not None:
            self.offset += timedelta(minutes=later_min)
        elif not same_window:
            self.day += 1
            self.offset = timedelta(0)
        now = datetime(2026, 1, 1, 12, 0, 0) + timedelta(days=self.day) + self.offset
        conn = sqlite3.connect(self.db); conn.row_factory = sqlite3.Row
        try:
            conn.executemany(
                "INSERT INTO environment_logs (chamber_id, logged_at, temp_f, humidity_rh, co2_ppm, "
                "sensor_key) VALUES (?,?,?,?,?,?)",
                [(chamber_id, (now - timedelta(minutes=m)).strftime(FMT), temp_f, humidity_rh,
                  co2_ppm, sensor_key or None) for m in range(80, -1, -10)])
            pending = mushroom_app._check_env_alerts(conn, chamber_id, temp_f, humidity_rh, co2_ppm,
                                                     sensor_key=sensor_key, sensor_name=sensor_name,
                                                     now=now)
            conn.commit()
        finally:
            conn.close()
        return pending

    def feed_and_send(self, *a, **kw):
        pending = self.feed(*a, **kw)
        mushroom_app._send_pending_alerts(pending)
        return pending

    def state(self, chamber_id=None):
        """Range-check rows only (the window check keeps the B-023 keys)."""
        rows = query(self.db, "SELECT chamber_id, sensor_key, parameter, streak, alerted, "
                              "range_lo, range_hi FROM env_alert_sensor_state "
                              "WHERE parameter IN ('temp','humidity','co2') ORDER BY rowid")
        return [r for r in rows if chamber_id is None or r[0] == chamber_id]

    def streaks(self, chamber_id, sensor="unknown"):
        return {r[2]: r[3] for r in self.state(chamber_id) if r[1] == sensor}

    def row(self, chamber_id, sensor, param="temp"):
        rows = query(self.db, "SELECT streak, alerted FROM env_alert_sensor_state "
                              "WHERE chamber_id=? AND sensor_key=? AND parameter=?",
                     (chamber_id, sensor, param))
        return rows[0] if rows else None


class TestIncubationChamber(AlertBase):
    """B-023 decision A, kept: INC alerts on the colonizing range of the blocks
    located in it, widened by INCUBATION_TEMP_MARGIN_F (70-75 -> 68-77)."""

    def test_margin_constant(self):
        self.assertEqual(mushroom_app.INCUBATION_TEMP_MARGIN_F, 2.0)

    def test_incubator_margin_boundaries(self):
        self.add_colonizing("TP-001")
        for t in (68.0, 69.0, 76.0, 77.0):           # outside 70-75 but inside the margin
            self.assertEqual(self.feed(INCUBATOR_ID, t), [], t)
            self.assertEqual(self.streaks(INCUBATOR_ID).get("temp", 0), 0, t)
        self.feed(INCUBATOR_ID, 77.1)
        self.assertEqual([r[2:] for r in self.state(INCUBATOR_ID)], [("temp", 1, 1, 68.0, 77.0)])
        self.feed(INCUBATOR_ID, 72.0)
        self.assertEqual(self.row(INCUBATOR_ID, "unknown"), (0, 1))   # clear, B-029 hold
        self.feed(INCUBATOR_ID, 72.0, later_min=30)
        self.assertEqual(self.row(INCUBATOR_ID, "unknown"), (0, 0))   # re-armed
        self.feed(INCUBATOR_ID, 67.9)
        self.assertEqual(self.row(INCUBATOR_ID, "unknown"), (1, 1))

    def test_incubator_uses_colonizing_range(self):
        self.add_colonizing("TP-001")
        pending = self.feed(INCUBATOR_ID, 78.0)      # inside fruiting 60-80, above 75 + 2
        self.assertEqual([r[2:] for r in self.state(INCUBATOR_ID)], [("temp", 1, 1, 68.0, 77.0)])
        self.assertIn("Temperature HIGH", pending[0]["args"][0])
        self.assertIn("TP-001 (Test Pearl)", pending[0]["args"][1])

    def test_incubator_alerts_once_per_excursion(self):
        self.add_colonizing("TP-001")
        self.assertEqual(len(self.feed(INCUBATOR_ID, 66.0)), 1)
        self.assertEqual(self.feed(INCUBATOR_ID, 66.0, same_window=True), [])

    def test_incubator_ignores_humidity_and_co2(self):
        # species data has no colonizing humidity / CO2 range
        self.add_colonizing("TP-001")
        self.feed(INCUBATOR_ID, 72.0, humidity_rh=40.0, co2_ppm=5000)
        self.assertEqual(self.streaks(INCUBATOR_ID).get("humidity", 0), 0)
        self.assertEqual(self.streaks(INCUBATOR_ID).get("co2", 0), 0)

    def test_fruiting_chamber_skips_block_in_incubator(self):
        # chamber_id=1 is the block's fruiting chamber, but it sits in the incubator
        self.add_colonizing("TP-001")
        self.assertEqual(self.feed(1, 85.0, humidity_rh=50.0), [])
        self.assertEqual(self.state(1), [])

    def test_fruiting_chamber_has_no_margin(self):
        self.add_batch("TP-002", species="Test Pearl", status="fruiting", chamber_id=1)
        self.feed(1, 80.0)                           # top of fruiting 60-80
        self.assertEqual(self.streaks(1).get("temp", 0), 0)
        self.feed(1, 80.5, humidity_rh=84.5)
        self.assertEqual({r[2]: r[3:] for r in self.state(1)},
                         {"temp": (1, 1, 60.0, 80.0), "humidity": (1, 1, 85.0, 95.0)})

    def test_incubator_checks_blocks_located_in_it(self):
        self.add_colonizing("TP-001")
        asked = []
        real = mushroom_app._lookup_timeline
        with mock.patch.object(mushroom_app, "_lookup_timeline",
                               side_effect=lambda sp, conn=None: asked.append(sp) or real(sp, conn)):
            self.feed(INCUBATOR_ID, 78.0)
        self.assertEqual(asked, ["Test Pearl"])

    def test_mixed_species_any_block_out_of_range_counts(self):
        # out of range for any block; the first such block names it
        self.add_colonizing("TP-001", species="Test Pearl")         # 70-75 -> 68-77
        self.add_colonizing("TC-001", species="Test Cold Fungus")   # 60-65 -> 58-67
        self.feed(INCUBATOR_ID, 72.0)
        self.assertEqual([r[2:] for r in self.state(INCUBATOR_ID)], [("temp", 1, 1, 58.0, 67.0)])
        self.feed(INCUBATOR_ID, 67.5)               # outside both: first block (TP-001) wins
        self.assertEqual([r[2:] for r in self.state(INCUBATOR_ID)], [("temp", 2, 1, 68.0, 77.0)])

    def test_unknown_species_uses_default_colonizing_range(self):
        from agent_config import DEFAULT_TIMELINE
        lo, hi = DEFAULT_TIMELINE["colonization_temp_f"]
        m = mushroom_app.INCUBATION_TEMP_MARGIN_F
        self.add_colonizing("MU-001", species="Made-up Unlisted")
        self.feed(INCUBATOR_ID, hi + m + 1)
        self.assertEqual([r[2:] for r in self.state(INCUBATOR_ID)],
                         [("temp", 1, 1, float(lo - m), float(hi + m))])


class TestPerSensor(AlertBase):
    """B-023 point 2, kept: each sensor keeps its own state and window."""

    def setUp(self):
        super().setUp()
        self.add_batch("TP-002", species="Test Pearl", status="fruiting", chamber_id=1)

    def test_second_sensor_does_not_affect_first(self):
        pending = self.feed(1, 85.0, sensor_key="dev-a")              # out of range
        pending += self.feed(1, 70.0, sensor_key="dev-b", same_window=True)   # in range
        self.assertEqual(self.row(1, "dev-a"), (1, 1))
        self.assertEqual(self.row(1, "dev-b"), (0, 0))
        self.assertEqual([p["keys"] for p in pending], [[(1, "dev-a", "temp")]])

    def test_no_sensor_identity_is_one_unknown_sensor(self):
        self.feed(1, 85.0)
        self.feed(1, 85.0, sensor_key="")
        self.assertEqual({r[1] for r in self.state(1)}, {"unknown"})
        self.assertEqual(self.row(1, "unknown"), (2, 1))

    def test_missing_parameter_creates_no_row(self):
        self.feed(1, None, humidity_rh=None, co2_ppm=None, sensor_key="dev-a")
        self.assertEqual(query(self.db, "SELECT COUNT(*) FROM env_alert_sensor_state")[0][0], 0)

    def test_sensor_and_check_named_in_message(self):
        pending = self.feed(1, 85.0, sensor_key="dev-a", sensor_name="Test Sensor A")
        subject, body = pending[0]["args"]
        self.assertEqual(subject, "Alert: Test Tent A (Test Sensor A) Temperature HIGH")
        self.assertIn("Check: out of range for the whole window", body)


class TestStaleRows(AlertBase):
    """B-023 fix 3, kept: rows reset or pruned when they no longer describe a live problem."""

    def setUp(self):
        super().setUp()
        self.bid = self.add_batch("TP-002", species="Test Pearl", status="fruiting", chamber_id=1)

    def test_no_active_blocks_resets_row(self):
        self.set_row(1, "dev-a", "temp", 3, 1)
        self.sql(("UPDATE batches SET status='done' WHERE id=?", (self.bid,)))
        self.assertEqual(self.feed(1, 85.0, sensor_key="dev-a"), [])
        self.assertEqual(self.row(1, "dev-a"), (0, 0))

    def test_retired_chamber_resets_rows(self):
        self.set_row(1, "dev-a", "temp", 3, 1)
        self.set_row(1, "unknown", "quiet", 2, 0)
        self.sql("UPDATE chambers SET retired_at='2026-01-01' WHERE id=1")
        self.assertEqual(self.feed(1, 150.0, sensor_key="dev-a"), [])
        self.assertEqual(query(self.db, "SELECT streak, alerted FROM env_alert_sensor_state"),
                         [(0, 0), (0, 0)])

    def test_sensor_moved_drops_old_chamber_row(self):
        self.add_batch("TP-003", species="Test Pearl", status="fruiting", chamber_id=2)
        self.set_row(1, "dev-a", "temp", 2, 0)
        self.feed(2, 85.0, sensor_key="dev-a")       # dev-a now reports from chamber 2
        self.assertIsNone(self.row(1, "dev-a"))
        self.assertEqual(self.row(2, "dev-a"), (1, 1))

    def test_block_move_judged_against_new_chamber(self):
        self.add_batch("TP-003", species="Test Cold Fungus", status="fruiting", chamber_id=2)
        self.feed(2, 70.0, sensor_key="dev-b")      # above Test Cold Fungus 55-65
        self.assertEqual(self.row(2, "dev-b"), (1, 1))
        self.sql(("UPDATE batches SET chamber_id=1 WHERE label='TP-003'"))
        self.feed(2, 70.0, sensor_key="dev-b")      # chamber 2 is now empty
        self.assertEqual(self.row(2, "dev-b"), (0, 0))
        self.feed(1, 70.0, sensor_key="dev-a")      # moved block's range applies in chamber 1
        self.assertEqual([r[2:] for r in self.state(1) if r[2] == "temp"],
                         [("temp", 1, 1, 55.0, 65.0)])

    def test_colonized_block_leaves_incubator(self):
        bid = self.add_colonizing("TP-004")
        self.feed(INCUBATOR_ID, 66.0, sensor_key="dev-i")
        self.assertEqual(self.row(INCUBATOR_ID, "dev-i"), (1, 1))
        self.sql(("UPDATE batches SET status='colonized' WHERE id=?", (bid,)))
        self.feed(INCUBATOR_ID, 66.0, sensor_key="dev-i")
        self.assertEqual(self.row(INCUBATOR_ID, "dev-i"), (0, 0))
        self.feed(1, 66.0, sensor_key="dev-a")      # now in chamber 1: fruiting 60-80
        self.assertEqual(self.streaks(1, "dev-a").get("temp", 0), 0)

    def test_poll_prunes_unmapped_sensors(self):
        self.add_device("dev-a", 1)
        self.add_device("dev-off", 1, enabled=0)
        self.add_device("dev-elsewhere", 2)
        self.set_row(1, "dev-a", "temp", 1)
        self.set_row(1, "dev-off", "temp", 2)
        self.set_row(1, "dev-elsewhere", "temp", 2)
        self.set_row(1, "dev-gone", "temp", 2)
        self.set_row(1, "unknown", "temp", 2)
        with mock.patch.object(mushroom_app, "_get_govee_key", lambda: "test-key"), \
             mock.patch.object(mushroom_app, "_govee_get_state",
                               return_value={"temp_f": 70.0, "humidity_rh": 90.0}):
            mushroom_app.govee_sync_all()
        self.assertEqual(sorted({r[1] for r in self.state(1)}), ["dev-a", "unknown"])

    def test_settings_page_lists_only_mapped_sensors(self):
        self.add_device("dev-a", 1, name="Test Sensor A")
        self.add_device("dev-b", 2, name="Test Sensor B")
        self.set_row(1, "dev-a", "temp", 1)
        self.set_row(1, "dev-b", "temp", 1)         # dev-b is mapped to chamber 2, not 1
        self.set_row(1, "dev-gone", "temp", 1)
        self.set_row(1, "unknown", "temp", 1)
        html = self.client.get("/settings/alerts").get_data(as_text=True)
        self.assertIn("Test Sensor A", html)
        self.assertIn("unknown", html)
        self.assertNotIn("Test Sensor B", html)
        self.assertNotIn("dev-gone", html)


class TestSendRetry(AlertBase):
    """B-023 fix 2, kept: an undelivered alert is not left marked alerted."""

    def setUp(self):
        super().setUp()
        self.add_batch("TP-002", species="Test Pearl", status="fruiting", chamber_id=1)

    def test_success_sends_once(self):
        self.feed_and_send(1, 85.0, sensor_key="dev-a")
        for _ in range(4):
            self.feed_and_send(1, 85.0, sensor_key="dev-a", same_window=True)
        self.assertEqual(mushroom_app._send_ntfy_alert.call_count, 1)
        self.assertEqual(mushroom_app._send_alert_email.call_count, 1)
        self.assertEqual(self.row(1, "dev-a"), (5, 1))

    def test_both_channels_fail_clears_alerted_and_retries(self):
        mushroom_app._send_ntfy_alert.side_effect = RuntimeError("network down")
        mushroom_app._send_alert_email.return_value = False
        with self.assertLogs("mushroom_app", level="ERROR") as logs:
            self.feed_and_send(1, 85.0, sensor_key="dev-a")
        self.assertTrue(any("not delivered" in m for m in logs.output), logs.output)
        self.assertEqual(self.row(1, "dev-a"), (1, 0))
        self.feed_and_send(1, 85.0, sensor_key="dev-a", same_window=True)   # one try per poll
        self.assertEqual(mushroom_app._send_ntfy_alert.call_count, 2)
        mushroom_app._send_ntfy_alert.side_effect = None
        mushroom_app._send_ntfy_alert.return_value = True
        self.feed_and_send(1, 85.0, sensor_key="dev-a", same_window=True)
        self.feed_and_send(1, 85.0, sensor_key="dev-a", same_window=True)
        self.assertEqual(mushroom_app._send_ntfy_alert.call_count, 3)
        self.assertEqual(self.row(1, "dev-a"), (4, 1))

    def test_one_channel_delivering_counts(self):
        mushroom_app._send_ntfy_alert.return_value = False   # e.g. topic not set
        self.feed_and_send(1, 85.0, sensor_key="dev-a")
        self.feed_and_send(1, 85.0, sensor_key="dev-a", same_window=True)
        self.assertEqual(mushroom_app._send_alert_email.call_count, 1)
        self.assertEqual(self.row(1, "dev-a"), (2, 1))

    def test_send_functions_report_failure(self):
        # the real senders return False instead of raising when they fail
        with mock.patch.object(mushroom_app, "_get_app_setting",
                               side_effect=lambda k, d=None: "made-up-topic" if k == "alert_ntfy_topic"
                               else "test@example.invalid" if k == "alert_gmail" else d), \
             mock.patch.object(mushroom_app, "_get_gmail_password", return_value="x"), \
             mock.patch("urllib.request.urlopen", side_effect=OSError("down")), \
             mock.patch("smtplib.SMTP", side_effect=OSError("down")):
            args = ("Alert: Test Tent A Temperature HIGH", "made-up body")
            self.assertIs(REAL_NTFY(*args), False)
            self.assertIs(REAL_EMAIL(*args), False)


class TestSchema7(AlertBase):
    def version(self):
        return query(self.db, "SELECT value FROM _meta WHERE key='schema_version'")[0][0]

    def to_schema_6(self):
        """The schema-6 shape: no sensor_key, no index, no detail column."""
        self.sql("DROP INDEX idx_env_logs_sensor",
                 "ALTER TABLE environment_logs DROP COLUMN sensor_key",
                 "ALTER TABLE env_alert_sensor_state DROP COLUMN detail",
                 "ALTER TABLE env_alert_sensor_state DROP COLUMN clear_since",
                 "UPDATE _meta SET value='6' WHERE key='schema_version'")

    def test_schema_6_upgrade_is_additive_resets_and_is_idempotent(self):
        self.to_schema_6()
        self.sql("INSERT INTO environment_logs (chamber_id, logged_at, temp_f) "
                 "VALUES (1, '2026-01-01 00:00:00', 70.0)")
        self.set_row(2, "dev-h", "humidity", 3, 1)   # a B-023 streak that alerted
        init_temp_db(self.db)
        self.assertEqual(mushroom_tracker.SCHEMA_VERSION, "7")
        self.assertEqual(self.version(), "7")
        self.assertEqual([r[1] for r in query(self.db, "PRAGMA table_info(environment_logs)")][-1],
                         "sensor_key")
        self.assertEqual([r[1] for r in query(self.db, "PRAGMA table_info(env_alert_sensor_state)")],
                         ["chamber_id", "sensor_key", "parameter", "streak", "alerted",
                          "last_value", "range_lo", "range_hi", "updated_at", "detail",
                          "clear_since"])
        self.assertTrue(query(self.db, "SELECT 1 FROM sqlite_master WHERE name='idx_env_logs_sensor'"))
        self.assertEqual(query(self.db, "SELECT temp_f, sensor_key FROM environment_logs"),
                         [(70.0, None)])             # old readings kept, no sensor id
        self.assertEqual(self.row(2, "dev-h", "humidity"), (0, 0))   # new checks start clean
        self.set_row(2, "dev-h", "humidity", 2, 1)
        before = query(self.db, "SELECT * FROM env_alert_sensor_state")
        init_temp_db(self.db)                        # second run changes nothing
        self.assertEqual(self.version(), "7")
        self.assertEqual(query(self.db, "SELECT * FROM env_alert_sensor_state"), before)

    def test_schema_5_upgrade_still_works(self):
        self.to_schema_6()
        self.sql("DROP TABLE env_alert_sensor_state",
                 "UPDATE _meta SET value='5' WHERE key='schema_version'",
                 "INSERT INTO env_alert_state (chamber_id, parameter, streak, alerted) "
                 "VALUES (2, 'humidity', 3, 1)")
        self.add_device("dev-h", 2)
        init_temp_db(self.db)
        self.assertEqual(self.version(), "7")
        # carried over by B-023, then started clean by B-029
        self.assertEqual(query(self.db, "SELECT sensor_key, parameter, streak, alerted "
                                        "FROM env_alert_sensor_state"), [("dev-h", "humidity", 0, 0)])
        self.assertEqual(query(self.db, "SELECT chamber_id, parameter, streak FROM env_alert_state"),
                         [(2, "humidity", 3)])       # legacy table left alone

    def test_undo_changeset_applies(self):
        """The documented undo goes through apply_changeset unchanged."""
        import yaml
        import apply_changeset
        self.set_row(1, "dev-a", "temp", 1, 1)
        self.set_row(1, "dev-a", "quiet", 0, 0)
        cs = {"id": "test-undo-b029", "approval": "A-9999", "author": "test",
              "created": "2026-01-01", "description": "made-up undo", "schema_version": "7",
              "ops": [{"op": "upsert", "table": "_meta",
                       "values": {"key": "schema_version", "value": "6"}, "expect_rows": 1},
                      {"op": "delete", "table": "env_alert_sensor_state", "all": True,
                       "expect_rows": 2}]}
        path = self.db.parent / "undo.yaml"
        path.write_text(yaml.safe_dump(cs), encoding="utf-8")
        rc = apply_changeset.run(path, self.db, dry_run=False,
                                 backup_dir=self.db.parent / "backups", out=lambda s: None)
        self.assertEqual(rc, 0)
        self.assertEqual(self.version(), "6")
        self.assertEqual(query(self.db, "SELECT COUNT(*) FROM env_alert_sensor_state")[0][0], 0)


class TestSendAfterCommit(AlertBase):
    """B-023 point 3, kept: sends happen after the commit; a failed send loses nothing."""

    def setUp(self):
        super().setUp()
        self.add_batch("TP-002", species="Test Pearl", status="fruiting", chamber_id=1)
        conn = sqlite3.connect(self.db)
        conn.executemany(
            "INSERT INTO govee_devices (device_id, sku, device_name, chamber_id, enabled) "
            "VALUES (?, 'H5179', ?, 1, 1)",
            [("dev-a", "Test Sensor A"), ("dev-b", "Test Sensor B")])
        # dev-a has 80 min of hot readings already: the poll's reading completes
        # its window. Readings end 10 min before now (the poll's own time).
        now = datetime.now().replace(microsecond=0)
        conn.executemany(
            "INSERT INTO environment_logs (chamber_id, logged_at, temp_f, humidity_rh, sensor_key) "
            "VALUES (1, ?, ?, 90.0, ?)",
            [((now - timedelta(minutes=m)).strftime(FMT), 85.0 + m / 100, "dev-a")
             for m in range(80, 9, -10)])
        conn.commit(); conn.close()
        self.readings = {"dev-a": {"temp_f": 85.0, "humidity_rh": 90.0},
                         "dev-b": {"temp_f": 70.0, "humidity_rh": 90.0}}
        for p in (mock.patch.object(mushroom_app, "_get_govee_key", lambda: "test-key"),
                  mock.patch.object(mushroom_app, "_govee_get_state",
                                    side_effect=lambda key, did, sku: dict(self.readings[did]))):
            p.start()
            self.addCleanup(p.stop)

    def committed(self):
        """What another connection sees: committed rows only."""
        return (query(self.db, "SELECT COUNT(*) FROM environment_logs WHERE logged_at >= ?",
                      ((datetime.now() - timedelta(minutes=5)).strftime(FMT),))[0][0],
                query(self.db, "SELECT streak, alerted FROM env_alert_sensor_state "
                               "WHERE sensor_key='dev-a' AND parameter='temp'")[0])

    def test_check_env_alerts_does_not_send(self):
        conn = sqlite3.connect(self.db); conn.row_factory = sqlite3.Row
        try:
            pending = mushroom_app._check_env_alerts(conn, 1, 85.0, 90.0, sensor_key="dev-a")
            self.assertTrue(conn.in_transaction)     # left for the caller to commit
            conn.commit()
        finally:
            conn.close()
        self.assertEqual(len(pending), 1)
        mushroom_app._send_ntfy_alert.assert_not_called()
        mushroom_app._send_alert_email.assert_not_called()

    def test_poll_sends_after_commit(self):
        seen = []
        mushroom_app._send_ntfy_alert.side_effect = lambda *a: seen.append(self.committed()[0])
        ins, skp, errs = mushroom_app.govee_sync_all()
        self.assertEqual((ins, errs), (2, []))
        self.assertEqual(seen, [2])                  # both readings committed before the send
        self.assertEqual(self.committed(), (2, (1, 1)))
        subject = mushroom_app._send_alert_email.call_args[0][0]
        self.assertEqual(subject, "Alert: Test Tent A (Test Sensor A) Temperature HIGH")
        self.assertEqual(self.row(1, "dev-b"), (0, 0))   # dev-b: window not full, nothing held
        self.assertEqual(query(self.db, "SELECT sensor_key FROM environment_logs "
                                        "WHERE temp_f=70.0"), [("dev-b",)])

    def test_one_failed_channel_keeps_reading(self):
        mushroom_app._send_ntfy_alert.side_effect = RuntimeError("network down")
        ins, skp, errs = mushroom_app.govee_sync_all()
        self.assertEqual(ins, 2)
        self.assertEqual(self.committed(), (2, (1, 1)))       # email delivered it
        mushroom_app._send_alert_email.assert_called_once()   # other channel still tried

    def test_all_channels_failed_keeps_reading_and_clears_alerted(self):
        mushroom_app._send_ntfy_alert.side_effect = RuntimeError("network down")
        mushroom_app._send_alert_email.return_value = False
        ins, skp, errs = mushroom_app.govee_sync_all()
        self.assertEqual(ins, 2)
        self.assertEqual(self.committed(), (2, (1, 0)))

    def test_failed_alert_check_keeps_reading(self):
        with mock.patch.object(mushroom_app, "_lookup_timeline", side_effect=RuntimeError("boom")):
            ins, skp, errs = mushroom_app.govee_sync_all()
        self.assertEqual(ins, 2)
        self.assertEqual(query(self.db, "SELECT COUNT(*) FROM environment_logs WHERE logged_at >= ?",
                               ((datetime.now() - timedelta(minutes=5)).strftime(FMT),))[0][0], 2)
        # the reading's check rows rolled back; only the separate quiet check wrote
        self.assertEqual(query(self.db, "SELECT DISTINCT parameter FROM env_alert_sensor_state"),
                         [("quiet",)])
        self.assertTrue(all("alert check error" in e for e in errs), errs)
        self.assertEqual(len(errs), 2)
        mushroom_app._send_ntfy_alert.assert_not_called()


if __name__ == "__main__":
    import unittest
    unittest.main()
