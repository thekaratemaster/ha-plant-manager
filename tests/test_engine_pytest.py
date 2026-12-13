from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from custom_components.plant_manager import engine
from custom_components.plant_manager.models import (
    STATUS_ALERTS_DISABLED,
    STATUS_BATTERY_LOW,
    STATUS_DRY,
    STATUS_OK,
    STATUS_RECENTLY_WATERED,
    STATUS_SENSOR_UNAVAILABLE,
)

from .test_models import make_plant

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, None), ("", None), ("unknown", None), ("unavailable", None), ("abc", None), ("42.5", 42.5), (7, 7.0)],
)
def test_parse_float(value, expected):
    assert engine.parse_float(value) == expected


def test_parse_timestamp_and_to_iso():
    assert engine.parse_timestamp(None) is None
    assert engine.parse_timestamp("garbage") is None
    assert engine.to_iso(None) is None
    assert engine.to_iso(NOW) == "2026-06-01T12:00:00+00:00"
    assert engine.parse_timestamp(engine.to_iso(NOW)) == NOW


def test_days_since():
    assert engine.days_since(None, now=NOW) is None
    assert engine.days_since(engine.to_iso(NOW - timedelta(days=3, hours=2)), now=NOW) == 3
    # future timestamps clamp to zero
    assert engine.days_since(engine.to_iso(NOW + timedelta(days=1)), now=NOW) == 0


@pytest.mark.parametrize(
    ("overrides", "moisture", "battery", "status", "needs_water"),
    [
        ({"alerts_enabled": False}, 5.0, None, STATUS_ALERTS_DISABLED, False),
        ({}, None, None, STATUS_SENSOR_UNAVAILABLE, False),
        ({"last_watered_at": engine.to_iso(NOW - timedelta(hours=1))}, 5.0, None, STATUS_RECENTLY_WATERED, False),
        ({}, 10.0, None, STATUS_DRY, True),
        ({}, 50.0, 10.0, STATUS_BATTERY_LOW, False),
        ({}, 50.0, 90.0, STATUS_OK, False),
        ({}, 50.0, None, STATUS_OK, False),
    ],
)
def test_evaluate_status(overrides, moisture, battery, status, needs_water):
    snap = engine.evaluate_status(make_plant(**overrides), moisture=moisture, battery=battery, now=NOW)
    assert snap.status == status
    assert snap.needs_water is needs_water


def test_dry_wins_over_low_battery():
    snap = engine.evaluate_status(make_plant(), moisture=5.0, battery=1.0, now=NOW)
    assert snap.status == STATUS_DRY


def test_watering_detection_ignores_unavailable_reading():
    updates, event = engine.update_watering_detection(make_plant(), moisture=None, now=NOW)
    assert updates == {}
    assert event is None


def test_watering_detection_pending_then_confirmed():
    plant = make_plant(last_moisture=20.0)
    updates, event = engine.update_watering_detection(plant, moisture=50.0, now=NOW)
    assert event is None
    assert updates["pending_previous_moisture"] == 20.0
    assert updates["pending_watering_since"] == engine.to_iso(NOW)

    for key, value in updates.items():
        setattr(plant, key, value)
    later = NOW + timedelta(seconds=engine.WATERING_CONFIRMATION_SECONDS + 1)
    updates, event = engine.update_watering_detection(plant, moisture=52.0, now=later)
    assert event is not None
    assert event["event_type"] == "auto_watered"
    assert event["details"]["delta"] == 32.0
    assert updates["last_watered_at"] == engine.to_iso(later)
    assert updates["pending_watering_since"] is None


def test_watering_detection_pending_times_out_when_not_sustained():
    plant = make_plant(
        pending_watering_since=engine.to_iso(NOW - timedelta(seconds=engine.PENDING_WATERING_TIMEOUT_SECONDS + 1)),
        pending_previous_moisture=20.0,
        last_moisture=45.0,
    )
    updates, event = engine.update_watering_detection(plant, moisture=21.0, now=NOW)
    assert event is None
    assert updates["pending_watering_since"] is None
    assert updates["baseline_moisture"] == 21.0


def test_watering_detection_pending_cleared_on_prolonged_unavailable():
    plant = make_plant(
        pending_watering_since=engine.to_iso(NOW - timedelta(seconds=engine.PENDING_WATERING_TIMEOUT_SECONDS)),
        pending_previous_moisture=20.0,
    )
    updates, _ = engine.update_watering_detection(plant, moisture=None, now=NOW)
    assert updates == {"pending_watering_since": None, "pending_previous_moisture": None}


def test_append_watering_event_and_cap():
    history = None
    for i in range(engine.MAX_WATERING_HISTORY_ENTRIES + 5):
        history = engine.append_watering_event(
            history, source="auto", timestamp=str(i), previous_moisture=10.0, current_moisture=40.0
        )
    assert len(history) == engine.MAX_WATERING_HISTORY_ENTRIES
    assert history[0]["timestamp"] == str(engine.MAX_WATERING_HISTORY_ENTRIES + 4)
    assert history[0]["delta"] == 30.0


def test_append_watering_event_manual_has_no_delta():
    history = engine.append_watering_event(
        [], source="manual", timestamp="t", previous_moisture=None, current_moisture=30.0
    )
    assert history[0]["delta"] is None


def test_due_for_digest():
    dry = engine.evaluate_status(make_plant(), moisture=5.0, battery=None, now=NOW)
    assert engine.due_for_digest(dry, now=NOW)

    ok = engine.evaluate_status(make_plant(), moisture=60.0, battery=None, now=NOW)
    assert not engine.due_for_digest(ok, now=NOW)

    notified = make_plant(last_notified_at=engine.to_iso(NOW - timedelta(hours=1)))
    snap = engine.evaluate_status(notified, moisture=5.0, battery=None, now=NOW)
    assert not engine.due_for_digest(snap, now=NOW)
    assert engine.due_for_digest(snap, now=NOW + timedelta(hours=engine.REMINDER_INTERVAL_HOURS))


def test_reset_notification_suppression():
    notified = make_plant(last_notified_at=engine.to_iso(NOW))
    dry = engine.evaluate_status(notified, moisture=5.0, battery=None, now=NOW)
    ok = engine.evaluate_status(notified, moisture=60.0, battery=None, now=NOW)
    assert engine.reset_notification_suppression(notified, dry) == {}
    assert engine.reset_notification_suppression(notified, ok) == {"last_notified_at": None}
    never = make_plant()
    assert engine.reset_notification_suppression(never, ok) == {}


def test_format_digest_message_handles_missing_moisture_and_location():
    plant = make_plant(location_label="")
    snap = engine.evaluate_status(plant, moisture=None, battery=None, now=NOW)
    message = engine.format_digest_message([snap])
    assert "Indoor:" in message
    assert "Outdoor:" not in message
    assert "Fern (Unassigned): N/A" in message


def test_choose_timezone():
    assert engine.choose_timezone(None, None) == timezone.utc
    assert engine.choose_timezone("Not/AZone", None) == timezone.utc
    assert str(engine.choose_timezone("Europe/Paris", "UTC")) == "Europe/Paris"
    assert str(engine.choose_timezone(None, "America/Denver")) == "America/Denver"
