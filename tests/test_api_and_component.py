"""Comprehensive, PII-free unit tests for custom_components/agromagic.

Covers: metadata/Hassfest/HACS compliance, URL/SSRF validation, auth/error classification,
concurrency (401 epoch dedup, poll-vs-command races, locked PATCH merge), MQTT framing &
cross-device fail-closed filtering, JWT token redaction, physical irrigation safety
(master valve rejection, Stop All all-zones + offline bypass, duration clamping, false-OK
rejection on SET ENA/PMU, raw command validation), Rain Pause vs Irrigation Plans semantics,
water unit stability & rolling-window state classes, and PII-free diagnostics.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import importlib.util
import json
from pathlib import Path
import py_compile
import sys
import types
import unittest
import aiohttp
import yaml

ROOT = Path(__file__).resolve().parent.parent
COMP = ROOT / "custom_components" / "agromagic"


def _install_ha_stubs():
    """Install lightweight Home Assistant stubs so coordinator, entities, diagnostics, and __init__ run locally."""
    if "aiohttp" not in sys.modules:
        raise RuntimeError("Run tests with aiohttp installed (e.g. uv run --with aiohttp --with pyyaml)")

    def _mod(name: str, is_pkg: bool = False):
        m = types.ModuleType(name)
        if is_pkg:
            m.__path__ = []
        sys.modules[name] = m
        return m

    _mod("homeassistant", True)
    const = _mod("homeassistant.const")

    class Platform:
        BINARY_SENSOR = "binary_sensor"
        BUTTON = "button"
        NUMBER = "number"
        SENSOR = "sensor"
        SWITCH = "switch"

    class EntityCategory:
        CONFIG = "config"
        DIAGNOSTIC = "diagnostic"

    class UnitOfTime:
        MINUTES = "min"
        DAYS = "d"

    class UnitOfVolume:
        LITERS = "L"
        CUBIC_METERS = "m³"

    class UnitOfVolumeFlowRate:
        LITERS_PER_HOUR = "L/h"
        CUBIC_METERS_PER_HOUR = "m³/h"

    const.Platform = Platform
    const.EntityCategory = EntityCategory
    const.UnitOfTime = UnitOfTime
    const.UnitOfVolume = UnitOfVolume
    const.UnitOfVolumeFlowRate = UnitOfVolumeFlowRate
    const.PERCENTAGE = "%"
    const.CONF_USERNAME = "username"
    const.CONF_PASSWORD = "password"

    exc = _mod("homeassistant.exceptions")

    class HomeAssistantError(Exception):
        pass

    class ConfigEntryAuthFailed(HomeAssistantError):
        pass

    class ConfigEntryError(HomeAssistantError):
        pass

    exc.HomeAssistantError = HomeAssistantError
    exc.ConfigEntryAuthFailed = ConfigEntryAuthFailed
    exc.ConfigEntryError = ConfigEntryError

    ce = _mod("homeassistant.config_entries")

    class ConfigEntry:
        def __class_getitem__(cls, item):
            return cls

    class OptionsFlow:
        pass

    class OptionsFlowWithReload(OptionsFlow):
        pass

    class ConfigFlow:
        def __init_subclass__(cls, **kwargs):
            pass

    ce.ConfigEntry = ConfigEntry
    ce.ConfigFlow = ConfigFlow
    ce.ConfigFlowResult = dict
    ce.OptionsFlow = OptionsFlow
    ce.OptionsFlowWithReload = OptionsFlowWithReload

    core = _mod("homeassistant.core")
    core.HomeAssistant = object
    core.ServiceCall = object
    core.SupportsResponse = types.SimpleNamespace(OPTIONAL="optional")
    core.callback = lambda fn: fn

    _mod("homeassistant.helpers", True)
    dr = _mod("homeassistant.helpers.device_registry")
    dr.CONNECTION_NETWORK_MAC = "mac"
    dr.DeviceInfo = dict
    dr.DeviceEntry = object

    uc = _mod("homeassistant.helpers.update_coordinator")

    class UpdateFailed(Exception):
        pass

    class DataUpdateCoordinator:
        def __class_getitem__(cls, item):
            return cls

        def __init__(self, hass, logger, *, config_entry=None, name="", update_interval=None):
            self.hass = hass
            self.config_entry = config_entry
            self.name = name
            self.update_interval = update_interval
            self.data = None
            self.listener_updates = 0
            self.refresh_requests = 0
            self.set_updated_data_calls = 0
            self._listeners = []

        def async_add_listener(self, cb):
            self._listeners.append(cb)
            return lambda: self._listeners.remove(cb)

        def async_update_listeners(self):
            self.listener_updates += 1
            for cb in list(self._listeners):
                cb()

        def async_set_updated_data(self, data):
            self.set_updated_data_calls += 1
            self.data = data
            self.async_update_listeners()

        async def async_request_refresh(self):
            self.refresh_requests += 1
            self.data = await self._async_update_data()

    class CoordinatorEntity:
        def __class_getitem__(cls, item):
            return cls

        def __init__(self, coordinator):
            self.coordinator = coordinator
            self.last_update_success = True

        @property
        def available(self) -> bool:
            return self.last_update_success

        async def async_added_to_hass(self):
            pass

    uc.UpdateFailed = UpdateFailed
    uc.DataUpdateCoordinator = DataUpdateCoordinator
    uc.CoordinatorEntity = CoordinatorEntity

    cv = _mod("homeassistant.helpers.config_validation")
    cv.string = str
    cv.config_entry_only_config_schema = lambda d: (lambda c: c)

    ah = _mod("homeassistant.helpers.aiohttp_client")
    ah.async_create_clientsession = lambda hass, **kw: None

    ep = _mod("homeassistant.helpers.entity_platform")
    ep.AddEntitiesCallback = object

    svc = _mod("homeassistant.helpers.service")
    svc.async_register_admin_service = lambda *a, **kw: None

    typ = _mod("homeassistant.helpers.typing")
    typ.ConfigType = dict

    _mod("homeassistant.components", True)
    diag = _mod("homeassistant.components.diagnostics")
    diag.async_redact_data = lambda d, keys: {
        k: ("**REDACTED**" if k in keys else v) for k, v in d.items()
    }

    sw = _mod("homeassistant.components.switch")
    sw.SwitchDeviceClass = types.SimpleNamespace(SWITCH="switch")
    sw.SwitchEntity = type("SwitchEntity", (), {})

    num = _mod("homeassistant.components.number")
    num.NumberDeviceClass = types.SimpleNamespace(DURATION="duration")
    num.NumberMode = types.SimpleNamespace(BOX="box", SLIDER="slider")
    num.NumberEntity = type("NumberEntity", (), {})

    class RestoreNumber(num.NumberEntity):
        async def async_get_last_number_data(self):
            return None

    num.RestoreNumber = RestoreNumber

    btn = _mod("homeassistant.components.button")
    btn.ButtonEntity = type("ButtonEntity", (), {})

    bs = _mod("homeassistant.components.binary_sensor")
    bs.BinarySensorDeviceClass = types.SimpleNamespace(
        CONNECTIVITY="connectivity", OPENING="opening", RUNNING="running", PROBLEM="problem"
    )
    bs.BinarySensorEntity = type("BinarySensorEntity", (), {})

    sn = _mod("homeassistant.components.sensor")
    sn.SensorDeviceClass = types.SimpleNamespace(
        VOLUME_FLOW_RATE="volume_flow_rate", VOLUME="volume", WATER="water", DURATION="duration"
    )
    sn.SensorStateClass = types.SimpleNamespace(
        MEASUREMENT="measurement", TOTAL="total", TOTAL_INCREASING="total_increasing"
    )
    sn.SensorEntity = type("SensorEntity", (), {})

    if "voluptuous" not in sys.modules:
        vol = _mod("voluptuous")
        vol.Schema = lambda s: s
        vol.Required = lambda k, default=None: k
        vol.Optional = lambda k, default=None: k
        vol.All = lambda *a: a
        vol.Coerce = lambda t: t
        vol.Range = lambda **kw: kw


def _load_modules():
    _install_ha_stubs()
    sys.modules["custom_components"] = types.ModuleType("custom_components")
    pkg = types.ModuleType("custom_components.agromagic")
    pkg.__path__ = [str(COMP)]
    sys.modules["custom_components.agromagic"] = pkg

    # Load __init__.py after const/api/coordinator/frontend so relative imports work seamlessly
    order = (
        "const",
        "api",
        "coordinator",
        "frontend",
        "__init__",
        "diagnostics",
        "switch",
        "number",
        "button",
        "binary_sensor",
        "sensor",
    )
    mods = {}
    for name in order:
        fq = "custom_components.agromagic" if name == "__init__" else f"custom_components.agromagic.{name}"
        spec = importlib.util.spec_from_file_location(fq, COMP / f"{name}.py")
        mod = importlib.util.module_from_spec(spec)
        if name == "__init__":
            mod.__path__ = [str(COMP)]
        sys.modules[fq] = mod
        spec.loader.exec_module(mod)
        mods[name] = mod
    return mods


MODS = _load_modules()
const = MODS["const"]
api = MODS["api"]
coord_mod = MODS["coordinator"]
init_mod = MODS["__init__"]
diag_mod = MODS["diagnostics"]
switch_mod = MODS["switch"]
number_mod = MODS["number"]
button_mod = MODS["button"]
bs_mod = MODS["binary_sensor"]
sensor_mod = MODS["sensor"]
HomeAssistantError = sys.modules["homeassistant.exceptions"].HomeAssistantError
ConfigEntryAuthFailed = sys.modules["homeassistant.exceptions"].ConfigEntryAuthFailed
UpdateFailed = sys.modules["homeassistant.helpers.update_coordinator"].UpdateFailed

import aiohttp  # noqa: E402


# Synthetic, PII-free controller payload mirroring real AC4 CWM WiFi structure
SAMPLE_DEVICE = {
    "id": 1001,
    "device_id": "0000000001",
    "notes": "0000000001 Test Garden",
    "flags": "AC CWM WIFI LITER 020000000001",
    "vcount": "4",
    "status": "CONNECTED",
    "valves_details": {"1": "Zone 1", "2": "Zone 2", "3": "Zone 3", "4": "Master"},
    "valves_status": '"0000 , 1111"',
    "plans": "Plans\r1,1,0600,25,127,15,0,2\r2,1,0630,30,127,15,0,2\rOK\r$VEN:\r1111\rOK\r$",
    "params": [
        {"key": "PMU", "value": "100"},
        {"key": "DI1", "value": "1"},
        {"key": "MU1", "value": "1"},
        {"key": "ENA", "value": "6"},
        {"key": "ALE", "value": "1"},
        {"key": "MAS", "value": "1"},
        {"key": "VER", "value": "CWM SW9.23 B655S3.1 WIFI AC4"},
        {"key": "RECEPTION", "value": "68"},
        {"key": "RECEPTION_AT", "value": "2026-12-17T10:00:00.000Z"},
    ],
    "weather_control": False,
    "weather_status": "clear",
}


class _FakeResp:
    def __init__(self, status: int, body="", headers: dict[str, str] | None = None):
        self.status = status
        self._body = body
        self.headers = headers or {}
        self.closed = False

    async def __aenter__(self):
        await asyncio.sleep(0)
        return self

    async def __aexit__(self, *args):
        self.closed = True
        return False

    async def text(self) -> str:
        return self._body if isinstance(self._body, str) else json.dumps(self._body)

    async def json(self, content_type=None):
        if isinstance(self._body, str):
            return json.loads(self._body)
        return self._body


class _FakeWSMsg:
    def __init__(self, mtype, data):
        self.type = mtype
        self.data = data if isinstance(data, str) else json.dumps(data)


class _FakeWS:
    def __init__(self, incoming: list[_FakeWSMsg]):
        self._incoming = list(incoming)
        self.sent: list[dict] = []
        self.closed = False

    async def send_json(self, obj: dict):
        self.sent.append(obj)

    async def receive(self, timeout=None):
        if not self._incoming:
            raise asyncio.TimeoutError()
        return self._incoming.pop(0)

    async def close(self):
        self.closed = True


class _FakeSession:
    def __init__(self, handlers, ws_factory=None):
        self._handlers = handlers
        self._ws_factory = ws_factory
        self.calls: list[tuple] = []
        self.closed = False

    def get(self, url, **kwargs):
        return self.request("GET", url, **kwargs)

    def post(self, url, **kwargs):
        return self.request("POST", url, **kwargs)

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        # Validate kwargs against real aiohttp signature & ensure redirects disabled
        import inspect
        valid = set(inspect.signature(aiohttp.ClientSession._request).parameters) - {"self"}
        unknown = set(kwargs) - valid
        assert not unknown, f"Invalid aiohttp request kwargs: {unknown}"
        assert kwargs.get("allow_redirects") is False, f"allow_redirects not False on {method} {url}"
        fn = self._handlers[(method, url)]
        return fn(kwargs) if callable(fn) else fn

    async def ws_connect(self, url, **kwargs):
        import inspect
        valid = set(inspect.signature(aiohttp.ClientSession._ws_connect).parameters) - {"self"}
        unknown = set(kwargs) - valid
        assert not unknown, f"Invalid aiohttp ws_connect kwargs: {unknown}"
        self.calls.append(("WS", url, kwargs))
        return self._ws_factory(url, kwargs)

    async def close(self):
        self.closed = True


class _FakeEntry:
    def __init__(self, entry_id="entry_1"):
        self.entry_id = entry_id
        self.reauth_started = 0

    def async_start_reauth(self, hass):
        self.reauth_started += 1


class _FakeHass:
    def __init__(self):
        self.reloads: list[str] = []
        self.config_entries = types.SimpleNamespace(
            async_schedule_reload=lambda eid: self.reloads.append(eid)
        )


def _make_coord(client, initial_state=None):
    hass = _FakeHass()
    entry = _FakeEntry()
    c = coord_mod.AgroMagicCoordinator(hass, entry, client, scan_interval=60)
    if initial_state is not None:
        c.data = {initial_state.device_id: initial_state}
    return c, hass, entry


class TestMetadataAndCompliance(unittest.TestCase):
    def test_all_python_files_compile(self):
        py_files = sorted(COMP.glob("*.py"))
        self.assertGreaterEqual(len(py_files), 10)
        for fp in py_files:
            py_compile.compile(str(fp), doraise=True)

    def test_manifest_hassfest_compliance(self):
        m = json.loads((COMP / "manifest.json").read_text())
        keys = list(m.keys())
        self.assertEqual(keys[:2], ["domain", "name"])
        self.assertEqual(keys[2:], sorted(keys[2:]))
        self.assertEqual(m["domain"], "agromagic")
        self.assertEqual(m["version"], const.VERSION)
        self.assertEqual(m["codeowners"], ["@agrafi"])
        self.assertEqual(m["categories"], ["garden_plants", "water.meters_leak_detection"])
        self.assertEqual(m["connectivity"], ["cloud"])
        self.assertEqual(m["after_dependencies"], ["frontend", "http"])
        self.assertTrue(m["config_flow"])
        self.assertIn("documentation", m)
        self.assertIn("issue_tracker", m)

    def test_brand_icons_and_blueprints_and_translation_keys(self):
        # Verify brand icons exist and have exact HA Marketplace dimensions
        import struct
        for fname, expected in [("icon.png", (256, 256)), ("icon@2x.png", (512, 512))]:
            raw = (COMP / "brand" / fname).read_bytes()
            self.assertEqual(raw[:8], b"\x89PNG\r\n\x1a\n")
            w, h = struct.unpack(">II", raw[16:24])
            self.assertEqual((w, h), expected, f"Bad dimensions for {fname}")
            # Color type 6 = RGBA (transparent background support)
            self.assertEqual(raw[25], 6)

        # Verify every entity _attr_translation_key exists in strings.json & translations/en.json
        tr = json.loads((COMP / "translations" / "en.json").read_text())
        ent_tr = tr.get("entity", {})
        for domain, mod in [
            ("binary_sensor", bs_mod),
            ("button", button_mod),
            ("number", number_mod),
            ("sensor", sensor_mod),
            ("switch", switch_mod),
        ]:
            found = set()
            for obj in vars(mod).values():
                if isinstance(obj, type) and hasattr(obj, "_attr_translation_key"):
                    tk = obj._attr_translation_key
                    self.assertIn(tk, ent_tr.get(domain, {}), f"Missing translation {domain}.{tk}")
                    found.add(tk)
            self.assertEqual(found, set(ent_tr.get(domain, {}).keys()), f"Extra translations in {domain}")

        # Verify automation blueprints are valid YAML with HA !input tags
        class _BPLoader(yaml.SafeLoader):
            pass
        _BPLoader.add_constructor("!input", lambda loader, node: f"!input:{loader.construct_scalar(node)}")
        bps = sorted((ROOT / "blueprints" / "automation" / "agromagic").glob("*.yaml"))
        self.assertEqual(len(bps), 2)
        for bp in bps:
            doc = yaml.load(bp.read_text(), Loader=_BPLoader)
            self.assertEqual(doc["blueprint"]["domain"], "automation")
            self.assertIn("source_url", doc["blueprint"])
            self.assertIn("triggers", doc)
            self.assertIn("actions", doc)

    def test_frontend_module_registration_and_idempotency(self):
        async def run():
            fe_mod = MODS["frontend"]
            registered_paths = []
            extra_urls = []

            http_m = types.ModuleType("homeassistant.components.http")
            http_m.StaticPathConfig = lambda url, path, cache_headers=False: (url, path, cache_headers)
            sys.modules["homeassistant.components.http"] = http_m
            fr_m = types.ModuleType("homeassistant.components.frontend")
            fr_m.add_extra_js_url = lambda hass, url: extra_urls.append(url)
            sys.modules["homeassistant.components.frontend"] = fr_m

            async def _reg(configs):
                registered_paths.extend(configs)

            async def _exec(fn, *a):
                return fn(*a)

            hass = types.SimpleNamespace(
                data={},
                http=types.SimpleNamespace(async_register_static_paths=_reg),
                config=types.SimpleNamespace(components={"http", "frontend"}),
                async_add_executor_job=_exec,
            )
            self.assertTrue(await fe_mod.async_register_frontend(hass))
            # Second call is idempotent
            self.assertTrue(await fe_mod.async_register_frontend(hass))
            self.assertEqual(len(registered_paths), 1)
            self.assertEqual(registered_paths[0][0], "/agromagic/agromagic-dashboard.js")
            self.assertTrue(registered_paths[0][1].endswith("frontend/agromagic-dashboard.js"))
            self.assertEqual(extra_urls, [f"/agromagic/agromagic-dashboard.js?v={const.VERSION}"])

            # Gracefully skips when frontend missing
            headless = types.SimpleNamespace(data={}, http=None, config=types.SimpleNamespace(components=set()))
            self.assertFalse(await fe_mod.async_register_frontend(headless))

        asyncio.run(run())

    def test_hacs_json_present_and_valid(self):
        hj = json.loads((ROOT / "hacs.json").read_text())
        self.assertTrue(hj.get("name"))

    def test_translations_match_strings_and_require_https(self):
        s = json.loads((COMP / "strings.json").read_text())
        en = json.loads((COMP / "translations" / "en.json").read_text())
        self.assertEqual(s, en)
        self.assertIn("https://", s["config"]["error"]["invalid_url"])
        self.assertNotIn("or http://", s["config"]["error"]["invalid_url"])

    def test_services_yaml_hassfest_valid_no_response_key(self):
        # Hassfest rejects `response:` in services.yaml (Core reads SupportsResponse.OPTIONAL from code)
        sy = yaml.safe_load((COMP / "services.yaml").read_text())
        self.assertIn("open_valve", sy)
        self.assertIn("send_command", sy)
        self.assertNotIn("response", sy["send_command"])
        self.assertNotIn("response", sy["open_valve"])
        self.assertIn("SupportsResponse.OPTIONAL", (COMP / "__init__.py").read_text())


class TestSecurityAndValidation(unittest.TestCase):
    def test_normalize_base_url_accepts_valid_https(self):
        self.assertEqual(
            api.normalize_base_url("HTTPS://CLM04.Cellomatics.com/"),
            "https://clm04.cellomatics.com",
        )
        self.assertEqual(
            api.normalize_base_url("https://clm04.cellomatics.com:443"),
            "https://clm04.cellomatics.com",
        )
        self.assertEqual(
            api.normalize_base_url("https://clm04.cellomatics.com:8443"),
            "https://clm04.cellomatics.com:8443",
        )

    def test_normalize_base_url_blocks_http_ssrf_and_malformed(self):
        bad_urls = [
            "",
            None,
            "http://clm04.cellomatics.com",
            "ftp://clm04.cellomatics.com",
            "file:///etc/passwd",
            "https://",
            "https://user:pass@clm04.cellomatics.com",
            "https://clm04.cellomatics.com/extra/path",
            "https://clm04.cellomatics.com?a=1",
            "https://clm04.cellomatics.com#frag",
            "https://localhost",
            "https://foo.local",
            "https://supervisor.internal",
            "https://127.0.0.1",
            "https://172.30.32.2",
            "https://169.254.169.254",
            "https://192.168.1.1",
            "https://10.0.0.1",
            "https://100.64.0.1",  # CGNAT / Tailscale (not is_global)
            "https://198.18.0.1",  # RFC 2544 benchmark (not is_global)
            "https://[::1]",
            "https://clm04.cellomatics.com\r\nX-Inject: 1",
        ]
        for u in bad_urls:
            with self.subTest(url=u):
                with self.assertRaises(api.AgroMagicInvalidUrlError):
                    api.normalize_base_url(u)

    def test_validate_raw_command(self):
        self.assertEqual(init_mod.validate_raw_command("  valves;!status;!flow;! "), "valves;!status;!flow;!")
        for bad in ["", "   ", "MON1,5\r\nSET ALE 0", "flow\x00;!", "x" * 201, "שלום", "a\x1bb"]:
            with self.subTest(bad=repr(bad)):
                with self.assertRaises(HomeAssistantError):
                    init_mod.validate_raw_command(bad)

    def test_redact_token_handles_percent_encoded_chars(self):
        tok = "hdr.a+b/c==:sig"
        from urllib.parse import quote
        enc = quote(tok, safe="")
        msg = f"handshake failed wss://clm04.cellomatics.com/ws?token={enc} raw={tok}"
        red = api.redact_token(msg, tok)
        self.assertNotIn(tok, red)
        self.assertNotIn(enc, red)
        self.assertIn("token=<REDACTED>", red)

    def test_diagnostics_redacts_all_pii_and_unknown_params(self):
        dev = dict(
            SAMPLE_DEVICE,
            notes="0000000001 SecretSurname",
            params=SAMPLE_DEVICE["params"] + [
                {"key": "WIFI_PASS", "value": "hunter2"},
                {"key": "SMS_PHONE", "value": "+972500000000"},
            ],
        )
        alerts = [
            {
                "record_id": 7,
                "device_id": "0000000001",
                "device_name": "0000000001 SecretSurname",
                "payload": "NOT_CONNECTED_ALERT_0000000001",
                "datetime": "2026-12-17T00:00:00Z",
                "users": "alice,bob",
            }
        ]
        st = api.build_device_state(dev, alerts=alerts, total_alerts=1)
        out = json.dumps(diag_mod.sanitize_device_for_diagnostics(st))
        for secret in ("0000000001", "SecretSurname", "020000000001", "hunter2", "972500000000", "alice"):
            self.assertNotIn(secret, out)
        # Safe params preserved
        self.assertIn("WIFI AC4", out)
        self.assertIn('"PMU": "100"', out)


class TestParsersAndState(unittest.TestCase):
    def test_mqtt_reply_uses_last_match_no_crossline_and_error_detect(self):
        # Unsolicited stale VALVES followed by real updated VALVES + decimal FLOW + space param
        raw = (
            "VALVES:0000 , 1111\rNO TASK\r$CTR:0,FLOW:0$\r"
            "VALVES:1001 , 1111\rMAN#1 00:10\r$CTR:12.5,FLOW:340.5$\rENA 1\rPMU:85\rOK\r"
        )
        p = api.parse_mqtt_reply(raw)
        self.assertTrue(p["ok"])
        self.assertFalse(p["error"])
        self.assertTrue(p["valve_states"][1])
        self.assertTrue(p["valve_states"][4])
        self.assertEqual(p["counter_raw"], 12.5)
        self.assertEqual(p["flow_raw"], 340.5)
        self.assertEqual(p["active_task"], "MAN#1 00:10")
        self.assertEqual(p["params"], {"ENA": "1", "PMU": "85"})

        # Cross-line guard: newline after single-group VALVES must NOT consume plan line '1,1,0600'
        p2 = api.parse_mqtt_reply("VALVES:0100\r1,1,0600,25,127,15,0,2\r")
        self.assertEqual(p2["valve_states"], {1: False, 2: True, 3: False, 4: False})
        self.assertEqual(p2["valve_enabled"], {})

        # Firmware error detection
        self.assertTrue(api.parse_mqtt_reply("SET ENA 0\rERR\r")["error"])
        self.assertTrue(api.parse_mqtt_reply("INVALID COMMAND\r")["error"])

    def test_join_mqtt_chunks_reassembles_split_tokens(self):
        joined = api._join_mqtt_chunks(["VALVES:10", "01 , 1111\rFL", "OW:90\rOK\r"])
        p = api.parse_mqtt_reply(joined)
        self.assertEqual(p["valves_normalized"], "1001 , 1111")
        self.assertEqual(p["flow_raw"], 90.0)
        self.assertTrue(p["ok"])
        # Separates un-delimited fresh records
        joined2 = api._join_mqtt_chunks(["VALVES:0000 , 1111", "OK"])
        self.assertTrue(api.parse_mqtt_reply(joined2)["ok"])

    def test_valves_status_rejects_dates_and_handles_masked_10bit(self):
        self.assertEqual(api.parse_valves_status("ERR 2026-12-17"), ({}, {}, "", False))
        raw = {
            "device_id": "0000000002",
            "flags": "DC CWM WIFI 020000AC0002",  # 'AC' inside MAC must NOT misclassify as AC!
            "vcount": "0",
            "status": "CONNECTED",
            "valves_status": "10--00---- , 11--10----",
            "params": [{"key": "ENA", "value": 0}, {"key": "MAS", "value": 0}],  # int 0!
        }
        st = api.build_device_state(raw)
        self.assertEqual(st.model, "AgroMagic DC6")
        self.assertEqual(st.vcount, 6)
        self.assertEqual(st.zone_indices, [1, 2, 5, 6])
        self.assertEqual(st.ena, 0)
        self.assertFalse(st.plans_not_disabled)
        self.assertIsNone(st.pause_days_remaining)
        self.assertIsNone(st.water_flow)  # never fake 0.0!

    def test_signal_picks_newer_timestamp_and_alerts_sorted(self):
        now = datetime.now(timezone.utc)
        t_old = (now - timedelta(hours=5)).isoformat()
        t_new = (now - timedelta(minutes=10)).isoformat()
        alerts_unsorted = [
            {"record_id": 1, "payload": "NOT_CONNECTED_ALERT", "datetime": t_old},
            {"record_id": 2, "payload": "HF_ALERT_ZONE1", "datetime": t_new},
        ]
        st = api.build_device_state(
            SAMPLE_DEVICE,
            signals={"0000000001": (91, "2026-12-17T12:00:00.000Z")},
            alerts=alerts_unsorted,
            total_alerts=2,
        )
        self.assertEqual(st.signal_percent, 91)
        self.assertEqual(st.latest_alert["record_id"], 2)
        self.assertTrue(st.flow_alert_active)

        # Clearing all alerts resets total_alerts to 0 (not sticky!)
        st_cleared = api.build_device_state(SAMPLE_DEVICE, previous=st, alerts=[], total_alerts=0)
        self.assertEqual(st_cleared.total_alerts, 0)
        self.assertFalse(st_cleared.flow_alert_active)

    def test_report_error_vs_empty_and_use_cubic_meters(self):
        st1 = api.build_device_state(
            SAMPLE_DEVICE,
            reports_today_map={"0000000001": {"totalVolume": 12.5, "totalDuration": 20, "totalEvents": 2, "useCubicMeters": True}},
            reports_30d_map={"0000000001": {"totalVolume": 100, "totalDuration": 200, "totalEvents": 20, "useCubicMeters": True}},
        )
        self.assertTrue(st1.use_cubic_meters)
        self.assertEqual(st1.volume_today, 12.5)
        # Transient error (None) retains cached value
        st2 = api.build_device_state(SAMPLE_DEVICE, previous=st1, reports_today_map=None, reports_30d_map=None)
        self.assertEqual(st2.volume_today, 12.5)
        # Valid HTTP 200 empty dict ({}) resets to 0.0 (no sticky yesterday!)
        st3 = api.build_device_state(SAMPLE_DEVICE, previous=st1, reports_today_map={}, reports_30d_map={})
        self.assertEqual(st3.volume_today, 0.0)


class TestAsyncClientAuthAndWS(unittest.TestCase):
    def test_auth_error_classification_and_concurrent_401_dedup(self):
        async def run():
            # BLOCK_MODE_ACTIVE is AgroMagicConnectionError, NOT AgroMagicAuthError!
            self.assertTrue(issubclass(api.AgroMagicBlockModeError, api.AgroMagicConnectionError))
            self.assertFalse(issubclass(api.AgroMagicBlockModeError, api.AgroMagicAuthError))

            # HTTP 503 on credentials POST -> AgroMagicConnectionError (not AuthError)
            sess503 = _FakeSession(
                {
                    ("GET", "https://clm04.cellomatics.com/api/auth/csrf"): _FakeResp(200, {"csrfToken": "c"}),
                    ("POST", "https://clm04.cellomatics.com/api/auth/callback/credentials"): _FakeResp(503, "down"),
                }
            )
            with self.assertRaises(api.AgroMagicConnectionError):
                await api.AgroMagicApiClient(sess503, "u", "p").async_login()

            # HTML 200 WAF page -> AgroMagicConnectionError (never uncaught JSONDecodeError)
            sess_html = _FakeSession(
                {
                    ("GET", "https://clm04.cellomatics.com/api/auth/csrf"): _FakeResp(200, "<html>waf</html>"),
                }
            )
            with self.assertRaises(api.AgroMagicConnectionError):
                await api.AgroMagicApiClient(sess_html, "u", "p").async_login()

            # 403 does NOT trigger reauth or clear _authenticated; 204 returns None; concurrent 401 -> 1 refresh
            logins = {"n": 0}
            dev_calls = {"n": 0}
            exp = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()

            def csrf_h(_):
                logins["n"] += 1
                return _FakeResp(200, {"csrfToken": f"c{logins['n']}"})

            def dev_h(_):
                dev_calls["n"] += 1
                if dev_calls["n"] <= 2:
                    return _FakeResp(401, {"error": "expired"})
                return _FakeResp(200, {"devices": [SAMPLE_DEVICE]})

            sess = _FakeSession(
                {
                    ("GET", "https://clm04.cellomatics.com/api/auth/csrf"): csrf_h,
                    ("POST", "https://clm04.cellomatics.com/api/auth/callback/credentials"): _FakeResp(200, {"url": "https://clm04.cellomatics.com/"}),
                    ("GET", "https://clm04.cellomatics.com/api/auth/session"): _FakeResp(200, {"user": {"id": "1", "name": "u", "role": "user"}, "expires": exp}),
                    ("GET", "https://clm04.cellomatics.com/api/devices"): dev_h,
                    ("GET", "https://clm04.cellomatics.com/api/forbidden"): _FakeResp(403, {"error": "no"}),
                    ("PATCH", "https://clm04.cellomatics.com/api/devices/0000000001"): _FakeResp(204, ""),
                    ("GET", "https://clm04.cellomatics.com/api/redir"): _FakeResp(302, "", {"Location": "https://evil.example/"}),
                }
            )
            cl = api.AgroMagicApiClient(sess, "u", "p")
            await cl.async_login()
            self.assertEqual(logins["n"], 1)
            # Two concurrent 401s share ONE refresh
            r1, r2 = await asyncio.gather(cl.async_get_devices(), cl.async_get_devices())
            self.assertEqual(len(r1), 1)
            self.assertEqual(len(r2), 1)
            self.assertEqual(logins["n"], 2)
            # 403 -> ReadOnlyError, still authenticated
            with self.assertRaises(api.AgroMagicReadOnlyError):
                await cl._request_json("GET", "/api/forbidden")
            self.assertTrue(cl._authenticated)
            # 204 PATCH succeeds
            self.assertIsNone(await cl._request_json("PATCH", "/api/devices/0000000001", json_body={}))
            # Unexpected redirect rejected
            with self.assertRaises(api.AgroMagicConnectionError):
                await cl._request_json("GET", "/api/redir")

        asyncio.run(run())

    def test_ws_strict_device_filter_and_encoded_token_redaction(self):
        async def run():
            exp = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
            tok = "eyJ.a+b/c==:secret"
            # Frames with empty deviceId & missing topic OR foreign topic MUST be ignored!
            ws = _FakeWS(
                [
                    _FakeWSMsg(aiohttp.WSMsgType.TEXT, "null"),
                    _FakeWSMsg(aiohttp.WSMsgType.TEXT, {"type": "error", "deviceId": "9999999999", "code": "watch_only_blocked"}),
                    _FakeWSMsg(aiohttp.WSMsgType.TEXT, {"type": "mqtt", "message": "VALVES:1111 , 1111\rFLOW:999$"}),
                    _FakeWSMsg(aiohttp.WSMsgType.TEXT, {"type": "mqtt", "topic": "9999999999/OUTGOING", "message": "VALVES:1111 , 1111\rFLOW:999$"}),
                    _FakeWSMsg(aiohttp.WSMsgType.TEXT, {"type": "mqtt", "deviceId": "0000000001", "topic": "0000000001/INCOMING", "message": "VALVES:1111 , 1111"}),
                    _FakeWSMsg(aiohttp.WSMsgType.TEXT, {"type": "mqtt", "topic": "0000000001/OUTGOING", "message": "VALVES:00"}),
                    _FakeWSMsg(aiohttp.WSMsgType.TEXT, {"type": "mqtt", "deviceId": "0000000001", "topic": "0000000001/OUTGOING", "message": "00 , 1111\rOK\rNO TASK\r$CTR:5,FLOW:0$\r"}),
                ]
            )
            sess = _FakeSession(
                {
                    ("GET", "https://clm04.cellomatics.com/api/auth/csrf"): _FakeResp(200, {"csrfToken": "c"}),
                    ("POST", "https://clm04.cellomatics.com/api/auth/callback/credentials"): _FakeResp(200, {"url": "https://clm04.cellomatics.com/"}),
                    ("GET", "https://clm04.cellomatics.com/api/auth/session"): _FakeResp(200, {"user": {"id": "1", "name": "u", "role": "user"}, "expires": exp}),
                    ("GET", "https://clm04.cellomatics.com/api/auth/token"): _FakeResp(200, {"token": tok}),
                },
                ws_factory=lambda u, kw: ws,
            )
            cl = api.AgroMagicApiClient(sess, "u", "p")
            rep = await cl.async_send_command("0000000001", "valves;!status;!flow;!", timeout=3.0)
            self.assertEqual(rep["valves_normalized"], "0000 , 1111")
            self.assertEqual(rep["flow_raw"], 0.0)
            self.assertTrue(ws.closed)
            self.assertEqual(ws.sent[-1], {"type": "mqtt_disconnect", "deviceId": "0000000001"})

            # Percent-encoded token redacted on WS error
            sess._ws_factory = lambda u, kw: (_ for _ in ()).throw(aiohttp.ClientError(f"fail {u}"))
            with self.assertRaises(api.AgroMagicConnectionError) as ctx:
                await cl.async_send_command("0000000001", "flow;!", timeout=2.0)
            self.assertNotIn("secret", str(ctx.exception))
            self.assertIn("<REDACTED>", str(ctx.exception))

        asyncio.run(run())


class _StubClient:
    base_url = "https://clm04.cellomatics.com"
    user_info = {"role": "user"}

    def __init__(self, reply_fn, fresh_device=None):
        self._reply_fn = reply_fn
        self._fresh_device = fresh_device or SAMPLE_DEVICE
        self.commands: list[tuple[str, str]] = []
        self.patches: list[tuple[str, dict]] = []

    async def async_send_command(self, did, payload, **kw):
        self.commands.append((did, payload))
        return await self._reply_fn(did, payload)

    async def async_get_device(self, did):
        return self._fresh_device

    async def async_patch_device(self, did, body):
        self.patches.append((did, body))


class TestCoordinatorAndEntitySafety(unittest.TestCase):
    def test_open_valve_blocks_master_and_invalid_and_clamps_duration(self):
        async def run():
            st = api.build_device_state(SAMPLE_DEVICE)
            cl = _StubClient(lambda d, p: asyncio.sleep(0, result=api.parse_mqtt_reply("VALVES:1001 , 1111\rOK\r$CTR:0,FLOW:100$")))
            c, _, _ = _make_coord(cl, st)

            # Master valve (4) rejected!
            with self.assertRaises(HomeAssistantError):
                await c.async_open_valve("0000000001", 4, 10)
            # Out-of-range valve rejected!
            with self.assertRaises(HomeAssistantError):
                await c.async_open_valve("0000000001", 15, 10)
            # Duration > 180 clamped to 180!
            await c.async_open_valve("0000000001", 1, 9999)
            self.assertEqual(cl.commands[-1][1], "MON1,180;!valves;!status;!flow;!")
            # Original st object not mutated in place; tightening 60s -> 15s re-arms poll timer once
            self.assertFalse(st.valve_states[1])
            self.assertTrue(c.data["0000000001"].valve_states[1])
            self.assertEqual(c.update_interval, timedelta(seconds=const.ACTIVE_SCAN_INTERVAL))
            self.assertEqual(c.set_updated_data_calls, 1)
            self.assertEqual(c.listener_updates, 1)
            # Subsequent write while already active must NOT postpone poll timer via async_set_updated_data
            await c.async_open_valve("0000000001", 2, 5)
            self.assertEqual(c.set_updated_data_calls, 1)
            await c.async_cancel_background_tasks()

        asyncio.run(run())

    def test_active_task_formatting_post_open_refresh_and_session_ownership(self):
        async def run():
            st = api.build_device_state(SAMPLE_DEVICE)
            self.assertEqual(api.format_active_task("NO TASK", st), "Idle")
            self.assertEqual(api.format_active_task("NO TASK;", st), "Idle")
            self.assertEqual(api.format_active_task(";;;", st), "Idle")
            self.assertEqual(api.format_active_task("MAN#1:2,0;", st), "Manual: Zone 1 (2 min)")
            self.assertEqual(api.format_active_task("MAN#1:2,0;NO TASK", st), "Manual: Zone 1 (2 min)")
            # Schedules omit hardcoded 'min' since CWM plans may be L/m³ or min
            self.assertEqual(
                api.format_active_task("PLAN#2:30,5;", st), "Scheduled: Zone 2 (30)"
            )
            self.assertEqual(
                api.format_active_task("MAN#1:2,0;MAN#3:5,0;", st),
                "Manual: Zone 1 (2 min), Manual: Zone 3 (5 min)",
            )
            self.assertEqual(api.format_active_task("CUSTOM_STATUS", st), "CUSTOM_STATUS")
            # _join_mqtt_chunks separates fused MAN# line
            self.assertEqual(
                api.parse_mqtt_reply(api._join_mqtt_chunks(["VALVES:1001,1111", "MAN#1:5,0;"]))["active_task"],
                "MAN#1:5,0;",
            )

            # Sensor exposes friendly state + raw_task + structured attributes
            st.active_task = "MAN#1:2,0;"
            c0, _, _ = _make_coord(_StubClient(None), st)
            ts = sensor_mod.AgroMagicActiveTaskSensor(c0, "0000000001")
            self.assertEqual(ts.native_value, "Manual: Zone 1 (2 min)")
            self.assertEqual(ts.extra_state_attributes["raw_task"], "MAN#1:2,0;")
            self.assertEqual(ts.extra_state_attributes["remaining_minutes"], 2)
            self.assertEqual(ts.extra_state_attributes["valve_index"], 1)
            # Schedule switch exposes valve_index for frontend strategy pairing
            ssw = switch_mod.AgroMagicValveScheduleSwitch(c0, "0000000001", 2)
            self.assertEqual(ssw.extra_state_attributes, {"valve_index": 2})

            # Post-open delayed refresh catches delayed Master Valve (1000 -> 1001) & PATCHes DB
            step = {"n": 0}
            async def reply(did, payload):
                step["n"] += 1
                if step["n"] == 1:
                    return api.parse_mqtt_reply("VALVES:1000 , 1111\rOK\rMAN#1:2,0;\r$CTR:0,FLOW:0$")
                if payload.startswith("valves;"):
                    return api.parse_mqtt_reply("VALVES:1001 , 1111\rOK\rMAN#1:2,0;\r$CTR:1,FLOW:120$")
                return api.parse_mqtt_reply("VALVES:0000 , 1111\rOK\rNO TASK\r$CTR:1,FLOW:0$")

            cl = _StubClient(reply)
            c, _, _ = _make_coord(cl, api.build_device_state(SAMPLE_DEVICE))
            c._post_open_delay = 0.02
            await c.async_open_valve("0000000001", 1, 2)
            self.assertFalse(c.data["0000000001"].valve_states[4])
            await asyncio.sleep(0.08)
            self.assertTrue(c.data["0000000001"].valve_states[4])
            self.assertEqual(c.data["0000000001"].water_flow, 120.0)
            self.assertEqual(c.update_interval, timedelta(seconds=15))
            # Closing returns poll interval back to idle 60s
            await c.async_close_valve("0000000001", 1)
            self.assertEqual(c.update_interval, timedelta(seconds=60))
            await c.async_cancel_background_tasks()

            # HA-managed session (owns_session=False) clears cookies & NEVER calls session.close()
            cleared = {"n": 0}
            fake_s = _FakeSession({})
            fake_s.cookie_jar = types.SimpleNamespace(clear=lambda: cleared.__setitem__("n", cleared["n"] + 1))
            cli_ha = api.AgroMagicApiClient(fake_s, "u", "p", owns_session=False)
            await cli_ha.async_close()
            self.assertEqual(cleared["n"], 1)
            self.assertFalse(fake_s.closed)

            cli_own = api.AgroMagicApiClient(fake_s, "u", "p", owns_session=True)
            await cli_own.async_close()
            self.assertTrue(fake_s.closed)

        asyncio.run(run())

    def test_stop_all_closes_every_zone_even_when_offline_and_closes_stuck_master(self):
        async def run():
            offline_dev = dict(SAMPLE_DEVICE, status="DISCONNECTED", valves_status='"1001 , 1111"')
            st = api.build_device_state(offline_dev)
            calls = {"n": 0}

            async def reply(did, payload):
                calls["n"] += 1
                if calls["n"] == 1:
                    # Simulate master valve (4) still open after closing 1,2,3
                    return api.parse_mqtt_reply("VALVES:0001 , 1111\rOK\r$CTR:0,FLOW:0$")
                return api.parse_mqtt_reply("VALVES:0000 , 1111\rOK\r$CTR:0,FLOW:0$")

            cl = _StubClient(reply)
            c, _, _ = _make_coord(cl, st)
            await c.async_stop_all_valves("0000000001")
            # Must send MOFF for ALL zones (1, 2, 3), not just cached open zone 1!
            self.assertEqual(cl.commands[0][1], "MOFF1;!MOFF2;!MOFF3;!valves;!status;!flow;!")
            # Must also close stuck master valve 4!
            self.assertEqual(cl.commands[1][1], "MOFF4;!valves;!status;!flow;!")
            # Stop All button remains available offline
            btn = button_mod.AgroMagicStopAllButton(c, "0000000001")
            self.assertTrue(btn.available)

            # C-2: 12-zone + master (vcount=13): chunk 1 fails -> chunk 2 AND master STILL run!
            dev13 = dict(
                SAMPLE_DEVICE,
                vcount="13",
                valves_status='"' + "1" * 13 + " , " + "1" * 13 + '"',
                valves_details={str(i): f"Z{i}" for i in range(1, 14)},
            )
            st13 = api.build_device_state(dev13)
            seen = []
            async def fail_first_chunk(did, payload):
                seen.append(payload)
                if len(seen) == 1:
                    raise api.AgroMagicConnectionError("chunk1 timeout")
                return api.parse_mqtt_reply("VALVES:" + "0" * 13 + " , " + "1" * 13 + "\rOK\r$CTR:0,FLOW:0$")
            c13, _, _ = _make_coord(_StubClient(fail_first_chunk), st13)
            with self.assertRaises(HomeAssistantError):
                await c13.async_stop_all_valves("0000000001")
            self.assertEqual(len(seen), 3)  # chunk1 (1..8), chunk2 (9..12), AND master (13)!
            self.assertIn("MOFF9;!", seen[1])
            self.assertIn("MOFF13;!", seen[2])

        asyncio.run(run())

    def test_round2_fixes_flow_alert_throttle_patch_auth_and_log_redact(self):
        async def run():
            # H-5: Active 24h flow alert pushed off 50-item page MUST survive throttled polls (alerts=None)
            now = datetime.now(timezone.utc)
            flow_al = {"record_id": 1, "payload": "HIGH_FLOW_ALERT", "datetime": (now - timedelta(hours=1)).isoformat()}
            non_flow_50 = [
                {"record_id": 100 + i, "payload": "INFO_SYNC", "datetime": (now - timedelta(minutes=i)).isoformat()}
                for i in range(const.ALERTS_FETCH_LIMIT)
            ]
            st_a = api.build_device_state(SAMPLE_DEVICE, alerts=[flow_al], total_alerts=1)
            self.assertTrue(st_a.flow_alert_active)
            st_b = api.build_device_state(SAMPLE_DEVICE, previous=st_a, alerts=non_flow_50, total_alerts=51)
            self.assertTrue(st_b.flow_alert_active)
            # Throttled poll passes alerts=None — MUST remain active!
            st_c = api.build_device_state(SAMPLE_DEVICE, previous=st_b, alerts=None, total_alerts=None)
            self.assertTrue(st_c.flow_alert_active)
            self.assertEqual(st_c.latest_flow_alert["record_id"], 1)

            # M-4: Auth error on optional DB PATCH still publishes verified valve state & triggers reauth
            class _PatchAuthClient(_StubClient):
                async def async_patch_device(self, did, body):
                    raise api.AgroMagicAuthError("expired after ws")
            cl = _PatchAuthClient(
                lambda d, p: asyncio.sleep(0, result=api.parse_mqtt_reply("VALVES:1001 , 1111\rOK\r$CTR:0,FLOW:0$"))
            )
            c, _, entry = _make_coord(cl, api.build_device_state(SAMPLE_DEVICE))
            c._post_open_delay = 0
            await c.async_open_valve("0000000001", 1, 5)
            self.assertTrue(c.data["0000000001"].valve_states[1])  # published!
            self.assertEqual(entry.reauth_started, 1)  # reauth triggered!

            # L-4: Sensitive raw command values masked in audit log helper
            self.assertEqual(
                init_mod._redact_command_for_log("SET WIFI_PASS secret123;!get ena;!"),
                "SET WIFI_PASS <REDACTED>;!get ena;!",
            )
            self.assertEqual(
                init_mod._redact_command_for_log("SET PASS=hunter2;!"),
                "SET PASS=<REDACTED>;!",
            )

            # H-3: Verify aiohttp ClientSession.detach() works cleanly without closing connector
            real_s = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar())
            conn = real_s.connector
            real_s.cookie_jar.clear()
            real_s.detach()
            self.assertTrue(real_s.closed)
            self.assertFalse(conn.closed)
            await conn.close()

        asyncio.run(run())

    def test_set_ena_rejects_unconfirmed_ok_and_merges_fresh_params_without_dups(self):
        async def run():
            st = api.build_device_state(SAMPLE_DEVICE)
            # Case 1: bare unrelated OK without ENA echo -> MUST RAISE & NOT PATCH!
            cl_bad = _StubClient(lambda d, p: asyncio.sleep(0, result=api.parse_mqtt_reply("OK\r")))
            c_bad, _, _ = _make_coord(cl_bad, st)
            with self.assertRaises(HomeAssistantError):
                await c_bad.async_set_ena("0000000001", 0)
            self.assertEqual(cl_bad.patches, [])
            self.assertEqual(c_bad.data["0000000001"].ena, 6)
            self.assertIn("0000000001", c_bad._force_live_poll)

            # Case 2: echoed stale ENA:6 when requesting 0 -> MUST RAISE!
            cl_mismatch = _StubClient(lambda d, p: asyncio.sleep(0, result=api.parse_mqtt_reply("ENA:6\rOK\r")))
            c_mis, _, _ = _make_coord(cl_mismatch, st)
            with self.assertRaises(HomeAssistantError):
                await c_mis.async_set_ena("0000000001", 0)
            self.assertEqual(cl_mismatch.patches, [])

            # Case 3: valid echo + fresh portal param with $ENA & concurrent PMU=120 -> merges cleanly!
            fresh = dict(SAMPLE_DEVICE, params=[{"key": "$ENA", "value": "6"}, {"key": "PMU", "value": "120"}])
            cl_ok = _StubClient(
                lambda d, p: asyncio.sleep(0, result=api.parse_mqtt_reply("OK\rENA:0\r")),
                fresh_device=fresh,
            )
            c_ok, _, _ = _make_coord(cl_ok, st)
            await c_ok.async_set_ena("0000000001", 0)
            self.assertEqual(cl_ok.commands[0][1], "SET ENA 0;!;get ena;!")
            self.assertEqual(len(cl_ok.patches), 1)
            patched_params = cl_ok.patches[0][1]["params"]
            self.assertEqual(len(patched_params), 2)  # no duplicate ENA + $ENA!
            pmap = {api.normalize_param_key(x["key"]): x["value"] for x in patched_params}
            self.assertEqual(pmap, {"ENA": "0", "PMU": "120"})

        asyncio.run(run())

    def test_rain_pause_and_plans_switch_and_sensor_unit_stability(self):
        async def run():
            # ENA=6 (paused 5 days): Plans switch is ON (not indefinitely disabled), Rain Pause=5.0, Paused=True
            st_paused = api.build_device_state(SAMPLE_DEVICE)
            cl = _StubClient(lambda d, p: asyncio.sleep(0, result=api.parse_mqtt_reply("ENA:1\r")))
            c, _, _ = _make_coord(cl, st_paused)
            sw = switch_mod.AgroMagicPlansEnabledSwitch(c, "0000000001")
            rp = number_mod.AgroMagicRainPauseNumber(c, "0000000001")
            pb = bs_mod.AgroMagicPausedBinarySensor(c, "0000000001")
            self.assertTrue(sw.is_on)
            self.assertEqual(rp.native_value, 5.0)
            self.assertTrue(pb.is_on)

            # ENA=0 (indefinitely disabled): Plans switch OFF, Rain Pause None, setting 0 raises!
            st_dis = api.build_device_state(dict(SAMPLE_DEVICE, params=[{"key": "ENA", "value": "0"}]))
            c.data = {"0000000001": st_dis}
            self.assertFalse(sw.is_on)
            self.assertIsNone(rp.native_value)
            with self.assertRaises(HomeAssistantError):
                await rp.async_set_native_value(0)
            self.assertEqual(cl.commands, [])

            # Water sensors: rolling windows have state_class=None & preserve m³ when state temporarily missing
            st_m3 = api.build_device_state(dict(SAMPLE_DEVICE, flags="AC CWM WIFI CUBE 020000000001"))
            c.data = {"0000000001": st_m3}
            s_24 = sensor_mod.AgroMagicVolumeTodaySensor(c, "0000000001")
            s_30 = sensor_mod.AgroMagicVolume30dSensor(c, "0000000001")
            s_ctr = sensor_mod.AgroMagicCounterSensor(c, "0000000001")
            self.assertIsNone(s_24._attr_state_class)
            self.assertIsNone(s_30._attr_state_class)
            self.assertIsNone(s_ctr._attr_state_class)
            self.assertEqual(s_24.native_unit_of_measurement, "m³")
            c.data = {}
            self.assertEqual(s_24.native_unit_of_measurement, "m³")  # never flips back to L!

        asyncio.run(run())

    def test_auth_error_on_command_triggers_reauth(self):
        async def run():
            st = api.build_device_state(SAMPLE_DEVICE)

            async def fail_auth(d, p):
                raise api.AgroMagicAuthError("expired")

            cl = _StubClient(fail_auth)
            c, _, entry = _make_coord(cl, st)
            with self.assertRaises(HomeAssistantError):
                await c.async_open_valve("0000000001", 1, 5)
            self.assertEqual(entry.reauth_started, 1)

        asyncio.run(run())

    def test_poll_vs_command_race_preserves_fresh_valve_and_pmu_snap(self):
        async def run():
            st = api.build_device_state(SAMPLE_DEVICE)
            gate = asyncio.Event()
            poll_entered = asyncio.Event()

            class _RaceClient(_StubClient):
                async def async_get_devices(self):
                    return [SAMPLE_DEVICE]

                async def async_get_signals(self):
                    return {}

                async def async_get_irrigation_report(self, days):
                    return {}

                async def async_get_alerts(self, did, limit=50):
                    return [], 0

                async def async_get_device(self, did):
                    if not poll_entered.is_set():
                        poll_entered.set()
                        await gate.wait()
                    return dict(SAMPLE_DEVICE, valves_status='"0000 , 1111"')

            async def reply(did, payload):
                if payload.startswith("MON1"):
                    return api.parse_mqtt_reply("VALVES:1001 , 1111\rOK\r$CTR:10,FLOW:220$")
                if payload.startswith("SET PMU"):
                    return api.parse_mqtt_reply("PMU:85\rOK\r")
                return api.parse_mqtt_reply("VALVES:0000 , 1111\rOK\r$CTR:0,FLOW:0$")

            cl = _RaceClient(reply)
            c, _, _ = _make_coord(cl, st)
            c._initial_live_fetched.add("0000000001")

            poll_task = asyncio.create_task(c._async_update_data())
            await poll_entered.wait()
            # Command opens valve 1 while REST poll is in flight
            await c.async_open_valve("0000000001", 1, 10)
            self.assertTrue(c.data["0000000001"].valve_states[1])
            # Now stale REST poll returns "0000 , 1111" — MUST preserve open valve & 220 flow!
            gate.set()
            polled = await poll_task
            self.assertTrue(polled["0000000001"].valve_states[1])
            self.assertEqual(polled["0000000001"].water_flow, 220.0)

            # PMU snaps 83 -> 85 and uses exact ;!; delimiter
            await c.async_set_pmu("0000000001", 83)
            self.assertEqual(cl.commands[-1][1], "SET PMU 85;!;get pmu;!")
            self.assertEqual(c.data["0000000001"].pmu, 85)
            await c.async_cancel_background_tasks()

        asyncio.run(run())

    def test_block_mode_produces_update_failed_not_auth_failed(self):
        async def run():
            class _MaintClient(_StubClient):
                async def async_get_devices(self):
                    raise api.AgroMagicBlockModeError("maintenance")

            c, _, _ = _make_coord(_MaintClient(None))
            with self.assertRaises(UpdateFailed):
                await c._async_update_data()

        asyncio.run(run())

    def test_dynamic_device_discovery_and_alerts_fault_isolation(self):
        async def run():
            class _PartialFailClient(_StubClient):
                async def async_get_devices(self):
                    return [SAMPLE_DEVICE]

                async def async_get_signals(self):
                    return {}

                async def async_get_irrigation_report(self, days):
                    return None  # transient report failure

                async def async_get_alerts(self, did, limit=50):
                    raise api.AgroMagicConnectionError("alerts 500")

                async def async_get_device(self, did):
                    return SAMPLE_DEVICE

            cl = _PartialFailClient(
                lambda d, p: asyncio.sleep(0, result=api.parse_mqtt_reply("VALVES:0000 , 1111\rOK\rNO TASK\r$CTR:0,FLOW:0$"))
            )
            c, _, _ = _make_coord(cl)
            res = await c._async_update_data()
            self.assertIn("0000000001", res)
            self.assertIsNone(c._last_report_fetch)  # must retry next cycle!
            self.assertIsNone(res["0000000001"].volume_today)  # not fake 0.0!
            self.assertEqual(res["0000000001"].water_flow, 0.0)  # real live WS reading

            # Verify dynamic listener adds switches when a second device appears
            added = []
            entry = types.SimpleNamespace(runtime_data=c, async_on_unload=lambda cb: None)
            c.data = {}
            await switch_mod.async_setup_entry(None, entry, added.extend)
            self.assertEqual(len(added), 0)
            c.data = res
            c.async_update_listeners()
            # 1 plans switch + 3 zone switches + 3 zone schedule switches = 7
            self.assertEqual(len(added), 7)

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
