"""Button entities for AgroMagic controller actions."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import AgroMagicConfigEntry
from .coordinator import AgroMagicCoordinator, AgroMagicEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AgroMagicConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up AgroMagic buttons with dynamic device discovery."""
    coordinator = entry.runtime_data
    known_devices: set[str] = set()

    @callback
    def _async_add_new() -> None:
        new_entities: list[ButtonEntity] = []
        for did in (coordinator.data or {}):
            if did in known_devices:
                continue
            known_devices.add(did)
            new_entities.extend(
                [
                    AgroMagicStopAllButton(coordinator, did),
                    AgroMagicRefreshButton(coordinator, did),
                ]
            )
        if new_entities:
            async_add_entities(new_entities)

    _async_add_new()
    entry.async_on_unload(coordinator.async_add_listener(_async_add_new))


class AgroMagicStopAllButton(AgroMagicEntity, ButtonEntity):
    """Unconditionally stop all irrigation zone valves (remains enabled even if status cache is stale)."""

    _attr_translation_key = "stop_all_valves"
    _attr_icon = "mdi:stop-circle-outline"

    def __init__(self, coordinator: AgroMagicCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id)
        self._attr_unique_id = f"{device_id}_stop_all"

    async def async_press(self) -> None:
        await self.coordinator.async_stop_all_valves(self._device_id)


class AgroMagicRefreshButton(AgroMagicEntity, ButtonEntity):
    """Trigger a live MQTT status/flow/params query and refresh reports."""

    _attr_translation_key = "refresh_status"
    _attr_icon = "mdi:refresh"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: AgroMagicCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id)
        self._attr_unique_id = f"{device_id}_refresh"

    @property
    def available(self) -> bool:
        st = self.device_state
        return super().available and st is not None and st.is_connected

    async def async_press(self) -> None:
        await self.coordinator.async_live_refresh(self._device_id)
