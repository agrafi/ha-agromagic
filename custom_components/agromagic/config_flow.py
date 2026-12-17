"""Config flow for AgroMagic (Cellomatics) integration."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

import aiohttp
import voluptuous as vol

from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import (
    AgroMagicApiClient,
    AgroMagicAuthError,
    AgroMagicBlockModeError,
    AgroMagicConnectionError,
    AgroMagicForcePasswordChangeError,
    AgroMagicInvalidUrlError,
    normalize_base_url,
)
from .const import (
    CONF_BASE_URL,
    CONF_SCAN_INTERVAL,
    DEFAULT_BASE_URL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
)

_LOGGER = logging.getLogger(__name__)


async def _async_validate_input(
    hass: HomeAssistant, username: str, password: str, raw_base_url: str | None
) -> tuple[str | None, dict[str, str]]:
    """Validate URL & credentials, returning (normalized_base_url, errors)."""
    errors: dict[str, str] = {}
    if not username.strip():
        errors[CONF_USERNAME] = "invalid_auth"
        return None, errors
    if not password:
        errors[CONF_PASSWORD] = "invalid_auth"
        return None, errors

    try:
        base_url = normalize_base_url(raw_base_url or DEFAULT_BASE_URL)
    except AgroMagicInvalidUrlError:
        errors[CONF_BASE_URL] = "invalid_url"
        return None, errors

    # Ephemeral isolated cookie jar sharing HA's connector; detach() releases without
    # closing the shared connector, registering a shutdown listener leak, or firing HA's frame warning.
    session = async_create_clientsession(
        hass, cookie_jar=aiohttp.CookieJar(), auto_cleanup=False
    )
    client = AgroMagicApiClient(
        session, username.strip(), password, base_url, owns_session=False
    )
    try:
        await client.async_login(force=True)
        await client.async_get_devices()
    except AgroMagicBlockModeError:
        errors["base"] = "block_mode"
    except AgroMagicForcePasswordChangeError:
        errors["base"] = "force_password_change"
    except AgroMagicAuthError:
        errors["base"] = "invalid_auth"
    except AgroMagicConnectionError:
        errors["base"] = "cannot_connect"
    except Exception:  # noqa: BLE001
        _LOGGER.exception("Unexpected error during AgroMagic authentication")
        errors["base"] = "unknown"
    finally:
        await client.async_close()
        session.detach()

    return (None if errors else base_url), errors


def _credentials_schema(username_default: str, url_default: str) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_USERNAME, default=username_default): TextSelector(
                TextSelectorConfig(type=TextSelectorType.TEXT, autocomplete="username")
            ),
            vol.Required(CONF_PASSWORD): TextSelector(
                TextSelectorConfig(
                    type=TextSelectorType.PASSWORD, autocomplete="current-password"
                )
            ),
            vol.Optional(CONF_BASE_URL, default=url_default): TextSelector(
                TextSelectorConfig(type=TextSelectorType.URL)
            ),
        }
    )


class AgroMagicConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for AgroMagic (Cellomatics)."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}

        if user_input is not None:
            username = str(user_input.get(CONF_USERNAME, "")).strip()
            password = str(user_input.get(CONF_PASSWORD, ""))
            base_url, errors = await _async_validate_input(
                self.hass, username, password, user_input.get(CONF_BASE_URL)
            )
            if base_url is not None:
                await self.async_set_unique_id(f"{base_url}::{username.lower()}")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"AgroMagic ({username})",
                    data={
                        CONF_USERNAME: username,
                        CONF_PASSWORD: password,
                        CONF_BASE_URL: base_url,
                    },
                )

        return self.async_show_form(
            step_id="user",
            data_schema=_credentials_schema(
                str((user_input or {}).get(CONF_USERNAME, "")),
                str((user_input or {}).get(CONF_BASE_URL) or DEFAULT_BASE_URL),
            ),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle re-authentication when session/password fails."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm updated password during re-auth."""
        reauth_entry = self._get_reauth_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            username = reauth_entry.data[CONF_USERNAME]
            password = str(user_input.get(CONF_PASSWORD, ""))
            raw_url = reauth_entry.data.get(CONF_BASE_URL) or DEFAULT_BASE_URL
            base_url, errors = await _async_validate_input(
                self.hass, username, password, raw_url
            )
            if base_url is not None:
                return self.async_update_reload_and_abort(
                    reauth_entry,
                    data_updates={CONF_PASSWORD: password, CONF_BASE_URL: base_url},
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            description_placeholders={"username": reauth_entry.data[CONF_USERNAME]},
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_PASSWORD): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.PASSWORD)
                    )
                }
            ),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Allow updating credentials or portal URL while maintaining unique_id hygiene."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            username = str(user_input.get(CONF_USERNAME, "")).strip()
            password = str(user_input.get(CONF_PASSWORD, ""))
            base_url, errors = await _async_validate_input(
                self.hass, username, password, user_input.get(CONF_BASE_URL)
            )
            if base_url is not None:
                new_uid = f"{base_url}::{username.lower()}"
                if new_uid != entry.unique_id:
                    for existing in self._async_current_entries():
                        if existing.entry_id != entry.entry_id and existing.unique_id == new_uid:
                            return self.async_abort(reason="already_configured")
                    self.hass.config_entries.async_update_entry(entry, unique_id=new_uid)
                return self.async_update_reload_and_abort(
                    entry,
                    title=f"AgroMagic ({username})",
                    data_updates={
                        CONF_USERNAME: username,
                        CONF_PASSWORD: password,
                        CONF_BASE_URL: base_url,
                    },
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=_credentials_schema(
                str(
                    (user_input or {}).get(
                        CONF_USERNAME, entry.data.get(CONF_USERNAME, "")
                    )
                ),
                str(
                    (user_input or {}).get(CONF_BASE_URL)
                    or entry.data.get(CONF_BASE_URL)
                    or DEFAULT_BASE_URL
                ),
            ),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> AgroMagicOptionsFlow:
        return AgroMagicOptionsFlow()


class AgroMagicOptionsFlow(config_entries.OptionsFlowWithReload):
    """Options flow for AgroMagic polling interval (auto-reloads on options save only)."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            interval = max(
                MIN_SCAN_INTERVAL,
                min(MAX_SCAN_INTERVAL, int(user_input[CONF_SCAN_INTERVAL])),
            )
            return self.async_create_entry(data={CONF_SCAN_INTERVAL: interval})

        current = max(
            MIN_SCAN_INTERVAL,
            min(
                MAX_SCAN_INTERVAL,
                int(self.config_entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)),
            ),
        )
        schema = vol.Schema(
            {
                vol.Required(CONF_SCAN_INTERVAL, default=current): vol.All(
                    NumberSelector(
                        NumberSelectorConfig(
                            min=MIN_SCAN_INTERVAL,
                            max=MAX_SCAN_INTERVAL,
                            step=15,
                            unit_of_measurement="s",
                            mode=NumberSelectorMode.BOX,
                        )
                    ),
                    vol.Coerce(int),
                    vol.Range(min=MIN_SCAN_INTERVAL, max=MAX_SCAN_INTERVAL),
                )
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
