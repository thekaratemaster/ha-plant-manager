from __future__ import annotations

from custom_components.plant_manager.models import Plant, PlantSnapshot, STATUS_OK


def make_plant(**overrides) -> Plant:
    payload = {
        "id": "p1",
        "name": "Fern",
        "zone": "indoor",
        "location_label": "Hall",
        "moisture_sensor_entity_id": "sensor.fern_moisture",
        "battery_sensor_entity_id": None,
        "low_threshold": 30.0,
        "battery_low_threshold": 15.0,
        "min_increase": 15.0,
        "min_interval_days": 3,
        "alerts_enabled": True,
        "notes": None,
        "last_watered_at": None,
        "last_notified_at": None,
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-01T00:00:00+00:00",
    }
    payload.update(overrides)
    return Plant(**payload)


def test_plant_defaults():
    plant = make_plant()
    assert plant.needs_water is False
    assert plant.current_status is None
    assert plant.last_moisture is None
    assert plant.baseline_moisture is None


def test_plant_to_dict_roundtrip():
    plant = make_plant(notes="bright light")
    data = plant.to_dict()
    assert data["name"] == "Fern"
    assert data["notes"] == "bright light"
    assert Plant(**data) == plant


def test_snapshot_to_dict_merges_plant_and_status():
    plant = make_plant()
    snap = PlantSnapshot(
        plant=plant,
        status=STATUS_OK,
        needs_water=False,
        moisture=55.0,
        battery=80.0,
        days_since_watered=2,
    )
    data = snap.to_dict()
    assert data["id"] == "p1"
    assert data["status"] == STATUS_OK
    assert data["current_moisture"] == 55.0
    assert data["current_battery"] == 80.0
    assert data["days_since_watered"] == 2
    assert data["needs_water"] is False


def test_plant_display_label():
    from custom_components.plant_manager.models import plant_display_label

    assert plant_display_label("Fiddle leaf", "Living room") == "Fiddle leaf — Living room"
    assert plant_display_label("Fiddle leaf", "") == "Fiddle leaf"
    assert plant_display_label("Fiddle leaf", None) == "Fiddle leaf"
    assert plant_display_label("Fiddle leaf", "  ") == "Fiddle leaf"
