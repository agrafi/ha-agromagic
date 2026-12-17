"""Constants for the AgroMagic (Cellomatics) integration."""

from __future__ import annotations

from homeassistant.const import Platform

DOMAIN = "agromagic"
VERSION = "1.0.0"

FRONTEND_URL_BASE = "/agromagic"
FRONTEND_MODULE = "agromagic-dashboard.js"

CONF_BASE_URL = "base_url"
CONF_SCAN_INTERVAL = "scan_interval"

DEFAULT_BASE_URL = "https://clm04.cellomatics.com"
DEFAULT_SCAN_INTERVAL = 60  # seconds (idle)
ACTIVE_SCAN_INTERVAL = 15  # seconds (while any valve is open or flow > 0)
MIN_SCAN_INTERVAL = 30
MAX_SCAN_INTERVAL = 600
POST_OPEN_REFRESH_DELAY = 5.0  # seconds (catches delayed master valve & initial flow)
ALERTS_MIN_REFRESH_INTERVAL = 25.0  # seconds (buffer below 30s min poll / 2x15s active poll)

DEFAULT_MANUAL_DURATION = 10  # minutes
MIN_MANUAL_DURATION = 1
MAX_MANUAL_DURATION = 180

MIN_PMU = 10
MAX_PMU = 150
STEP_PMU = 5

MAX_PAUSE_DAYS = 30
MAX_VALVES = 64
STOP_ALL_CHUNK_SIZE = 8
MAX_CONCURRENT_DEVICE_POLLS = 4
ALERTS_FETCH_LIMIT = 50

REPORT_REFRESH_INTERVAL = 300  # seconds (5 min)
LIVE_WS_CONNECT_TIMEOUT = 10.0  # seconds
LIVE_WS_COMMAND_TIMEOUT = 15.0  # seconds
LIVE_WS_MAX_BUFFER_BYTES = 65_536
ALERT_ACTIVE_WINDOW_HOURS = 24
MAX_RAW_COMMAND_LENGTH = 200

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.NUMBER,
    Platform.SENSOR,
    Platform.SWITCH,
]

SERVICE_OPEN_VALVE = "open_valve"
SERVICE_SEND_COMMAND = "send_command"
ATTR_CONTROLLER_ID = "controller_id"
ATTR_VALVE = "valve"
ATTR_DURATION = "duration"
ATTR_COMMAND = "command"

# Keywords identifying water flow / leak / burst alerts (case-insensitive)
FLOW_ALERT_KEYWORDS = (
    "HIGH_FLOW",
    "HIGHFLOW",
    "HFLOW",
    "HF_ALERT",
    "LOW_FLOW",
    "LOWFLOW",
    "LFLOW",
    "LF_ALERT",
    "NO_FLOW",
    "NOFLOW",
    "NF_ALERT",
    "UNPLANNED",
    "UNCONTROLLED",
    "UF_ALERT",
    "LEAK",
    "BURST",
    "OVERFLOW",
    "OFLOW",
    "FLOW_ALERT",
    "WATER_BREAK",
)
CONNECTIVITY_ALERT_KEYWORDS = (
    "NOT_CONNECTED",
    "DISCONNECT",
    "OFFLINE",
)

# Non-sensitive controller parameter keys safe to include in diagnostics
SAFE_DIAGNOSTIC_PARAMS = frozenset(
    {
        "VER",
        "PMU",
        "ENA",
        "MAS",
        "ALE",
        "ADO",
        "ADU",
        "AMI",
        "DI1",
        "DI2",
        "DIF",
        "MU1",
        "MU2",
        "MUF",
        "DPW",
        "CSL",
        "MDF",
        "REP",
        "ENG",
        "EN2",
        "EN3",
        "EN4",
        "WFR",
        "WFB",
        "RECEPTION",
        "RECEPTION_AT",
    }
)
