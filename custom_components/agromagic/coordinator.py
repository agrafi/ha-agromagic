"""DataUpdateCoordinator for AgroMagic (Cellomatics) controllers."""

from __future__ import annotations

import asyncio
import copy
from datetime import datetime, timedelta, timezone
import logging
import re
import time
from typing import Any
from urllib.parse import quote

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
    UpdateFailed,
)

from .api import (
    AgroMagicApiClient,
    AgroMagicAuthError,
    AgroMagicDeviceState,
    AgroMagicError,
    AgroMagicReadOnlyError,
    build_device_state,
    is_valid_device_id,
    normalize_param_key,
    parse_valves_status,
)
from .const import (
    ACTIVE_SCAN_INTERVAL,
    ALERTS_FETCH_LIMIT,
    ALERTS_MIN_REFRESH_INTERVAL,
    DEFAULT_MANUAL_DURATION,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MAX_CONCURRENT_DEVICE_POLLS,
    MAX_MANUAL_DURATION,
    MAX_PAUSE_DAYS,
    MAX_PMU,
    MAX_SCAN_INTERVAL,
    MIN_MANUAL_DURATION,
    MIN_PMU,
    MIN_SCAN_INTERVAL,
    POST_OPEN_REFRESH_DELAY,
    REPORT_REFRESH_INTERVAL,
    STEP_PMU,
    STOP_ALL_CHUNK_SIZE,
)

_LOGGER = logging.getLogger(__name__)


def _merge_params_list(
    base_raw_params: list[dict[str, str]], updates: dict[str, str]
) -> list[dict[str, str]]:
    """Return a deduplicated deep copy of raw_params merged with normalized updates."""
    result: list[dict[str, str]] = []
    seen_idx: dict[str, int] = {}
    for item in base_raw_params:
        if not isinstance(item, dict) or item.get("key") is None:
            continue
        norm = normalize_param_key(item["key"])
        val = "" if item.get("value") is None else str(item["value"]).strip()
        if norm in seen_idx:
            result[seen_idx[norm]]["value"] = val
        else:
            seen_idx[norm] = len(result)
            result.append({"key": str(item["key"]), "value": val})
    for k, v in updates.items():
        norm = normalize_param_key(k)
        if norm in seen_idx:
            result[seen_idx[norm]]["value"] = str(v)
        else:
            seen_idx[norm] = len(result)
            result.append({"key": norm, "value": str(v)})
    return result


