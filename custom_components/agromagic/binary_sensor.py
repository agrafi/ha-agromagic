"""Binary sensor entities for AgroMagic irrigation controllers."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import AgroMagicConfigEntry
from .coordinator import AgroMagicCoordinator, AgroMagicEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AgroMagicConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up AgroMagic binary sensors with dynamic device discovery."""
    coordinator = entry.runtime_data
    known_devices: set[str] = set()

    @callback
    def _async_add_new() -> None:
        new_entities: list[BinarySensorEntity] = []
        for did, st in (coordinator.data or {}).items():
            if did in known_devices:
                continue
            known_devices.add(did)
            new_entities.extend(
                [
                    AgroMagicConnectedBinarySensor(coordinator, did),
                    AgroMagicActiveBinarySensor(coordinator, did),
                    AgroMagicPausedBinarySensor(coordinator, did),
                    AgroMagicFlowAlertBinarySensor(coordinator, did),
                ]
            )
            if st.has_master_valve and st.master_valve_index is not None:
                new_entities.append(
                    AgroMagicMasterValveBinarySensor(
                        coordinator, did, st.master_valve_index
                    )
                )
        if new_entities:
            async_add_entities(new_entities)

    _async_add_new()
    entry.async_on_unload(coordinator.async_add_listener(_async_add_new))


class AgroMagicConnectedBinarySensor(AgroMagicEntity, BinarySensorEntity):
    """Cloud connectivity state of the AgroMagic controller."""

    _attr_translation_key = "connectivity"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: AgroMagicCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id)
        self._attr_unique_id = f"{device_id}_connected"

    @property
    def is_on(self) -> bool:
        st = self.device_state
        return st.is_connected if st else False

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        st = self.device_state
        if not st:
            return {}
        return {
            "status_raw": st.status,
            "status_updated_at": st.status_updated_at,
            "flags": st.flags,
        }


class AgroMagicMasterValveBinarySensor(AgroMagicEntity, BinarySensorEntity):
    """Read-only state of the master valve (highest valve index when MAS != 0)."""

    _attr_translation_key = "master_valve"
    _attr_icon = "mdi:pipe-valve"
    _attr_device_class = BinarySensorDeviceClass.OPENING

    def __init__(
        self, coordinator: AgroMagicCoordinator, device_id: str, valve_index: int
    ) -> None:
        super().__init__(coordinator, device_id)
        self._valve_index = valve_index
        self._attr_unique_id = f"{device_id}_master_valve"

    @property
    def is_on(self) -> bool | None:
        st = self.device_state
        return st.valve_states.get(self._valve_index) if st else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        st = self.device_state
        if not st:
            return {}
        return {
            "valve_index": self._valve_index,
            "label": st.valve_name(self._valve_index),
            "enabled": st.valve_enabled.get(self._valve_index),
        }


class AgroMagicActiveBinarySensor(AgroMagicEntity, BinarySensorEntity):
    """True when any valve (including master) is open or positive water flow is measured."""

    _attr_translation_key = "irrigation_active"
    _attr_icon = "mdi:water"
    _attr_device_class = BinarySensorDeviceClass.RUNNING

    def __init__(self, coordinator: AgroMagicCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id)
        self._attr_unique_id = f"{device_id}_active"

    @property
    def is_on(self) -> bool:
        st = self.device_state
        if not st:
            return False
        return st.any_valve_open or (st.water_flow is not None and st.water_flow > 0)


class AgroMagicPausedBinarySensor(AgroMagicEntity, BinarySensorEntity):
    """True when scheduled irrigation plans are disabled (ENA=0) or paused (ENA>=2)."""

    _attr_translation_key = "irrigation_paused"
    _attr_icon = "mdi:pause-circle-outline"

    def __init__(self, coordinator: AgroMagicCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id)
        self._attr_unique_id = f"{device_id}_paused"

    @property
    def is_on(self) -> bool | None:
        st = self.device_state
        if not st or st.ena is None:
            return None
        return st.ena != 1

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        st = self.device_state
        if not st:
            return {}
        return {
            "ena": st.ena,
            "days_remaining": st.pause_days_remaining,
            "indefinite": st.ena == 0,
        }


class AgroMagicFlowAlertBinarySensor(AgroMagicEntity, BinarySensorEntity):
    """True when a flow / leak / burst alert was received in the last 24 hours."""

    _attr_translation_key = "flow_alert"
    _attr_icon = "mdi:pipe-leak"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, coordinator: AgroMagicCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id)
        self._attr_unique_id = f"{device_id}_flow_alert"

    @property
    def is_on(self) -> bool:
        st = self.device_state
        return st.flow_alert_active if st else False

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        st = self.device_state
        if not st or not st.latest_flow_alert:
            return {}
        al = st.latest_flow_alert
        return {
            "record_id": al.get("record_id"),
            "payload": al.get("payload"),
            "datetime": al.get("datetime"),
        }
