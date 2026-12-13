from __future__ import annotations

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.plant_manager.const import (
    CONF_DIGEST_TIMES,
    CONF_NOTIFY_SERVICE,
    CONF_PLANTS,
    DOMAIN,
)

PLANT_INPUT = {
    "name": "Monstera",
    "zone": "indoor",
    "location_label": "Living room",
    "moisture_sensor_entity_id": "sensor.monstera_moisture",
    "low_threshold": 30,
    "battery_low_threshold": 15,
    "min_increase": 15,
    "min_interval_days": 3,
    "alerts_enabled": True,
    "notes": "",
}


def _entry(hass: HomeAssistant, plants=None) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        data={},
        options={CONF_NOTIFY_SERVICE: "", CONF_DIGEST_TIMES: "07:00", CONF_PLANTS: plants or []},
    )
    entry.add_to_hass(hass)
    return entry


async def _open_step(hass: HomeAssistant, entry, step: str):
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    return await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": step})


async def test_user_flow_creates_entry(hass: HomeAssistant):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_NOTIFY_SERVICE: "notify.phone", CONF_DIGEST_TIMES: "08:00,18:00"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Plant Manager"
    assert result["options"] == {
        CONF_NOTIFY_SERVICE: "notify.phone",
        CONF_DIGEST_TIMES: "08:00,18:00",
        CONF_PLANTS: [],
    }


async def test_user_flow_single_instance(hass: HomeAssistant):
    _entry(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_options_add_plant(hass: HomeAssistant):
    entry = _entry(hass)
    result = await _open_step(hass, entry, "add_plant")
    assert result["step_id"] == "add_plant"

    result = await hass.config_entries.options.async_configure(result["flow_id"], PLANT_INPUT)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    plants = result["data"][CONF_PLANTS]
    assert len(plants) == 1
    plant = plants[0]
    assert plant["name"] == "Monstera"
    assert plant["id"]
    assert plant["low_threshold"] == 30.0
    assert plant["min_interval_days"] == 3
    assert plant["battery_sensor_entity_id"] is None
    assert plant["notes"] is None


async def test_options_settings_preserves_plants(hass: HomeAssistant):
    existing = {"id": "abc", "name": "Fern"}
    entry = _entry(hass, [existing])
    result = await _open_step(hass, entry, "settings")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_NOTIFY_SERVICE: "notify.x", CONF_DIGEST_TIMES: "09:00"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_NOTIFY_SERVICE] == "notify.x"
    assert result["data"][CONF_PLANTS] == [existing]


async def test_options_edit_and_remove_abort_without_plants(hass: HomeAssistant):
    entry = _entry(hass)
    for step in ("edit_plant", "remove_plant"):
        result = await _open_step(hass, entry, step)
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "no_plants"


async def test_options_edit_plant(hass: HomeAssistant):
    existing = {
        "id": "abc",
        "name": "Fern",
        "zone": "indoor",
        "location_label": "",
        "moisture_sensor_entity_id": "sensor.fern",
        "battery_sensor_entity_id": None,
        "low_threshold": 30.0,
        "battery_low_threshold": 15.0,
        "min_increase": 15.0,
        "min_interval_days": 3,
        "alerts_enabled": True,
        "notes": None,
        "created_at": "2026-01-01T00:00:00+00:00",
    }
    entry = _entry(hass, [existing])
    result = await _open_step(hass, entry, "edit_plant")
    assert result["step_id"] == "edit_plant"
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"plant_id": "abc"})
    assert result["step_id"] == "edit_plant_form"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {**PLANT_INPUT, "name": "Big Fern", "moisture_sensor_entity_id": "sensor.fern"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    (plant,) = result["data"][CONF_PLANTS]
    assert plant["id"] == "abc"
    assert plant["name"] == "Big Fern"
    assert plant["created_at"] == existing["created_at"]


async def test_options_remove_plant(hass: HomeAssistant):
    plants = [{"id": "a", "name": "A"}, {"id": "b", "name": "B"}]
    entry = _entry(hass, plants)
    result = await _open_step(hass, entry, "remove_plant")
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"plant_ids": ["a"]})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_PLANTS] == [{"id": "b", "name": "B"}]


async def test_menu_lists_plants_with_location(hass: HomeAssistant):
    plants = [
        {**PLANT_INPUT, "id": "a", "name": "Fiddle leaf"},
        {**PLANT_INPUT, "id": "b", "name": "Cactus", "location_label": ""},
    ]
    entry = _entry(hass, plants)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    text = result["description_placeholders"]["plants"]
    assert "- Fiddle leaf — Living room" in text
    assert "- Cactus" in text and "Cactus —" not in text


async def test_menu_with_no_plants(hass: HomeAssistant):
    entry = _entry(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["description_placeholders"]["plants"] == "No plants yet."


async def test_edit_and_remove_selectors_show_location(hass: HomeAssistant):
    entry = _entry(hass, [{**PLANT_INPUT, "id": "a", "name": "Fiddle leaf"}])
    for step, field in (("edit_plant", "plant_id"), ("remove_plant", "plant_ids")):
        result = await _open_step(hass, entry, step)
        selector_cfg = next(k for k in result["data_schema"].schema if k == field)
        options = result["data_schema"].schema[selector_cfg].config["options"]
        assert options == [{"value": "a", "label": "Fiddle leaf — Living room"}]
        hass.config_entries.options.async_abort(result["flow_id"])