class AgroMagicCoordinator(DataUpdateCoordinator[dict[str, AgroMagicDeviceState]]):
    """Coordinates REST polling and serialized live WebSocket commands for AgroMagic."""

    config_entry: ConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: AgroMagicApiClient,
        scan_interval: int = DEFAULT_SCAN_INTERVAL,
    ) -> None:
        clamped = max(MIN_SCAN_INTERVAL, min(MAX_SCAN_INTERVAL, int(scan_interval)))
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_{entry.entry_id}",
            update_interval=timedelta(seconds=clamped),
        )
        self.client = client
        self._idle_interval = timedelta(seconds=clamped)
        self._active_interval = timedelta(seconds=min(ACTIVE_SCAN_INTERVAL, clamped))
        self._post_open_delay = POST_OPEN_REFRESH_DELAY
        self.manual_durations: dict[str, int] = {}
        self._last_report_fetch: datetime | None = None
        self._last_alerts_fetch: dict[str, float] = {}
        self._reports_today: dict[str, dict[str, Any]] | None = None
        self._reports_30d: dict[str, dict[str, Any]] | None = None
        self._initial_live_fetched: set[str] = set()
        self._force_live_poll: set[str] = set()
        self._skip_next_ws_poll: set[str] = set()
        self._ws_read_only: set[str] = set()
        self._op_locks: dict[str, asyncio.Lock] = {}
        self._cmd_seq: dict[str, int] = {}
        self._post_open_tasks: dict[str, asyncio.Task[None]] = {}
        self._known_topology: dict[str, tuple[tuple[int, ...], int | None]] = {}
        self._reload_scheduled = False
        self._shutdown = False

    def _op_lock(self, device_id: str) -> asyncio.Lock:
        lock = self._op_locks.get(device_id)
        if lock is None:
            lock = asyncio.Lock()
            self._op_locks[device_id] = lock
        return lock

    def _sync_poll_interval(self, data_map: dict[str, AgroMagicDeviceState]) -> bool:
        """Use faster polling while any connected controller has an open valve or active flow.

        Returns True when the interval tightened (idle -> active).
        """
        any_active = any(
            st.is_connected and (st.any_valve_open or (st.water_flow or 0) > 0)
            for st in data_map.values()
        )
        target = self._active_interval if any_active else self._idle_interval
        prev = self.update_interval
        if prev != target:
            self.update_interval = target
            _LOGGER.debug(
                "AgroMagic poll interval switched %s -> %s (active=%s)",
                prev,
                target,
                any_active,
            )
            return prev is not None and target < prev
        return False

    def _cancel_post_open_refresh(self, device_id: str) -> None:
        task = self._post_open_tasks.pop(device_id, None)
        if task is not None and not task.done():
            task.cancel()

    def _schedule_post_open_refresh(self, device_id: str) -> None:
        """Schedule a one-shot delayed live poll to catch delayed master valve & initial flow."""
        if self._shutdown or self._post_open_delay <= 0:
            return
        self._cancel_post_open_refresh(device_id)

        async def _delayed() -> None:
            try:
                await asyncio.sleep(self._post_open_delay)
                if self._shutdown:
                    return
                async with self._op_lock(device_id):
                    if self._shutdown:
                        return
                    cur = (self.data or {}).get(device_id)
                    if cur is None or not cur.is_connected or not cur.any_valve_open:
                        return
                    _, _, before_norm, _ = parse_valves_status(cur.valves_status_raw)
                    reply = await self.client.async_send_command(
                        device_id,
                        "valves;!status;!flow;!",
                        expect_markers=("VALVES:", "FLOW:"),
                        timeout=10.0,
                    )
                    if self._shutdown or reply.get("error"):
                        return
                    latest = (self.data or {}).get(device_id)
                    if latest is None:
                        return
                    cloned = copy.deepcopy(latest)
                    self._apply_live_reply(cloned, reply)
                    live_norm = reply.get("valves_normalized")
                    if live_norm and live_norm != before_norm:
                        try:
                            await self.client.async_patch_device(
                                device_id, {"valves_status": live_norm}
                            )
                        except AgroMagicAuthError:
                            self.config_entry.async_start_reauth(self.hass)
                    if self._shutdown:
                        return
                    self._cmd_seq[device_id] = self._cmd_seq.get(device_id, 0) + 1
                    self._publish_device_state(device_id, cloned)
            except asyncio.CancelledError:
                return
            except AgroMagicAuthError:
                self.config_entry.async_start_reauth(self.hass)
            except AgroMagicError as err:
                _LOGGER.debug("Post-open live refresh failed for %s: %s", device_id, err)
            finally:
                if self._post_open_tasks.get(device_id) is asyncio.current_task():
                    self._post_open_tasks.pop(device_id, None)

        creator = getattr(self.config_entry, "async_create_background_task", None)
        if callable(creator):
            task = creator(self.hass, _delayed(), f"{DOMAIN}_post_open_{device_id}")
        else:
            task = asyncio.create_task(_delayed())
        self._post_open_tasks[device_id] = task

    async def async_cancel_background_tasks(self) -> None:
        """Cancel all pending delayed live-refresh tasks on unload."""
        self._shutdown = True
        tasks = list(self._post_open_tasks.values())
        self._post_open_tasks.clear()
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def get_manual_duration(self, device_id: str) -> int:
        return self.manual_durations.get(device_id, DEFAULT_MANUAL_DURATION)

    def set_manual_duration(self, device_id: str, minutes: int) -> None:
        clamped = max(MIN_MANUAL_DURATION, min(MAX_MANUAL_DURATION, int(minutes)))
        self.manual_durations[device_id] = clamped

    @staticmethod
    def _copy_live_fields(dst: AgroMagicDeviceState, src: AgroMagicDeviceState) -> None:
        """Preserve fresher live WS valves, telemetry, params, and signal onto a polled state."""
        dst.valve_states = dict(src.valve_states)
        dst.valve_enabled = dict(src.valve_enabled)
        dst.valves_status_raw = src.valves_status_raw
        dst.valves_masked = src.valves_masked
        dst.valves_updated_at = src.valves_updated_at
        dst.water_flow = src.water_flow
        dst.water_counter = src.water_counter
        dst.active_task = src.active_task
        dst.params = dict(src.params)
        dst.raw_params = copy.deepcopy(src.raw_params)
        dst.params_updated_at = src.params_updated_at
        if src.signal_percent is not None and (
            dst.signal_received_at is None
            or (src.signal_received_at and src.signal_received_at > dst.signal_received_at)
        ):
            dst.signal_percent = src.signal_percent
            dst.signal_received_at = src.signal_received_at

    def _publish_device_state(self, device_id: str, new_state: AgroMagicDeviceState) -> None:
        """Replace state in a fresh dict; re-arm timer only when tightening to active poll rate."""
        updated = dict(self.data or {})
        updated[device_id] = new_state
        tightened = self._sync_poll_interval(updated)
        if tightened:
            self.async_set_updated_data(updated)
        else:
            self.data = updated
            self.async_update_listeners()

    async def _async_poll_single_device(
        self,
        sem: asyncio.Semaphore,
        summary: dict[str, Any],
        prev_map: dict[str, AgroMagicDeviceState],
        signals: dict[str, tuple[int, str | None]],
    ) -> tuple[str, AgroMagicDeviceState | None]:
        did = str(summary.get("device_id") or "").strip()
        if not is_valid_device_id(did):
            return "", None

        async with sem:
            seq_before = self._cmd_seq.get(did, 0)
            prev = prev_map.get(did)
            detail = await self.client.async_get_device(did)
            # Do not let null detail keys overwrite non-null summary fields
            merged = {**summary, **{k: v for k, v in detail.items() if v is not None}}

            # Fault-isolate and throttle alerts fetch (avoids hammering REST during 15s active poll)
            alerts: list[dict[str, Any]] | None = None
            total_alerts: int | None = None
            now_mono = time.monotonic()
            if (
                prev is None
                or (now_mono - self._last_alerts_fetch.get(did, 0.0)) >= ALERTS_MIN_REFRESH_INTERVAL
            ):
                try:
                    alerts, total_alerts = await self.client.async_get_alerts(
                        did, limit=ALERTS_FETCH_LIMIT
                    )
                    self._last_alerts_fetch[did] = now_mono
                except AgroMagicAuthError:
                    raise
                except AgroMagicError as err:
                    _LOGGER.debug("Alerts fetch failed for %s (keeping prior): %s", did, err)

            state = build_device_state(
                merged,
                previous=prev,
                signals=signals,
                alerts=alerts,
                total_alerts=total_alerts,
                reports_today_map=self._reports_today,
                reports_30d_map=self._reports_30d,
            )

            # Clear startup-fetch flag when controller goes offline so reconnect re-syncs
            if not state.is_connected:
                self._initial_live_fetched.discard(did)

            # If a command executed while REST fetch was in flight, preserve its newer live fields
            if self._cmd_seq.get(did, 0) != seq_before:
                latest = (self.data or {}).get(did)
                if latest is not None:
                    self._copy_live_fields(state, latest)
                return did, state

            # Decide whether to perform a live WS readout
            skip_ws = did in self._skip_next_ws_poll
            self._skip_next_ws_poll.discard(did)
            reconnected = bool(prev and not prev.is_connected and state.is_connected)
            need_live = (
                state.is_connected
                and not skip_ws
                and did not in self._ws_read_only
                and (
                    did not in self._initial_live_fetched
                    or reconnected
                    or did in self._force_live_poll
                    or state.any_valve_open
                    or bool(prev and prev.any_valve_open)
                    or bool(prev and (prev.water_flow or 0) > 0)
                )
            )
            if need_live:
                _, _, rest_norm, _ = parse_valves_status(state.valves_status_raw)
                try:
                    async with self._op_lock(did):
                        # Re-check if a command ran while waiting on lock (copy ALL live fields incl. params)
                        if self._cmd_seq.get(did, 0) != seq_before:
                            latest = (self.data or {}).get(did)
                            if latest is not None:
                                self._copy_live_fields(state, latest)
                            return did, state

                        reply = await self.client.async_send_command(
                            did,
                            "valves;!status;!flow;!",
                            expect_markers=("VALVES:", "FLOW:"),
                            timeout=10.0,
                        )
                        if not reply.get("error"):
                            self._apply_live_reply(state, reply)
                            self._initial_live_fetched.add(did)
                            self._force_live_poll.discard(did)
                            # Sync back to portal DB if valve bits transitioned (e.g. manual timer expired)
                            live_norm = reply.get("valves_normalized")
                            if live_norm and live_norm != rest_norm:
                                await self.client.async_patch_device(
                                    did, {"valves_status": live_norm}
                                )
                except AgroMagicAuthError:
                    raise
                except AgroMagicReadOnlyError:
                    _LOGGER.info(
                        "AgroMagic controller %s reports read-only WS access; skipping live WS polls",
                        did,
                    )
                    self._ws_read_only.add(did)
                except AgroMagicError as ws_err:
                    _LOGGER.debug("Live WS poll failed for %s: %s", did, ws_err)
                    # Avoid permanently sticking stale flow > 0 or stale active_task when zones are closed
                    if not state.any_valve_open:
                        state.water_flow = None
                        state.active_task = None

            return did, state

    async def _async_update_data(self) -> dict[str, AgroMagicDeviceState]:
        try:
            summaries = await self.client.async_get_devices()
            signals = await self.client.async_get_signals()

            now = datetime.now(timezone.utc)
            if (
                self._last_report_fetch is None
                or (now - self._last_report_fetch).total_seconds() >= REPORT_REFRESH_INTERVAL
            ):
                r_today, r_30d = await asyncio.gather(
                    self.client.async_get_irrigation_report(1),
                    self.client.async_get_irrigation_report(30),
                )
                if r_today is not None:
                    self._reports_today = r_today
                if r_30d is not None:
                    self._reports_30d = r_30d
                # Advance timestamp only when both succeeded so failures retry next poll
                if r_today is not None and r_30d is not None:
                    self._last_report_fetch = now

            prev_map = self.data or {}
            sem = asyncio.Semaphore(MAX_CONCURRENT_DEVICE_POLLS)
            results = await asyncio.gather(
                *(self._async_poll_single_device(sem, s, prev_map, signals) for s in summaries),
                return_exceptions=True,
            )

            new_map: dict[str, AgroMagicDeviceState] = {}
            first_err: Exception | None = None
            for summary, res in zip(summaries, results):
                if isinstance(res, AgroMagicAuthError):
                    raise ConfigEntryAuthFailed(str(res)) from res
                if isinstance(res, Exception):
                    did = str(summary.get("device_id") or "")
                    _LOGGER.warning("Failed polling AgroMagic controller %s: %s", did, res)
                    first_err = first_err or res
                    if did in prev_map:
                        new_map[did] = prev_map[did]
                    continue
                did, st = res
                if did and st is not None:
                    new_map[did] = st

            if summaries and not new_map and first_err is not None:
                raise UpdateFailed(str(first_err)) from first_err

            # Check for existing-device valve topology changes (vcount / MAS / mask)
            for did, st in new_map.items():
                topo = (tuple(st.zone_indices), st.master_valve_index)
                old_topo = self._known_topology.get(did)
                if old_topo is None:
                    self._known_topology[did] = topo
                elif old_topo != topo and not self._reload_scheduled:
                    _LOGGER.info(
                        "AgroMagic controller %s topology changed %s -> %s; scheduling reload",
                        did,
                        old_topo,
                        topo,
                    )
                    self._known_topology[did] = topo
                    self._reload_scheduled = True
                    self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)

            self._sync_poll_interval(new_map)
            return new_map
        except ConfigEntryAuthFailed:
            raise
        except AgroMagicAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except AgroMagicError as err:
            raise UpdateFailed(str(err)) from err

    @staticmethod
    def _apply_live_reply(state: AgroMagicDeviceState, reply: dict[str, Any]) -> None:
        """Apply parsed MQTT response onto a cloned AgroMagicDeviceState."""
        now_iso = datetime.now(timezone.utc).isoformat()
        if reply.get("valve_states"):
            state.valve_states = dict(reply["valve_states"])
        if reply.get("valve_enabled"):
            state.valve_enabled = dict(reply["valve_enabled"])
        if "valves_masked" in reply:
            state.valves_masked = bool(reply["valves_masked"])
        if reply.get("valves_normalized"):
            state.valves_status_raw = f'"{reply["valves_normalized"]}"'
            state.valves_updated_at = now_iso
        if "flow_raw" in reply:
            state.water_flow = state.scale_water(reply["flow_raw"])
        if "counter_raw" in reply:
            state.water_counter = state.scale_water(reply["counter_raw"])
        if "active_task" in reply:
            state.active_task = reply["active_task"]
        if reply.get("params"):
            updates = {normalize_param_key(k): str(v) for k, v in reply["params"].items()}
            state.params = {**state.params, **updates}
            state.raw_params = _merge_params_list(state.raw_params, updates)
            state.params_updated_at = now_iso
            if "RECEPTION" in updates:
                try:
                    state.signal_percent = int(float(updates["RECEPTION"]))
                    state.signal_received_at = now_iso
                except ValueError:
                    pass

    async def _async_patch_merged_params(
        self, device_id: str, param_updates: dict[str, str], fallback_raw: list[dict[str, str]]
    ) -> list[dict[str, str]]:
        """Re-fetch current portal params before PATCH so concurrent edits are never clobbered."""
        base = fallback_raw
        try:
            fresh = await self.client.async_get_device(device_id)
            if isinstance(fresh.get("params"), list) and fresh["params"]:
                base = fresh["params"]
        except AgroMagicAuthError:
            raise
        except AgroMagicError as err:
            _LOGGER.debug("Pre-PATCH param refresh failed for %s: %s", device_id, err)
        merged = _merge_params_list(base, param_updates)
        await self.client.async_patch_device(device_id, {"params": merged})
        return merged

    async def async_execute_command(
        self,
        device_id: str,
        payload: str,
        *,
        expect_markers: tuple[str, ...] = ("VALVES:", "FLOW:"),
        sync_db: bool = True,
        allow_when_offline: bool = False,
        verify_param: tuple[str, str] | None = None,
        refresh_after: bool = False,
        schedule_post_open: bool = False,
    ) -> dict[str, Any]:
        """Serialize WS command, state update, and DB PATCH under a per-device lock."""
        async with self._op_lock(device_id):
            pre_state = (self.data or {}).get(device_id)
            if pre_state and not pre_state.is_connected and not allow_when_offline:
                raise HomeAssistantError(f"AgroMagic controller {pre_state.name} is offline")

            try:
                reply = await self.client.async_send_command(
                    device_id, payload, expect_markers=expect_markers
                )
            except AgroMagicAuthError as err:
                self.config_entry.async_start_reauth(self.hass)
                raise HomeAssistantError(f"Authentication required: {err}") from err
            except AgroMagicError as err:
                # Reconcile actual hardware state on next poll in case command landed before timeout
                self._force_live_poll.add(device_id)
                raise HomeAssistantError(str(err)) from err

            if reply.get("error"):
                self._force_live_poll.add(device_id)
                raise HomeAssistantError(
                    f"Controller {device_id} rejected command: {reply.get('raw', '')[:120]}"
                )

            verified_param_updates: dict[str, str] = dict(reply.get("params") or {})
            if verify_param is not None:
                p_key, p_expected = verify_param
                echoed = verified_param_updates.get(p_key)
                if echoed is not None:
                    if echoed != p_expected:
                        self._force_live_poll.add(device_id)
                        raise HomeAssistantError(
                            f"Controller {device_id} reported {p_key}={echoed} instead of {p_expected}"
                        )
                else:
                    # Require explicit param acknowledgement (never accept an unrelated OK)
                    explicit_ok = bool(
                        re.search(
                            rf"\b(?:SET\s+)?{re.escape(p_key)}\b[^\r\n]*\bOK\b",
                            str(reply.get("raw") or ""),
                            re.I,
                        )
                    )
                    if not explicit_ok:
                        self._force_live_poll.add(device_id)
                        raise HomeAssistantError(
                            f"Controller {device_id} did not confirm {p_key}={p_expected}"
                        )
                    verified_param_updates[p_key] = p_expected
                    reply = {**reply, "params": verified_param_updates}

            # Re-read latest state AFTER await and always publish verified hardware state
            latest = (self.data or {}).get(device_id)
            if latest is not None:
                cloned = copy.deepcopy(latest)
                self._apply_live_reply(cloned, reply)
                if sync_db:
                    try:
                        if reply.get("valves_normalized"):
                            await self.client.async_patch_device(
                                device_id, {"valves_status": reply["valves_normalized"]}
                            )
                        if verified_param_updates:
                            cloned.raw_params = await self._async_patch_merged_params(
                                device_id, verified_param_updates, cloned.raw_params
                            )
                    except AgroMagicAuthError as err:
                        _LOGGER.warning(
                            "Post-command DB sync hit auth error for %s; starting reauth: %s",
                            device_id,
                            err,
                        )
                        self.config_entry.async_start_reauth(self.hass)
                self._cmd_seq[device_id] = self._cmd_seq.get(device_id, 0) + 1
                self._publish_device_state(device_id, cloned)

            if schedule_post_open:
                self._schedule_post_open_refresh(device_id)

        if refresh_after:
            self._skip_next_ws_poll.add(device_id)
            self._last_report_fetch = None
            self._last_alerts_fetch.pop(device_id, None)
            await self.async_request_refresh()
        return reply

    def _require_zone_valve(self, device_id: str, valve: int) -> int:
        v = int(valve)
        st = (self.data or {}).get(device_id)
        if st is None:
            raise HomeAssistantError(f"AgroMagic controller {device_id} not found")
        if st.master_valve_index is not None and v == st.master_valve_index:
            raise HomeAssistantError(
                f"Valve {v} is the master valve and cannot be opened directly"
            )
        if v not in st.zone_indices:
            raise HomeAssistantError(
                f"Invalid valve {v} for controller {st.name}; valid zones: {st.zone_indices}"
            )
        return v

    def _require_any_valve(self, device_id: str, valve: int) -> int:
        v = int(valve)
        st = (self.data or {}).get(device_id)
        if st is None:
            raise HomeAssistantError(f"AgroMagic controller {device_id} not found")
        if v not in st.all_valve_indices:
            raise HomeAssistantError(
                f"Invalid valve {v} for controller {st.name}; valid valves: {st.all_valve_indices}"
            )
        return v

    async def async_open_valve(self, device_id: str, valve: int, duration: int) -> None:
        v = self._require_zone_valve(device_id, valve)
        dur = max(MIN_MANUAL_DURATION, min(MAX_MANUAL_DURATION, int(duration)))
        cmd = f"MON{v},{dur};!valves;!status;!flow;!"
        # Schedule delayed follow-up inside lock to catch delayed master valve & initial flow
        await self.async_execute_command(
            device_id, cmd, expect_markers=("VALVES:", "FLOW:"), schedule_post_open=True
        )

    async def async_close_valve(self, device_id: str, valve: int) -> None:
        v = self._require_any_valve(device_id, valve)
        self._cancel_post_open_refresh(device_id)
        cmd = f"MOFF{v};!valves;!status;!flow;!"
        await self.async_execute_command(
            device_id, cmd, expect_markers=("VALVES:", "FLOW:"), allow_when_offline=True
        )

    async def async_stop_all_valves(self, device_id: str) -> None:
        """Unconditionally attempt to close every zone chunk (even if one fails) + master valve."""
        st = (self.data or {}).get(device_id)
        if st is None:
            raise HomeAssistantError(f"AgroMagic controller {device_id} not found")
        self._cancel_post_open_refresh(device_id)
        zones = st.zone_indices
        last_reply: dict[str, Any] = {}
        first_err: HomeAssistantError | None = None
        for i in range(0, len(zones), STOP_ALL_CHUNK_SIZE):
            chunk = zones[i : i + STOP_ALL_CHUNK_SIZE]
            cmd = "".join(f"MOFF{z};!" for z in chunk) + "valves;!status;!flow;!"
            try:
                last_reply = await self.async_execute_command(
                    device_id, cmd, expect_markers=("VALVES:", "FLOW:"), allow_when_offline=True
                )
            except HomeAssistantError as err:
                _LOGGER.warning(
                    "Stop-all chunk %s failed on controller %s (continuing remaining zones): %s",
                    chunk,
                    device_id,
                    err,
                )
                if first_err is None:
                    first_err = err
        # Close master valve if it remained open OR if any zone chunk failed (safety fail-closed)
        master = st.master_valve_index
        reported_master_open = bool((last_reply.get("valve_states") or {}).get(master))
        cached_master_open = bool(st.valve_states.get(master)) and not last_reply.get("valve_states")
        if master is not None and (reported_master_open or first_err is not None or cached_master_open):
            try:
                await self.async_execute_command(
                    device_id,
                    f"MOFF{master};!valves;!status;!flow;!",
                    expect_markers=("VALVES:", "FLOW:"),
                    allow_when_offline=True,
                )
            except HomeAssistantError as err:
                if first_err is None:
                    first_err = err
        if first_err is not None:
            raise first_err

    async def async_set_valve_schedule_enabled(
        self, device_id: str, valve: int, enabled: bool
    ) -> None:
        v = self._require_zone_valve(device_id, valve)
        verb = "cmd vse" if enabled else "cmd vre"
        cmd = f"{verb} {v};!valves;!status;!flow;!"
        await self.async_execute_command(device_id, cmd, expect_markers=("VALVES:",))

    async def async_set_ena(self, device_id: str, ena_value: int) -> None:
        """Set ENA param: 0=disabled indefinitely, 1=enabled, 2..31=paused (N-1) days."""
        val = max(0, min(MAX_PAUSE_DAYS + 1, int(ena_value)))
        # Exact portal delimiter (;!;) + standalone read-back (no unrelated valves;! OK!)
        cmd = f"SET ENA {val};!;get ena;!"
        await self.async_execute_command(
            device_id,
            cmd,
            expect_markers=("ENA:",),
            verify_param=("ENA", str(val)),
        )

    async def async_set_pmu(self, device_id: str, pmu_percent: int) -> None:
        """Set seasonal adjustment percentage (10-150%, snapped to step 5)."""
        snapped = int(round(pmu_percent / STEP_PMU) * STEP_PMU)
        val = max(MIN_PMU, min(MAX_PMU, snapped))
        cmd = f"SET PMU {val};!;get pmu;!"
        await self.async_execute_command(
            device_id,
            cmd,
            expect_markers=("PMU:",),
            verify_param=("PMU", str(val)),
        )

    async def async_live_refresh(self, device_id: str) -> None:
        """Request fresh live valves, flow, counter, ENA, PMU, and REST reports."""
        await self.async_execute_command(
            device_id,
            "valves;!status;!flow;!get ena pmu;!",
            expect_markers=("VALVES:", "FLOW:"),
            sync_db=True,
            refresh_after=True,
        )


class AgroMagicEntity(CoordinatorEntity[AgroMagicCoordinator]):
    """Base entity for AgroMagic controller entities."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: AgroMagicCoordinator, device_id: str) -> None:
        super().__init__(coordinator)
        self._device_id = device_id

    @property
    def device_state(self) -> AgroMagicDeviceState | None:
        return (self.coordinator.data or {}).get(self._device_id)

    @property
    def available(self) -> bool:
        return super().available and self.device_state is not None

    @property
    def device_info(self) -> DeviceInfo:
        st = self.device_state
        connections = (
            {(CONNECTION_NETWORK_MAC, st.mac_address)}
            if st and st.mac_address
            else set()
        )
        safe_id = quote(self._device_id, safe="")
        return DeviceInfo(
            identifiers={(DOMAIN, self._device_id)},
            connections=connections,
            name=st.name if st else f"AgroMagic {self._device_id}",
            manufacturer="Cellomatics IoT",
            model=st.model if st else "AgroMagic",
            sw_version=st.firmware_version if st else None,
            serial_number=self._device_id,
            configuration_url=f"{self.coordinator.client.base_url}/devices/{safe_id}",
        )
