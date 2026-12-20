"""B-023: incubation-chamber alerts, per-sensor streaks, sends after commit,
retry on a failed send, stale-row resets and the schema 5 -> 6 carry-over.

Temp DB only; ntfy / email are always mocked and the Govee API is faked.
Species, chambers, sensors and readings are made up.
"""
import sqlite3
from unittest import mock

from species_targets import clear_species_db_cache
from tests.helpers import init_temp_db, query
from tests.test_quick_entry import INCUBATOR_ID, QuickEntryBase, mushroom_app

import mushroom_tracker

REAL_NTFY, REAL_EMAIL = mushroom_app._send_ntfy_alert, mushroom_app._send_alert_email


def settings(key, default=None):
    return "1" if key == "alert_enabled" else default


class AlertBase(QuickEntryBase):
    WITH_INCUBATOR = True

    def setUp(self):
        super().setUp()
        clear_species_db_cache()
        self.addCleanup(clear_species_db_cache)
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

    def check(self, chamber_id, temp_f, humidity_rh=90.0, co2_ppm=None, **kw):
        conn = sqlite3.connect(self.db); conn.row_factory = sqlite3.Row
        try:
            pending = mushroom_app._check_env_alerts(conn, chamber_id, temp_f, humidity_rh,
                                                     co2_ppm, **kw)
            conn.commit()
        finally:
            conn.close()
        return pending

    def check_and_send(self, *a, **kw):
        pending = self.check(*a, **kw)
        mushroom_app._send_pending_alerts(pending)
        return pending

    def state(self, chamber_id=None):
        rows = query(self.db, "SELECT chamber_id, sensor_key, parameter, streak, alerted, "
                              "range_lo, range_hi FROM env_alert_sensor_state ORDER BY rowid")
        return [r for r in rows if chamber_id is None or r[0] == chamber_id]

    def streaks(self, chamber_id, sensor="unknown"):
        return {r[2]: r[3] for r in self.state(chamber_id) if r[1] == sensor}

    def row(self, chamber_id, sensor, param="temp"):
        rows = query(self.db, "SELECT streak, alerted FROM env_alert_sensor_state "
                              "WHERE chamber_id=? AND sensor_key=? AND parameter=?",
                     (chamber_id, sensor, param))
        return rows[0] if rows else None


