/**
 * Native Node.js unit tests for custom_components/agromagic/frontend/agromagic-dashboard.js.
 * Run: node --test tests/test_frontend_strategy.mjs
 */

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import test from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const JS_PATH = resolve(__dirname, "../custom_components/agromagic/frontend/agromagic-dashboard.js");

// Minimal browser stubs before importing the ES module
class FakeElement {
  constructor(tag = "div") {
    this.tagName = tag.toUpperCase();
    this.children = [];
    this.attrs = {};
    this.style = {};
    this.listeners = {};
    this.className = "";
    this._textContent = "";
    this.value = "";
    this.shadowRoot = null;
  }
  attachShadow() {
    this.shadowRoot = new FakeElement("shadow-root");
    return this.shadowRoot;
  }
  setAttribute(k, v) {
    this.attrs[k] = String(v);
  }
  getAttribute(k) {
    return this.attrs[k];
  }
  appendChild(c) {
    this.children.push(c);
    return c;
  }
  append(...cs) {
    for (const c of cs) this.appendChild(c);
  }
  addEventListener(type, fn) {
    (this.listeners[type] ||= []).push(fn);
  }
  dispatchEvent(ev) {
    this.lastEvent = ev;
    for (const fn of this.listeners[ev.type] || []) fn(ev);
    return true;
  }
  set textContent(v) {
    this._textContent = String(v ?? "");
    if (this._textContent === "") this.children = [];
  }
  get textContent() {
    return this._textContent;
  }
}

const registry = new Map();
const navHistory = [];
const winEvents = [];

globalThis.HTMLElement = FakeElement;
globalThis.CustomEvent = class CustomEvent {
  constructor(type, opts = {}) {
    this.type = type;
    this.detail = opts.detail;
    this.bubbles = !!opts.bubbles;
    this.composed = !!opts.composed;
  }
};
globalThis.Event = class Event {
  constructor(type) {
    this.type = type;
  }
};
globalThis.document = {
  createElement: (tag) => {
    const Cls = registry.get(tag);
    return Cls ? new Cls() : new FakeElement(tag);
  },
};
globalThis.customElements = {
  define: (tag, cls) => registry.set(tag, cls),
  get: (tag) => registry.get(tag),
};
globalThis.window = {
  history: { pushState: (_s, _t, url) => navHistory.push(url) },
  dispatchEvent: (ev) => winEvents.push(ev.type),
};

const mod = await import(pathToFileURL(JS_PATH).href);

