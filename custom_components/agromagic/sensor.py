"""Sensor entities for AgroMagic irrigation telemetry, water usage, and alerts."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import (
    EntityCategory,
    PERCENTAGE,
    UnitOfTime,
    UnitOfVolume,
    UnitOfVolumeFlowRate,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import AgroMagicConfigEntry
from .api import classify_alert, format_active_task, parse_active_task
from .coordinator import AgroMagicCoordinator, AgroMagicEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AgroMagicConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up AgroMagic sensors with dynamic device discovery."""
    coordinator = entry.runtime_data
    known_devices: set[str] = set()

    @callback
    def _async_add_new() -> None:
        new_entities: list[SensorEntity] = []
        for did in (coordinator.data or {}):
            if did in known_devices:
                continue
            known_devices.add(did)
            new_entities.extend(
                [
                    AgroMagicSignalSensor(coordinator, did),
                    AgroMagicFlowSensor(coordinator, did),
                    AgroMagicCounterSensor(coordinator, did),
                    AgroMagicVolumeTodaySensor(coordinator, did),
                    AgroMagicVolume30dSensor(coordinator, did),
                    AgroMagicActiveTaskSensor(coordinator, did),
                    AgroMagicPauseDaysSensor(coordinator, did),
                    AgroMagicLastAlertSensor(coordinator, did),
                    AgroMagicPlansCountSensor(coordinator, did),
                ]
            )
        if new_entities:
            async_add_entities(new_entities)

    _async_add_new()
    entry.async_on_unload(coordinator.async_add_listener(_async_add_new))


class _AgroMagicWaterUnitMixin(AgroMagicEntity):
    """Caches cubic-meter vs liter unit so a brief missing state never flips LTS units."""

    def __init__(self, coordinator: AgroMagicCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id)
        st = self.device_state
        self._cached_cubic: bool = st.use_cubic_meters if st is not None else False

    def _is_cubic(self) -> bool:
        st = self.device_state
        if st is not None:
            self._cached_cubic = st.use_cubic_meters
        return self._cached_cubic


class AgroMagicSignalSensor(AgroMagicEntity, SensorEntity):
    """Wi-Fi / cellular reception percentage reported by the controller."""

    _attr_translation_key = "signal_strength"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: AgroMagicCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id)
        self._attr_unique_id = f"{device_id}_signal"

    @property
    def icon(self) -> str:
        st = self.device_state
        return "mdi:wifi" if (st is None or st.is_wifi) else "mdi:signal-cellular-3"

    @property
    def native_value(self) -> int | None:
        st = self.device_state
        return st.signal_percent if st else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        st = self.device_state
        return {"received_at": st.signal_received_at} if st else {}


class AgroMagicFlowSensor(_AgroMagicWaterUnitMixin, SensorEntity):
    """Live water flow rate reported by the controller's water meter (None until measured)."""

    _attr_translation_key = "water_flow"
    _attr_icon = "mdi:water-pump"
    _attr_device_class = SensorDeviceClass.VOLUME_FLOW_RATE
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: AgroMagicCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id)
        self._attr_unique_id = f"{device_id}_water_flow"

    @property
    def native_unit_of_measurement(self) -> str:
        return (
            UnitOfVolumeFlowRate.CUBIC_METERS_PER_HOUR
            if self._is_cubic()
            else UnitOfVolumeFlowRate.LITERS_PER_HOUR
        )

    @property
    def native_value(self) -> float | None:
        st = self.device_state
        return st.water_flow if st else None


class AgroMagicCounterSensor(_AgroMagicWaterUnitMixin, SensorEntity):
    """Live water meter counter from $CTR (state_class omitted to prevent reset skew)."""

    _attr_translation_key = "water_meter"
    _attr_icon = "mdi:counter"
    _attr_device_class = SensorDeviceClass.VOLUME
    _attr_state_class = None

    def __init__(self, coordinator: AgroMagicCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id)
        self._attr_unique_id = f"{device_id}_water_counter"

    @property
    def native_unit_of_measurement(self) -> str:
        return UnitOfVolume.CUBIC_METERS if self._is_cubic() else UnitOfVolume.LITERS

    @property
    def native_value(self) -> float | None:
        st = self.device_state
        return st.water_counter if st else None


class AgroMagicVolumeTodaySensor(_AgroMagicWaterUnitMixin, SensorEntity):
    """Water consumption over the rolling 1-day irrigation report window."""

    _attr_translation_key = "water_last_24h"
    _attr_icon = "mdi:water-check"
    _attr_device_class = SensorDeviceClass.VOLUME
    # Rolling window can decrease as older runs age out — do NOT set TOTAL_INCREASING
    _attr_state_class = None

    def __init__(self, coordinator: AgroMagicCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id)
        self._attr_unique_id = f"{device_id}_water_today"

    @property
    def native_unit_of_measurement(self) -> str:
        return UnitOfVolume.CUBIC_METERS if self._is_cubic() else UnitOfVolume.LITERS

    @property
    def native_value(self) -> float | None:
        st = self.device_state
        return st.volume_today if st else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        st = self.device_state
        if not st:
            return {}
        return {
            "duration_minutes": st.duration_today,
            "events": st.events_today,
        }


