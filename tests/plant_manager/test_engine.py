from __future__ import annotations

from datetime import timedelta
import importlib.util
from pathlib import Path
import sys
import types
import unittest

ROOT = Path(__file__).resolve().parents[2]
PKG_DIR = ROOT / "custom_components" / "plant_manager"
PKG_NAME = "test_plant_manager_addon"


def _load_module(module_name: str, path: Path):
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def load_addon_modules():
    if PKG_NAME not in sys.modules:
        package = types.ModuleType(PKG_NAME)
        package.__path__ = [str(PKG_DIR)]
        sys.modules[PKG_NAME] = package

    models = _load_module(f"{PKG_NAME}.models", PKG_DIR / "models.py")
    engine = _load_module(f"{PKG_NAME}.engine", PKG_DIR / "engine.py")
    return models, engine


models, engine = load_addon_modules()


class PlantManagerEngineTests(unittest.TestCase):
    def _make_plant(self, **overrides):
        now = engine.to_iso(engine.now_utc())
        payload = {
            "id": "plant-1",
            "name": "Spider Plant",
            "zone": "indoor",
            "location_label": "Office",
            "moisture_sensor_entity_id": "sensor.office_plant_moisture",
            "battery_sensor_entity_id": "sensor.office_plant_battery",
            "low_threshold": 25.0,
            "battery_low_threshold": 15.0,
            "min_increase": 5.0,
            "min_interval_days": 1,
            "alerts_enabled": True,
            "notes": None,
            "last_watered_at": None,
            "last_notified_at": None,
            "created_at": now,
            "updated_at": now,
            "last_moisture": None,
            "last_moisture_at": None,
            "pending_watering_since": None,
            "pending_previous_moisture": None,
            "current_status": None,
            "current_moisture": None,
            "current_battery": None,
            "needs_water": False,
        }
        payload.update(overrides)
        return models.Plant(**payload)

    def test_evaluate_status_prefers_battery_low_over_dry(self) -> None:
        plant = self._make_plant()
        snapshot = engine.evaluate_status(plant, moisture=18.0, battery=10.0, now=engine.now_utc())

        self.assertEqual(snapshot.status, models.STATUS_BATTERY_LOW)
        self.assertFalse(snapshot.needs_water)

    def test_evaluate_status_marks_recently_watered_within_interval(self) -> None:
        watered_at = engine.to_iso(engine.now_utc() - timedelta(hours=4))
        plant = self._make_plant(last_watered_at=watered_at, min_interval_days=2)

        snapshot = engine.evaluate_status(plant, moisture=10.0, battery=80.0, now=engine.now_utc())

        self.assertEqual(snapshot.status, models.STATUS_RECENTLY_WATERED)
        self.assertFalse(snapshot.needs_water)

    def test_evaluate_status_handles_disabled_alerts(self) -> None:
        plant = self._make_plant(alerts_enabled=False)

        snapshot = engine.evaluate_status(plant, moisture=10.0, battery=80.0, now=engine.now_utc())

        self.assertEqual(snapshot.status, models.STATUS_ALERTS_DISABLED)
        self.assertFalse(snapshot.needs_water)

    def test_update_watering_detection_confirms_sustained_increase(self) -> None:
        plant = self._make_plant(last_moisture=20.0)
        started_at = engine.now_utc()
        first_updates, first_event = engine.update_watering_detection(plant, moisture=27.0, now=started_at)

        self.assertIsNone(first_event)
        self.assertIsNotNone(first_updates["pending_watering_since"])

        confirmed_plant = self._make_plant(
            last_moisture=27.0,
            pending_watering_since=first_updates["pending_watering_since"],
            pending_previous_moisture=20.0,
        )
        second_updates, second_event = engine.update_watering_detection(
            confirmed_plant,
            moisture=28.0,
            now=started_at + timedelta(minutes=6),
        )

        self.assertEqual(second_event["event_type"], "auto_watered")
        self.assertIsNotNone(second_updates["last_watered_at"])
        self.assertIsNone(second_updates["last_notified_at"])

    def test_append_watering_event_computes_delta_and_prepends_newest_first(self) -> None:
        existing = [{"timestamp": "2026-01-01T00:00:00+00:00", "source": "manual",
                     "previous_moisture": None, "current_moisture": 40.0, "delta": None}]

        result = engine.append_watering_event(
            existing,
            source="auto",
            timestamp="2026-01-02T00:00:00+00:00",
            previous_moisture=20.0,
            current_moisture=35.0,
        )

        self.assertEqual(len(result), 2)
        self.assertEqual(result[0]["timestamp"], "2026-01-02T00:00:00+00:00")
        self.assertEqual(result[0]["source"], "auto")
        self.assertEqual(result[0]["delta"], 15.0)
        self.assertEqual(result[1], existing[0])

    def test_append_watering_event_manual_source_has_no_previous_moisture_or_delta(self) -> None:
        result = engine.append_watering_event(
            None,
            source="manual",
            timestamp="2026-01-01T00:00:00+00:00",
            previous_moisture=None,
            current_moisture=42.0,
        )

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["source"], "manual")
        self.assertIsNone(result[0]["previous_moisture"])
        self.assertIsNone(result[0]["delta"])
        self.assertEqual(result[0]["current_moisture"], 42.0)

    def test_append_watering_event_caps_at_max_entries(self) -> None:
        history: list[dict[str, object]] = []
        for i in range(engine.MAX_WATERING_HISTORY_ENTRIES + 5):
            history = engine.append_watering_event(
                history,
                source="manual",
                timestamp=f"event-{i}",
                previous_moisture=None,
                current_moisture=float(i),
            )

        self.assertEqual(len(history), engine.MAX_WATERING_HISTORY_ENTRIES)
        self.assertEqual(history[0]["timestamp"], f"event-{engine.MAX_WATERING_HISTORY_ENTRIES + 4}")
        self.assertEqual(history[-1]["timestamp"], "event-5")

    def _step(self, plant, moisture, now):
        """Apply one reading and fold the updates back into the plant, like the coordinator."""
        updates, event = engine.update_watering_detection(plant, moisture=moisture, now=now)
        fields = {k: getattr(plant, k) for k in plant.__dataclass_fields__}
        fields.update({k: v for k, v in updates.items() if k in fields})
        return models.Plant(**fields), event

    def test_gradual_rise_over_several_readings_is_detected(self) -> None:
        t0 = engine.now_utc()
        plant = self._make_plant(min_increase=15.0, last_moisture=20.0)
        plant, event = self._step(plant, 20.0, t0)
        for minutes, moisture in ((1, 24.0), (2, 30.0), (3, 36.0)):
            plant, event = self._step(plant, moisture, t0 + timedelta(minutes=minutes))
            self.assertIsNone(event)
        self.assertIsNotNone(plant.pending_watering_since)
        self.assertEqual(plant.pending_previous_moisture, 20.0)

        plant, event = self._step(plant, 36.0, t0 + timedelta(minutes=9))
        self.assertEqual(event["event_type"], "auto_watered")
        self.assertEqual(event["details"]["delta"], 16.0)
        self.assertEqual(plant.baseline_moisture, 36.0)

    def test_small_fluctuations_do_not_start_pending_watering(self) -> None:
        t0 = engine.now_utc()
        plant = self._make_plant(min_increase=15.0, last_moisture=30.0)
        for minutes, moisture in enumerate((30.0, 33.0, 31.0, 35.0, 32.0, 36.0)):
            plant, event = self._step(plant, moisture, t0 + timedelta(minutes=minutes))
            self.assertIsNone(event)
            self.assertIsNone(plant.pending_watering_since)

    def test_baseline_expires_after_window(self) -> None:
        t0 = engine.now_utc()
        plant = self._make_plant(min_increase=15.0, last_moisture=20.0)
        plant, _ = self._step(plant, 20.0, t0)
        late = t0 + timedelta(seconds=engine.WATERING_BASELINE_WINDOW_SECONDS + 60)
        # Slow drift: baseline expired, so the reference becomes the previous reading.
        plant = self._make_plant(**{**{k: getattr(plant, k) for k in plant.__dataclass_fields__}, "last_moisture": 30.0})
        plant, _ = self._step(plant, 32.0, late)
        self.assertIsNone(plant.pending_watering_since)
        self.assertEqual(plant.baseline_moisture, 32.0)

    def test_due_for_digest_reminds_after_interval(self) -> None:
        now = engine.now_utc()
        recent = engine.to_iso(now - timedelta(hours=2))
        old = engine.to_iso(now - timedelta(hours=engine.REMINDER_INTERVAL_HOURS + 1))
        for notified, expected in ((None, True), (recent, False), (old, True)):
            plant = self._make_plant(last_notified_at=notified)
            snapshot = engine.evaluate_status(plant, moisture=5.0, battery=90.0, now=now)
            self.assertEqual(engine.due_for_digest(snapshot, now=now), expected)

    def test_due_for_digest_after_watering_since_last_notice(self) -> None:
        now = engine.now_utc()
        plant = self._make_plant(
            last_notified_at=engine.to_iso(now - timedelta(hours=3)),
            last_watered_at=engine.to_iso(now - timedelta(hours=2)),
            min_interval_days=1,
        )
        snapshot = engine.evaluate_status(plant, moisture=5.0, battery=90.0, now=now + timedelta(days=2))
        self.assertTrue(engine.due_for_digest(snapshot, now=now))

    def test_digest_message_groups_indoor_and_outdoor(self) -> None:
        indoor = engine.evaluate_status(self._make_plant(name="Fern", zone="indoor"), moisture=12.0, battery=90.0, now=engine.now_utc())
        outdoor = engine.evaluate_status(self._make_plant(id="plant-2", name="Rosemary", zone="outdoor"), moisture=9.0, battery=90.0, now=engine.now_utc())

        message = engine.format_digest_message([indoor, outdoor])

        self.assertIn("Indoor:", message)
        self.assertIn("Outdoor:", message)
        self.assertIn("Fern", message)
        self.assertIn("Rosemary", message)

    def test_parse_float_rejects_non_finite_values(self):
        for bad in ("nan", "inf", "-inf", float("nan"), "unavailable", "", None, "abc"):
            self.assertIsNone(engine.parse_float(bad))
        self.assertEqual(engine.parse_float("12.5"), 12.5)

    def test_naive_timestamps_are_treated_as_utc(self):
        now = engine.now_utc()
        naive = (now - timedelta(days=2)).replace(tzinfo=None).isoformat()
        self.assertEqual(engine.days_since(naive, now=now), 2)
        plant = self._make_plant(last_watered_at=naive, min_interval_days=3)
        self.assertTrue(engine.is_recently_watered(plant, now=now))

    def test_sensor_outage_does_not_rearm_notifications(self):
        now = engine.now_utc()
        plant = self._make_plant(last_notified_at=engine.to_iso(now))
        unavailable = engine.evaluate_status(plant, moisture=None, battery=None, now=now)
        self.assertEqual(engine.reset_notification_suppression(plant, unavailable), {})
        ok = engine.evaluate_status(plant, moisture=60.0, battery=90.0, now=now)
        self.assertEqual(
            engine.reset_notification_suppression(plant, ok), {"last_notified_at": None}
        )


if __name__ == "__main__":
    unittest.main()