class TestIncubationChamber(AlertBase):
    """Point 1 and Paul's decision A: INC alerts on the colonizing range of the
    blocks located in it, widened by INCUBATION_TEMP_MARGIN_F (70-75 -> 68-77)."""

    def test_margin_constant(self):
        self.assertEqual(mushroom_app.INCUBATION_TEMP_MARGIN_F, 2.0)

    def test_incubator_margin_boundaries(self):
        self.add_colonizing("TP-001")
        for t in (68.0, 69.0, 76.0, 77.0):           # outside 70-75 but inside the margin
            self.check(INCUBATOR_ID, t)
            self.assertEqual(self.streaks(INCUBATOR_ID).get("temp", 0), 0, t)
        self.check(INCUBATOR_ID, 77.1)
        self.assertEqual([r[2:] for r in self.state(INCUBATOR_ID)], [("temp", 1, 0, 68.0, 77.0)])
        self.check(INCUBATOR_ID, 67.9)
        self.assertEqual(self.streaks(INCUBATOR_ID)["temp"], 2)

    def test_incubator_uses_colonizing_range(self):
        self.add_colonizing("TP-001")
        self.check(INCUBATOR_ID, 78.0)               # inside fruiting 60-80, above 75 + 2
        self.assertEqual([r[2:] for r in self.state(INCUBATOR_ID)], [("temp", 1, 0, 68.0, 77.0)])
        self.check(INCUBATOR_ID, 72.0)
        self.assertEqual(self.streaks(INCUBATOR_ID)["temp"], 0)

    def test_incubator_alert_due_after_three(self):
        self.add_colonizing("TP-001")
        self.assertEqual(self.check(INCUBATOR_ID, 66.0), [])
        self.assertEqual(self.check(INCUBATOR_ID, 66.0), [])
        pending = self.check(INCUBATOR_ID, 66.0)
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["args"][1:7], ("temp", 66.0, 68.0, 77.0, "TP-001", "Test Pearl"))
        self.assertEqual(self.check(INCUBATOR_ID, 66.0), [])   # once per excursion

    def test_incubator_ignores_humidity_and_co2(self):
        # species data has no colonizing humidity / CO2 range
        self.add_colonizing("TP-001")
        self.check(INCUBATOR_ID, 72.0, humidity_rh=40.0, co2_ppm=5000)
        self.assertEqual(self.streaks(INCUBATOR_ID).get("humidity", 0), 0)
        self.assertEqual(self.streaks(INCUBATOR_ID).get("co2", 0), 0)

    def test_fruiting_chamber_skips_block_in_incubator(self):
        # chamber_id=1 is the block's fruiting chamber, but it sits in the incubator
        self.add_colonizing("TP-001")
        self.check(1, 85.0, humidity_rh=50.0)
        self.assertEqual(self.state(1), [])

    def test_fruiting_chamber_has_no_margin(self):
        self.add_batch("TP-002", species="Test Pearl", status="fruiting", chamber_id=1)
        self.check(1, 80.0)                          # top of fruiting 60-80
        self.assertEqual(self.streaks(1).get("temp", 0), 0)
        self.check(1, 80.5, humidity_rh=84.5)
        self.assertEqual({r[2]: r[3:] for r in self.state(1)},
                         {"temp": (1, 0, 60.0, 80.0), "humidity": (1, 0, 85.0, 95.0)})

    def test_incubator_checks_blocks_located_in_it(self):
        # Schema-independent: the colonizing block in the incubator is looked up at all.
        self.add_colonizing("TP-001")
        asked = []
        real = mushroom_app._lookup_timeline
        with mock.patch.object(mushroom_app, "_lookup_timeline",
                               side_effect=lambda sp, conn=None: asked.append(sp) or real(sp, conn)):
            try:
                self.check(INCUBATOR_ID, 78.0)
            except sqlite3.Error:
                pass
        self.assertEqual(asked, ["Test Pearl"])

    def test_mixed_species_any_block_out_of_range_counts(self):
        # Same rule as fruiting: out of range for any block; the first such block names it.
        self.add_colonizing("TP-001", species="Test Pearl")         # 70-75 -> 68-77
        self.add_colonizing("TC-001", species="Test Cold Fungus")   # 60-65 -> 58-67
        self.check(INCUBATOR_ID, 72.0)
        self.assertEqual([r[2:] for r in self.state(INCUBATOR_ID)], [("temp", 1, 0, 58.0, 67.0)])
        self.check(INCUBATOR_ID, 67.5)               # outside both: first block (TP-001) wins
        self.assertEqual([r[2:] for r in self.state(INCUBATOR_ID)], [("temp", 2, 0, 68.0, 77.0)])

    def test_unknown_species_uses_default_colonizing_range(self):
        from agent_config import DEFAULT_TIMELINE
        lo, hi = DEFAULT_TIMELINE["colonization_temp_f"]
        m = mushroom_app.INCUBATION_TEMP_MARGIN_F
        self.add_colonizing("MU-001", species="Made-up Unlisted")
        self.check(INCUBATOR_ID, hi + m + 1)
        self.assertEqual([r[2:] for r in self.state(INCUBATOR_ID)],
                         [("temp", 1, 0, float(lo - m), float(hi + m))])


