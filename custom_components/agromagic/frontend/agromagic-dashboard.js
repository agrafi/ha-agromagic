/**
 * AgroMagic (Cellomatics) — Built-in Home Assistant Dashboard Strategies & Status Badge.
 *
 * Provides:
 *  - Dashboard strategy  `custom:agromagic`  (Settings -> Dashboards -> Add -> Community dashboards)
 *  - View strategy       `custom:agromagic`  (Drop an Irrigation tab into any existing dashboard)
 *  - Section strategy    `custom:agromagic`  (Add Section -> Automatic -> Community sections, HA 2026.11+)
 *  - Status badge        `custom:agromagic-status-badge` (Single dynamic pill for Home view)
 *
 * Uses 100% native Home Assistant cards (version-gated for HA 2025.8–2026.12+)
 * and pure DOM APIs (no HTML string injection, no external dependencies).
 */

const DOCS_URL = "https://github.com/agrafi/ha-agromagic";
const DOMAIN = "agromagic";
const ENTITY_ID_RE = /^[a-z0-9_]+\.[a-z0-9_]+$/;
const SAFE_NAV_PATH_RE = /^\/(?!\/)[^\s"'<>\\\x00-\x1f\x7f]*$/;
const HA_VERSION_RE = /^(\d{4})\.(\d{1,2})/;
const ZONE_COLORS = [
  "#26a69a",
  "#66bb6a",
  "#ffa726",
  "#42a5f5",
  "#29b6f6",
  "#9ccc65",
  "#ffca28",
  "#ec407a",
];

const BADGE_COLOR_VARS = {
  red: "var(--red-color, #db4437)",
  amber: "var(--amber-color, #ffa600)",
  blue: "var(--blue-color, #039be5)",
  green: "var(--green-color, #43a047)",
  "blue-grey": "var(--blue-grey-color, #607d8b)",
};

const BADGE_WATCH_ROLES = [
  "flow_alert",
  "connectivity",
  "irrigation_active",
  "water_flow",
  "active_task",
  "irrigation_plans",
  "irrigation_paused",
  "pause_days_remaining",
];

const KNOWN_ROLES = new Set([
  "connectivity",
  "flow_alert",
  "irrigation_active",
  "irrigation_paused",
  "master_valve",
  "stop_all_valves",
  "refresh_status",
  "manual_duration",
  "rain_pause",
  "seasonal_adjustment",
  "active_task",
  "last_alert",
  "pause_days_remaining",
  "scheduled_plans",
  "signal_strength",
  "water_flow",
  "water_last_24h",
  "water_last_30_days",
  "water_meter",
  "irrigation_plans",
  "zone_valve",
  "zone_schedule",
]);

function isValidEntityId(id) {
  return typeof id === "string" && ENTITY_ID_RE.test(id);
}

function isSafeNavPath(path) {
  return typeof path === "string" && SAFE_NAV_PATH_RE.test(path);
}

function cleanLabel(text, fallback = "") {
  const s = String(text ?? "").replace(/[\x00-\x1f\x7f]/g, "").trim();
  return s || fallback;
}

function slugifyPath(raw, fallback = "irrigation") {
  const slug = cleanLabel(raw, "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 40);
  return slug || fallback;
}

function haAtLeast(hass, major, minor) {
  const ver = hass?.config?.version;
  if (typeof ver !== "string") return false;
  const m = ver.match(HA_VERSION_RE);
  if (!m) return false;
  const y = Number(m[1]);
  const mo = Number(m[2]);
  return y > major || (y === major && mo >= minor);
}

function detectCapabilities(hass) {
  return {
    tileGraphs: haAtLeast(hass, 2025, 9),     // trend-graph & bar-gauge features
    shortcut: haAtLeast(hass, 2026, 5),       // shortcut card (min_columns: 6 horiz / 3 vert)
    precipFeature: haAtLeast(hass, 2026, 6),  // weather precipitation-forecast tile feature
  };
}

function makeActionCard(caps, opts) {
  const {
    label,
    description,
    icon,
    color,
    tap_action,
    columns = 12,
    rows = 1,
    vertical = false,
    visibility,
  } = opts;
  const vis = visibility?.length ? { visibility } : {};
  if (caps.shortcut) {
    // hui-shortcut-card enforces min_columns=6 when horizontal, min_columns=3 when vertical
    const useVert = vertical || columns < 6;
    const useRows = useVert ? Math.max(rows, 2) : rows;
    return {
      type: "shortcut",
      label,
      ...(description && !useVert ? { description } : {}),
      icon,
      color,
      ...(useVert ? { vertical: true } : {}),
      grid_options: { columns, rows: useRows },
      tap_action,
      ...vis,
    };
  }
  // Universal fallback for HA 2025.8–2026.4 (ensures Stop All Valves always renders cleanly)
  return {
    type: "button",
    name: label,
    icon,
    show_name: true,
    show_icon: true,
    grid_options: { columns, rows: Math.max(rows, 1) },
    tap_action,
    ...vis,
  };
}

function inferRole(entityId, entry, stateObj) {
  const tk = entry?.translation_key;
  if (typeof tk === "string" && KNOWN_ROLES.has(tk)) {
    return tk;
  }
  const attrs = stateObj?.attributes || {};
  const domain = entityId.split(".", 1)[0];
  if (domain === "switch") {
    if ("ena_raw" in attrs) return "irrigation_plans";
    if ("schedule_enabled" in attrs && "valve_index" in attrs) return "zone_valve";
    if (
      entityId.endsWith("_schedule") &&
      ("valve_index" in attrs || entry?.entity_category === "config")
    ) {
      return "zone_schedule";
    }
  }
  if (domain === "binary_sensor") {
    if ("status_raw" in attrs) return "connectivity";
    if ("valve_index" in attrs && attrs.device_class === "opening") return "master_valve";
    if (attrs.device_class === "running") return "irrigation_active";
    if ("indefinite" in attrs && "ena" in attrs) return "irrigation_paused";
    if (attrs.device_class === "problem") return "flow_alert";
  }
  if (domain === "sensor") {
    if ("plans" in attrs) return "scheduled_plans";
    if ("is_flow_alert" in attrs) return "last_alert";
    if ("raw_task" in attrs || entityId.endsWith("_active_task")) return "active_task";
    if ("mode" in attrs && "ena" in attrs) return "pause_days_remaining";
    if (attrs.device_class === "volume_flow_rate") return "water_flow";
    if ("received_at" in attrs && attrs.unit_of_measurement === "%") return "signal_strength";
    if (entityId.endsWith("_water_last_24h") || entityId.endsWith("_water_today")) {
      return "water_last_24h";
    }
    if (entityId.endsWith("_water_last_30_days")) return "water_last_30_days";
    if (entityId.endsWith("_water_meter")) return "water_meter";
  }
  if (domain === "number") {
    if (entityId.endsWith("_manual_duration")) return "manual_duration";
    if (entityId.endsWith("_rain_pause")) return "rain_pause";
    if (entityId.endsWith("_seasonal_adjustment")) return "seasonal_adjustment";
  }
  if (domain === "button") {
    if (entityId.endsWith("_stop_all_valves")) return "stop_all_valves";
    if (entityId.endsWith("_refresh_status")) return "refresh_status";
  }
  return null;
}

function shortZoneLabel(entry, stateObj, deviceName, fallback) {
  if (entry?.name) return cleanLabel(entry.name, fallback);
  const fn = cleanLabel(stateObj?.attributes?.friendly_name, "");
  if (fn && deviceName && fn.startsWith(deviceName)) {
    const stripped = fn.slice(deviceName.length).trim();
    if (stripped) return stripped;
  }
  return fn || fallback;
}

function parseZoneIndex(entityId, stateObj, isSchedule) {
  const rawIdx = Number(stateObj?.attributes?.valve_index);
  if (Number.isInteger(rawIdx) && rawIdx >= 1) return { index: rawIdx, fromState: true };
  const m = isSchedule ? entityId.match(/_(\d+)_schedule$/) : entityId.match(/_(\d+)$/);
  if (m) {
    const n = Number(m[1]);
    if (Number.isInteger(n) && n >= 1) return { index: n, fromState: false };
  }
  return { index: null, fromState: false };
}

function discoverControllers(hass) {
  const entities = hass?.entities || {};
  const devices = hass?.devices || {};
  const states = hass?.states || {};
  const byDevice = new Map();
  let hadUnresolved = false;

  for (const [key, entry] of Object.entries(entities)) {
    if (!entry || entry.platform !== DOMAIN) continue;
    if (entry.disabled_by || entry.hidden_by || entry.hidden) continue;
    const entityId = isValidEntityId(entry.entity_id) ? entry.entity_id : key;
    if (!isValidEntityId(entityId)) continue;

    const devId = String(entry.device_id || "default");
    if (!byDevice.has(devId)) {
      const dev = Object.hasOwn(devices, devId) ? devices[devId] : null;
      const devName = cleanLabel(dev?.name_by_user || dev?.name, "AgroMagic");
      byDevice.set(devId, {
        deviceId: devId,
        name: devName,
        roles: {},
        zones: [],
        _pendingZones: [],
        _usedZoneIdx: new Set(),
        zoneSchedules: new Map(),
      });
    }
    const ctrl = byDevice.get(devId);
    const stateObj = Object.hasOwn(states, entityId) ? states[entityId] : undefined;
    const role = inferRole(entityId, entry, stateObj);
    if (!role) {
      if (!stateObj) hadUnresolved = true;
      continue;
    }

    if (role === "zone_valve") {
      const { index, fromState } = parseZoneIndex(entityId, stateObj, false);
      if (!fromState) hadUnresolved = true;
      if (index !== null && !ctrl._usedZoneIdx.has(index)) {
        ctrl._usedZoneIdx.add(index);
        ctrl.zones.push({
          index,
          entityId,
          label: shortZoneLabel(entry, stateObj, ctrl.name, `Zone ${index}`),
        });
      } else {
        ctrl._pendingZones.push({ entityId, entry, stateObj });
      }
    } else if (role === "zone_schedule") {
      const { index, fromState } = parseZoneIndex(entityId, stateObj, true);
      if (!fromState) hadUnresolved = true;
      if (index !== null && !ctrl.zoneSchedules.has(index)) {
        ctrl.zoneSchedules.set(index, entityId);
      }
    } else {
      ctrl.roles[role] = entityId;
    }
  }

  const list = Array.from(byDevice.values()).filter(
    (c) => Object.keys(c.roles).length > 0 || c.zones.length > 0 || c._pendingZones.length > 0
  );
  for (const ctrl of list) {
    // Assign deterministic collision-free indices to any zones lacking valve_index/numeric suffix
    ctrl._pendingZones.sort((a, b) => a.entityId.localeCompare(b.entityId));
    let nextIdx = 1;
    for (const pz of ctrl._pendingZones) {
      while (ctrl._usedZoneIdx.has(nextIdx)) nextIdx++;
      ctrl._usedZoneIdx.add(nextIdx);
      ctrl.zones.push({
        index: nextIdx,
        entityId: pz.entityId,
        label: shortZoneLabel(pz.entry, pz.stateObj, ctrl.name, `Zone ${nextIdx}`),
      });
    }
    delete ctrl._pendingZones;
    delete ctrl._usedZoneIdx;
    ctrl.zones.sort((a, b) => a.index - b.index);
    for (const z of ctrl.zones) {
      z.scheduleEntityId = ctrl.zoneSchedules.get(z.index) || null;
    }
  }
  list.sort((a, b) => a.name.localeCompare(b.name));
  list._hadUnresolved = hadUnresolved;
  return list;
}

// Per-instance memoization keyed by (hass.entities, hass.devices) to avoid O(N) scan per hass tick
const _discoveryCache = new WeakMap();

function discoverControllersCached(hass) {
  const entities = hass?.entities;
  const devices = hass?.devices;
  if (!entities || typeof entities !== "object") {
    return discoverControllers(hass);
  }
  const cached = _discoveryCache.get(entities);
  if (
    cached &&
    cached.devices === devices &&
    (!cached.list._hadUnresolved || cached.states === hass?.states)
  ) {
    return cached.list;
  }
  const list = discoverControllers(hass);
  _discoveryCache.set(entities, { devices, states: hass?.states, list });
  return list;
}

function shouldRegenerateStrategy(oldHass, newHass, checkWeather) {
  if (!oldHass || !newHass) return true;
  if (oldHass.entities !== newHass.entities || oldHass.devices !== newHass.devices) return true;
  if (oldHass.config?.version !== newHass.config?.version) return true;
  if (oldHass.states === newHass.states) return false;

  const entities = newHass.entities || {};
  const oldStates = oldHass.states || {};
  const newStates = newHass.states || {};
  for (const [key, entry] of Object.entries(entities)) {
    if (!entry || entry.platform !== DOMAIN || entry.disabled_by || entry.hidden) continue;
    const eid = entry.entity_id || key;
    const os = oldStates[eid];
    const ns = newStates[eid];
    if (!os && ns) return true;
    const tk = entry.translation_key;
    if (
      (tk === "zone_valve" || tk === "zone_schedule") &&
      os?.attributes?.valve_index == null &&
      ns?.attributes?.valve_index != null
    ) {
      return true;
    }
  }
  if (checkWeather) {
    const hadW = Object.keys(oldStates).some((id) => id.startsWith("weather."));
    if (!hadW && Object.keys(newStates).some((id) => id.startsWith("weather."))) return true;
  }
  return false;
}

function selectController(controllers, deviceId) {
  if (!controllers.length) return null;
  if (typeof deviceId === "string" && deviceId.trim()) {
    const found = controllers.find((c) => c.deviceId === deviceId.trim());
    if (found) return found;
  }
  return controllers[0];
}

function supportsForecast(stateObj) {
  const sf = Number(stateObj?.attributes?.supported_features);
  // Forecast bits: DAILY=1, HOURLY=2, TWICE_DAILY=4; accept if unspecified (legacy) or any bit set
  return !Number.isFinite(sf) || (sf & 7) !== 0;
}

function findWeatherEntity(config, hass) {
  const states = hass?.states || {};
  if (
    isValidEntityId(config?.weather_entity) &&
    config.weather_entity.startsWith("weather.") &&
    Object.hasOwn(states, config.weather_entity)
  ) {
    return config.weather_entity;
  }
  if (Object.hasOwn(states, "weather.home") && supportsForecast(states["weather.home"])) {
    return "weather.home";
  }
  const weatherIds = Object.keys(states)
    .filter((id) => id.startsWith("weather.") && isValidEntityId(id))
    .sort();
  return weatherIds.find((id) => supportsForecast(states[id])) || null;
}

function makeMeterVisibility(r) {
  const conds = [];
  for (const key of ["water_flow", "water_meter", "water_last_24h", "water_last_30_days"]) {
    if (isValidEntityId(r[key])) {
      conds.push({ condition: "numeric_state", entity: r[key], above: 0 });
    }
  }
  return conds.length ? [{ condition: "or", conditions: conds }] : [];
}

/**
 * Builds a Jinja Markdown table referencing ONLY validated entity IDs and integer zone indices.
 * No untrusted device or zone names are ever interpolated into template syntax.
 */
function buildPlansMarkdown(ctrl) {
  const r = ctrl.roles;
  const parts = [];

  if (isValidEntityId(r.irrigation_plans)) {
    parts.push(`{% set mode = state_attr('${r.irrigation_plans}', 'mode') | default('unknown', true) %}`);
  } else {
    parts.push(`{% set mode = 'unknown' %}`);
  }
  if (isValidEntityId(r.seasonal_adjustment)) {
    parts.push(`{% set pmu = states('${r.seasonal_adjustment}') | int(100) %}`);
  } else {
    parts.push(`{% set pmu = 100 %}`);
  }
  if (isValidEntityId(r.pause_days_remaining)) {
    parts.push(`{% set rem_ok = has_value('${r.pause_days_remaining}') %}`);
    parts.push(`{% set rem = states('${r.pause_days_remaining}') %}`);
  } else {
    parts.push(`{% set rem_ok = false %}{% set rem = '' %}`);
  }
  if (isValidEntityId(r.scheduled_plans)) {
    parts.push(`{% set plans = state_attr('${r.scheduled_plans}', 'plans') | default([], true) %}`);
    parts.push(`{% set v_ts = state_attr('${r.scheduled_plans}', 'valves_updated_at') %}`);
  } else {
    parts.push(`{% set plans = [] %}{% set v_ts = none %}`);
  }

  const schedPairs = ctrl.zones
    .filter((z) => Number.isInteger(z.index) && isValidEntityId(z.scheduleEntityId))
    .map((z) => `${z.index}: '${z.scheduleEntityId}'`);
  parts.push(`{% set sched_map = {${schedPairs.join(", ")}} %}`);
  parts.push(`{% set dt = as_datetime(v_ts, none) if v_ts else none %}`);

  parts.push(
    `{%- if mode == 'paused' -%}**Status:** Rain Paused{% if rem_ok %} (**{{ rem | string | replace('|', '/') }} d** left){% endif %} · **Seasonal:** {{ pmu }}%` +
      `{%- elif mode == 'disabled' -%}**Status:** Disabled indefinitely · **Seasonal:** {{ pmu }}%` +
      `{%- elif mode == 'enabled' -%}**Status:** Armed & Active · **Seasonal:** {{ pmu }}%` +
      `{%- else -%}**Status:** {{ mode | string | replace('|', '/') }} · **Seasonal:** {{ pmu }}%{%- endif -%}` +
      `{{ '\\n\\n' }}` +
      `{%- if plans | length > 0 -%}` +
      `| Zone | Start | Amount | Days | Sched |{{ '\\n' }}` +
      `|:---:|:---:|:---:|:---|:---:|` +
      `{%- for p in plans -%}` +
      `{%- set vi = p.valve | int(0) -%}` +
      `{%- set se = sched_map.get(vi) -%}` +
      `{%- set st_s = ('' if p.start_time is none else p.start_time) | string | replace('|', '/') | replace('\\n', ' ') | replace('\\r', ' ') -%}` +
      `{%- set am_s = ('' if p.amount is none else p.amount) | string | replace('|', '/') | replace('\\n', ' ') | replace('\\r', ' ') -%}` +
      `{%- set dy_s = ('' if p.days is none else p.days) | string | replace('|', '/') | replace('\\n', ' ') | replace('\\r', ' ') -%}` +
      `{%- set ic = ('On' if is_state(se, 'on') else 'Paused') if se else '-' -%}` +
      `{{ '\\n' }}| **{{ vi }}** | {{ st_s }} | {{ am_s }} | {{ dy_s }} | {{ ic }} |` +
      `{%- endfor -%}` +
      `{%- else -%}_No scheduled plans reported by controller._{%- endif -%}` +
      `{%- if dt is not none -%}{{ '\\n\\n' }}_Valves synced: {{ as_local(dt).strftime('%Y-%m-%d %H:%M') }}_{%- endif -%}`
  );

  return parts.join("");
}

function buildEmptyViewBody() {
  return {
    type: "sections",
    max_columns: 2,
    sections: [
      {
        type: "grid",
        column_span: 2,
        cards: [
          {
            type: "heading",
            heading: "AgroMagic Irrigation",
            icon: "mdi:sprinkler-variant",
            heading_style: "title",
          },
          {
            type: "markdown",
            content:
              "No AgroMagic controllers were found yet.\n\nGo to **Settings → Devices & services → Add integration → AgroMagic (Cellomatics)** to connect your account. This dashboard updates automatically once connected.",
            grid_options: { columns: 12, rows: "auto" },
          },
        ],
      },
    ],
  };
}

function buildControllerViewBody(ctrl, weatherEntity, caps) {
  const r = ctrl.roles;
  const badges = [];
  if (r.connectivity) badges.push({ type: "entity", entity: r.connectivity, name: "Controller" });
  if (r.irrigation_active) badges.push({ type: "entity", entity: r.irrigation_active, name: "Watering", color: "blue" });
  if (r.water_flow) {
    badges.push({
      type: "entity",
      entity: r.water_flow,
      name: "Flow",
      color: "cyan",
      visibility: [{ condition: "numeric_state", entity: r.water_flow, above: 0 }],
    });
  }
  if (r.pause_days_remaining && r.irrigation_plans && r.irrigation_paused) {
    badges.push({
      type: "entity",
      entity: r.pause_days_remaining,
      name: "Rain Pause",
      icon: "mdi:weather-pouring",
      color: "amber",
      visibility: [
        { condition: "state", entity: r.irrigation_plans, state: "on" },
        { condition: "state", entity: r.irrigation_paused, state: "on" },
      ],
    });
  }
  if (r.signal_strength) badges.push({ type: "entity", entity: r.signal_strength, name: "Signal" });

  const sections = [];

  // Conditional full-width alert banner
  const alertConds = [];
  const alertCards = [
    { type: "heading", heading: "Attention", icon: "mdi:alert-octagon-outline", heading_style: "title" },
  ];
  if (r.flow_alert) {
    alertConds.push({ condition: "state", entity: r.flow_alert, state: "on" });
    alertCards.push({
      type: "tile",
      entity: r.flow_alert,
      name: "Flow / Leak Alert",
      color: "red",
      state_content: ["state", "payload"],
      grid_options: { columns: 6, rows: 1 },
      visibility: [{ condition: "state", entity: r.flow_alert, state: "on" }],
    });
    if (r.stop_all_valves) {
      alertCards.push(
        makeActionCard(caps, {
          label: "STOP ALL VALVES",
          description: "Emergency shutoff",
          icon: "mdi:stop-circle",
          color: "red",
          columns: 6,
          rows: 1,
          tap_action: {
            action: "perform-action",
            perform_action: "button.press",
            target: { entity_id: r.stop_all_valves },
          },
          visibility: [{ condition: "state", entity: r.flow_alert, state: "on" }],
        })
      );
    }
  }
  if (r.connectivity) {
    alertConds.push({ condition: "state", entity: r.connectivity, state: "off" });
    alertCards.push({
      type: "tile",
      entity: r.connectivity,
      name: "Controller Offline",
      color: "amber",
      grid_options: { columns: 6, rows: 1 },
      visibility: [{ condition: "state", entity: r.connectivity, state: "off" }],
    });
  }
  if (alertConds.length) {
    sections.push({
      type: "grid",
      column_span: 4,
      background: true,
      visibility: [{ condition: "or", conditions: alertConds }],
      cards: alertCards,
    });
  }

  // Section 1: Manual Zones
  const manualHeadingBadges = [];
  if (r.master_valve) manualHeadingBadges.push({ type: "entity", entity: r.master_valve, show_state: false, icon: "mdi:pipe-valve" });
  if (r.irrigation_active) manualHeadingBadges.push({ type: "entity", entity: r.irrigation_active, show_state: false, icon: "mdi:water", color: "blue" });

  const manualCards = [
    {
      type: "heading",
      heading: "Manual Zones",
      icon: "mdi:sprinkler-variant",
      heading_style: "title",
      ...(manualHeadingBadges.length ? { badges: manualHeadingBadges } : {}),
    },
  ];
  if (r.stop_all_valves) {
    manualCards.push(
      makeActionCard(caps, {
        label: "Stop All Valves",
        description: "Close all zones immediately",
        icon: "mdi:stop-circle",
        color: "red",
        columns: 12,
        rows: 1,
        tap_action: {
          action: "perform-action",
          perform_action: "button.press",
          target: { entity_id: r.stop_all_valves },
        },
      })
    );
  }
  if (r.manual_duration) {
    manualCards.push({
      type: "tile",
      entity: r.manual_duration,
      name: "Manual Duration",
      color: "blue",
      features: [{ type: "numeric-input", style: "buttons" }],
      grid_options: { columns: 12, rows: 2 },
    });
  }
  if (ctrl.zones.length) {
    manualCards.push({ type: "heading", heading: "Valves", icon: "mdi:valve", heading_style: "subtitle" });
    for (const z of ctrl.zones) {
      manualCards.push({
        type: "tile",
        entity: z.entityId,
        name: z.label,
        color: "blue",
        state_content: ["state", "last_changed"],
        features: [{ type: "toggle" }],
        features_position: "inline",
        tap_action: { action: "more-info" },
        icon_tap_action: { action: "more-info" },
        grid_options: { columns: 12, rows: 1 },
      });
    }
  }
  if (r.master_valve || r.active_task) {
    manualCards.push({ type: "heading", heading: "Live Hardware", icon: "mdi:pipe-valve", heading_style: "subtitle" });
    const cols = r.master_valve && r.active_task ? 6 : 12;
    if (r.master_valve) {
      manualCards.push({ type: "tile", entity: r.master_valve, name: "Master Valve", color: "cyan", grid_options: { columns: cols, rows: 1 } });
    }
    if (r.active_task) {
      manualCards.push({ type: "tile", entity: r.active_task, name: "Active Task", color: "teal", grid_options: { columns: cols, rows: 1 } });
    }
  }
  sections.push({ type: "grid", background: true, cards: manualCards });

  // Section 2: Schedule & Rain
  const schedCards = [
    {
      type: "heading",
      heading: "Schedule & Rain",
      icon: "mdi:calendar-clock",
      heading_style: "title",
      ...(r.irrigation_paused
        ? { badges: [{ type: "entity", entity: r.irrigation_paused, show_state: false, icon: "mdi:weather-pouring", color: "amber" }] }
        : {}),
    },
  ];
  if (r.irrigation_plans) {
    schedCards.push({
      type: "tile",
      entity: r.irrigation_plans,
      name: "Irrigation Plans",
      color: "green",
      state_content: ["mode"],
      features: [{ type: "toggle" }],
      features_position: "inline",
      tap_action: { action: "more-info" },
      icon_tap_action: { action: "more-info" },
      grid_options: { columns: 12, rows: 1 },
    });
    if (r.irrigation_paused) {
      schedCards.push(
        makeActionCard(caps, {
          label: "Resume Plans Now",
          description: "Clear pause & arm schedules",
          icon: "mdi:play-circle-outline",
          color: "green",
          columns: 12,
          rows: 1,
          visibility: [{ condition: "state", entity: r.irrigation_paused, state: "on" }],
          tap_action: {
            action: "perform-action",
            perform_action: "switch.turn_on",
            target: { entity_id: r.irrigation_plans },
            confirmation: { text: "Resume scheduled irrigation plans now?" },
          },
        })
      );
    }
  }
  if (r.rain_pause) {
    schedCards.push({
      type: "tile",
      entity: r.rain_pause,
      name: "Rain Pause",
      color: "amber",
      features: [{ type: "numeric-input", style: "buttons" }],
      grid_options: { columns: 12, rows: 2 },
    });
    for (const d of [1, 3, 7]) {
      schedCards.push(
        makeActionCard(caps, {
          label: d === 1 ? "1 Day" : `${d} Days`,
          icon: "mdi:weather-pouring",
          color: "amber",
          columns: 4,
          rows: caps.shortcut ? 2 : 1,
          vertical: true,
          tap_action: {
            action: "perform-action",
            perform_action: "number.set_value",
            target: { entity_id: r.rain_pause },
            data: { value: d },
            confirmation: { text: `Pause scheduled irrigation for ${d} day${d > 1 ? "s" : ""}?` },
          },
        })
      );
    }
  }
  if (r.seasonal_adjustment) {
    schedCards.push({
      type: "tile",
      entity: r.seasonal_adjustment,
      name: "Seasonal Adjustment",
      color: "orange",
      features: [{ type: "numeric-input", style: "slider" }],
      grid_options: { columns: 12, rows: 2 },
    });
  }
  const schedZones = ctrl.zones.filter((z) => z.scheduleEntityId);
  if (schedZones.length) {
    schedCards.push({ type: "heading", heading: "Zone Schedules", icon: "mdi:calendar-check-outline", heading_style: "subtitle" });
    const cols = schedZones.length === 1 ? 12 : schedZones.length === 2 || schedZones.length === 4 ? 6 : 4;
    for (const z of schedZones) {
      schedCards.push({
        type: "tile",
        entity: z.scheduleEntityId,
        name: z.label,
        color: "green",
        vertical: true,
        grid_options: { columns: cols, rows: 2 },
      });
    }
  }
  sections.push({ type: "grid", background: true, cards: schedCards });

  // Section 3: Activity, Auto-Revealing Water Meters & Forecast
  const actCards = [
    { type: "heading", heading: "Activity & Forecast", icon: "mdi:chart-timeline-variant", heading_style: "title" },
  ];
  const meterVis = makeMeterVisibility(r);
  if (r.water_flow) {
    actCards.push({
      type: "tile",
      entity: r.water_flow,
      name: "Live Flow",
      color: "blue",
      ...(caps.tileGraphs ? { features: [{ type: "trend-graph", hours_to_show: 24 }] } : {}),
      grid_options: { columns: 6, rows: caps.tileGraphs ? 2 : 1 },
      visibility: meterVis,
    });
  }
  if (r.water_meter) {
    actCards.push({
      type: "tile",
      entity: r.water_meter,
      name: "Water Meter",
      color: "cyan",
      ...(caps.tileGraphs ? { features: [{ type: "trend-graph", hours_to_show: 24 }] } : {}),
      grid_options: { columns: 6, rows: caps.tileGraphs ? 2 : 1 },
      visibility: meterVis,
    });
  }
  if (r.water_last_24h) {
    actCards.push({
      type: "tile",
      entity: r.water_last_24h,
      name: "Last 24 Hours",
      color: "teal",
      grid_options: { columns: 6, rows: 1 },
      visibility: meterVis,
    });
  }
  if (r.water_last_30_days) {
    actCards.push({
      type: "tile",
      entity: r.water_last_30_days,
      name: "Last 30 Days",
      color: "indigo",
      grid_options: { columns: 6, rows: 1 },
      visibility: meterVis,
    });
  }
  const histEntities = ctrl.zones.map((z, idx) => ({
    entity: z.entityId,
    name: z.label,
    color: ZONE_COLORS[idx % ZONE_COLORS.length],
  }));
  if (r.master_valve) {
    histEntities.push({ entity: r.master_valve, name: "Master", color: "#ab47bc" });
  }
  if (histEntities.length) {
    const histRows = Math.min(10, Math.max(4, Math.ceil(histEntities.length * 0.75) + 1));
    actCards.push({
      type: "history-graph",
      title: "24h Valve Activity",
      hours_to_show: 24,
      grid_options: { columns: 12, rows: histRows },
      entities: histEntities,
    });
  }
  const logEntities = [
    ...ctrl.zones.map((z) => z.entityId),
    r.master_valve,
    r.rain_pause,
    r.irrigation_plans,
  ].filter(isValidEntityId);
  if (logEntities.length) {
    actCards.push({
      type: "logbook",
      title: "Recent Runs (72h)",
      hours_to_show: 72,
      grid_options: { columns: 12, rows: 4 },
      entities: logEntities,
    });
  }
  if (weatherEntity) {
    actCards.push({ type: "heading", heading: "Rain Forecast", icon: "mdi:weather-rainy", heading_style: "subtitle" });
    if (caps.precipFeature) {
      actCards.push({
        type: "tile",
        entity: weatherEntity,
        name: "Precipitation (5d)",
        features: [{ type: "precipitation-forecast", forecast_type: "daily", days_to_show: 5 }],
        grid_options: { columns: 12, rows: 3 },
      });
    } else {
      actCards.push({
        type: "weather-forecast",
        entity: weatherEntity,
        forecast_type: "daily",
        grid_options: { columns: 12, rows: 3 },
      });
    }
  }
  sections.push({ type: "grid", cards: actCards });

  // Section 4: Scheduled Plans & Diagnostics
  const diagCards = [
    {
      type: "heading",
      heading: "Scheduled Plans",
      icon: "mdi:calendar-text",
      heading_style: "title",
      ...(r.scheduled_plans ? { badges: [{ type: "entity", entity: r.scheduled_plans, show_state: true }] } : {}),
    },
    {
      type: "markdown",
      content: buildPlansMarkdown(ctrl),
      grid_options: { columns: 12, rows: "auto" },
    },
    { type: "heading", heading: "Health & Alerts", icon: "mdi:heart-pulse", heading_style: "subtitle" },
  ];
  if (r.flow_alert) {
    diagCards.push({ type: "tile", entity: r.flow_alert, name: "Flow Alert", color: "red", grid_options: { columns: 6, rows: 1 } });
  }
  if (r.connectivity) {
    diagCards.push({ type: "tile", entity: r.connectivity, name: "Cloud Link", color: "green", grid_options: { columns: 6, rows: 1 } });
  }
  if (r.signal_strength) {
    diagCards.push({
      type: "tile",
      entity: r.signal_strength,
      name: "Signal Strength",
      color: "teal",
      ...(caps.tileGraphs ? { features: [{ type: "bar-gauge", min: 0, max: 100 }] } : {}),
      grid_options: { columns: 12, rows: caps.tileGraphs ? 2 : 1 },
    });
  }
  if (r.last_alert) {
    diagCards.push({
      type: "tile",
      entity: r.last_alert,
      name: "Last Alert",
      state_content: ["state", "datetime"],
      grid_options: { columns: 12, rows: 1 },
    });
  }
  if (r.refresh_status) {
    diagCards.push(
      makeActionCard(caps, {
        label: "Refresh Live Status",
        description: "Query controller via MQTT",
        icon: "mdi:refresh",
        color: "blue-grey",
        columns: 12,
        rows: 1,
        tap_action: {
          action: "perform-action",
          perform_action: "button.press",
          target: { entity_id: r.refresh_status },
        },
      })
    );
  }
  sections.push({ type: "grid", cards: diagCards });

  return {
    type: "sections",
    max_columns: 4,
    badges,
    sections,
  };
}

function buildCompactSection(ctrl, config, caps) {
  if (!ctrl) {
    return {
      type: "grid",
      cards: [
        { type: "heading", heading: "Irrigation", icon: "mdi:sprinkler-variant", heading_style: "title" },
        { type: "markdown", content: "_No AgroMagic controller configured._", grid_options: { columns: 12, rows: "auto" } },
      ],
    };
  }
  const r = ctrl.roles;
  const heading = {
    type: "heading",
    heading: cleanLabel(config?.title, ctrl.name || "Irrigation"),
    icon: "mdi:sprinkler-variant",
    heading_style: "title",
  };
  if (isSafeNavPath(config?.navigation_path)) {
    heading.tap_action = { action: "navigate", navigation_path: config.navigation_path };
  }
  const hBadges = [];
  if (r.irrigation_paused) hBadges.push({ type: "entity", entity: r.irrigation_paused, show_state: false, icon: "mdi:weather-pouring", color: "amber" });
  if (r.connectivity) hBadges.push({ type: "entity", entity: r.connectivity, show_state: false });
  if (hBadges.length) heading.badges = hBadges;

  const cards = [heading];
  if (r.stop_all_valves) {
    cards.push(
      makeActionCard(caps, {
        label: "Stop All Valves",
        icon: "mdi:stop-circle",
        color: "red",
        columns: 12,
        rows: 1,
        tap_action: {
          action: "perform-action",
          perform_action: "button.press",
          target: { entity_id: r.stop_all_valves },
        },
      })
    );
  }
  if (r.manual_duration) {
    cards.push({
      type: "tile",
      entity: r.manual_duration,
      name: "Manual Duration",
      color: "blue",
      features: [{ type: "numeric-input", style: "buttons" }],
      grid_options: { columns: 12, rows: 2 },
    });
  }
  const zoneCols = ctrl.zones.length > 8 ? 6 : 12;
  for (const z of ctrl.zones) {
    cards.push({
      type: "tile",
      entity: z.entityId,
      name: z.label,
      color: "blue",
      features: [{ type: "toggle" }],
      features_position: "inline",
      tap_action: { action: "more-info" },
      icon_tap_action: { action: "more-info" },
      grid_options: { columns: zoneCols, rows: 1 },
    });
  }
  if (r.irrigation_plans) {
    cards.push({
      type: "tile",
      entity: r.irrigation_plans,
      name: "Irrigation Plans",
      color: "green",
      state_content: ["mode"],
      features: [{ type: "toggle" }],
      features_position: "inline",
      tap_action: { action: "more-info" },
      icon_tap_action: { action: "more-info" },
      grid_options: { columns: 12, rows: 1 },
    });
  }
  if (r.rain_pause) {
    cards.push({
      type: "tile",
      entity: r.rain_pause,
      name: "Rain Pause",
      color: "amber",
      features: [{ type: "numeric-input", style: "buttons" }],
      grid_options: { columns: 12, rows: 2 },
    });
  }
  return { type: "grid", background: true, cards };
}

function uniqueDashboardViewPath(name, index, total, used) {
  const base = total === 1 ? "irrigation" : slugifyPath(name, `controller-${index + 1}`);
  let candidate = base;
  let n = 2;
  while (used.has(candidate)) {
    candidate = `${base}-${n++}`;
  }
  used.add(candidate);
  return candidate;
}

function computeBadgeState(ctrl, hass, customName) {
  const baseName = cleanLabel(customName, "Irrigation");
  if (!ctrl) {
    return {
      icon: "mdi:sprinkler-variant",
      color: "blue-grey",
      label: baseName,
      value: "Not set up",
      entityId: null,
    };
  }
  const r = ctrl.roles;
  const states = hass?.states || {};
  const st = (eid) => (eid && Object.hasOwn(states, eid) ? states[eid]?.state : undefined);
  const flowAlert = st(r.flow_alert) === "on";
  const conn = st(r.connectivity);
  const active = st(r.irrigation_active) === "on";
  const plans = st(r.irrigation_plans);
  const paused = st(r.irrigation_paused) === "on";

  if (flowAlert) {
    return { icon: "mdi:pipe-leak", color: "red", label: `${baseName} Alert`, value: "Problem", entityId: r.flow_alert };
  }
  if (r.connectivity && conn !== "on") {
    return { icon: "mdi:sprinkler-off", color: "red", label: baseName, value: "Offline", entityId: r.connectivity };
  }
  if (active) {
    const flowObj = r.water_flow && Object.hasOwn(states, r.water_flow) ? states[r.water_flow] : null;
    const flowNum = flowObj ? Number(flowObj.state) : NaN;
    if (Number.isFinite(flowNum) && flowNum > 0) {
      const unit = cleanLabel(flowObj.attributes?.unit_of_measurement, "L/h");
      return { icon: "mdi:sprinkler-variant", color: "blue", label: "Watering", value: `${flowNum} ${unit}`, entityId: r.water_flow };
    }
    const taskVal = st(r.active_task);
    const display =
      taskVal && !["unknown", "unavailable", "Idle", "NO TASK"].includes(taskVal)
        ? cleanLabel(taskVal, "Running")
        : "Running";
    return { icon: "mdi:sprinkler-variant", color: "blue", label: "Watering", value: display, entityId: r.active_task || r.irrigation_active };
  }
  if (r.irrigation_plans && plans === "off") {
    return { icon: "mdi:sprinkler-off", color: "blue-grey", label: baseName, value: "Off", entityId: r.irrigation_plans };
  }
  if (r.irrigation_plans && plans !== "on") {
    return { icon: "mdi:sprinkler-variant", color: "blue-grey", label: baseName, value: "Unknown", entityId: r.irrigation_plans };
  }
  if (paused) {
    const remObj = r.pause_days_remaining && Object.hasOwn(states, r.pause_days_remaining) ? states[r.pause_days_remaining] : null;
    const rem = remObj && !["unknown", "unavailable"].includes(remObj.state) ? `${cleanLabel(remObj.state)} d` : "Paused";
    return { icon: "mdi:weather-pouring", color: "amber", label: `${baseName} Pause`, value: rem, entityId: r.pause_days_remaining || r.irrigation_paused };
  }
  return { icon: "mdi:sprinkler-variant", color: "green", label: baseName, value: "On", entityId: r.irrigation_plans || r.connectivity || null };
}

class AgroMagicDashboardStrategy extends HTMLElement {
  static noEditor = true;
  static registryDependencies = ["entities", "devices"];

  static shouldRegenerate(_config, oldHass, newHass) {
    return shouldRegenerateStrategy(oldHass, newHass, true);
  }

  static getCreateSuggestions() {
    return { title: "Irrigation", icon: "mdi:sprinkler-variant" };
  }

  static async generate(config, hass) {
    const controllers = discoverControllersCached(hass);
    if (!controllers.length) {
      return {
        title: cleanLabel(config?.title, "Irrigation"),
        views: [{ title: "Irrigation", path: "irrigation", icon: "mdi:sprinkler-variant", ...buildEmptyViewBody() }],
      };
    }
    const caps = detectCapabilities(hass);
    const weather = findWeatherEntity(config, hass);
    const used = new Set();
    const views = controllers.map((ctrl, idx) => ({
      title: controllers.length === 1 ? "Irrigation" : ctrl.name,
      path: uniqueDashboardViewPath(ctrl.name, idx, controllers.length, used),
      icon: "mdi:sprinkler-variant",
      ...buildControllerViewBody(ctrl, weather, caps),
    }));
    return { title: cleanLabel(config?.title, "Irrigation"), views };
  }
}

class AgroMagicViewStrategy extends HTMLElement {
  static registryDependencies = ["entities", "devices"];

  static shouldRegenerate(_config, oldHass, newHass) {
    return shouldRegenerateStrategy(oldHass, newHass, true);
  }

  static async generate(config, hass) {
    const controllers = discoverControllersCached(hass);
    const ctrl = selectController(controllers, config?.device_id);
    const body = ctrl
      ? buildControllerViewBody(ctrl, findWeatherEntity(config, hass), detectCapabilities(hass))
      : buildEmptyViewBody();
    // Preserve caller's view-level title/path/icon; only emit overrides when set on strategy config
    const out = { ...body };
    if (typeof config?.title === "string" && config.title.trim()) {
      out.title = cleanLabel(config.title);
    }
    if (typeof config?.path === "string" && config.path.trim()) {
      out.path = slugifyPath(config.path);
    }
    if (typeof config?.icon === "string" && config.icon.trim()) {
      out.icon = cleanLabel(config.icon);
    }
    return out;
  }
}

class AgroMagicSectionStrategy extends HTMLElement {
  static registryDependencies = ["entities", "devices"];

  static shouldRegenerate(_config, oldHass, newHass) {
    return shouldRegenerateStrategy(oldHass, newHass, false);
  }

  static getStubConfig(hass) {
    const ctrls = discoverControllersCached(hass);
    return {
      type: `custom:${DOMAIN}`,
      ...(ctrls[0] ? { device_id: ctrls[0].deviceId } : {}),
    };
  }

  static getConfigElement() {
    return document.createElement("agromagic-section-strategy-editor");
  }

  static async generate(config, hass) {
    const controllers = discoverControllersCached(hass);
    const ctrl = selectController(controllers, config?.device_id);
    return buildCompactSection(ctrl, config, detectCapabilities(hass));
  }
}

class AgroMagicSectionStrategyEditor extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._config = { type: `custom:${DOMAIN}` };
    this._hass = null;
    this._rendered = false;
    this._lastEntities = null;
    this._lastDevices = null;
  }

  setConfig(config) {
    this._config = { type: `custom:${DOMAIN}`, ...(config || {}) };
    this._syncValues();
  }

  set hass(hass) {
    this._hass = hass;
    if (!this._rendered) this._build();
    if (hass?.entities !== this._lastEntities || hass?.devices !== this._lastDevices) {
      this._lastEntities = hass?.entities || null;
      this._lastDevices = hass?.devices || null;
      this._syncOptions();
    }
  }

  _emit(patch) {
    const next = { ...this._config, ...patch };
    for (const k of ["device_id", "title", "navigation_path"]) {
      if (!next[k]) delete next[k];
    }
    this._config = next;
    this.dispatchEvent(new CustomEvent("config-changed", { detail: { config: next }, bubbles: true, composed: true }));
  }

  _build() {
    this._rendered = true;
    const root = this.shadowRoot;
    const style = document.createElement("style");
    style.textContent =
      ".wrap{display:flex;flex-direction:column;gap:12px;padding:8px 0;font-family:var(--paper-font-body1_-_font-family,sans-serif)}" +
      "label{display:flex;flex-direction:column;gap:4px;font-size:13px;color:var(--secondary-text-color)}" +
      "select,input{padding:8px;border-radius:6px;border:1px solid var(--divider-color,#888);background:var(--card-background-color,transparent);color:var(--primary-text-color);font-size:14px}" +
      ".err{font-size:12px;color:var(--error-color,#db4437);min-height:1em}";
    const wrap = document.createElement("div");
    wrap.className = "wrap";

    const lDev = document.createElement("label");
    lDev.textContent = "Controller";
    this._sel = document.createElement("select");
    this._sel.addEventListener("change", () => this._emit({ device_id: this._sel.value }));
    lDev.appendChild(this._sel);

    const lTitle = document.createElement("label");
    lTitle.textContent = "Section title (optional)";
    this._titleIn = document.createElement("input");
    this._titleIn.type = "text";
    this._titleIn.placeholder = "Irrigation";
    // Emit raw during input (preserves spaces while typing); trim on commit (change)
    this._titleIn.addEventListener("input", () => this._emit({ title: this._titleIn.value }));
    this._titleIn.addEventListener("change", () => {
      const trimmed = this._titleIn.value.trim();
      this._titleIn.value = trimmed;
      this._emit({ title: trimmed });
    });
    lTitle.appendChild(this._titleIn);

    const lNav = document.createElement("label");
    lNav.textContent = "Heading tap path (optional, e.g. /irrigation)";
    this._navIn = document.createElement("input");
    this._navIn.type = "text";
    this._navIn.placeholder = "/irrigation";
    this._navErr = document.createElement("span");
    this._navErr.className = "err";
    this._navIn.addEventListener("change", () => {
      const v = this._navIn.value.trim();
      if (!v || isSafeNavPath(v)) {
        this._navErr.textContent = "";
        this._emit({ navigation_path: v });
      } else {
        this._navErr.textContent = "Path must start with '/' (e.g. /irrigation) without spaces or '//'.";
      }
    });
    lNav.append(this._navIn, this._navErr);

    wrap.append(lDev, lTitle, lNav);
    root.append(style, wrap);
    this._syncValues();
  }

  _syncOptions() {
    if (!this._sel || !this._hass) return;
    const ctrls = discoverControllersCached(this._hass);
    const sig = ctrls.map((c) => `${c.deviceId}:${c.name}`).join("|");
    if (sig === this._optSig) return;
    this._optSig = sig;
    this._sel.textContent = "";
    const autoOpt = document.createElement("option");
    autoOpt.value = "";
    autoOpt.textContent = "Auto (first controller)";
    this._sel.appendChild(autoOpt);
    for (const c of ctrls) {
      const opt = document.createElement("option");
      opt.value = c.deviceId;
      opt.textContent = c.name;
      this._sel.appendChild(opt);
    }
    this._sel.value = this._config.device_id || "";
  }

  _syncValues() {
    if (!this._rendered) return;
    const active = this.shadowRoot.activeElement;
    if (active !== this._sel) this._sel.value = this._config.device_id || "";
    if (active !== this._titleIn) this._titleIn.value = this._config.title || "";
    if (active !== this._navIn) {
      this._navIn.value = this._config.navigation_path || "";
      this._navErr.textContent = "";
    }
  }
}

