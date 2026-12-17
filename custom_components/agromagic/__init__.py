"""The AgroMagic (Cellomatics) irrigation integration."""

from __future__ import annotations

import logging
import re

import aiohttp
import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import ConfigEntryError, HomeAssistantError
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.helpers.typing import ConfigType

from .api import AgroMagicApiClient, AgroMagicInvalidUrlError, normalize_base_url
from .const import (
    ATTR_COMMAND,
    ATTR_CONTROLLER_ID,
    ATTR_DURATION,
    ATTR_VALVE,
    CONF_BASE_URL,
    CONF_SCAN_INTERVAL,
    DEFAULT_BASE_URL,
    DEFAULT_MANUAL_DURATION,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MAX_MANUAL_DURATION,
    MAX_RAW_COMMAND_LENGTH,
    MAX_SCAN_INTERVAL,
    MAX_VALVES,
    MIN_MANUAL_DURATION,
    MIN_SCAN_INTERVAL,
    PLATFORMS,
    SERVICE_OPEN_VALVE,
    SERVICE_SEND_COMMAND,
)
from .coordinator import AgroMagicCoordinator
from .frontend import async_register_frontend

_LOGGER = logging.getLogger(__name__)
_PRINTABLE_ASCII_RE = re.compile(rf"^[\x20-\x7e]{{1,{MAX_RAW_COMMAND_LENGTH}}}$")
_SENSITIVE_CMD_RE = re.compile(
    r"(\b[A-Z0-9_]*(?:PASS(?:WORD)?|PWD|PSK|WIFI|APN|KEY|PIN|TOKEN|SECRET)[A-Z0-9_]*\b[ \t:=]+)[^;]+",
    re.I,
)


def _redact_command_for_log(cmd: str) -> str:
    return _SENSITIVE_CMD_RE.sub(r"\1<REDACTED>", cmd)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type AgroMagicConfigEntry = ConfigEntry[AgroMagicCoordinator]

OPEN_VALVE_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_CONTROLLER_ID): cv.string,
        vol.Required(ATTR_VALVE): vol.All(vol.Coerce(int), vol.Range(min=1, max=MAX_VALVES)),
        vol.Optional(ATTR_DURATION, default=DEFAULT_MANUAL_DURATION): vol.All(
            vol.Coerce(int), vol.Range(min=MIN_MANUAL_DURATION, max=MAX_MANUAL_DURATION)
        ),
    }
)

SEND_COMMAND_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_CONTROLLER_ID): cv.string,
        vol.Required(ATTR_COMMAND): cv.string,
    }
)


def validate_raw_command(raw: str) -> str:
    """Reject empty, oversized, or non-printable/control-character raw commands."""
    if "\r" in raw or "\n" in raw or "\x00" in raw:
        raise HomeAssistantError("Command must not contain newline or null characters")
    cmd = raw.strip()
    if not cmd or not _PRINTABLE_ASCII_RE.fullmatch(cmd):
        raise HomeAssistantError(
            f"Command must be 1-{MAX_RAW_COMMAND_LENGTH} printable ASCII characters"
        )
    return cmd


def _resolve_coordinator(
    hass: HomeAssistant, controller_id: str | None
) -> tuple[AgroMagicCoordinator, str]:
    """Find the coordinator and device_id for a service call."""
    target = (controller_id or "").strip() or None
    entries: list[AgroMagicConfigEntry] = hass.config_entries.async_loaded_entries(DOMAIN)
    matches: list[tuple[AgroMagicCoordinator, str]] = []
    for entry in entries:
        coord = entry.runtime_data
        for did in (coord.data or {}):
            if target is None or did == target:
                matches.append((coord, did))
    if not matches:
        raise HomeAssistantError(
            f"AgroMagic controller '{target}' not found"
            if target
            else "No loaded AgroMagic controllers found"
        )
    if len(matches) > 1 and target is None:
        raise HomeAssistantError(
            "Multiple AgroMagic controllers exist; please specify controller_id"
        )
    return matches[0]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register AgroMagic domain services and bundled frontend module once."""
    await async_register_frontend(hass)

    if not hass.services.has_service(DOMAIN, SERVICE_OPEN_VALVE):

        async def handle_open_valve(call: ServiceCall) -> None:
            coord, did = _resolve_coordinator(hass, call.data.get(ATTR_CONTROLLER_ID))
            await coord.async_open_valve(did, call.data[ATTR_VALVE], call.data[ATTR_DURATION])

        hass.services.async_register(
            DOMAIN, SERVICE_OPEN_VALVE, handle_open_valve, schema=OPEN_VALVE_SCHEMA
        )

    if not hass.services.has_service(DOMAIN, SERVICE_SEND_COMMAND):

        async def handle_send_command(call: ServiceCall) -> dict[str, object] | None:
            coord, did = _resolve_coordinator(hass, call.data.get(ATTR_CONTROLLER_ID))
            cmd = validate_raw_command(str(call.data[ATTR_COMMAND]))
            _LOGGER.info(
                "Admin user %s sending raw AgroMagic command to %s (len=%d): %s",
                call.context.user_id,
                did,
                len(cmd),
                _redact_command_for_log(cmd),
            )
            reply = await coord.async_execute_command(
                did, cmd, expect_markers=("OK",), sync_db=False
            )
            if call.return_response:
                return {
                    "controller_id": did,
                    "raw": reply.get("raw", ""),
                    "ok": bool(reply.get("ok", False)),
                }
            return None

        async_register_admin_service(
            hass,
            DOMAIN,
            SERVICE_SEND_COMMAND,
            handle_send_command,
            schema=SEND_COMMAND_SCHEMA,
            supports_response=SupportsResponse.OPTIONAL,
        )

    return True


async def async_setup_entry(hass: HomeAssistant, entry: AgroMagicConfigEntry) -> bool:
    """Set up AgroMagic from a config entry."""
    # Retry frontend registration if `frontend` finished loading after async_setup
    await async_register_frontend(hass)

    try:
        base_url = normalize_base_url(entry.data.get(CONF_BASE_URL) or DEFAULT_BASE_URL)
    except AgroMagicInvalidUrlError as err:
        raise ConfigEntryError(f"Invalid AgroMagic portal URL: {err}") from err

    session = async_create_clientsession(
        hass, cookie_jar=aiohttp.CookieJar(), auto_cleanup=True
    )
    client = AgroMagicApiClient(
        session=session,
        username=entry.data[CONF_USERNAME],
        password=entry.data[CONF_PASSWORD],
        base_url=base_url,
        owns_session=False,  # HA manages closing sessions from async_create_clientsession
    )
    # Clear auth cookies on unload (HA owns session lifecycle)
    entry.async_on_unload(client.async_close)

    raw_interval = entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
    scan_interval = max(MIN_SCAN_INTERVAL, min(MAX_SCAN_INTERVAL, int(raw_interval)))
    coordinator = AgroMagicCoordinator(hass, entry, client, scan_interval=scan_interval)
    entry.async_on_unload(coordinator.async_cancel_background_tasks)

    try:
        await coordinator.async_config_entry_first_refresh()
    except Exception:
        await coordinator.async_cancel_background_tasks()
        await client.async_close()
        raise

    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: AgroMagicConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    config_entry: AgroMagicConfigEntry,
    device_entry: dr.DeviceEntry,
) -> bool:
    """Allow deleting orphaned controller devices no longer returned by the account."""
    coord = config_entry.runtime_data
    active_ids = set(coord.data or {})
    return not any(
        domain == DOMAIN and ident in active_ids
        for domain, ident in device_entry.identifiers
    )