class AgroMagicVolume30dSensor(_AgroMagicWaterUnitMixin, SensorEntity):
    """Water consumption over the rolling 30-day irrigation report window."""

    _attr_translation_key = "water_last_30_days"
    _attr_icon = "mdi:chart-bar"
    _attr_device_class = SensorDeviceClass.VOLUME
    _attr_state_class = None

    def __init__(self, coordinator: AgroMagicCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id)
        self._attr_unique_id = f"{device_id}_water_30d"

    @property
    def native_unit_of_measurement(self) -> str:
        return UnitOfVolume.CUBIC_METERS if self._is_cubic() else UnitOfVolume.LITERS

    @property
    def native_value(self) -> float | None:
        st = self.device_state
        return st.volume_30d if st else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        st = self.device_state
        if not st:
            return {}
        return {
            "duration_minutes": st.duration_30d,
            "events": st.events_30d,
        }


class AgroMagicActiveTaskSensor(AgroMagicEntity, SensorEntity):
    """Current running irrigation task returned by controller `status`."""

    _attr_translation_key = "active_task"
    _attr_icon = "mdi:sprinkler"

    def __init__(self, coordinator: AgroMagicCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id)
        self._attr_unique_id = f"{device_id}_active_task"

    @property
    def native_value(self) -> str | None:
        st = self.device_state
        if not st or not st.active_task:
            return None
        return format_active_task(st.active_task, st)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        st = self.device_state
        if not st or not st.active_task:
            return {}
        tasks = parse_active_task(st.active_task)
        attrs: dict[str, Any] = {
            "raw_task": st.active_task[:512],
            "is_idle": len(tasks) == 0,
            "tasks": tasks,
        }
        if tasks and "valve" in tasks[0]:
            v_idx = tasks[0]["valve"]
            attrs["valve_index"] = v_idx
            attrs["valve_name"] = st.valve_name(v_idx)
            if "remaining" in tasks[0]:
                attrs["remaining"] = tasks[0]["remaining"]
                if tasks[0].get("prefix") == "MAN":
                    attrs["remaining_minutes"] = tasks[0]["remaining"]
        return attrs


class AgroMagicPauseDaysSensor(AgroMagicEntity, SensorEntity):
    """Remaining rain-pause days (0 = active, unknown when indefinitely disabled)."""

    _attr_translation_key = "pause_days_remaining"
    _attr_icon = "mdi:calendar-clock"
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfTime.DAYS

    def __init__(self, coordinator: AgroMagicCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id)
        self._attr_unique_id = f"{device_id}_pause_days_remaining"

    @property
    def native_value(self) -> int | None:
        st = self.device_state
        return st.pause_days_remaining if st else None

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
        return {"mode": mode, "ena": e}


class AgroMagicLastAlertSensor(AgroMagicEntity, SensorEntity):
    """Latest alert reported by AgroMagic cloud for this controller."""

    _attr_translation_key = "last_alert"
    _attr_icon = "mdi:alert-outline"

    def __init__(self, coordinator: AgroMagicCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id)
        self._attr_unique_id = f"{device_id}_last_alert"

    @property
    def native_value(self) -> str | None:
        st = self.device_state
        if not st or not st.latest_alert:
            return None
        payload = st.latest_alert.get("payload")
        return str(payload)[:255] if payload else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        st = self.device_state
        if not st:
            return {}
        al = st.latest_alert or {}
        payload = str(al.get("payload") or "")
        is_flow, is_conn = classify_alert(payload)
        return {
            "record_id": al.get("record_id"),
            "datetime": al.get("datetime"),
            "total_alerts": st.total_alerts,
            "is_flow_alert": is_flow,
            "is_connectivity_alert": is_conn,
            "alerts_enabled_param": st.params.get("ALE"),
        }


class AgroMagicPlansCountSensor(AgroMagicEntity, SensorEntity):
    """Number of irrigation plans stored on the controller, with parsed details."""

    _attr_translation_key = "scheduled_plans"
    _attr_icon = "mdi:calendar-text"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: AgroMagicCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id)
        self._attr_unique_id = f"{device_id}_plans_count"

    @property
    def native_value(self) -> int | None:
        st = self.device_state
        return len(st.parsed_plans) if st else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        st = self.device_state
        if not st:
            return {}
        return {
            "plans": [dict(p) for p in st.parsed_plans[:200]],
            "valves_updated_at": st.valves_updated_at,
            "params_updated_at": st.params_updated_at,
        }
