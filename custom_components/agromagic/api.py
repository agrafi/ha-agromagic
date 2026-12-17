"""Async API client for AgroMagic (Cellomatics clm04 Next.js / NextAuth + WS MQTT bridge)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import ipaddress
import json
import logging
import re
from typing import Any
from urllib.parse import parse_qs, quote, urlparse

import aiohttp

from .const import (
    ALERT_ACTIVE_WINDOW_HOURS,
    ALERTS_FETCH_LIMIT,
    CONNECTIVITY_ALERT_KEYWORDS,
    DEFAULT_BASE_URL,
    FLOW_ALERT_KEYWORDS,
    LIVE_WS_COMMAND_TIMEOUT,
    LIVE_WS_CONNECT_TIMEOUT,
    LIVE_WS_MAX_BUFFER_BYTES,
    MAX_VALVES,
)

_LOGGER = logging.getLogger(__name__)

# Single-line valve matching ([ \t]* prevents capturing digits across \r/\n)
_VALVES_BITS_RE = re.compile(r"([01-]{1,64})[ \t]*[,|/\t ][ \t]*([01-]{1,64})")
_VALVES_SINGLE_RE = re.compile(r"(?<![A-Za-z0-9_.-])(?=-*[01])([01-]{1,64})(?![A-Za-z0-9_.-])")
_VALVES_LINE_RE = re.compile(
    r"VALVES[ \t]*:[ \t]*([01-]{1,64})(?:[ \t]*[,|/\t ][ \t]*([01-]{1,64}))?",
    re.I,
)
_CTR_RE = re.compile(r"\$?CTR[ \t]*:[ \t]*(\d+(?:\.\d+)?)", re.I)
_FLOW_RE = re.compile(r"\bFLOW[ \t]*:[ \t]*(\d+(?:\.\d+)?)", re.I)
_PARAM_KV_RE = re.compile(
    r"(?:^|[\s,;:$+])(PMU|ENA|MAS|ALE|ADO|ADU|AMI|DI1|DI2|DIF|MU1|MU2|MUF|RECEPTION)"
    r"[ \t]*(?:[:=][ \t]*|[ \t]+)(\d+)(?=$|[\s,;$])",
    re.I,
)
_FIRMWARE_ERR_RE = re.compile(
    r"(?:^|[\s;:$])(ERR|ERROR|FAIL|FAILED|INVALID|UNKNOWN(?:\s+CMD|\s+COMMAND)?)(?=$|[\s;:$,.!])",
    re.I,
)
_TOKEN_QS_RE = re.compile(r"([?&]token=)[^&\s\"']+", re.I)
_MAC_RE = re.compile(r"\b([0-9A-Fa-f]{12})\b")
_PLAN_LINE_RE = re.compile(r"^(\d+),(\d+),(\d{4}),(\d+),(\d+),(\d+),(\d+),(\d+)$")
_TASK_TOKEN_RE = re.compile(
    r"^(MAN|MAV|PLAN|SDL|PRG)#(\d+)(?::(\d+(?:\.\d+)?)(?:,(\d+(?:\.\d+)?))?|[ \t]+(\d{1,2}:\d{2}))?$",
    re.I,
)
_TASK_KIND_LABELS = {
    "MAN": ("manual", "Manual"),
    "MAV": ("manual", "Manual"),
    "PLAN": ("scheduled", "Scheduled"),
    "SDL": ("scheduled", "Scheduled"),
    "PRG": ("scheduled", "Scheduled"),
}
_LIGHTING_RE = re.compile(r"\[(?:תאורה|light)\]", re.I)
_CTRL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")

_DAY_NAMES = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")


class AgroMagicError(Exception):
    """Base error for AgroMagic client."""


class AgroMagicInvalidUrlError(AgroMagicError):
    """Portal URL failed HTTPS / SSRF validation."""


class AgroMagicAuthError(AgroMagicError):
    """Invalid credentials or expired session that could not be refreshed."""


class AgroMagicForcePasswordChangeError(AgroMagicAuthError):
    """Account requires a password change in the web portal."""


class AgroMagicConnectionError(AgroMagicError):
    """Transient network, maintenance, or server communication failure."""


class AgroMagicBlockModeError(AgroMagicConnectionError):
    """Portal is temporarily in maintenance/block mode (auto-recovers)."""


class AgroMagicReadOnlyError(AgroMagicError):
    """Account lacks permission to perform the requested operation."""


def normalize_base_url(raw: str | None) -> str:
    """Validate and normalize the AgroMagic portal URL (HTTPS-only, rejects local/private IPs)."""
    text = (raw or "").strip()
    if not text or _CTRL_CHAR_RE.search(text):
        raise AgroMagicInvalidUrlError("Portal URL is empty or contains control characters")

    parsed = urlparse(text)
    if parsed.scheme.lower() != "https":
        raise AgroMagicInvalidUrlError("Portal URL must use https://")
    if parsed.username is not None or parsed.password is not None:
        raise AgroMagicInvalidUrlError("Portal URL must not include credentials")
    if parsed.path not in ("", "/") or parsed.params or parsed.query or parsed.fragment:
        raise AgroMagicInvalidUrlError("Portal URL must be an origin without path, query, or fragment")

    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        raise AgroMagicInvalidUrlError("Portal URL is missing a hostname")
    if hostname in ("localhost",) or hostname.endswith((".localhost", ".local", ".internal")):
        raise AgroMagicInvalidUrlError("Local/internal hostnames are not allowed")

    try:
        ip = ipaddress.ip_address(hostname)
    except ValueError:
        # Domain name — must contain at least one dot and valid hostname chars
        if "." not in hostname or not re.fullmatch(r"[a-z0-9.-]{1,253}", hostname):
            raise AgroMagicInvalidUrlError("Invalid portal hostname")
        host_fmt = hostname
    else:
        # Blocks private, loopback, link-local, multicast, reserved, unspecified, and CGNAT (100.64.0.0/10)
        if not ip.is_global:
            raise AgroMagicInvalidUrlError("Private or non-global IP addresses are not allowed")
        host_fmt = f"[{ip}]" if ip.version == 6 else str(ip)

    try:
        port = parsed.port
    except ValueError as err:
        raise AgroMagicInvalidUrlError("Invalid portal port") from err

    if port is not None and port != 443:
        if not (1 <= port <= 65535):
            raise AgroMagicInvalidUrlError("Portal port out of range")
        return f"https://{host_fmt}:{port}"
    return f"https://{host_fmt}"


def normalize_param_key(key: Any) -> str:
    """Normalize a controller parameter key (strips whitespace and leading $/+)."""
    return str(key or "").strip().lstrip("$+").upper()


def is_valid_device_id(device_id: str) -> bool:
    """Reject empty, traversal, or control-character device IDs."""
    return bool(
        device_id
        and device_id not in (".", "..")
        and "/" not in device_id
        and "\\" not in device_id
        and not _CTRL_CHAR_RE.search(device_id)
        and len(device_id) <= 64
    )


def redact_token(text: str, *tokens: str) -> str:
    """Remove raw, percent-encoded, and query-string tokens from error messages."""
    out = text
    for tok in tokens:
        if tok:
            out = out.replace(tok, "<REDACTED>")
            encoded = quote(tok, safe="")
            if encoded != tok:
                out = out.replace(encoded, "<REDACTED>")
    return _TOKEN_QS_RE.sub(r"\1<REDACTED>", out)


def _safe_int(value: Any, default: int | None = None) -> int | None:
    if value is None or isinstance(value, bool):
        return default
    try:
        return int(float(str(value).strip()))
    except (ValueError, TypeError):
        return default


def _safe_float(value: Any, default: float | None = None) -> float | None:
    if value is None or isinstance(value, bool):
        return default
    try:
        v = float(str(value).strip())
        return v if v == v and v not in (float("inf"), float("-inf")) else default
    except (ValueError, TypeError):
        return default


@dataclass
class AgroMagicDeviceState:
    """Normalized state for a single AgroMagic irrigation controller."""

    device_id: str
    name: str
    status: str = "UNKNOWN"
    flags: str = ""
    vcount: int = 0
    valves_details: dict[str, Any] = field(default_factory=dict)
    valve_states: dict[int, bool] = field(default_factory=dict)
    valve_enabled: dict[int, bool] = field(default_factory=dict)
    valves_status_raw: str = ""
    valves_masked: bool = False
    raw_params: list[dict[str, str]] = field(default_factory=list)
    params: dict[str, str] = field(default_factory=dict)
    plans_raw: str = ""
    parsed_plans: list[dict[str, Any]] = field(default_factory=list)
    weather_control: bool = False
    weather_status: str | None = None
    signal_percent: int | None = None
    signal_received_at: str | None = None
    report_use_cubic_meters: bool | None = None
    water_flow: float | None = None
    water_counter: float | None = None
    active_task: str | None = None
    volume_today: float | None = None
    duration_today: float | None = None
    events_today: int | None = None
    volume_30d: float | None = None
    duration_30d: float | None = None
    events_30d: int | None = None
    alerts: list[dict[str, Any]] = field(default_factory=list)
    total_alerts: int = 0
    latest_alert: dict[str, Any] | None = None
    latest_flow_alert: dict[str, Any] | None = None
    flow_alert_active: bool = False
    valves_updated_at: str | None = None
    params_updated_at: str | None = None
    status_updated_at: str | None = None

    @property
    def flag_tokens(self) -> set[str]:
        return {tok for tok in re.split(r"[\s,;]+", self.flags.upper()) if tok}

    @property
    def is_connected(self) -> bool:
        return self.status.strip().upper() == "CONNECTED"

    @property
    def is_wifi(self) -> bool:
        return "WIFI" in self.flag_tokens

    @property
    def use_cubic_meters(self) -> bool:
        if self.report_use_cubic_meters is not None:
            return self.report_use_cubic_meters
        return "CUBE" in self.flag_tokens or "CUBIC" in self.flag_tokens

    @property
    def mac_address(self) -> str | None:
        match = _MAC_RE.search(self.flags)
        if not match:
            return None
        raw = match.group(1).lower()
        return ":".join(raw[i : i + 2] for i in range(0, 12, 2))

    @property
    def firmware_version(self) -> str | None:
        return self.params.get("VER")

    @property
    def model(self) -> str:
        ver = self.params.get("VER", "")
        if "WIFI" in ver.upper():
            idx = ver.upper().find("WIFI")
            return f"AgroMagic {ver[idx:].strip()}"
        tokens = self.flag_tokens
        if "AC" in tokens:
            return f"AgroMagic AC{self.vcount}"
        if "DC" in tokens:
            return f"AgroMagic DC{self.vcount}"
        return f"AgroMagic {self.vcount}" if self.vcount else "AgroMagic"

    @property
    def all_valve_indices(self) -> list[int]:
        if self.valves_masked:
            present = sorted(set(self.valve_states) | set(self.valve_enabled))
            if present:
                return present
        return list(range(1, min(self.vcount, MAX_VALVES) + 1))

    @property
    def has_master_valve(self) -> bool:
        mas = _safe_int(self.params.get("MAS"), 0) or 0
        all_idx = self.all_valve_indices
        if mas == 0 or len(all_idx) < 2:
            return False
        # Do not hide highest channel as master if a plan explicitly schedules it
        highest = all_idx[-1]
        if any(p.get("valve") == highest for p in self.parsed_plans):
            return False
        return True

    @property
    def master_valve_index(self) -> int | None:
        return self.all_valve_indices[-1] if self.has_master_valve else None

    @property
    def zone_indices(self) -> list[int]:
        all_idx = self.all_valve_indices
        if self.has_master_valve:
            return all_idx[:-1]
        return all_idx

    @property
    def ena(self) -> int | None:
        return _safe_int(self.params.get("ENA"))

    @property
    def plans_not_disabled(self) -> bool | None:
        """True if enabled (1) or temporarily paused (2..31); False only if indefinitely disabled (0)."""
        e = self.ena
        return None if e is None else e != 0

    @property
    def plans_actively_enabled(self) -> bool | None:
        """True only when ENA == 1 (neither disabled nor paused)."""
        e = self.ena
        return None if e is None else e == 1

    @property
    def pause_days_remaining(self) -> int | None:
        e = self.ena
        if e is None or e == 0:
            return None
        if e == 1:
            return 0
        return max(0, e - 1)

    @property
    def pmu(self) -> int | None:
        return _safe_int(self.params.get("PMU"))

    @property
    def any_zone_open(self) -> bool:
        return any(self.valve_states.get(i, False) for i in self.zone_indices)

    @property
    def any_valve_open(self) -> bool:
        return any(self.valve_states.values())

    def is_lighting_channel(self, index: int) -> bool:
        entry = self.valves_details.get(str(index))
        if isinstance(entry, dict):
            if entry.get("type") == 2:
                return True
            raw_name = str(entry.get("name") or entry.get("label") or entry.get("title") or "")
        elif isinstance(entry, str):
            raw_name = entry
        else:
            raw_name = ""
        return bool(_LIGHTING_RE.search(raw_name))

    def valve_name(self, index: int) -> str:
        entry = self.valves_details.get(str(index))
        if isinstance(entry, dict):
            name = str(entry.get("name") or entry.get("label") or entry.get("title") or "").strip()
        elif isinstance(entry, str):
            name = entry.strip()
        else:
            name = ""
        return name or f"Valve {index}"

    def scale_water(self, raw_value: float) -> float:
        """Apply MU1 / DI1 scaling factors (defaults 1/1)."""
        mu = _safe_float(self.params.get("MU1"), 1.0)
        di = _safe_float(self.params.get("DI1"), 1.0)
        if mu is None:
            mu = 1.0
        if di is None or di == 0:
            di = 1.0
        val = raw_value * mu / di
        return round(val, 2) if val % 1 else float(int(val))


def parse_valves_status(raw: str | None) -> tuple[dict[int, bool], dict[int, bool], str, bool]:
    """Parse AgroMagic valves_status like '\"0000 , 1111\"' or '10--00---- , 11--10----'.

    Returns (valve_states, valve_enabled, normalized_str, is_masked).
    """
    if not raw:
        return {}, {}, "", False
    cleaned = str(raw).strip().strip('"').strip("'").strip()
    match = _VALVES_BITS_RE.search(cleaned)
    if match and ("0" in match.group(1) or "1" in match.group(1)):
        state_bits, enable_bits = match.group(1), match.group(2)
        normalized = f"{state_bits} , {enable_bits}"
    else:
        single = _VALVES_SINGLE_RE.search(cleaned)
        if not single:
            return {}, {}, "", False
        state_bits, enable_bits = single.group(1), ""
        normalized = state_bits

    is_masked = "-" in state_bits or "-" in enable_bits
    states: dict[int, bool] = {}
    for idx, ch in enumerate(state_bits[:MAX_VALVES], start=1):
        if ch in ("0", "1"):
            states[idx] = ch == "1"

    enabled: dict[int, bool] = {}
    for idx, ch in enumerate(enable_bits[:MAX_VALVES], start=1):
        if ch in ("0", "1"):
            enabled[idx] = ch == "1"

    return states, enabled, normalized, is_masked


def parse_plans(raw: str | None) -> list[dict[str, Any]]:
    """Parse compact AgroMagic plan lines (e.g. '1,1,0600,25,127,15,0,2')."""
    if not raw or not isinstance(raw, str):
        return []
    plans: list[dict[str, Any]] = []
    for line in re.split(r"[\r\n]+", raw):
        line = line.strip()
        m = _PLAN_LINE_RE.match(line)
        if not m:
            continue
        valve, slot, hhmm, amount, day_mask_s, p6, p7, p8 = m.groups()
        hour, minute = int(hhmm[:2]), int(hhmm[2:])
        start_time = f"{hour:02d}:{minute:02d}" if (hour <= 23 and minute <= 59) else hhmm
        day_mask = int(day_mask_s)
        if day_mask == 127:
            days_str = "Daily"
        elif 0 <= day_mask < 128:
            days_str = ", ".join(_DAY_NAMES[i] for i in range(7) if day_mask & (1 << i))
        else:
            days_str = f"Mask/Interval ({day_mask})"
        plans.append(
            {
                "valve": int(valve),
                "start_slot": int(slot),
                "start_time": start_time,
                "amount": int(amount),
                "days": days_str,
                "day_mask": day_mask,
                "extra": [int(p6), int(p7), int(p8)],
            }
        )
    return plans


def classify_alert(payload: str) -> tuple[bool, bool]:
    """Return (is_flow_alert, is_connectivity_alert) for an alert payload."""
    upper = (payload or "").upper()
    is_conn = any(k in upper for k in CONNECTIVITY_ALERT_KEYWORDS)
    is_flow = any(k in upper for k in FLOW_ALERT_KEYWORDS)
    if not is_flow and not is_conn and "_ALERT_" in upper and "VAL:" in upper:
        is_flow = True
    return is_flow, is_conn


def _parse_iso_dt(value: Any) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def parse_mqtt_reply(text: str) -> dict[str, Any]:
    """Extract live valve bits, flow, counter, active task, params, and error status.

    Always selects the LAST occurrence when multiple readings appear in one stream so
    stale/unsolicited lines cannot shadow the command's post-action readout.
    """
    parsed: dict[str, Any] = {
        "raw": text,
        "ok": bool(re.search(r"\bOK\b", text, re.I)),
        "error": bool(_FIRMWARE_ERR_RE.search(text)),
    }

    valve_matches = list(_VALVES_LINE_RE.finditer(text))
    if valve_matches:
        vm = valve_matches[-1]
        st, en = vm.group(1), vm.group(2) or ""
        raw_v = f"{st} , {en}".strip(" ,") if en else st
        s_map, e_map, norm, is_masked = parse_valves_status(raw_v)
        if norm:
            parsed["valves_raw"] = raw_v
            parsed["valve_states"] = s_map
            parsed["valve_enabled"] = e_map
            parsed["valves_normalized"] = norm
            parsed["valves_masked"] = is_masked

    ctr_matches = list(_CTR_RE.finditer(text))
    if ctr_matches:
        val = _safe_float(ctr_matches[-1].group(1))
        if val is not None:
            parsed["counter_raw"] = val

    flow_matches = list(_FLOW_RE.finditer(text))
    if flow_matches:
        val = _safe_float(flow_matches[-1].group(1))
        if val is not None:
            parsed["flow_raw"] = val

    params: dict[str, str] = {}
    for km in _PARAM_KV_RE.finditer(text):
        params[km.group(1).upper()] = km.group(2)
    if params:
        parsed["params"] = params

    # Last matching active-task line (e.g., 'NO TASK', 'MAN#1:2,0;', 'PLAN#...', 'MAV#...')
    last_task: str | None = None
    for raw_line in re.split(r"[\r\n]+", text):
        ln = raw_line.strip().strip("$").strip()
        if not ln or ln.upper() == "OK":
            continue
        if re.match(r"^(NO\s+TASK|MAN#|MAV#|SDL#|PLAN#|PRG#|V\d+\s+)", ln, re.I):
            last_task = ln
    if last_task is not None:
        parsed["active_task"] = last_task

    return parsed


def parse_active_task(raw: str | None) -> list[dict[str, Any]]:
    """Parse raw controller active-task text (e.g. 'MAN#1:2,0;') into structured entries."""
    if not raw or not isinstance(raw, str):
        return []
    cleaned = _CTRL_CHAR_RE.sub("", raw).strip().strip("$").strip().strip(";").strip()
    if not cleaned or re.fullmatch(r"NO\s+TASK", cleaned, re.I):
        return []
    tasks: list[dict[str, Any]] = []
    for part in cleaned.split(";"):
        tok = part.strip()
        if not tok or re.fullmatch(r"NO\s+TASK", tok, re.I):
            continue
        if len(tasks) >= MAX_VALVES:
            break
        m = _TASK_TOKEN_RE.match(tok)
        if not m:
            tasks.append({"type": "other", "label": tok[:120], "raw": tok[:120]})
            continue
        prefix, valve_s, rem_s, ctr_s, hhmm = m.groups()
        pfx_up = prefix.upper()
        kind, label = _TASK_KIND_LABELS.get(pfx_up, ("other", pfx_up))
        entry: dict[str, Any] = {
            "type": kind,
            "prefix": pfx_up,
            "label": label,
            "valve": int(valve_s),
            "raw": tok[:120],
        }
        if rem_s is not None:
            rem_f = _safe_float(rem_s)
            if rem_f is not None:
                entry["remaining"] = int(rem_f) if rem_f.is_integer() else rem_f
        if ctr_s is not None:
            ctr_f = _safe_float(ctr_s)
            if ctr_f is not None:
                entry["counter"] = int(ctr_f) if ctr_f.is_integer() else ctr_f
        if hhmm is not None:
            entry["remaining_text"] = hhmm
        tasks.append(entry)
    return tasks


def format_active_task(
    raw: str | None, state: AgroMagicDeviceState | None = None
) -> str | None:
    """Format raw controller task string into a human-friendly status (max 255 chars)."""
    if not raw or not isinstance(raw, str):
        return None
    cleaned = _CTRL_CHAR_RE.sub("", raw).strip().strip("$").strip().strip(";").strip()
    if not cleaned:
        return "Idle" if ";" in raw else None
    if re.fullmatch(r"NO\s+TASK", cleaned, re.I):
        return "Idle"
    tasks = parse_active_task(cleaned)
    if not tasks:
        return "Idle"
    parts: list[str] = []
    for t in tasks:
        if "valve" not in t:
            parts.append(str(t["label"]))
            continue
        v_idx = t["valve"]
        v_name = state.valve_name(v_idx) if state is not None else f"Valve {v_idx}"
        if "remaining" in t:
            # Only MAN# (manual timed run via MON) is confirmed minutes; schedules can be L/m³ or min
            unit = " min" if t.get("prefix") == "MAN" else ""
            parts.append(f"{t['label']}: {v_name} ({t['remaining']}{unit})")
        elif "remaining_text" in t:
            parts.append(f"{t['label']}: {v_name} ({t['remaining_text']})")
        else:
            parts.append(f"{t['label']}: {v_name}")
    return ", ".join(parts)[:255]


def _join_mqtt_chunks(parts: list[str]) -> str:
    """Reassemble MQTT chunks without splitting fragmented tokens or fusing distinct records."""
    if not parts:
        return ""
    out = parts[0]
    for nxt in parts[1:]:
        if (
            out
            and nxt
            and out[-1] not in "\r\n$ \t,;:"
            and re.match(
                r"^(?:VALVES:|NO\s+TASK|MAN#|MAV#|SDL#|PLAN#|PRG#|\$?CTR:|FLOW:|ENA:|PMU:|OK\b|ERR\b|ERROR\b)",
                nxt,
                re.I,
            )
            and not (out[-1].isalpha() and nxt[0].isalpha())
        ):
            out += "\n" + nxt
        else:
            out += nxt
    return out


def _extract_error_from_url(url_str: str) -> str | None:
    if not url_str:
        return None
    qs = parse_qs(urlparse(url_str).query)
    if "error" in qs and qs["error"]:
        return qs["error"][0]
    return None


class AgroMagicApiClient:
    """Async HTTP + WebSocket client for Cellomatics AgroMagic cloud portal."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        username: str,
        password: str,
        base_url: str = DEFAULT_BASE_URL,
        *,
        owns_session: bool = False,
    ) -> None:
        self._session = session
        self._owns_session = owns_session
        self._username = username
        self._password = password
        self._base_url = normalize_base_url(base_url)
        self._auth_lock = asyncio.Lock()
        self._auth_epoch = 0
        self._cmd_locks: dict[str, asyncio.Lock] = {}
        self._authenticated = False
        self._refresh_after: datetime | None = None
        self._user_info: dict[str, Any] = {}

    @property
    def base_url(self) -> str:
        return self._base_url

    @property
    def user_info(self) -> dict[str, Any]:
        return self._user_info

    async def async_close(self) -> None:
        """Clear session cookies and close the aiohttp session only if owned by this client."""
        self._authenticated = False
        self._refresh_after = None
        jar = getattr(self._session, "cookie_jar", None)
        if jar is not None and hasattr(jar, "clear"):
            jar.clear()
        if self._owns_session and not getattr(self._session, "closed", True):
            await self._session.close()

    def _device_lock(self, device_id: str) -> asyncio.Lock:
        lock = self._cmd_locks.get(device_id)
        if lock is None:
            lock = asyncio.Lock()
            self._cmd_locks[device_id] = lock
        return lock

    def _session_needs_refresh(self) -> bool:
        if not self._authenticated:
            return True
        if self._refresh_after is not None:
            return datetime.now(timezone.utc) >= self._refresh_after
        return False

    async def async_login(
        self, *, force: bool = False, failed_epoch: int | None = None
    ) -> dict[str, Any]:
        """Authenticate with NextAuth credentials provider and verify session."""
        async with self._auth_lock:
            # If another coroutine already refreshed since our 401, reuse its session
            if failed_epoch is not None and self._auth_epoch != failed_epoch and self._authenticated:
                return self._user_info
            if not force and not self._session_needs_refresh():
                return self._user_info

            timeout = aiohttp.ClientTimeout(total=20)
            try:
                # 1. Obtain CSRF token & cookie (no redirects)
                async with self._session.get(
                    f"{self._base_url}/api/auth/csrf",
                    timeout=timeout,
                    allow_redirects=False,
                ) as resp:
                    if resp.status != 200:
                        raise AgroMagicConnectionError(
                            f"CSRF request failed with HTTP {resp.status}"
                        )
                    csrf_data = await resp.json(content_type=None)
                    if not isinstance(csrf_data, dict) or not csrf_data.get("csrfToken"):
                        raise AgroMagicConnectionError("Missing csrfToken from portal")
                    csrf_token = str(csrf_data["csrfToken"])

                # 2. Submit credentials callback (NextAuth v4 form POST; NEVER follow redirects!)
                form = {
                    "csrfToken": csrf_token,
                    "username": self._username,
                    "password": self._password,
                    "callbackUrl": f"{self._base_url}/",
                    "json": "true",
                }
                headers = {
                    "Content-Type": "application/x-www-form-urlencoded",
                    "X-Auth-Return-Redirect": "1",
                    "Origin": self._base_url,
                    "Referer": f"{self._base_url}/login",
                }
                async with self._session.post(
                    f"{self._base_url}/api/auth/callback/credentials",
                    data=form,
                    headers=headers,
                    timeout=timeout,
                    allow_redirects=False,
                ) as resp:
                    if resp.status >= 500 or resp.status == 429:
                        raise AgroMagicConnectionError(
                            f"Portal login temporarily unavailable (HTTP {resp.status})"
                        )
                    body_text = await resp.text()
                    err_code: str | None = None
                    if resp.status in (301, 302, 303, 307, 308):
                        loc = resp.headers.get("Location", "")
                        err_code = _extract_error_from_url(loc)
                    else:
                        try:
                            payload = json.loads(body_text)
                        except ValueError:
                            payload = None
                        if isinstance(payload, dict):
                            err_code = _extract_error_from_url(str(payload.get("url") or ""))
                            if not err_code and payload.get("error"):
                                err_code = str(payload["error"])
                        elif resp.status == 200:
                            # Unexpected non-JSON 200 (e.g. WAF/maintenance HTML)
                            raise AgroMagicConnectionError(
                                "Unexpected non-JSON response from login endpoint"
                            )

                    if err_code == "BLOCK_MODE_ACTIVE":
                        raise AgroMagicBlockModeError("Portal is in maintenance/block mode")
                    if err_code == "FORCE_PASSWORD_CHANGE":
                        self._authenticated = False
                        raise AgroMagicForcePasswordChangeError(
                            "Account requires password change on web portal"
                        )
                    if err_code or resp.status in (401, 403):
                        self._authenticated = False
                        raise AgroMagicAuthError(f"Login rejected ({err_code or resp.status})")
                    if resp.status not in (200, 301, 302, 303):
                        raise AgroMagicConnectionError(
                            f"Unexpected HTTP {resp.status} from login endpoint"
                        )

                # 3. Verify active session & expiry (no redirects)
                async with self._session.get(
                    f"{self._base_url}/api/auth/session",
                    timeout=timeout,
                    allow_redirects=False,
                ) as resp:
                    if resp.status >= 500 or resp.status == 429 or resp.status != 200:
                        if resp.status in (401, 403):
                            self._authenticated = False
                            raise AgroMagicAuthError(f"Session rejected (HTTP {resp.status})")
                        raise AgroMagicConnectionError(
                            f"Session check failed with HTTP {resp.status}"
                        )
                    sess = await resp.json(content_type=None)
                    if not isinstance(sess, dict):
                        raise AgroMagicConnectionError("Invalid session response from portal")
                    user = sess.get("user")
                    if not isinstance(user, dict) or not user:
                        self._authenticated = False
                        raise AgroMagicAuthError("Invalid username or password")

                    self._user_info = {
                        "id": user.get("id"),
                        "name": user.get("name"),
                        "role": user.get("role"),
                        "isDemo": bool(user.get("isDemo", False)),
                        "role_level": user.get("role_level"),
                    }
                    # Compute safe proactive refresh time (never causes tight login loop on short TTL/skew)
                    expires = _parse_iso_dt(sess.get("expires"))
                    now = datetime.now(timezone.utc)
                    if expires is not None and expires > now + timedelta(minutes=10):
                        ttl = (expires - now).total_seconds()
                        margin = min(3600.0, ttl * 0.5)
                        self._refresh_after = expires - timedelta(seconds=margin)
                    else:
                        self._refresh_after = None  # rely on 401 refresh instead of spinning

                    self._authenticated = True
                    self._auth_epoch += 1
                    return self._user_info
            except (AgroMagicAuthError, AgroMagicConnectionError):
                raise
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as err:
                raise AgroMagicConnectionError(f"Failed connecting to AgroMagic: {err}") from err

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        """Perform an authenticated JSON request with safe single re-login on 401 (no redirects)."""
        url = f"{self._base_url}{path}"
        timeout = aiohttp.ClientTimeout(total=20)
        headers = {"Cache-Control": "no-store"}

        for attempt in range(2):
            if self._session_needs_refresh():
                await self.async_login()
            epoch = self._auth_epoch
            needs_reauth = False
            try:
                async with self._session.request(
                    method,
                    url,
                    json=json_body,
                    headers=headers,
                    timeout=timeout,
                    allow_redirects=False,
                ) as resp:
                    if resp.status in (301, 302, 303, 307, 308):
                        loc = resp.headers.get("Location", "")
                        if "/login" in loc or "/api/auth/signin" in loc:
                            needs_reauth = True
                        else:
                            raise AgroMagicConnectionError(
                                f"{method} {path} returned unexpected redirect (HTTP {resp.status})"
                            )
                    elif resp.status == 401:
                        needs_reauth = True
                    elif resp.status == 403:
                        raise AgroMagicReadOnlyError(
                            f"Forbidden for {method} {path} (HTTP 403)"
                        )
                    elif resp.status == 204:
                        return None
                    elif resp.status >= 400:
                        txt = await resp.text()
                        raise AgroMagicConnectionError(
                            f"{method} {path} failed (HTTP {resp.status}): {txt[:200]}"
                        )
                    else:
                        return await resp.json(content_type=None)
            except (AgroMagicAuthError, AgroMagicReadOnlyError, AgroMagicConnectionError):
                raise
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as err:
                raise AgroMagicConnectionError(f"Request {method} {path} error: {err}") from err

            if needs_reauth:
                if attempt == 0:
                    _LOGGER.debug("AgroMagic %s returned 401/login redirect, refreshing session", path)
                    await self.async_login(force=True, failed_epoch=epoch)
                    continue
                self._authenticated = False
                raise AgroMagicAuthError(f"Unauthorized for {path}")

        raise AgroMagicAuthError(f"Unauthorized for {path}")

    async def async_get_devices(self) -> list[dict[str, Any]]:
        data = await self._request_json("GET", "/api/devices")
        if not isinstance(data, dict) or not isinstance(data.get("devices"), list):
            return []
        return [d for d in data["devices"] if isinstance(d, dict)]

    async def async_get_device(self, device_id: str) -> dict[str, Any]:
        if not is_valid_device_id(device_id):
            raise AgroMagicError("Invalid device_id")
        safe_id = quote(device_id, safe="")
        data = await self._request_json("GET", f"/api/devices/{safe_id}")
        if isinstance(data, dict) and isinstance(data.get("device"), dict):
            return data["device"]
        return data if isinstance(data, dict) else {}

    async def async_patch_device(self, device_id: str, body: dict[str, Any]) -> None:
        """Sync updated valves_status or params back to the portal DB (matches web UI)."""
        if not is_valid_device_id(device_id):
            return
        safe_id = quote(device_id, safe="")
        try:
            await self._request_json("PATCH", f"/api/devices/{safe_id}", json_body=body)
        except AgroMagicAuthError:
            raise
        except AgroMagicError as err:
            _LOGGER.debug("Optional PATCH /api/devices/%s failed: %s", device_id, err)

    async def async_get_alerts(
        self, device_id: str, limit: int = ALERTS_FETCH_LIMIT
    ) -> tuple[list[dict[str, Any]], int]:
        if not is_valid_device_id(device_id):
            raise AgroMagicError("Invalid device_id")
        safe_id = quote(device_id, safe="")
        data = await self._request_json(
            "GET", f"/api/alerts?device_id={safe_id}&limit={max(1, int(limit))}"
        )
        if not isinstance(data, dict) or not isinstance(data.get("alerts"), list):
            return [], 0
        alerts = [a for a in data["alerts"] if isinstance(a, dict)]
        raw_total = data.get("totalCount")
        if raw_total is None:
            raw_total = data.get("count")
        total = _safe_int(raw_total, len(alerts))
        return alerts, total if total is not None else len(alerts)

    async def async_get_signals(self) -> dict[str, tuple[int, str | None]]:
        """Return {device_id: (percent, receivedAt)} from /api/signal/all."""
        try:
            data = await self._request_json("GET", "/api/signal/all")
        except AgroMagicAuthError:
            raise
        except AgroMagicError:
            return {}
        out: dict[str, tuple[int, str | None]] = {}
        rows = data.get("data") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            return out
        for item in rows:
            if not isinstance(item, dict):
                continue
            did = str(item.get("deviceId") or "")
            pct = _safe_int(item.get("percent"))
            if did and pct is not None:
                recv = item.get("receivedAt")
                out[did] = (pct, recv if isinstance(recv, str) else None)
        return out

    async def async_get_irrigation_report(self, days: int) -> dict[str, dict[str, Any]] | None:
        """Return {device_id: report_row} on HTTP 200, or None on transient failure."""
        try:
            data = await self._request_json("GET", f"/api/reports/irrigation?days={max(1, int(days))}")
        except AgroMagicAuthError:
            raise
        except AgroMagicError as err:
            _LOGGER.debug("Irrigation report (days=%s) unavailable: %s", days, err)
            return None
        if not isinstance(data, dict):
            return None
        rows = data.get("data")
        if not isinstance(rows, list):
            return {}
        out: dict[str, dict[str, Any]] = {}
        for row in rows:
            if isinstance(row, dict):
                did = str(row.get("deviceId") or "")
                if did:
                    out[did] = row
        return out

    async def async_get_ws_token(self) -> str:
        data = await self._request_json("GET", "/api/auth/token")
        token = data.get("token") if isinstance(data, dict) else None
        if not token or not isinstance(token, str):
            raise AgroMagicAuthError("Failed to retrieve WebSocket auth token")
        return token

    async def async_send_command(
        self,
        device_id: str,
        payload: str,
        *,
        expect_markers: tuple[str, ...] = ("VALVES:", "FLOW:"),
        timeout: float = LIVE_WS_COMMAND_TIMEOUT,
    ) -> dict[str, Any]:
        """Send an ASCII AgroMagic command over the portal WebSocket MQTT bridge (WSS only)."""
        if not is_valid_device_id(device_id):
            raise AgroMagicError("Invalid device_id")
        if not self._base_url.startswith("https://"):
            raise AgroMagicInvalidUrlError("WebSocket requires https:// base URL")
        ws_base = "wss://" + self._base_url[len("https://") :]

        async with self._device_lock(device_id):
            for attempt in range(2):
                token = await self.async_get_ws_token()
                # Snapshot auth epoch AFTER token fetch so WS 401 still re-authenticates
                epoch = self._auth_epoch
                quoted_token = quote(token, safe="")
                ws_url = f"{ws_base}/ws?token={quoted_token}"

                buf_parts: list[str] = []
                buf_len = 0
                combined_upper = ""
                try:
                    ws = await asyncio.wait_for(
                        self._session.ws_connect(
                            ws_url,
                            heartbeat=20,
                            origin=self._base_url,
                            max_msg_size=262_144,
                        ),
                        timeout=LIVE_WS_CONNECT_TIMEOUT,
                    )
                    try:
                        await ws.send_json(
                            {"type": "mqtt", "deviceId": device_id, "payload": payload}
                        )
                        # Start receive deadline AFTER handshake & send complete
                        deadline = asyncio.get_running_loop().time() + timeout
                        got_first_mqtt = False
                        while True:
                            remaining = deadline - asyncio.get_running_loop().time()
                            if remaining <= 0:
                                break
                            all_matched = bool(expect_markers) and all(
                                m.upper() in combined_upper for m in expect_markers
                            )
                            # Once all expected markers arrive, briefly drain trailing lines;
                            # otherwise wait up to 8s inter-chunk (bounded by deadline).
                            wait_for = min(
                                remaining,
                                0.4 if all_matched else (8.0 if got_first_mqtt else remaining),
                            )
                            try:
                                msg = await ws.receive(timeout=wait_for)
                            except asyncio.TimeoutError:
                                if all_matched or (got_first_mqtt and not expect_markers):
                                    break
                                if got_first_mqtt and wait_for >= 8.0:
                                    break
                                continue

                            if msg.type == aiohttp.WSMsgType.TEXT:
                                try:
                                    data = json.loads(msg.data)
                                except ValueError:
                                    continue
                                if not isinstance(data, dict):
                                    continue
                                mtype = data.get("type")
                                msg_did = str(
                                    data.get("deviceId") or data.get("device_id") or ""
                                ).strip()
                                if mtype == "error":
                                    if msg_did and msg_did != device_id:
                                        continue
                                    code = data.get("code")
                                    if code == "watch_only_blocked":
                                        raise AgroMagicReadOnlyError(
                                            "Account is read-only and cannot send commands"
                                        )
                                    raw_err = str(
                                        data.get("message")
                                        or data.get("error")
                                        or "Command error"
                                    )
                                    raise AgroMagicError(
                                        redact_token(raw_err, token, quoted_token)[:200]
                                    )
                                if mtype == "mqtt":
                                    topic = str(data.get("topic") or "").strip()
                                    topic_did = topic.split("/", 1)[0] if "/" in topic else ""
                                    # Fail closed: require strict match on deviceId & /OUTGOING topic
                                    if topic:
                                        if topic_did != device_id or not topic.upper().endswith(
                                            "/OUTGOING"
                                        ):
                                            continue
                                    if msg_did:
                                        if msg_did != device_id:
                                            continue
                                    elif topic_did != device_id:
                                        continue

                                    raw_msg = data.get("message")
                                    if raw_msg is None:
                                        raw_msg = data.get("payload")
                                    if raw_msg is None:
                                        continue
                                    text = str(raw_msg)
                                    if not text:
                                        continue
                                    if buf_len + len(text) > LIVE_WS_MAX_BUFFER_BYTES:
                                        text = text[: max(0, LIVE_WS_MAX_BUFFER_BYTES - buf_len)]
                                    if text:
                                        buf_parts.append(text)
                                        buf_len += len(text)
                                        combined_upper = _join_mqtt_chunks(buf_parts).upper() if buf_len <= 4096 else (combined_upper + text.upper())
                                        got_first_mqtt = True
                                    if buf_len >= LIVE_WS_MAX_BUFFER_BYTES:
                                        break
                            elif msg.type in (
                                aiohttp.WSMsgType.CLOSED,
                                aiohttp.WSMsgType.CLOSING,
                                aiohttp.WSMsgType.ERROR,
                            ):
                                break
                    finally:
                        try:
                            if not ws.closed:
                                await asyncio.wait_for(
                                    ws.send_json(
                                        {"type": "mqtt_disconnect", "deviceId": device_id}
                                    ),
                                    timeout=1.0,
                                )
                        except Exception:  # noqa: BLE001
                            pass
                        try:
                            await ws.close()
                        except Exception:  # noqa: BLE001
                            pass
                except (AgroMagicReadOnlyError, AgroMagicAuthError, AgroMagicError):
                    raise
                except aiohttp.ClientError as err:
                    status = getattr(err, "status", None)
                    if status == 401:
                        if attempt == 0:
                            await self.async_login(force=True, failed_epoch=epoch)
                            continue
                        self._authenticated = False
                        raise AgroMagicAuthError("WebSocket authentication rejected") from None
                    safe_msg = redact_token(str(err), token, quoted_token)
                    raise AgroMagicConnectionError(
                        f"WebSocket command failed: {safe_msg}"
                    ) from None
                except asyncio.TimeoutError:
                    raise AgroMagicConnectionError(
                        f"WebSocket connect timed out for controller {device_id}"
                    ) from None

                full_text = _join_mqtt_chunks(buf_parts)
                if not full_text:
                    raise AgroMagicConnectionError(
                        f"No response from AgroMagic controller {device_id} within {timeout:.0f}s"
                    )
                return parse_mqtt_reply(full_text)

        raise AgroMagicAuthError("WebSocket authentication failed")