class TestPerSensorStreak(AlertBase):
    """Point 2: each sensor keeps its own streak."""

    def setUp(self):
        super().setUp()
        self.add_batch("TP-002", species="Test Pearl", status="fruiting", chamber_id=1)

    def test_second_sensor_does_not_reset_first(self):
        pending = []
        for _ in range(3):
            pending += self.check(1, 85.0, sensor_key="dev-a")   # out of range
            pending += self.check(1, 70.0, sensor_key="dev-b")   # in range
        self.assertEqual(self.streaks(1, "dev-a")["temp"], 3)
        self.assertEqual(self.streaks(1, "dev-b").get("temp", 0), 0)
        self.assertEqual([p["key"] for p in pending], [(1, "dev-a", "temp")])

    def test_streaks_are_separate_rows(self):
        self.check(1, 85.0, sensor_key="dev-a")
        self.check(1, 85.0, sensor_key="dev-b")
        self.check(1, 85.0, sensor_key="dev-b")
        self.assertEqual(self.streaks(1, "dev-a")["temp"], 1)
        self.assertEqual(self.streaks(1, "dev-b")["temp"], 2)

    def test_no_sensor_identity_is_one_unknown_sensor(self):
        self.check(1, 85.0)
        self.check(1, 85.0, sensor_key=None)
        self.check(1, 85.0, sensor_key="")
        self.assertEqual(self.streaks(1, "unknown")["temp"], 3)
        self.assertEqual({r[1] for r in self.state(1)}, {"unknown"})

    def test_missing_parameter_creates_no_row(self):
        self.check(1, None, humidity_rh=None, co2_ppm=None, sensor_key="dev-a")
        self.assertEqual(self.state(1), [])

    def test_sensor_name_in_message(self):
        for _ in range(3):
            pending = self.check(1, 85.0, sensor_key="dev-a", sensor_name="Test Sensor A")
        self.assertEqual(pending[0]["args"][0], "Test Tent A (Test Sensor A)")