function makeSampleHass(overrides = {}) {
  const devId = "dev_abc";
  const p = "garden";
  const entities = {
    [`binary_sensor.${p}_conn`]: { entity_id: `binary_sensor.${p}_conn`, device_id: devId, platform: "agromagic", translation_key: "connectivity" },
    [`binary_sensor.${p}_act`]: { entity_id: `binary_sensor.${p}_act`, device_id: devId, platform: "agromagic", translation_key: "irrigation_active" },
    [`binary_sensor.${p}_pau`]: { entity_id: `binary_sensor.${p}_pau`, device_id: devId, platform: "agromagic", translation_key: "irrigation_paused" },
    [`binary_sensor.${p}_fa`]: { entity_id: `binary_sensor.${p}_fa`, device_id: devId, platform: "agromagic", translation_key: "flow_alert" },
    [`binary_sensor.${p}_mv`]: { entity_id: `binary_sensor.${p}_mv`, device_id: devId, platform: "agromagic", translation_key: "master_valve" },
    [`button.${p}_stop`]: { entity_id: `button.${p}_stop`, device_id: devId, platform: "agromagic", translation_key: "stop_all_valves" },
    [`button.${p}_ref`]: { entity_id: `button.${p}_ref`, device_id: devId, platform: "agromagic", translation_key: "refresh_status" },
    [`number.${p}_dur`]: { entity_id: `number.${p}_dur`, device_id: devId, platform: "agromagic", translation_key: "manual_duration" },
    [`number.${p}_rp`]: { entity_id: `number.${p}_rp`, device_id: devId, platform: "agromagic", translation_key: "rain_pause" },
    [`number.${p}_pmu`]: { entity_id: `number.${p}_pmu`, device_id: devId, platform: "agromagic", translation_key: "seasonal_adjustment" },
    [`sensor.${p}_sig`]: { entity_id: `sensor.${p}_sig`, device_id: devId, platform: "agromagic", translation_key: "signal_strength" },
    [`sensor.${p}_flow`]: { entity_id: `sensor.${p}_flow`, device_id: devId, platform: "agromagic", translation_key: "water_flow" },
    [`sensor.${p}_ctr`]: { entity_id: `sensor.${p}_ctr`, device_id: devId, platform: "agromagic", translation_key: "water_meter" },
    [`sensor.${p}_v24`]: { entity_id: `sensor.${p}_v24`, device_id: devId, platform: "agromagic", translation_key: "water_last_24h" },
    [`sensor.${p}_v30`]: { entity_id: `sensor.${p}_v30`, device_id: devId, platform: "agromagic", translation_key: "water_last_30_days" },
    [`sensor.${p}_task`]: { entity_id: `sensor.${p}_task`, device_id: devId, platform: "agromagic", translation_key: "active_task" },
    [`sensor.${p}_prem`]: { entity_id: `sensor.${p}_prem`, device_id: devId, platform: "agromagic", translation_key: "pause_days_remaining" },
    [`sensor.${p}_al`]: { entity_id: `sensor.${p}_al`, device_id: devId, platform: "agromagic", translation_key: "last_alert" },
    [`sensor.${p}_pl`]: { entity_id: `sensor.${p}_pl`, device_id: devId, platform: "agromagic", translation_key: "scheduled_plans" },
    [`switch.${p}_plans`]: { entity_id: `switch.${p}_plans`, device_id: devId, platform: "agromagic", translation_key: "irrigation_plans" },
    // Non-contiguous masked indices (5 before 1) to verify numeric sorting + valve_index pairing
    [`switch.${p}_renamed_z5`]: { entity_id: `switch.${p}_renamed_z5`, device_id: devId, platform: "agromagic", translation_key: "zone_valve", name: "Terrace" },
    [`switch.${p}_renamed_z5_s`]: { entity_id: `switch.${p}_renamed_z5_s`, device_id: devId, platform: "agromagic", translation_key: "zone_schedule" },
    [`switch.${p}_renamed_z1`]: { entity_id: `switch.${p}_renamed_z1`, device_id: devId, platform: "agromagic", translation_key: "zone_valve", name: "Front Lawn" },
    [`switch.${p}_renamed_z1_s`]: { entity_id: `switch.${p}_renamed_z1_s`, device_id: devId, platform: "agromagic", translation_key: "zone_schedule" },
    // Disabled entity must be skipped
    [`switch.${p}_disabled`]: { entity_id: `switch.${p}_disabled`, device_id: devId, platform: "agromagic", translation_key: "zone_valve", disabled_by: "user" },
    // Unrelated integration ignored
    "switch.other_plug": { entity_id: "switch.other_plug", device_id: "other", platform: "shelly" },
  };
  const states = {
    [`binary_sensor.${p}_conn`]: { state: "on", attributes: {} },
    [`binary_sensor.${p}_act`]: { state: "off", attributes: {} },
    [`binary_sensor.${p}_pau`]: { state: "on", attributes: { ena: 6, days_remaining: 5 } },
    [`binary_sensor.${p}_fa`]: { state: "off", attributes: {} },
    [`binary_sensor.${p}_mv`]: { state: "off", attributes: { valve_index: 6 } },
    [`sensor.${p}_flow`]: { state: "0.0", attributes: { unit_of_measurement: "L/h" } },
    [`sensor.${p}_task`]: { state: "Idle", attributes: { raw_task: "NO TASK" } },
    [`sensor.${p}_prem`]: { state: "5", attributes: { mode: "paused" } },
    [`switch.${p}_plans`]: { state: "on", attributes: { mode: "paused", ena_raw: 6 } },
    [`switch.${p}_renamed_z5`]: { state: "off", attributes: { valve_index: 5, friendly_name: "Balcony Terrace" } },
    [`switch.${p}_renamed_z5_s`]: { state: "on", attributes: { valve_index: 5 } },
    [`switch.${p}_renamed_z1`]: { state: "off", attributes: { valve_index: 1, friendly_name: "Balcony Front Lawn" } },
    [`switch.${p}_renamed_z1_s`]: { state: "on", attributes: { valve_index: 1 } },
    "weather.home": { state: "sunny", attributes: {} },
    ...overrides,
  };
  return {
    config: { version: "2026.12.2" },
    devices: { [devId]: { id: devId, name: "Balcony" } },
    entities,
    states,
  };
}

test("source contains no dangerous DOM or dynamic code sinks", () => {
  const src = readFileSync(JS_PATH, "utf8");
  for (const forbidden of ["innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"]) {
    assert.equal(src.includes(forbidden), false, `Found forbidden pattern: ${forbidden}`);
  }
});