def _sort_alerts_desc(alerts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    epoch0 = datetime.fromtimestamp(0, tz=timezone.utc)
    return sorted(
        alerts,
        key=lambda a: (
            _parse_iso_dt(a.get("datetime")) or epoch0,
            _safe_int(a.get("record_id"), 0) or 0,
        ),
        reverse=True,
    )


def build_device_state(
    raw: dict[str, Any],
    *,
    previous: AgroMagicDeviceState | None = None,
    signals: dict[str, tuple[int, str | None]] | None = None,
    alerts: list[dict[str, Any]] | None = None,
    total_alerts: int | None = None,
    reports_today_map: dict[str, dict[str, Any]] | None = None,
    reports_30d_map: dict[str, dict[str, Any]] | None = None,
) -> AgroMagicDeviceState:
    """Convert raw /api/devices/{id} JSON + supplemental feeds into AgroMagicDeviceState."""
    device_id = str(raw.get("device_id") or "").strip()
    name = str(raw.get("notes") or device_id).strip()
    flags = str(raw.get("flags") or "")
    status = str(raw.get("status") or "UNKNOWN")
    is_conn = status.strip().upper() == "CONNECTED"

    vcount = _safe_int(raw.get("vcount"), 0) or 0
    vcount = max(0, min(MAX_VALVES, vcount))

    raw_vd = raw.get("valves_details")
    valves_details: dict[str, Any] = {}
    if isinstance(raw_vd, str):
        try:
            loaded_vd = json.loads(raw_vd)
            if isinstance(loaded_vd, dict):
                valves_details = loaded_vd
        except ValueError:
            pass
    elif isinstance(raw_vd, dict):
        valves_details = dict(raw_vd)

    valves_status_raw = "" if raw.get("valves_status") is None else str(raw["valves_status"])
    v_states, v_enabled, _, is_masked = parse_valves_status(valves_status_raw)
    if vcount == 0:
        max_detail = max((_safe_int(k, 0) or 0 for k in valves_details), default=0)
        vcount = min(
            MAX_VALVES,
            max(max(v_states, default=0), max(v_enabled, default=0), max_detail),
        )

    raw_params_src = raw.get("params") if isinstance(raw.get("params"), list) else []
    raw_params: list[dict[str, str]] = []
    params: dict[str, str] = {}
    for item in raw_params_src:
        if isinstance(item, dict) and item.get("key") is not None:
            raw_key = str(item["key"])
            val_str = "" if item.get("value") is None else str(item["value"]).strip()
            raw_params.append({"key": raw_key, "value": val_str})
            params[normalize_param_key(raw_key)] = val_str

    if "ENA" not in params and raw.get("ena") is not None:
        params["ENA"] = str(raw["ena"]).strip()

    # Choose the newest reception measurement between params['RECEPTION'] and /api/signal/all
    param_sig = _safe_int(params.get("RECEPTION"))
    param_sig_at = params.get("RECEPTION_AT")
    feed_sig, feed_sig_at = signals[device_id] if (signals and device_id in signals) else (None, None)
    signal_pct: int | None = param_sig
    signal_at: str | None = param_sig_at
    if feed_sig is not None:
        if param_sig is None:
            signal_pct, signal_at = feed_sig, feed_sig_at
        else:
            p_dt = _parse_iso_dt(param_sig_at)
            f_dt = _parse_iso_dt(feed_sig_at)
            if f_dt is not None and (p_dt is None or f_dt > p_dt):
                signal_pct, signal_at = feed_sig, feed_sig_at

    plans_raw = "" if raw.get("plans") is None else str(raw["plans"])
    parsed_plans = parse_plans(plans_raw)

    # Sort alerts newest-first; keep prior flow alert if still inside 24h window and pushed off page
    alert_list = _sort_alerts_desc(alerts) if alerts is not None else (list(previous.alerts) if previous else [])
    latest_alert = alert_list[0] if alert_list else None
    latest_flow_alert: dict[str, Any] | None = None
    flow_alert_active = False
    cutoff = datetime.now(timezone.utc) - timedelta(hours=ALERT_ACTIVE_WINDOW_HOURS)
    for al in alert_list:
        is_flow, _ = classify_alert(str(al.get("payload") or ""))
        if is_flow:
            latest_flow_alert = al
            dt = _parse_iso_dt(al.get("datetime"))
            if dt and dt >= cutoff:
                flow_alert_active = True
            break
    if latest_flow_alert is None and previous and previous.latest_flow_alert:
        prev_dt = _parse_iso_dt(previous.latest_flow_alert.get("datetime"))
        # Preserve across throttled polls (alerts is None) as well as full non-flow pages
        if prev_dt and prev_dt >= cutoff and len(alert_list) >= ALERTS_FETCH_LIMIT:
            latest_flow_alert = previous.latest_flow_alert
            flow_alert_active = True

    resolved_total_alerts = (
        total_alerts
        if total_alerts is not None
        else (previous.total_alerts if previous else len(alert_list))
    )

    # Distinguish failed report fetch (None -> keep previous) from valid empty report ({} -> 0.0)
    report_use_cubic: bool | None = previous.report_use_cubic_meters if previous else None

    if reports_today_map is not None:
        row1 = reports_today_map.get(device_id)
        if row1 is not None:
            if isinstance(row1.get("useCubicMeters"), bool):
                report_use_cubic = row1["useCubicMeters"]
            vol_today = _safe_float(row1.get("totalVolume"), 0.0)
            dur_today = _safe_float(row1.get("totalDuration"), 0.0)
            ev_today = _safe_int(row1.get("totalEvents"), 0)
        else:
            vol_today, dur_today, ev_today = 0.0, 0.0, 0
    else:
        vol_today = previous.volume_today if previous else None
        dur_today = previous.duration_today if previous else None
        ev_today = previous.events_today if previous else None

    if reports_30d_map is not None:
        row30 = reports_30d_map.get(device_id)
        if row30 is not None:
            if isinstance(row30.get("useCubicMeters"), bool):
                report_use_cubic = row30["useCubicMeters"]
            vol_30d = _safe_float(row30.get("totalVolume"), 0.0)
            dur_30d = _safe_float(row30.get("totalDuration"), 0.0)
            ev_30d = _safe_int(row30.get("totalEvents"), 0)
        else:
            vol_30d, dur_30d, ev_30d = 0.0, 0.0, 0
    else:
        vol_30d = previous.volume_30d if previous else None
        dur_30d = previous.duration_30d if previous else None
        ev_30d = previous.events_30d if previous else None

    return AgroMagicDeviceState(
        device_id=device_id,
        name=name,
        status=status,
        flags=flags,
        vcount=vcount,
        valves_details=valves_details,
        valve_states=v_states,
        valve_enabled=v_enabled,
        valves_status_raw=valves_status_raw,
        valves_masked=is_masked,
        raw_params=raw_params,
        params=params,
        plans_raw=plans_raw,
        parsed_plans=parsed_plans,
        weather_control=bool(raw.get("weather_control", False)),
        weather_status=raw.get("weather_status") if isinstance(raw.get("weather_status"), str) else None,
        signal_percent=signal_pct,
        signal_received_at=signal_at,
        report_use_cubic_meters=report_use_cubic,
        # Default flow to None until actually measured; clear when offline
        water_flow=(previous.water_flow if (previous and is_conn) else None),
        water_counter=previous.water_counter if previous else None,
        active_task=(previous.active_task if (previous and is_conn) else None),
        volume_today=vol_today,
        duration_today=dur_today,
        events_today=ev_today,
        volume_30d=vol_30d,
        duration_30d=dur_30d,
        events_30d=ev_30d,
        alerts=alert_list,
        total_alerts=resolved_total_alerts,
        latest_alert=latest_alert,
        latest_flow_alert=latest_flow_alert,
        flow_alert_active=flow_alert_active,
        valves_updated_at=raw.get("valves_updated_at"),
        params_updated_at=raw.get("params_updated_at"),
        status_updated_at=raw.get("status_updated_at"),
    )