class AgroMagicStatusBadge extends HTMLElement {
  static getStubConfig() {
    return { type: "custom:agromagic-status-badge", name: "Irrigation" };
  }

  static getConfigForm() {
    return {
      schema: [
        { name: "name", selector: { text: {} } },
        { name: "device_id", selector: { device: { integration: DOMAIN } } },
        { name: "navigation_path", selector: { text: {} } },
      ],
    };
  }

  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._config = {};
    this._hass = null;
    this._lastSig = "";
    this._entityId = null;
    this._cachedCtrl = null;
    this._lastEntities = null;
    this._lastDevices = null;
    this._lastRoleRefs = null;
    this._buildDom();
  }

  setConfig(config) {
    if (config && config.navigation_path && !isSafeNavPath(config.navigation_path)) {
      throw new Error("navigation_path must be a relative Home Assistant path starting with '/'");
    }
    this._config = { ...(config || {}) };
    this._cachedCtrl = null;
    this._lastEntities = null;
    this._lastRoleRefs = null;
    this._lastSig = "";
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    this._render();
  }

  _buildDom() {
    const style = document.createElement("style");
    style.textContent =
      ":host{display:inline-flex}" +
      ".pill{display:inline-flex;align-items:center;gap:8px;height:36px;padding:0 12px 0 8px;" +
      "border-radius:var(--ha-badge-border-radius,9999px);" +
      "background:var(--ha-card-background,var(--card-background-color,#fff));" +
      "border:var(--ha-card-border-width,1px) solid var(--ha-card-border-color,var(--divider-color,rgba(0,0,0,.12)));" +
      "box-shadow:var(--ha-card-box-shadow,none);cursor:pointer;user-select:none;" +
      "color:var(--primary-text-color);font-family:var(--paper-font-body1_-_font-family,inherit);" +
      "line-height:1.15;box-sizing:border-box}" +
      ".pill:focus-visible{outline:2px solid var(--primary-color);outline-offset:2px}" +
      "ha-icon{--mdc-icon-size:18px;display:inline-flex;flex-shrink:0}" +
      ".txt{display:flex;flex-direction:column;min-width:0}" +
      ".lbl{font-size:10px;font-weight:500;color:var(--secondary-text-color);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:140px}" +
      ".val{font-size:12px;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:160px}";

    this._pill = document.createElement("div");
    this._pill.className = "pill";
    this._pill.setAttribute("role", "button");
    this._pill.setAttribute("tabindex", "0");
    this._pill.addEventListener("click", () => this._onActivate());
    this._pill.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" || ev.key === " ") {
        ev.preventDefault();
        this._onActivate();
      }
    });

    this._icon = document.createElement("ha-icon");
    const txt = document.createElement("div");
    txt.className = "txt";
    this._lbl = document.createElement("span");
    this._lbl.className = "lbl";
    this._val = document.createElement("span");
    this._val.className = "val";
    txt.append(this._lbl, this._val);
    this._pill.append(this._icon, txt);
    this.shadowRoot.append(style, this._pill);
  }

  _onActivate() {
    const nav = this._config.navigation_path;
    if (isSafeNavPath(nav)) {
      window.history.pushState(null, "", nav);
      window.dispatchEvent(new Event("location-changed"));
      return;
    }
    if (this._entityId && isValidEntityId(this._entityId)) {
      this.dispatchEvent(
        new CustomEvent("hass-more-info", {
          detail: { entityId: this._entityId },
          bubbles: true,
          composed: true,
        })
      );
    }
  }

  _render() {
    const hass = this._hass;
    if (!hass) return;

    // Re-discover only when entity/device registry references change (or unresolved)
    if (
      hass.entities !== this._lastEntities ||
      hass.devices !== this._lastDevices ||
      this._cachedCtrl === null
    ) {
      this._lastEntities = hass.entities;
      this._lastDevices = hass.devices;
      this._cachedCtrl = selectController(discoverControllersCached(hass), this._config.device_id);
      this._lastRoleRefs = null;
    }

    // O(1) short-circuit on unrelated entity ticks
    const ctrl = this._cachedCtrl;
    const states = hass.states || {};
    if (ctrl && this._lastRoleRefs) {
      let changed = false;
      for (let i = 0; i < BADGE_WATCH_ROLES.length; i++) {
        const eid = ctrl.roles[BADGE_WATCH_ROLES[i]];
        const cur = eid && Object.hasOwn(states, eid) ? states[eid] : undefined;
        if (cur !== this._lastRoleRefs[i]) {
          changed = true;
          break;
        }
      }
      if (!changed) return;
    }
    if (ctrl) {
      this._lastRoleRefs = BADGE_WATCH_ROLES.map((rk) => {
        const eid = ctrl.roles[rk];
        return eid && Object.hasOwn(states, eid) ? states[eid] : undefined;
      });
    }

    const info = computeBadgeState(ctrl, hass, this._config.name);
    const sig = `${info.icon}|${info.color}|${info.label}|${info.value}|${info.entityId || ""}`;
    if (sig === this._lastSig) return;
    this._lastSig = sig;
    this._entityId = info.entityId;
    this._icon.setAttribute("icon", info.icon);
    this._icon.style.color = BADGE_COLOR_VARS[info.color] || BADGE_COLOR_VARS["blue-grey"];
    this._lbl.textContent = info.label;
    this._val.textContent = info.value;
    this._pill.setAttribute("aria-label", `${info.label}: ${info.value}`);
  }
}