class TestStaleRows(AlertBase):
    """Fix 3: rows reset or pruned when they no longer describe a live excursion."""

    def setUp(self):
        super().setUp()
        self.bid = self.add_batch("TP-002", species="Test Pearl", status="fruiting", chamber_id=1)

    def test_no_active_blocks_resets_row(self):
        self.set_row(1, "dev-a", "temp", 3, 1)
        self.sql(("UPDATE batches SET status='done' WHERE id=?", (self.bid,)))
        self.assertEqual(self.check(1, 85.0, sensor_key="dev-a"), [])
        self.assertEqual(self.row(1, "dev-a"), (0, 0))

    def test_retired_chamber_resets_rows(self):
        self.set_row(1, "dev-a", "temp", 3, 1)
        self.set_row(1, "unknown", "humidity", 2, 0)
        self.sql("UPDATE chambers SET retired_at='2026-01-01' WHERE id=1")
        self.check(1, 85.0, sensor_key="dev-a")
        self.assertEqual([r[3:5] for r in self.state(1)], [(0, 0), (0, 0)])

    def test_sensor_moved_drops_old_chamber_row(self):
        self.add_batch("TP-003", species="Test Pearl", status="fruiting", chamber_id=2)
        self.set_row(1, "dev-a", "temp", 2, 0)
        self.check(2, 85.0, sensor_key="dev-a")      # dev-a now reports from chamber 2
        self.assertIsNone(self.row(1, "dev-a"))
        self.assertEqual(self.row(2, "dev-a"), (1, 0))

    def test_block_move_judged_against_new_chamber(self):
        self.add_batch("TP-003", species="Test Cold Fungus", status="fruiting", chamber_id=2)
        self.check(1, 70.0, sensor_key="dev-a")
        self.check(2, 70.0, sensor_key="dev-b")     # above Test Cold Fungus 55-65
        self.assertEqual(self.row(2, "dev-b"), (1, 0))
        self.sql(("UPDATE batches SET chamber_id=1 WHERE label='TP-003'"))
        self.check(2, 70.0, sensor_key="dev-b")     # chamber 2 is now empty
        self.assertEqual(self.row(2, "dev-b"), (0, 0))
        self.check(1, 70.0, sensor_key="dev-a")     # moved block's range applies in chamber 1
        self.assertEqual([r[2:] for r in self.state(1)], [("temp", 1, 0, 55.0, 65.0)])

    def test_colonized_block_leaves_incubator(self):
        bid = self.add_colonizing("TP-004")
        self.check(INCUBATOR_ID, 66.0, sensor_key="dev-i")
        self.assertEqual(self.row(INCUBATOR_ID, "dev-i"), (1, 0))
        self.sql(("UPDATE batches SET status='colonized' WHERE id=?", (bid,)))
        self.check(INCUBATOR_ID, 66.0, sensor_key="dev-i")
        self.assertEqual(self.row(INCUBATOR_ID, "dev-i"), (0, 0))
        self.check(1, 66.0, sensor_key="dev-a")      # now in chamber 1: fruiting 60-80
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
        self.assertEqual(sorted(r[1] for r in self.state(1)), ["dev-a", "unknown"])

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
    """Fix 2: an undelivered alert is not left marked alerted; one retry per reading."""

    def setUp(self):
        super().setUp()
        self.add_batch("TP-002", species="Test Pearl", status="fruiting", chamber_id=1)

    def test_success_sends_once(self):
        for _ in range(5):
            self.check_and_send(1, 85.0, sensor_key="dev-a")
        self.assertEqual(mushroom_app._send_ntfy_alert.call_count, 1)
        self.assertEqual(mushroom_app._send_alert_email.call_count, 1)
        self.assertEqual(self.row(1, "dev-a"), (5, 1))

    def test_both_channels_fail_clears_alerted_and_retries(self):
        mushroom_app._send_ntfy_alert.side_effect = RuntimeError("network down")
        mushroom_app._send_alert_email.return_value = False
        with self.assertLogs("mushroom_app", level="ERROR") as logs:
            for _ in range(3):
                self.check_and_send(1, 85.0, sensor_key="dev-a")
        self.assertTrue(any("not delivered" in m for m in logs.output), logs.output)
        self.assertEqual(self.row(1, "dev-a"), (3, 0))
        self.assertEqual(mushroom_app._send_ntfy_alert.call_count, 1)
        # still failing: exactly one more try per reading, never more
        self.check_and_send(1, 85.0, sensor_key="dev-a")
        self.check_and_send(1, 85.0, sensor_key="dev-a")
        self.assertEqual(mushroom_app._send_ntfy_alert.call_count, 3)
        # network back: one send, then quiet
        mushroom_app._send_ntfy_alert.side_effect = None
        mushroom_app._send_ntfy_alert.return_value = True
        self.check_and_send(1, 85.0, sensor_key="dev-a")
        self.check_and_send(1, 85.0, sensor_key="dev-a")
        self.assertEqual(mushroom_app._send_ntfy_alert.call_count, 4)
        self.assertEqual(self.row(1, "dev-a"), (7, 1))

    def test_one_channel_delivering_counts(self):
        mushroom_app._send_ntfy_alert.return_value = False   # e.g. topic not set
        for _ in range(4):
            self.check_and_send(1, 85.0, sensor_key="dev-a")
        self.assertEqual(mushroom_app._send_alert_email.call_count, 1)
        self.assertEqual(self.row(1, "dev-a"), (4, 1))

    def test_send_functions_report_failure(self):
        # the real senders return False instead of raising when they fail
        with mock.patch.object(mushroom_app, "_get_app_setting",
                               side_effect=lambda k, d=None: "made-up-topic" if k == "alert_ntfy_topic"
                               else "test@example.invalid" if k == "alert_gmail" else d), \
             mock.patch.object(mushroom_app, "_get_gmail_password", return_value="x"), \
             mock.patch("urllib.request.urlopen", side_effect=OSError("down")), \
             mock.patch("smtplib.SMTP", side_effect=OSError("down")):
            args = ("Test Tent A", "temp", 85.0, 60, 80, "TP-002", "Test Pearl", 3, "F")
            self.assertIs(REAL_NTFY(*args), False)
            self.assertIs(REAL_EMAIL(*args), False)


