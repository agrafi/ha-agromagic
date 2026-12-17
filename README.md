<p align="center">
  <img src="custom_components/agromagic/brand/icon.png" alt="AgroMagic (Cellomatics) icon" width="120" height="120">
</p>

<h1 align="center">AgroMagic (Cellomatics) for Home Assistant</h1>

<p align="center">
  Full monitoring, live WebSocket valve control, and a built-in zero-YAML dashboard for <strong>AgroMagic / Cellomatics IoT</strong> irrigation controllers (<code>clm04.cellomatics.com</code>).
</p>

<p align="center">
  <a href="https://github.com/agrafi/ha-agromagic/actions/workflows/validate.yaml"><img src="https://github.com/agrafi/ha-agromagic/actions/workflows/validate.yaml/badge.svg" alt="HACS Validation"></a>
  <a href="https://github.com/agrafi/ha-agromagic/actions/workflows/hassfest.yaml"><img src="https://github.com/agrafi/ha-agromagic/actions/workflows/hassfest.yaml/badge.svg" alt="Hassfest Validation"></a>
  <a href="https://github.com/agrafi/ha-agromagic/actions/workflows/tests.yaml"><img src="https://github.com/agrafi/ha-agromagic/actions/workflows/tests.yaml/badge.svg" alt="Unit Tests"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/agrafi/ha-agromagic" alt="MIT License"></a>
</p>

<p align="center">
  <a href="https://my.home-assistant.io/redirect/hacs_repository/?owner=agrafi&repository=ha-agromagic&category=integration"><img src="https://my.home-assistant.io/badges/hacs_repository.svg" alt="Open your Home Assistant instance and open a repository inside the Home Assistant Community Store."></a>
  <a href="https://my.home-assistant.io/redirect/config_flow_start/?domain=agromagic"><img src="https://my.home-assistant.io/badges/config_flow_start.svg" alt="Open your Home Assistant instance and start setting up a new integration."></a>
</p>

---

<p align="center">
  <img src="docs/dashboard-preview.png" alt="AgroMagic built-in Home Assistant Irrigation dashboard preview" width="900">
</p>

> **Disclaimer:** This is an independent, unofficial community integration for Cellomatics AgroMagic Wi-Fi/cellular controllers and is not affiliated with or endorsed by Cellomatics.

## Features

- **Username & password UI setup** — no API key required. Uses Home Assistant's managed HTTPS/WSS session with an isolated cookie jar, automatic token refresh, re-authentication flow, and reconfigure flow.
- **Zero external Python dependencies** — built directly on Home Assistant's bundled `aiohttp`.
- **Live zone valve control** — turn individual zones ON/OFF with configurable persisted `Manual Duration` (1–180 min), plus per-zone schedule enable/disable switches and lighting channel icons.
- **Irrigation safety first:**
  - Automatically detects and protects the **Master Valve** (`MAS != 0`, highest channel) as a read-only binary sensor — `open_valve` rejects master, masked, and out-of-range indices.
  - **Stop All Valves** unconditionally closes every zone (chunked), closes a stuck master valve if needed, and stays available even when cached cloud status is offline.
  - **Verified parameter writes** — `SET ENA` and `SET PMU` always read back and confirm the echoed controller value before updating Home Assistant or the portal database.
  - **Distinct pause vs. indefinite disable** — `Irrigation Plans` stays `ON` while temporarily rain-paused (`ENA >= 2`) and turns `OFF` only when indefinitely disabled (`ENA = 0`). `Rain Pause` refuses to silently re-enable an indefinitely disabled controller.
- **Adaptive live polling** — polls at your configured idle interval (default `60 s`, adjustable `30–600 s`), tightens automatically to **`15 s` while any valve is open or flowing**, and performs a **5 s post-open check** to pick up delayed master-valve engagement and initial water meter pulses.
- **Built-in Dashboard Strategies & Status Badge** — auto-loaded with zero manual resource setup and zero YAML (supports multiple controllers, arbitrary zone counts, any language, and auto-hides water meter tiles when no pulse meter is wired).
- **Water meter & alert telemetry** — live flow rate, meter counter, 24 h / 30 d rolling reports (auto-detecting `L` vs `m³`), Wi-Fi/cellular signal strength, formatted active task, scheduled plans table, and 24 h flow/leak alert sensor.
- **Privacy-friendly diagnostics** — redacts credentials, account details, serials, MAC addresses, device notes, and non-allowlisted controller parameters.

