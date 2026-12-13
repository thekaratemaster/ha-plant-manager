from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .models import (
    STATUS_ALERTS_DISABLED,
    STATUS_BATTERY_LOW,
    STATUS_DRY,
    STATUS_OK,
    STATUS_RECENTLY_WATERED,
    STATUS_SENSOR_UNAVAILABLE,
    Plant,
    PlantSnapshot,
)

WATERING_CONFIRMATION_SECONDS = 300
PENDING_WATERING_TIMEOUT_SECONDS = 900
WATERING_BASELINE_WINDOW_SECONDS = 1800
MAX_WATERING_HISTORY_ENTRIES = 20
REMINDER_INTERVAL_HOURS = 20


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def parse_float(value: object) -> float | None:
    if value in (None, "", "unknown", "unavailable"):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    # "nan"/"inf" parse as floats but are never valid readings and break comparisons.
    return result if math.isfinite(result) else None


def parse_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    # Naive timestamps would raise TypeError when subtracted from aware "now".
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def to_iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).isoformat()


def days_since(value: str | None, *, now: datetime) -> int | None:
    parsed = parse_timestamp(value)
    if parsed is None:
        return None
    return max(0, int((now - parsed).total_seconds() // 86400))


def is_recently_watered(plant: Plant, *, now: datetime) -> bool:
    last_watered = parse_timestamp(plant.last_watered_at)
    if last_watered is None:
        return False
    minimum_window = max(1, plant.min_interval_days)
    return now - last_watered < timedelta(days=minimum_window)


def evaluate_status(
    plant: Plant,
    *,
    moisture: float | None,
    battery: float | None,
    now: datetime,
) -> PlantSnapshot:
    # A plant with a battery sensor whose reading is dead (at/below threshold) or
    # missing has an unreliable moisture probe, so never ask for water: ask for a
    # battery replacement instead.
    battery_unreliable = bool(plant.battery_sensor_entity_id) and (
        battery is None or battery <= plant.battery_low_threshold
    )
    if not plant.alerts_enabled:
        status = STATUS_ALERTS_DISABLED
        needs_water = False
    elif battery_unreliable:
        status = STATUS_BATTERY_LOW
        needs_water = False
    elif moisture is None:
        status = STATUS_SENSOR_UNAVAILABLE
        needs_water = False
    elif is_recently_watered(plant, now=now):
        status = STATUS_RECENTLY_WATERED
        needs_water = False
    elif moisture < plant.low_threshold:
        status = STATUS_DRY
        needs_water = True
    else:
        status = STATUS_OK
        needs_water = False

    return PlantSnapshot(
        plant=plant,
        status=status,
        needs_water=needs_water,
        moisture=moisture,
        battery=battery,
        days_since_watered=days_since(plant.last_watered_at, now=now),
    )


def _effective_baseline(plant: Plant, *, now: datetime) -> float | None:
    """Lowest recent reading, if it is still inside the baseline window."""
    baseline_at = parse_timestamp(plant.baseline_at)
    if plant.baseline_moisture is None or baseline_at is None:
        return None
    if (now - baseline_at).total_seconds() > WATERING_BASELINE_WINDOW_SECONDS:
        return None
    return plant.baseline_moisture


def update_watering_detection(
    plant: Plant,
    *,
    moisture: float | None,
    now: datetime,
) -> tuple[dict[str, object], dict[str, object] | None]:
    updates: dict[str, object] = {}
    event: dict[str, object] | None = None

    pending_since = parse_timestamp(plant.pending_watering_since)
    previous_pending = plant.pending_previous_moisture

    if moisture is None:
        if pending_since and (now - pending_since).total_seconds() >= PENDING_WATERING_TIMEOUT_SECONDS:
            updates.update(
                {
                    "pending_watering_since": None,
                    "pending_previous_moisture": None,
                }
            )
        return updates, None

    baseline = _effective_baseline(plant, now=now)
    reset_baseline = False

    if pending_since and previous_pending is not None:
        sustained = moisture - previous_pending >= plant.min_increase
        if sustained and (now - pending_since).total_seconds() >= WATERING_CONFIRMATION_SECONDS:
            updates.update(
                {
                    "last_watered_at": to_iso(now),
                    "last_notified_at": None,
                    "pending_watering_since": None,
                    "pending_previous_moisture": None,
                }
            )
            event = {
                "event_type": "auto_watered",
                "details": {
                    "previous_moisture": previous_pending,
                    "current_moisture": moisture,
                    "delta": round(moisture - previous_pending, 2),
                },
            }
            reset_baseline = True
        elif (now - pending_since).total_seconds() >= PENDING_WATERING_TIMEOUT_SECONDS:
            updates.update(
                {
                    "pending_watering_since": None,
                    "pending_previous_moisture": None,
                }
            )
            reset_baseline = True
    else:
        # Compare against the lowest reading of the last half hour (falling back to the
        # previous reading) so a gradual rise across several readings is still detected.
        reference = baseline if baseline is not None else plant.last_moisture
        if reference is not None and moisture - reference >= plant.min_increase:
            updates.update(
                {
                    "pending_watering_since": to_iso(now),
                    "pending_previous_moisture": reference,
                }
            )
        elif baseline is None or moisture <= baseline:
            reset_baseline = True

    if reset_baseline:
        updates.update({"baseline_moisture": moisture, "baseline_at": to_iso(now)})

    updates.update({"last_moisture": moisture, "last_moisture_at": to_iso(now)})
    return updates, event


def append_watering_event(
    history: list[dict[str, object]] | None,
    *,
    source: str,
    timestamp: str,
    previous_moisture: float | None,
    current_moisture: float | None,
) -> list[dict[str, object]]:
    delta = (
        round(current_moisture - previous_moisture, 2)
        if previous_moisture is not None and current_moisture is not None
        else None
    )
    event = {
        "timestamp": timestamp,
        "source": source,
        "previous_moisture": previous_moisture,
        "current_moisture": current_moisture,
        "delta": delta,
    }
    return [event, *(history or [])][:MAX_WATERING_HISTORY_ENTRIES]


def _format_zone_lines(snapshots: list[PlantSnapshot], line) -> list[str]:
    lines: list[str] = []
    for title, zone in (("Indoor", "indoor"), ("Outdoor", "outdoor")):
        group = [snapshot for snapshot in snapshots if snapshot.plant.zone == zone]
        if group:
            lines.extend(["", f"{title}:"])
            lines.extend(line(snapshot) for snapshot in group)
    return lines


def _water_line(snapshot: PlantSnapshot) -> str:
    location = snapshot.plant.location_label or "Unassigned"
    moisture_str = f"{snapshot.moisture:.0f}%" if snapshot.moisture is not None else "N/A"
    return f"- {snapshot.plant.name} ({location}): {moisture_str}"


def _battery_line(snapshot: PlantSnapshot) -> str:
    location = snapshot.plant.location_label or "Unassigned"
    battery_str = f"{snapshot.battery:g}" if snapshot.battery is not None else "unavailable"
    return f"- {snapshot.plant.name} ({location}): battery {battery_str}"


def format_digest_message(
    snapshots: list[PlantSnapshot],
    battery_snapshots: list[PlantSnapshot] | None = None,
) -> str:
    sections: list[str] = []
    if snapshots:
        sections.append("\n".join(["Plants needing water:", *_format_zone_lines(snapshots, _water_line)]))
    if battery_snapshots:
        sections.append(
            "\n".join(
                [
                    "Replace battery (moisture reading unreliable):",
                    *_format_zone_lines(battery_snapshots, _battery_line),
                ]
            )
        )
    return "\n\n".join(sections) if sections else "Plants needing water:"


def due_for_digest(snapshot: PlantSnapshot, *, now: datetime | None = None) -> bool:
    if not snapshot.needs_water:
        return False
    if snapshot.plant.last_notified_at is None:
        return True

    last_notified = parse_timestamp(snapshot.plant.last_notified_at)
    last_watered = parse_timestamp(snapshot.plant.last_watered_at)
    if last_notified is None:
        return True
    if last_watered and last_watered > last_notified:
        return True
    # Still dry: remind again once the reminder interval has passed.
    return (now or now_utc()) - last_notified >= timedelta(hours=REMINDER_INTERVAL_HOURS)


def due_for_battery_digest(snapshot: PlantSnapshot, *, now: datetime | None = None) -> bool:
    if snapshot.status != STATUS_BATTERY_LOW:
        return False
    last_notified = parse_timestamp(snapshot.plant.last_battery_notified_at)
    if last_notified is None:
        return True
    return (now or now_utc()) - last_notified >= timedelta(hours=REMINDER_INTERVAL_HOURS)


def reset_notification_suppression(plant: Plant, snapshot: PlantSnapshot) -> dict[str, object]:
    updates: dict[str, object] = {}
    # Re-arm the battery alert once the battery is replaced (status leaves battery_low).
    if snapshot.status != STATUS_BATTERY_LOW and plant.last_battery_notified_at is not None:
        updates["last_battery_notified_at"] = None
    # A transient sensor outage must not re-arm notifications for a plant that is still dry.
    # A battery_low status also keeps it: the reading is unreliable, not proof of recovery.
    if (
        snapshot.status not in (STATUS_DRY, STATUS_SENSOR_UNAVAILABLE, STATUS_BATTERY_LOW)
        and plant.last_notified_at is not None
    ):
        updates["last_notified_at"] = None
    return updates


def choose_timezone(configured_timezone: str | None, ha_timezone: str | None) -> timezone | ZoneInfo:
    name = configured_timezone or ha_timezone
    if not name:
        return timezone.utc
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError:
        return timezone.utc