class TestSchema6(AlertBase):
    def version(self):
        return query(self.db, "SELECT value FROM _meta WHERE key='schema_version'")[0][0]

    def to_schema_5(self):
        self.sql("DROP TABLE env_alert_sensor_state",
                 "UPDATE _meta SET value='5' WHERE key='schema_version'")

    def test_schema_5_upgrade_is_additive_and_idempotent(self):
        self.to_schema_5()
        self.sql("INSERT INTO env_alert_state (chamber_id, parameter, streak, alerted) "
                 "VALUES (1, 'temp', 2, 0)")
        init_temp_db(self.db)
        self.assertEqual(mushroom_tracker.SCHEMA_VERSION, "6")
        self.assertEqual(self.version(), "6")
        cols = [r[1] for r in query(self.db, "PRAGMA table_info(env_alert_sensor_state)")]
        self.assertEqual(cols, ["chamber_id", "sensor_key", "parameter", "streak", "alerted",
                                "last_value", "range_lo", "range_hi", "updated_at"])
        pk = [r[1] for r in sorted(query(self.db, "PRAGMA table_info(env_alert_sensor_state)"),
                                   key=lambda r: r[5]) if r[5]]
        self.assertEqual(pk, ["chamber_id", "sensor_key", "parameter"])
        # legacy table and its rows are left alone (revert path)
        self.assertEqual(query(self.db, "SELECT chamber_id, parameter, streak FROM env_alert_state"),
                         [(1, "temp", 2)])
        self.check(1, 85.0, sensor_key="dev-a")
        before = query(self.db, "SELECT * FROM env_alert_sensor_state")
        init_temp_db(self.db)                        # second run changes nothing
        self.assertEqual(self.version(), "6")
        self.assertEqual(query(self.db, "SELECT * FROM env_alert_sensor_state"), before)

    def test_upgrade_carries_streak_to_climate_sensors_only(self):
        self.add_batch("TP-005", species="Test Pearl", status="fruiting", chamber_id=2)
        self.add_device("dev-h", 2, name="Test Hygrometer")                       # has reported
        self.add_device("dev-m", 2, name="Test Mister", last_synced=None)        # never a reading
        self.add_device("dev-l", 2, name="Test Light", last_synced=None, device_type="light")
        self.add_device("dev-x", 2, name="Test Off", enabled=0)
        self.to_schema_5()
        self.sql("INSERT INTO env_alert_state (chamber_id, parameter, streak, alerted, last_value, "
                 "range_lo, range_hi) VALUES (2, 'humidity', 3, 1, 70.0, 85, 95)",
                 "INSERT INTO env_alert_state (chamber_id, parameter, streak, alerted) "
                 "VALUES (2, 'temp', 0, 0)")
        init_temp_db(self.db)
        self.assertEqual(query(self.db, "SELECT chamber_id, sensor_key, parameter, streak, alerted, "
                                        "last_value FROM env_alert_sensor_state"),
                         [(2, "dev-h", "humidity", 3, 1, 70.0)])
        # the excursion that already alerted does not alert again
        self.assertEqual(self.check(2, 70.0, humidity_rh=70.0, sensor_key="dev-h"), [])
        self.assertEqual(self.row(2, "dev-h", "humidity"), (4, 1))

    def test_carry_over_never_overwrites(self):
        self.add_device("dev-h", 2)
        self.sql("INSERT INTO env_alert_state (chamber_id, parameter, streak, alerted) "
                 "VALUES (2, 'humidity', 3, 1)")
        self.set_row(2, "dev-h", "humidity", 0, 0)
        self.sql("UPDATE _meta SET value='5' WHERE key='schema_version'")
        init_temp_db(self.db)
        self.assertEqual(self.row(2, "dev-h", "humidity"), (0, 0))

    def test_poll_ignores_non_climate_devices(self):
        self.add_batch("TP-005", species="Test Pearl", status="fruiting", chamber_id=2)
        for did in ("dev-m", "dev-l", "dev-s"):
            self.add_device(did, 2, last_synced=None)
        self.add_device("dev-t", 2, last_synced=None)        # temperature but no humidity
        states = {"dev-m": {}, "dev-l": {}, "dev-s": {}, "dev-t": {"temp_f": 99.0}}
        with mock.patch.object(mushroom_app, "_get_govee_key", lambda: "test-key"), \
             mock.patch.object(mushroom_app, "_govee_get_state",
                               side_effect=lambda k, did, sku: dict(states[did])):
            ins, skp, errs = mushroom_app.govee_sync_all()
        self.assertEqual(ins, 0)
        self.assertEqual(self.state(), [])
        mushroom_app._send_ntfy_alert.assert_not_called()

    def test_undo_changeset_applies(self):
        """Fix 4: the documented undo goes through apply_changeset unchanged."""
        import yaml
        import apply_changeset
        self.sql("INSERT INTO env_alert_state (chamber_id, parameter, streak, alerted) "
                 "VALUES (2, 'humidity', 3, 1)")
        cs = {"id": "test-undo-b023", "approval": "A-9999", "author": "test",
              "created": "2026-01-01", "description": "made-up undo", "schema_version": "6",
              "ops": [{"op": "upsert", "table": "_meta",
                       "values": {"key": "schema_version", "value": "5"}, "expect_rows": 1},
                      {"op": "update", "table": "env_alert_state",
                       "where": {"chamber_id": 2, "parameter": "humidity"},
                       "values": {"streak": 0, "alerted": 0}, "expect_rows": 1}]}
        path = self.db.parent / "undo.yaml"
        path.write_text(yaml.safe_dump(cs), encoding="utf-8")
        rc = apply_changeset.run(path, self.db, dry_run=False,
                                 backup_dir=self.db.parent / "backups", out=lambda s: None)
        self.assertEqual(rc, 0)
        self.assertEqual(self.version(), "5")
        self.assertEqual(query(self.db, "SELECT streak, alerted FROM env_alert_state"), [(0, 0)])