test("registers custom elements, strategies, and status badge", () => {
  for (const tag of [
    "ll-strategy-dashboard-agromagic",
    "ll-strategy-view-agromagic",
    "ll-strategy-section-agromagic",
    "agromagic-section-strategy-editor",
    "agromagic-status-badge",
  ]) {
    assert.ok(registry.has(tag), `Missing custom element ${tag}`);
  }
  assert.ok(window.customStrategies.some((s) => s.type === "agromagic" && s.strategyType === "dashboard"));
  assert.ok(window.customStrategies.some((s) => s.type === "agromagic" && s.strategyType === "section"));
  assert.ok(window.customBadges.some((b) => b.type === "agromagic-status-badge"));
  assert.deepEqual(mod.AgroMagicDashboardStrategy.getCreateSuggestions(), {
    title: "Irrigation",
    icon: "mdi:sprinkler-variant",
  });
});

test("discovers controllers, sorts masked zones numerically, pairs renamed schedules, ignores disabled", () => {
  const hass = makeSampleHass();
  const ctrls = mod.discoverControllers(hass);
  assert.equal(ctrls.length, 1);
  assert.deepEqual(
    ctrls[0].zones.map((z) => [z.index, z.entityId, z.scheduleEntityId, z.label]),
    [
      [1, "switch.garden_renamed_z1", "switch.garden_renamed_z1_s", "Front Lawn"],
      [5, "switch.garden_renamed_z5", "switch.garden_renamed_z5_s", "Terrace"],
    ]
  );
});

test("dashboard, view, and section strategies build native sections with auto-hiding meters & empty fallback", async () => {
  const empty = await mod.AgroMagicDashboardStrategy.generate({}, { entities: {}, devices: {}, states: {} });
  assert.equal(empty.views.length, 1);
  assert.match(empty.views[0].sections[0].cards[1].content, /No AgroMagic controllers/);

  const hass = makeSampleHass();
  const dash = await mod.AgroMagicDashboardStrategy.generate({}, hass);
  assert.equal(dash.title, "Irrigation");
  assert.equal(dash.views.length, 1);
  const v = dash.views[0];
  assert.equal(v.type, "sections");
  assert.equal(v.path, "irrigation");
  // Conditional alert banner + 4 core sections
  assert.equal(v.sections.length, 5);
  // Water meter tiles must have visibility condition (> 0)
  const actCards = v.sections[3].cards;
  const flowTile = actCards.find((c) => c.entity === "sensor.garden_flow");
  assert.ok(flowTile?.visibility?.length === 1 && flowTile.visibility[0].condition === "or");
  // Auto-discovered weather.home forecast card
  assert.ok(actCards.some((c) => c.entity === "weather.home"));
  // Logbook + history graph present
  assert.ok(actCards.some((c) => c.type === "history-graph"));
  assert.ok(actCards.some((c) => c.type === "logbook"));

  // View strategy does NOT clobber user view metadata and respects explicit config.path (H-2)
  const viewDefault = await mod.AgroMagicViewStrategy.generate({}, hass);
  assert.equal(viewDefault.sections.length, 5);
  assert.equal("title" in viewDefault, false);
  assert.equal("path" in viewDefault, false);
  assert.equal("icon" in viewDefault, false);
  const viewCustom = await mod.AgroMagicViewStrategy.generate({ path: "Back Yard!", title: "Back Yard" }, hass);
  assert.equal(viewCustom.path, "back-yard");
  assert.equal(viewCustom.title, "Back Yard");

  // M-1: Quick-pause 4-column shortcut cards are vertical with rows >= 2
  const schedCards = v.sections[2].cards;
  const oneDay = schedCards.find((c) => c.label === "1 Day");
  assert.equal(oneDay.type, "shortcut");
  assert.equal(oneDay.vertical, true);
  assert.ok(oneDay.grid_options.rows >= 2);

  // H-1: On HA 2025.8, falls back to universal button & weather-forecast (no shortcut/bar-gauge/precip!)
  const oldHass = makeSampleHass();
  oldHass.config = { version: "2025.8.0" };
  const oldDash = await mod.AgroMagicDashboardStrategy.generate({}, oldHass);
  const oldJson = JSON.stringify(oldDash);
  assert.equal(oldJson.includes('"type":"shortcut"'), false);
  assert.equal(oldJson.includes('"precipitation-forecast"'), false);
  assert.equal(oldJson.includes('"bar-gauge"'), false);
  assert.equal(oldJson.includes('"trend-graph"'), false);
  assert.ok(oldJson.includes('"type":"button"'));
  assert.ok(oldJson.includes('"type":"weather-forecast"'));

  // H-6: Memoized discovery returns identical array reference for unchanged entities/devices
  const c1 = mod.discoverControllersCached(hass);
  const c2 = mod.discoverControllersCached({ ...hass, states: { ...hass.states } });
  assert.equal(c1, c2);

  // M-2: Partial states (missing valve_index) produces unique indices & triggers shouldRegenerate
  const partialHass = makeSampleHass();
  partialHass.states = { "switch.garden_renamed_z5": { state: "unavailable", attributes: {} } };
  const pc = mod.discoverControllers(partialHass)[0];
  const idxs = pc.zones.map((z) => z.index);
  assert.equal(new Set(idxs).size, idxs.length);
  assert.equal(mod.shouldRegenerateStrategy(partialHass, hass, true), true);
  assert.equal(mod.shouldRegenerateStrategy(hass, { ...hass, states: hass.states }, true), false);

  // Section strategy + StubConfig
  const stub = mod.AgroMagicSectionStrategy.getStubConfig(hass);
  assert.equal(stub.type, "custom:agromagic");
  assert.equal(stub.device_id, "dev_abc");
  const sec = await mod.AgroMagicSectionStrategy.generate({ device_id: "dev_abc", navigation_path: "/irrigation" }, hass);
  assert.equal(sec.type, "grid");
  assert.equal(sec.cards[0].tap_action.navigation_path, "/irrigation");
  // Unsafe nav path dropped in section heading
  const secBad = await mod.AgroMagicSectionStrategy.generate({ navigation_path: "javascript:alert(1)" }, hass);
  assert.equal(secBad.cards[0].tap_action, undefined);
});

