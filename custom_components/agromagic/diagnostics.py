"""Diagnostics support for AgroMagic (redacts credentials, PII, serials, MACs, and sensitive params)."""

from __future__ import annotations

import re
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant

from . import AgroMagicConfigEntry
from .api import AgroMagicDeviceState
from .const import SAFE_DIAGNOSTIC_PARAMS

_MAC_RE = re.compile(r"\b(?:[0-9A-Fa-f]{12}|(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2})\b")

TO_REDACT = {
    CONF_USERNAME,
    CONF_PASSWORD,
    "device_id",
    "device_name",
    "notes",
    "users",
    "user_name",
    "email",
    "phone",
    "mobile",
    "token",
    "id",
    "name",
    "mac",
    "serial",
    "address",
    "lat",
    "lon",
}


def _scrub_str(text: str | None, device_id: str) -> str | None:
    if text is None:
        return None
    out = text.replace(device_id, "**REDACTED**") if device_id else text
    return _MAC_RE.sub("**REDACTED**", out)


def sanitize_device_for_diagnostics(st: AgroMagicDeviceState) -> dict[str, Any]:
    """Return a strict PII-free diagnostic dict for a single controller."""
    safe_params = {
        k: (v if k in SAFE_DIAGNOSTIC_PARAMS else "**REDACTED**")
        for k, v in st.params.items()
    }
    safe_alerts = [
        {
            "record_id": a.get("record_id"),
            "datetime": a.get("datetime"),
            "payload": _scrub_str(str(a.get("payload") or ""), st.device_id),
        }
        for a in st.alerts[:10]
    ]
    return {
        "status": st.status,
        "flags": _scrub_str(st.flags, st.device_id),
        "model": st.model,
        "firmware_version": st.firmware_version,
        "vcount": st.vcount,
        "valves_masked": st.valves_masked,
        "zone_indices": st.zone_indices,
        "master_valve_index": st.master_valve_index,
        "valve_states": st.valve_states,
        "valve_enabled": st.valve_enabled,
        "use_cubic_meters": st.use_cubic_meters,
        "signal_percent": st.signal_percent,
        "signal_received_at": st.signal_received_at,
        "water_flow": st.water_flow,
        "water_counter": st.water_counter,
        "active_task": st.active_task,
        "volume_today": st.volume_today,
        "volume_30d": st.volume_30d,
        "weather_control": st.weather_control,
        "weather_status": st.weather_status,
        "params": safe_params,
        "plan_count": len(st.parsed_plans),
        "total_alerts": st.total_alerts,
        "flow_alert_active": st.flow_alert_active,
        "recent_alerts": safe_alerts,
        "valves_updated_at": st.valves_updated_at,
        "params_updated_at": st.params_updated_at,
        "status_updated_at": st.status_updated_at,
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: AgroMagicConfigEntry
) -> dict[str, Any]:
    """Return redacted diagnostics for a config entry."""
    coord = entry.runtime_data
    devices = {
        f"device_{idx}": sanitize_device_for_diagnostics(st)
        for idx, st in enumerate((coord.data or {}).values())
    }
    return {
        "entry": async_redact_data(dict(entry.data), TO_REDACT),
        "options": dict(entry.options),
        "user": async_redact_data(dict(coord.client.user_info), TO_REDACT),
        "devices": devices,
    }
