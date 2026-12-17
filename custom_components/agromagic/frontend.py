"""Frontend asset registration for AgroMagic built-in dashboard strategies and badge."""

from __future__ import annotations

import logging
from pathlib import Path

from homeassistant.core import HomeAssistant

from .const import DOMAIN, FRONTEND_MODULE, FRONTEND_URL_BASE, VERSION

_LOGGER = logging.getLogger(__name__)
_REGISTERED_KEY = f"{DOMAIN}_frontend_registered"


async def _async_resolve_version(hass: HomeAssistant) -> str:
    """Read version from HA's integration manifest (falls back to const.VERSION)."""
    try:
        from homeassistant.loader import async_get_integration

        integration = await async_get_integration(hass, DOMAIN)
        if integration and integration.version:
            return str(integration.version)
    except Exception:  # noqa: BLE001
        pass
    return VERSION


async def async_register_frontend(hass: HomeAssistant) -> bool:
    """Serve and auto-load the bundled dashboard strategy & badge module once."""
    if hass.data.get(_REGISTERED_KEY):
        return True

    if getattr(hass, "http", None) is None or "frontend" not in getattr(
        hass.config, "components", ()
    ):
        _LOGGER.debug("Skipping AgroMagic frontend registration (http/frontend not loaded)")
        return False

    js_path = Path(__file__).parent / "frontend" / FRONTEND_MODULE
    exists = await hass.async_add_executor_job(js_path.is_file)
    if not exists:
        _LOGGER.warning("AgroMagic frontend module not found at %s", js_path)
        return False

    from homeassistant.components.frontend import add_extra_js_url
    from homeassistant.components.http import StaticPathConfig

    # Guard across the await boundary against concurrent async_setup_entry retries
    if hass.data.get(_REGISTERED_KEY):
        return True
    hass.data[_REGISTERED_KEY] = True

    version = await _async_resolve_version(hass)
    static_url = f"{FRONTEND_URL_BASE}/{FRONTEND_MODULE}"
    try:
        await hass.http.async_register_static_paths(
            [StaticPathConfig(static_url, str(js_path), cache_headers=True)]
        )
        add_extra_js_url(hass, f"{static_url}?v={version}")
    except Exception:
        hass.data.pop(_REGISTERED_KEY, None)
        raise

    _LOGGER.debug("Registered AgroMagic frontend module at %s?v=%s", static_url, version)
    return True