test("markdown template never interpolates untrusted zone or device names (Jinja/XSS safe)", () => {
  const hass = makeSampleHass();
  hass.devices.dev_abc.name = "{{ cycler.__init__ }}<script>x</script>";
  hass.entities["switch.garden_renamed_z1"].name = "{{ 7*7 }} | <img src=x onerror=1>\r\n";
  const [ctrl] = mod.discoverControllers(hass);
  const md = mod.buildPlansMarkdown(ctrl);
  assert.equal(md.includes("cycler"), false);
  assert.equal(md.includes("<script"), false);
  assert.equal(md.includes("7*7"), false);
  assert.equal(md.includes("onerror"), false);
  assert.ok(md.includes("1: 'switch.garden_renamed_z1_s'"));
  assert.ok(md.includes("5: 'switch.garden_renamed_z5_s'"));
});

test("status badge covers all 6 states and rejects unsafe navigation_path", () => {
  const check = (ov) => {
    const h = makeSampleHass(ov);
    return mod.computeBadgeState(mod.discoverControllers(h)[0], h, "Irrigation");
  };
  assert.deepEqual([check()["color"], check()["value"]], ["amber", "5 d"]);
  assert.deepEqual([check({ "binary_sensor.garden_fa": { state: "on" } }).color, check({ "binary_sensor.garden_fa": { state: "on" } }).value], ["red", "Problem"]);
  assert.deepEqual([check({ "binary_sensor.garden_conn": { state: "off" } }).color, check({ "binary_sensor.garden_conn": { state: "off" } }).value], ["red", "Offline"]);
  // Active without flow meter -> shows formatted Active Task
  const actNoFlow = check({ "binary_sensor.garden_act": { state: "on" }, "sensor.garden_task": { state: "Manual: Front Lawn (2 min)" } });
  assert.equal(actNoFlow.color, "blue");
  assert.equal(actNoFlow.value, "Manual: Front Lawn (2 min)");
  // Active with flow meter > 0 -> shows flow rate
  const actFlow = check({ "binary_sensor.garden_act": { state: "on" }, "sensor.garden_flow": { state: "240", attributes: { unit_of_measurement: "L/h" } } });
  assert.equal(actFlow.value, "240 L/h");
  // Indefinitely disabled
  assert.deepEqual([check({ "switch.garden_plans": { state: "off" } }).color, check({ "switch.garden_plans": { state: "off" } }).value], ["blue-grey", "Off"]);
  // Armed & enabled
  assert.deepEqual([check({ "binary_sensor.garden_pau": { state: "off" } }).color, check({ "binary_sensor.garden_pau": { state: "off" } }).value], ["green", "On"]);

  // Badge custom element + open-redirect/XSS guard
  const badge = document.createElement("agromagic-status-badge");
  for (const bad of ["javascript:alert(1)", "https://evil.example/", "//evil.example/x", "/a<b", "/a\nb"]) {
    assert.throws(() => badge.setConfig({ navigation_path: bad }));
  }
  badge.setConfig({ name: "Garden", navigation_path: "/home-control/irrigation" });
  badge.hass = makeSampleHass();
  assert.equal(badge._lbl.textContent, "Garden Pause");
  assert.equal(badge._val.textContent, "5 d");
  navHistory.length = 0;
  badge._onActivate();
  assert.deepEqual(navHistory, ["/home-control/irrigation"]);
});