function registerAll() {
  const defs = [
    [`ll-strategy-dashboard-${DOMAIN}`, AgroMagicDashboardStrategy],
    [`ll-strategy-view-${DOMAIN}`, AgroMagicViewStrategy],
    [`ll-strategy-section-${DOMAIN}`, AgroMagicSectionStrategy],
    ["agromagic-section-strategy-editor", AgroMagicSectionStrategyEditor],
    ["agromagic-status-badge", AgroMagicStatusBadge],
  ];
  for (const [tag, cls] of defs) {
    if (!customElements.get(tag)) {
      customElements.define(tag, cls);
    }
  }

  window.customStrategies = window.customStrategies || [];
  const strategies = [
    {
      type: DOMAIN,
      strategyType: "dashboard",
      name: "AgroMagic Irrigation",
      description: "Auto-generated irrigation dashboard with zone controls, Stop All, rain pause, activity log, forecast, and scheduled plans.",
      documentationURL: DOCS_URL,
    },
    {
      type: DOMAIN,
      strategyType: "section",
      name: "AgroMagic Controller",
      description: "Compact irrigation zone control, Stop All, duration, and rain pause section for any dashboard view.",
      documentationURL: DOCS_URL,
    },
  ];
  for (const s of strategies) {
    if (!window.customStrategies.some((x) => x.type === s.type && x.strategyType === s.strategyType)) {
      window.customStrategies.push(s);
    }
  }

  window.customBadges = window.customBadges || [];
  if (!window.customBadges.some((b) => b.type === "agromagic-status-badge")) {
    window.customBadges.push({
      type: "agromagic-status-badge",
      name: "AgroMagic Status",
      description: "Dynamic irrigation status pill (Alert, Offline, Watering, Rain Pause, Off, or On) with optional tap navigation.",
      preview: true,
      documentationURL: DOCS_URL,
    });
  }
}

if (typeof window !== "undefined" && typeof customElements !== "undefined") {
  registerAll();
}

export {
  AgroMagicDashboardStrategy,
  AgroMagicSectionStrategy,
  AgroMagicStatusBadge,
  AgroMagicViewStrategy,
  buildPlansMarkdown,
  computeBadgeState,
  detectCapabilities,
  discoverControllers,
  discoverControllersCached,
  haAtLeast,
  isSafeNavPath,
  isValidEntityId,
  shouldRegenerateStrategy,
};