## Installation

### Home Assistant Marketplace / HACS (Recommended)

1. Click the **Open repository in HACS / Marketplace** button above — or open **Marketplace / HACS → ⋮ → Custom repositories**, enter `https://github.com/agrafi/ha-agromagic`, and choose category **Integration**.
2. Install **AgroMagic (Cellomatics)** and restart Home Assistant if prompted.
3. Click **Add Integration** above (or go to **Settings → Devices & services → Add integration → AgroMagic (Cellomatics)**) and sign in with your AgroMagic web portal (`https://clm04.cellomatics.com`) username and password.

### Manual Installation

Copy `custom_components/agromagic` into your Home Assistant `<config>/custom_components/agromagic` directory and restart Home Assistant.

## Built-in Dashboard & Status Badge

The integration automatically serves and registers its native frontend module (no manual resource setup required; reload your browser once after installing):

### 1. Full Irrigation Dashboard (1 click, zero YAML — HA 2026.5+)
Go to **Settings → Dashboards → Add dashboard → Community dashboards → AgroMagic Irrigation**.
- Automatically generates one sections view per controller with **Manual Zones**, **Stop All Valves**, **Schedule & Rain**, **Activity & Forecast** (auto-detecting your `weather.*` entity and auto-showing water meter cards only when a pulse meter reports `> 0`), and **Scheduled Plans & Diagnostics**.
- Want to tweak cards manually? Open **⋮ → Take control** anytime.

### 2. Compact Controller Section (HA 2026.11+)
Inside any sections view: **Add section → Automatic section → Community sections → AgroMagic Controller** (includes a visual controller picker and optional title / heading tap path).

### 3. Irrigation Tab Inside an Existing Dashboard (View Strategy)
Add a new view in YAML mode with:

```yaml
strategy:
  type: custom:agromagic
  # Optional:
  # device_id: "<your-ha-device-id>"
  # weather_entity: weather.home
```

### 4. Dynamic Status Badge (`custom:agromagic-status-badge`)
Add a badge on your Home view via the badge picker (**AgroMagic Status**) — displays one color-coded pill covering Alert (red), Offline (red), Watering (blue, live flow or active task), Rain Pause `N d` (amber), Disabled (grey), and Enabled (green):

```yaml
type: custom:agromagic-status-badge
name: Irrigation
navigation_path: /irrigation # optional relative path on tap
```

## Entities Created