class TestSendAfterCommit(AlertBase):
    """Point 3: sends happen after the commit; a failed send loses nothing."""

    def setUp(self):
        super().setUp()
        self.add_batch("TP-002", species="Test Pearl", status="fruiting", chamber_id=1)
        conn = sqlite3.connect(self.db)
        conn.executemany(
            "INSERT INTO govee_devices (device_id, sku, device_name, chamber_id, enabled) "
            "VALUES (?, 'H5179', ?, 1, 1)",
            [("dev-a", "Test Sensor A"), ("dev-b", "Test Sensor B")])
        # dev-a is two readings into an excursion; dev-b is not. The legacy
        # per-chamber row is there too, so the same test also runs on pre-B-023 code.
        conn.execute("INSERT INTO env_alert_state (chamber_id, parameter, streak, alerted) "
                     "VALUES (1, 'temp', 2, 0)")
        try:
            conn.execute("INSERT INTO env_alert_sensor_state (chamber_id, sensor_key, parameter, "
                         "streak, alerted) VALUES (1, 'dev-a', 'temp', 2, 0)")
        except sqlite3.OperationalError:
            pass                                     # pre-B-023 schema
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
        return (query(self.db, "SELECT COUNT(*) FROM environment_logs")[0][0],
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
        mushroom_app._send_ntfy_alert.side_effect = lambda *a: seen.append(
            query(self.db, "SELECT COUNT(*) FROM environment_logs")[0][0])
        ins, skp, errs = mushroom_app.govee_sync_all()
        self.assertEqual((ins, errs), (2, []))
        self.assertEqual(seen, [2])                  # both readings committed before the send
        self.assertEqual(self.committed(), (2, (3, 1)))
        args = mushroom_app._send_alert_email.call_args[0]
        self.assertEqual(args[:2], ("Test Tent A (Test Sensor A)", "temp"))
        self.assertEqual(self.streaks(1, "dev-b").get("temp", 0), 0)

    def test_one_failed_channel_keeps_reading(self):
        mushroom_app._send_ntfy_alert.side_effect = RuntimeError("network down")
        ins, skp, errs = mushroom_app.govee_sync_all()
        self.assertEqual(ins, 2)
        self.assertEqual(self.committed(), (2, (3, 1)))       # email delivered it
        mushroom_app._send_alert_email.assert_called_once()   # other channel still tried

    def test_all_channels_failed_keeps_reading_and_clears_alerted(self):
        mushroom_app._send_ntfy_alert.side_effect = RuntimeError("network down")
        mushroom_app._send_alert_email.return_value = False
        ins, skp, errs = mushroom_app.govee_sync_all()
        self.assertEqual(ins, 2)
        self.assertEqual(self.committed(), (2, (3, 0)))

    def test_failed_alert_check_keeps_reading(self):
        with mock.patch.object(mushroom_app, "_lookup_timeline", side_effect=RuntimeError("boom")):
            ins, skp, errs = mushroom_app.govee_sync_all()
        self.assertEqual(ins, 2)
        self.assertEqual(query(self.db, "SELECT COUNT(*) FROM environment_logs")[0][0], 2)
        self.assertTrue(all("alert check error" in e for e in errs), errs)
        self.assertEqual(len(errs), 2)
        mushroom_app._send_ntfy_alert.assert_not_called()


if __name__ == "__main__":
    import unittest
    unittest.main()
