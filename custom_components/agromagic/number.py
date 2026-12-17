"""Number entities for AgroMagic manual duration, seasonal adjustment, and rain pause."""

from __future__ import annotations

import math

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberMode,
    RestoreNumber,
)
from homeassistant.const import PERCENTAGE, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import AgroMagicConfigEntry
from .const import (
    DEFAULT_MANUAL_DURATION,
    MAX_MANUAL_DURATION,
    MAX_PAUSE_DAYS,
    MAX_PMU,
    MIN_MANUAL_DURATION,
    MIN_PMU,
    STEP_PMU,
)
from .coordinator import AgroMagicCoordinator, AgroMagicEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AgroMagicConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up AgroMagic number entities with dynamic device discovery."""
    coordinator = entry.runtime_data
    known_devices: set[str] = set()

    @callback
    def _async_add_new() -> None:
        new_entities: list[NumberEntity] = []
        for did in (coordinator.data or {}):
            if did in known_devices:
                continue
            known_devices.add(did)
            new_entities.extend(
                [
                    AgroMagicManualDurationNumber(coordinator, did),
                    AgroMagicSeasonalAdjustmentNumber(coordinator, did),
                    AgroMagicRainPauseNumber(coordinator, did),
                ]
            )
        if new_entities:
            async_add_entities(new_entities)

    _async_add_new()
    entry.async_on_unload(coordinator.async_add_listener(_async_add_new))


class AgroMagicManualDurationNumber(AgroMagicEntity, RestoreNumber):
    """Default duration (minutes) used when turning on a zone valve switch."""

    _attr_translation_key = "manual_duration"
    _attr_icon = "mdi:timer-outline"
    _attr_device_class = NumberDeviceClass.DURATION
    _attr_native_min_value = MIN_MANUAL_DURATION
    _attr_native_max_value = MAX_MANUAL_DURATION
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator: AgroMagicCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id)
        self._attr_unique_id = f"{device_id}_manual_duration"

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_number_data()
        if (
            last
            and last.native_value is not None
            and math.isfinite(last.native_value)
        ):
            self.coordinator.set_manual_duration(
                self._device_id, int(round(last.native_value))
            )
        else:
            self.coordinator.set_manual_duration(self._device_id, DEFAULT_MANUAL_DURATION)

    @property
    def native_value(self) -> float:
        return float(self.coordinator.get_manual_duration(self._device_id))

    async def async_set_native_value(self, value: float) -> None:
        if not math.isfinite(value):
            raise HomeAssistantError("Manual duration must be a finite number")
        self.coordinator.set_manual_duration(self._device_id, int(round(value)))
        # Refresh dependent valve switches' manual_duration_minutes attribute
        self.coordinator.async_update_listeners()


class AgroMagicSeasonalAdjustmentNumber(AgroMagicEntity, NumberEntity):
    """Seasonal adjustment percentage (PMU, 10–150%, step 5%)."""

    _attr_translation_key = "seasonal_adjustment"
    _attr_icon = "mdi:weather-sunny-alert"
    _attr_native_min_value = MIN_PMU
    _attr_native_max_value = MAX_PMU
    _attr_native_step = STEP_PMU
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_mode = NumberMode.SLIDER

    def __init__(self, coordinator: AgroMagicCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id)
        self._attr_unique_id = f"{device_id}_seasonal_adjustment"

    @property
    def available(self) -> bool:
        st = self.device_state
        return super().available and st is not None and st.is_connected

    @property
    def native_value(self) -> float | None:
        st = self.device_state
        return float(st.pmu) if st and st.pmu is not None else None

    async def async_set_native_value(self, value: float) -> None:
        if not math.isfinite(value):
            raise HomeAssistantError("Seasonal adjustment must be a finite number")
        await self.coordinator.async_set_pmu(self._device_id, int(round(value)))


class AgroMagicRainPauseNumber(AgroMagicEntity, NumberEntity):
    """Pause scheduled irrigation for 1–30 days (0 resumes a temporary pause only).

    Returns unknown (None) when plans are indefinitely disabled (ENA=0), and refuses
    to silently re-enable an indefinitely disabled controller when set to 0.
    """

    _attr_translation_key = "rain_pause"
    _attr_icon = "mdi:weather-pouring"
    _attr_device_class = NumberDeviceClass.DURATION
    _attr_native_min_value = 0
    _attr_native_max_value = MAX_PAUSE_DAYS
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfTime.DAYS
    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator: AgroMagicCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id)
        self._attr_unique_id = f"{device_id}_rain_pause_days"

    @property
    def available(self) -> bool:
        st = self.device_state
        return super().available and st is not None and st.is_connected

    @property
    def native_value(self) -> float | None:
        st = self.device_state
        if not st or st.ena is None or st.ena == 0:
            return None
        return float(st.ena - 1) if st.ena >= 2 else 0.0

    async def async_set_native_value(self, value: float) -> None:
        if not math.isfinite(value):
            raise HomeAssistantError("Rain pause days must be a finite number")
        days = max(0, min(MAX_PAUSE_DAYS, int(round(value))))
        st = self.device_state
        if days == 0 and st is not None and st.ena == 0:
            raise HomeAssistantError(
                "Irrigation plans are indefinitely disabled (ENA=0); "
                "turn on the Irrigation Plans switch to re-enable."
            )
        # AgroMagic ENA encoding: 1 = enabled, N+1 = pause for N days
        ena = 1 if days == 0 else days + 1
        await self.coordinator.async_set_ena(self._device_id, ena)