| Platform | Entity | Category | Description |
|---|---|---|---|
| **Switch** | Zone 1..N | Primary | Manual ON/OFF using `Manual Duration` (lighting channels detected automatically) |
| **Switch** | Irrigation plans | Primary | `OFF` only when indefinitely disabled (`ENA=0`); `ON` when enabled or paused (`mode` attr shows `enabled` / `paused` / `disabled`) |
| **Switch** | Zone 1..N schedule | Config | Enable/disable scheduled runs for an individual zone (`cmd vse` / `cmd vre`) |
| **Button** | Stop all valves | Primary | Immediately closes all zone valves (and stuck master valve); available offline |
| **Button** | Refresh status | Diagnostic | Triggers a live MQTT `valves / status / flow / ena / pmu` query and report refresh |
| **Number** | Manual duration | Primary | Persisted default run duration (`1–180 min`) for manual zone switches |
| **Number** | Rain pause | Primary | Temporary schedule pause (`1–30 d`; `0` resumes a temporary pause only; unknown when `ENA=0`) |
| **Number** | Seasonal adjustment | Primary | Global watering multiplier `PMU` (`10–150%`, step `5%`) |
| **Binary sensor** | Irrigation active | Primary | `on` when any valve (including master) is open or water flow `> 0` |
| **Binary sensor** | Irrigation paused | Primary | `on` when scheduled plans are paused or disabled (`ENA != 1`) |
| **Binary sensor** | Master valve | Primary | Read-only state of the master valve (created when `MAS != 0`) |
| **Binary sensor** | Flow alert | Primary | `on` when a flow / leak / burst alert occurred within the last 24 hours |
| **Binary sensor** | Connectivity | Diagnostic | Cloud link state (`CONNECTED`) |
| **Sensor** | Active task | Primary | Human-readable task (`Idle`, `Manual: Zone 1 (2 min)`, …) with `raw_task` & structured attrs |
| **Sensor** | Water flow | Primary | Live flow rate (`L/h` or `m³/h`, requires wired pulse water meter) |
| **Sensor** | Water meter | Primary | Live `$CTR` meter counter (`L` or `m³`) |
| **Sensor** | Water last 24h / 30 days | Primary | Rolling cloud irrigation report volumes (with `duration_minutes` & `events` attrs) |
| **Sensor** | Pause days remaining | Primary | Remaining rain-pause days (`0` when active, unknown when `ENA=0`) |
| **Sensor** | Last alert | Primary | Most recent alert payload, timestamp, and flow/connectivity classification |
| **Sensor** | Signal strength | Diagnostic | Wi-Fi / cellular reception percentage |
| **Sensor** | Scheduled plans | Diagnostic | Count of stored controller plans with full parsed schedule list in attributes |

## Actions (Services)

- **`agromagic.open_valve`** — Open a specific zone valve (`valve`, `duration: 1–180`, optional `controller_id`). Rejects the master valve, masked channels, and out-of-range indices.
- **`agromagic.send_command`** *(admin-only, optional response)* — Send a printable ASCII command (`1–200` chars) to a controller over the cloud MQTT WebSocket bridge for advanced diagnostics. Audit-logged with the caller's user ID.

## Automation Blueprints

Two ready-to-import blueprints are included in `blueprints/automation/agromagic/`:

- **Flow, Leak, Long-Run & Offline Safety Alert** — [![Import Blueprint](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fagrafi%2Fha-agromagic%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Fagromagic%2Firrigation_safety_alert.yaml)
- **Smart Rain Skip** — pauses 1–2 days before morning schedules when rain is forecast (never overrides `ENA=0` or shortens a longer pause) — [![Import Blueprint](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fagrafi%2Fha-agromagic%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Fagromagic%2Fsmart_rain_skip.yaml)

## Security & Reliability

- Enforces public `https://` / `wss://` origins (rejects plaintext HTTP, embedded credentials, paths/queries, and private/loopback/link-local IPs) and disables automatic HTTP redirects on all authenticated requests.
- Strictly filters WebSocket MQTT frames by exact `deviceId` and `{id}/OUTGOING` topic; caps incoming WS buffers at 64 KB; redacts raw and percent-encoded WebSocket JWTs from errors.
- Per-device locking and monotonic command sequencing prevent concurrent REST polls from overwriting fresher live WebSocket states.
- Portal maintenance (`BLOCK_MODE_ACTIVE`) and transient `5xx`/`429` responses retry gracefully without forcing re-authentication.

## Troubleshooting

- **Water flow & usage stay at `0.0 L`:** Your controller firmware may report `$CTR:0,FLOW:0$` if no wired pulse water meter is connected to the manifold. Verify in the AgroMagic web portal first; the built-in dashboard automatically hides zero-value meter cards until a reading `> 0` arrives.
- **Built-in dashboard doesn't show up under Community dashboards:** Refresh/clear browser cache after installing or updating so Home Assistant loads `/agromagic/agromagic-dashboard.js`. Community dashboard picker requires HA 2026.5+; Community section picker requires HA 2026.11+. Older versions can still use `strategy: { type: custom:agromagic }` in YAML.
- **Read-only / watch-only account:** The portal blocks WebSocket commands for watch-only accounts; the integration logs this once and gracefully falls back to REST monitoring.

## License

[MIT](LICENSE)
