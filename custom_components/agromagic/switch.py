"""Switch entities for AgroMagic irrigation zones and master plan enable."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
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
    """Set up AgroMagic switches and dynamically register newly discovered controllers."""
    coordinator = entry.runtime_data
    known_devices: set[str] = set()

    @callback
    def _async_add_new() -> None:
        new_entities: list[SwitchEntity] = []
        for did, st in (coordinator.data or {}).items():
            if did in known_devices:
                continue
            known_devices.add(did)
            new_entities.append(AgroMagicPlansEnabledSwitch(coordinator, did))
            for idx in st.zone_indices:
                new_entities.append(AgroMagicValveSwitch(coordinator, did, idx))
                new_entities.append(AgroMagicValveScheduleSwitch(coordinator, did, idx))
        if new_entities:
            async_add_entities(new_entities)

    _async_add_new()
    entry.async_on_unload(coordinator.async_add_listener(_async_add_new))


class AgroMagicPlansEnabledSwitch(AgroMagicEntity, SwitchEntity):
    """Master switch for scheduled irrigation plans (OFF only when indefinitely disabled, ENA=0).

    When temporarily rain-paused (ENA=2..31), this stays ON so the owner can still turn it OFF
    to disable indefinitely (while `Irrigation Paused` and `Pause Days Remaining` report the pause).
    """

    _attr_translation_key = "irrigation_plans"
    _attr_icon = "mdi:calendar-check"
    _attr_device_class = SwitchDeviceClass.SWITCH

    def __init__(self, coordinator: AgroMagicCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id)
        self._attr_unique_id = f"{device_id}_plans_enabled"

    @property
    def available(self) -> bool:
        st = self.device_state
        return super().available and st is not None and st.is_connected

    @property
    def is_on(self) -> bool | None:
        st = self.device_state
        return st.plans_not_disabled if st else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        st = self.device_state
        if not st:
            return {}
        e = st.ena
        mode = (
            "unknown"
            if e is None
            else ("disabled" if e == 0 else ("enabled" if e == 1 else "paused"))
        )
        return {
            "mode": mode,
            "actively_enabled": st.plans_actively_enabled,
            "temporarily_paused": bool(e is not None and e >= 2),
            "ena_raw": e,
            "pause_days_remaining": st.pause_days_remaining,
            "indefinite_disable": e == 0,
            "weather_control": st.weather_control,
            "weather_status": st.weather_status,
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_ena(self._device_id, 1)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_ena(self._device_id, 0)


class AgroMagicValveSwitch(AgroMagicEntity, SwitchEntity):
    """Manual ON/OFF control for an AgroMagic irrigation zone valve."""

    _attr_translation_key = "zone_valve"
    _attr_device_class = SwitchDeviceClass.SWITCH

    def __init__(
        self, coordinator: AgroMagicCoordinator, device_id: str, valve_index: int
    ) -> None:
        super().__init__(coordinator, device_id)
        self._valve_index = valve_index
        self._attr_unique_id = f"{device_id}_valve_{valve_index}"

    @property
    def name(self) -> str:
        st = self.device_state
        return st.valve_name(self._valve_index) if st else f"Valve {self._valve_index}"

    @property
    def icon(self) -> str:
        st = self.device_state
        if st and st.is_lighting_channel(self._valve_index):
            return "mdi:outdoor-lamp"
        return "mdi:sprinkler-variant"

    @property
    def available(self) -> bool:
        st = self.device_state
        if not super().available or st is None:
            return False
        # Keep available if cached OPEN so the owner can still send an emergency close
        return st.is_connected or bool(st.valve_states.get(self._valve_index))

    @property
    def is_on(self) -> bool | None:
        st = self.device_state
        return st.valve_states.get(self._valve_index) if st else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        st = self.device_state
        if not st:
            return {}
        zone_plans = [dict(p) for p in st.parsed_plans if p["valve"] == self._valve_index][:100]
        return {
            "valve_index": self._valve_index,
            "schedule_enabled": st.valve_enabled.get(self._valve_index),
            "is_lighting": st.is_lighting_channel(self._valve_index),
            "manual_duration_minutes": self.coordinator.get_manual_duration(self._device_id),
            "plans": zone_plans,
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        duration = self.coordinator.get_manual_duration(self._device_id)
        await self.coordinator.async_open_valve(self._device_id, self._valve_index, duration)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_close_valve(self._device_id, self._valve_index)


class AgroMagicValveScheduleSwitch(AgroMagicEntity, SwitchEntity):
    """Enable/disable scheduled runs for an individual zone (cmd vse / cmd vre)."""

    _attr_translation_key = "zone_schedule"
    _attr_icon = "mdi:valve"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_device_class = SwitchDeviceClass.SWITCH

    def __init__(
        self, coordinator: AgroMagicCoordinator, device_id: str, valve_index: int
    ) -> None:
        super().__init__(coordinator, device_id)
        self._valve_index = valve_index
        self._attr_unique_id = f"{device_id}_valve_{valve_index}_schedule"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"valve_index": self._valve_index}

    @property
    def name(self) -> str:
        st = self.device_state
        base = st.valve_name(self._valve_index) if st else f"Valve {self._valve_index}"
        return f"{base} Schedule"

    @property
    def available(self) -> bool:
        st = self.device_state
        return super().available and st is not None and st.is_connected

    @property
    def is_on(self) -> bool | None:
        st = self.device_state
        return st.valve_enabled.get(self._valve_index) if st else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_valve_schedule_enabled(
            self._device_id, self._valve_index, True
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_valve_schedule_enabled(
            self._device_id, self._valve_index, False
        )
