from __future__ import annotations

import copy
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.storage import Store

from .const import STORAGE_KEY, STORAGE_VERSION


class PlantManagerStore:
    """Persists runtime plant state (watering history, moisture readings, pending detections)."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self._data: dict[str, Any] = {}

    async def async_load(self) -> None:
        data = await self._store.async_load()
        self._data = data or {}

    async def async_save(self) -> None:
        await self._store.async_save(self._data)

    @callback
    def async_schedule_save(self, delay: float = 30) -> None:
        """Coalesce frequent writes (sensor readings) into one delayed save."""
        self._store.async_delay_save(lambda: self._data, delay)

    def get_plant_state(self, plant_id: str) -> dict[str, Any]:
        return copy.deepcopy(self._data.get("plant_states", {}).get(plant_id, {}))

    def set_plant_state(self, plant_id: str, state: dict[str, Any]) -> None:
        self._data.setdefault("plant_states", {})[plant_id] = state

    def remove_plant_state(self, plant_id: str) -> None:
        self._data.get("plant_states", {}).pop(plant_id, None)

    def prune_plant_states(self, active_ids: set[str]) -> bool:
        states = self._data.get("plant_states", {})
        stale = [plant_id for plant_id in states if plant_id not in active_ids]
        for plant_id in stale:
            states.pop(plant_id, None)
        return bool(stale)

    def get_digest_markers(self) -> dict[str, str]:
        return dict(self._data.get("digest_markers", {}))

    def set_digest_marker(self, slot: str, date_str: str) -> None:
        self._data.setdefault("digest_markers", {})[slot] = date_str
