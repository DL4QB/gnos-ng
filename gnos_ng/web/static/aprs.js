// APRS-Seite und APRS-Einstellungsbereich (Add-on).
// Regel: Daten von aussen nur als Textknoten einsetzen (textContent), nie als HTML.

import { el, t, icon, api, toast, field, ago, dateTime } from "./core.js";
import { createAprsMap } from "./aprs-map.js";

function card(title, iconName, ...children) {
  return el("section", { class: "card stack" },
    el("div", { class: "card-head" },
      el("h2", {}, iconName ? icon(iconName) : null, title)),
    ...children);
}

function cardWithActions(title, iconName, actions, ...children) {
  return el("section", { class: "card stack" },
    el("div", { class: "card-head" },
      el("h2", {}, iconName ? icon(iconName) : null, title),
      actions),
    ...children);
}

function button(label, onclick, cls = "btn btn-small", iconName = null) {
  return el("button", {
    type: "button",
    class: cls,
    onclick,
  }, iconName ? icon(iconName) : null, el("span", { text: label }));
}

function stateLabel(state) {
  const key = `aprs.state.${state || "disabled"}`;
  const label = t(key);
  return label === key ? String(state || "") : label;
}

function cell(value, cls = null) {
  return el("td", { class: cls, text: value == null ? "" : String(value) });
}

function table(headers, rows) {
  return el("div", { class: "table-wrap" },
    el("table", {},
      el("thead", {}, el("tr", {}, headers.map((h) => el("th", { text: h })))),
      el("tbody", {}, rows)));
}

export function aprsPage(main, hooks = {}) {
  let dead = false;
  let map = null;
  let mapMode = null;
  let mapHome = "";
  let loading = false;
  let pending = false;
  let fullscreen = false;
  let sendMode = "";

  const statusBox = el("div", { class: "stack aprs-status" });
  const stationBox = el("div");
  const packetBox = el("div");
  const sendBox = el("div");
  const mapNode = el("div", { class: "aprs-map" });
  const tileNotice = el("p", { class: "muted", text: t("aprs.map.osm") });
  const fullButton = button(t("aprs.map.fullscreen"), toggleFull, "btn btn-small", "screen");

  const mapCard = cardWithActions(t("aprs.map.title"), "globe", fullButton, tileNotice, mapNode);
  main.replaceChildren(
    card(t("aprs.status.title"), "globe", statusBox),
    mapCard,
    card(t("aprs.stations.title"), "list", stationBox),
    card(t("aprs.packets.title"), "monitor", packetBox),
    card(t("aprs.send.title"), "send", sendBox),
  );

  function toggleFull() {
    if (dead) return;
    fullscreen = !fullscreen;
    mapCard.classList.toggle("aprs-fullscreen", fullscreen);
    document.body.classList.toggle("aprs-fullscreen-open", fullscreen);
    fullButton.textContent = t(fullscreen ? "aprs.map.exit_fullscreen" : "aprs.map.fullscreen");
    fullButton.setAttribute("aria-pressed", String(fullscreen));
    if (map) {
      setTimeout(() => { if (map && !dead) map.invalidate(); }, 60);
    }
  }

  function onKeydown(event) {
    if (event.key === "Escape" && fullscreen) toggleFull();
  }
  document.addEventListener("keydown", onKeydown);

  function renderLoadError() {
    statusBox.replaceChildren(
      el("p", { class: "msg msg-warn", text: t("aprs.load_failed") }));
  }

  function renderStatus(s) {
    const is = s.is || {};
    const kiss = s.kiss || {};
    const lines = [];
    const isBits = [stateLabel(is.state)];
    if (is.verified) isBits.push(t("aprs.status.verified"));
    lines.push(el("p", { text: `${t("aprs.status.is")}: ${isBits.join(" · ")}` }));
    if (is.last_error) {
      lines.push(el("p", { class: "msg msg-warn", text: t("aprs.status.error", { error: is.last_error }) }));
    }
    lines.push(el("p", { text: `${t("aprs.status.kiss")}: ${stateLabel(kiss.state)}` }));
    if (kiss.last_error) {
      lines.push(el("p", { class: "msg msg-warn", text: t("aprs.status.error", { error: kiss.last_error }) }));
    }
    const txKey = s.is_tx_enabled && is.verified ? "aprs.status.tx_ready" : "aprs.status.tx_off";
    lines.push(el("p", { class: "muted", text: t(txKey) }));
    lines.push(el("p", { class: "muted", text:
      `${t("aprs.status.packets")}: ${s.packet_count || 0} · `
      + `${t("aprs.status.stations")}: ${s.station_count || 0} · `
      + `${t("aprs.status.duplicates")}: ${s.rx_duplicates || 0} · `
      + `${t("aprs.status.errors")}: ${s.parse_errors || 0}` }));
    statusBox.replaceChildren(...lines);
  }

  function renderSend(s) {
    const mode = !s.is_tx_enabled ? "off" : (s.is && s.is.verified ? "ready" : "waiting");
    if (sendMode === mode) return;
    sendMode = mode;
    if (mode === "off") {
      sendBox.replaceChildren(el("p", { class: "muted", text: t("aprs.send.disabled") }));
      return;
    }
    if (mode === "waiting") {
      sendBox.replaceChildren(el("p", { class: "muted", text: t("aprs.send.waiting") }));
      return;
    }
    const kind = el("select", {},
      el("option", { value: "status", text: t("aprs.send.status") }),
      el("option", { value: "message", text: t("aprs.send.message") }));
    const to = el("input", { maxlength: "9", autocomplete: "off", spellcheck: "false" });
    const text = el("textarea", { maxlength: "100", rows: "2" });
    const toField = field(t("aprs.send.to"), to);
    toField.hidden = true;
    const out = el("p", { class: "msg msg-warn", role: "alert", hidden: true });
    kind.addEventListener("change", () => {
      const message = kind.value === "message";
      toField.hidden = !message;
      text.maxLength = message ? 67 : 100;
    });
    const submit = button(t("aprs.send.submit"), async () => {
      out.hidden = true;
      if (!text.value.trim()) {
        out.textContent = t("aprs.send.empty");
        out.hidden = false;
        text.focus();
        return;
      }
      if (kind.value === "message" && !to.value.trim()) {
        out.textContent = t("set.aprs.invalid_callsign");
        out.hidden = false;
        to.focus();
        return;
      }
      submit.disabled = true;
      try {
        const res = await api("/api/aprs/send", {
          type: kind.value,
          to: to.value.trim(),
          text: text.value,
        });
        if (res.ok && res.data.ok) {
          toast(t("aprs.send.sent"));
          text.value = "";
          refresh();
        } else {
          out.textContent = (res.data.errors || []).join("; ") || t("aprs.error.failed");
          out.hidden = false;
        }
      } catch (_) {
        out.textContent = t("aprs.error.failed");
        out.hidden = false;
      } finally {
        submit.disabled = false;
      }
    }, "btn btn-primary", "send");
    sendBox.replaceChildren(
      el("div", { class: "aprs-grid" },
        field(t("aprs.send.type"), kind),
        toField),
      field(t("aprs.send.text"), text),
      out,
      el("div", { class: "segmented" }, submit));
  }

  function renderStations(items) {
    if (!items || !items.length) {
      stationBox.replaceChildren(el("p", { class: "empty", text: t("aprs.stations.empty") }));
      return;
    }
    const rows = items.map((s) => {
      const hasPos = s.lat != null && s.lon != null;
      const callNode = hasPos
        ? button(String(s.call || ""), () => { if (map) map.focus(s.lat, s.lon); })
        : el("span", { text: s.call || "" });
      return el("tr", {},
        el("td", {}, callNode),
        cell(hasPos ? `${Number(s.lat).toFixed(4)}, ${Number(s.lon).toFixed(4)}` : ""),
        cell(s.ambiguity || 0),
        cell(s.comment || "", "wrap"),
        cell(s.last_rx_ts ? ago(s.last_rx_ts) : ""),
        cell(s.last_transport || ""));
    });
    stationBox.replaceChildren(table([
      t("aprs.stations.call"),
      t("aprs.stations.position"),
      t("aprs.stations.ambiguity"),
      t("aprs.stations.comment"),
      t("aprs.stations.last"),
      t("aprs.stations.source"),
    ], rows));
  }

  function packetText(p) {
    if (p.kind === "message" && p.msg_text) {
      return `${p.msg_to || "?"}: ${p.msg_text}`;
    }
    if (p.kind === "status" && p.comment) return p.comment;
    return p.payload || p.comment || "";
  }

  function renderPackets(items) {
    if (!items || !items.length) {
      packetBox.replaceChildren(el("p", { class: "empty", text: t("aprs.packets.empty") }));
      return;
    }
    const rows = items.map((p) => el("tr", {},
      cell(p.ts ? dateTime(p.ts) : ""),
      cell((p.transports || []).join(", ")),
      cell(`${p.src || ""}>${p.dst || ""}`),
      cell(p.kind || ""),
      cell(packetText(p), "wrap"),
      cell(p.path || "", "wrap")));
    packetBox.replaceChildren(
      el("div", { class: "aprs-scroll" },
        table([
          t("aprs.packets.time"),
          t("aprs.packets.transports"),
          t("aprs.packets.calls"),
          t("aprs.packets.kind"),
          t("aprs.packets.payload"),
          t("aprs.packets.path"),
        ], rows)));
  }

  function updateMap(s) {
    const mode = s.map_tiles === "none" ? "none" : "osm";
    const homeKey = `${s.home_lat == null ? "" : s.home_lat}|${s.home_lon == null ? "" : s.home_lon}`;
    if (map && mapMode === mode && mapHome === homeKey) return;
    if (!window.L) {
      if (map) { map.destroy(); map = null; }
      mapMode = mode;
      mapHome = homeKey;
      tileNotice.hidden = false;
      tileNotice.textContent = t("aprs.map.unavailable");
      return;
    }
    if (map) { map.destroy(); map = null; }
    mapMode = mode;
    mapHome = homeKey;
    tileNotice.hidden = mode !== "osm";
    tileNotice.textContent = t("aprs.map.osm");
    map = createAprsMap(mapNode, {
      tileMode: mode,
      homeLat: s.home_lat,
      homeLon: s.home_lon,
      onTileError: () => { tileNotice.textContent = t("aprs.map.tile_error"); },
    });
  }

  async function refresh() {
    if (dead) return;
    if (loading) { pending = true; return; }
    loading = true;
    try {
      const statusRes = await api("/api/aprs/status");
      if (dead) return;
      if (!statusRes.ok || !statusRes.data) {
        renderLoadError();
        return;
      }
      const s = statusRes.data;
      if (!s.enabled) {
        statusBox.replaceChildren(el("p", { class: "muted", text: t("aprs.status.disabled") }));
        return;
      }
      renderStatus(s);
      renderSend(s);
      const [stationsRes, packetsRes] = await Promise.all([
        api("/api/aprs/stations?hours=24"),
        api("/api/aprs/packets?limit=100"),
      ]);
      if (dead) return;
      updateMap(s);
      if (stationsRes.ok && stationsRes.data.ok) {
        const items = stationsRes.data.items || [];
        renderStations(items);
        if (map) map.setStations(items);
      } else {
        stationBox.replaceChildren(el("p", { class: "msg msg-warn", text: t("aprs.load_failed") }));
      }
      if (packetsRes.ok && packetsRes.data.ok) {
        renderPackets(packetsRes.data.items || []);
      } else {
        packetBox.replaceChildren(el("p", { class: "msg msg-warn", text: t("aprs.load_failed") }));
      }
    } catch (_) {
      if (!dead) renderLoadError();
    } finally {
      loading = false;
      if (pending && !dead) {
        pending = false;
        refresh();
      }
    }
  }

  refresh();
  const timer = setInterval(refresh, 10000);
  return {
    onStatus: refresh,
    destroy() {
      dead = true;
      clearInterval(timer);
      document.removeEventListener("keydown", onKeydown);
      document.body.classList.remove("aprs-fullscreen-open");
      if (map) map.destroy();
      map = null;
    },
  };
}

export function aprsSettingsSection(registerSaveParticipant, hooks = {}) {
  const box = el("section", { class: "card stack" },
    el("div", { class: "card-head" },
      el("h2", {}, icon("globe"), t("set.aprs.title"))));
  const inputs = {};
  const diagnostics = el("p", { class: "aprs-diagnostic", role: "status" });
  const effective = el("p", { class: "muted" });
  const passHint = el("p", { class: "muted" });
  let initial = null;
  let loaded = false;

  const bools = ["enabled", "is_enabled", "is_tx_enabled", "kiss_enabled"];
  const texts = ["callsign", "home_lat", "home_lon", "map_tiles",
                 "is_host", "is_port", "is_filter", "kiss_host", "kiss_port"];

  function input(name, type = "text") {
    const node = el("input", { type, autocomplete: "off" });
    inputs[name] = node;
    return node;
  }

  function toggle(name) {
    const node = input(name, "checkbox");
    return el("label", { class: "aprs-toggle" }, node,
      el("span", { text: t(`set.aprs.${name}`) }));
  }

  const pass = input("passcode", "password");
  pass.autocomplete = "new-password";
  const clear = input("passcode_clear", "checkbox");
  const tiles = el("select", {},
    el("option", { value: "osm", text: t("set.aprs.tiles_osm") }),
    el("option", { value: "none", text: t("set.aprs.tiles_none") }));
  inputs.map_tiles = tiles;

  const checkButton = button(t("set.aprs.igate_check"), async () => {
    checkButton.disabled = true;
    diagnostics.textContent = "";
    try {
      const res = await api("/api/aprs/igate/check", {
        host: inputs.kiss_host.value,
        port: inputs.kiss_port.value,
      });
      const data = res.data || {};
      const igate = data.igate;
      const value = (v) => {
        if (v == null) return t("set.aprs.unknown");
        if (typeof v === "boolean") return t(v ? "set.aprs.yes" : "set.aprs.no");
        return String(v);
      };
      const parts = [`${t("set.aprs.tcp")}: ${value(data.tcp)}`];
      if (igate) {
        parts.push(`${t("set.aprs.igate_call")}: ${value(igate.callsign)}`);
        parts.push(`${t("set.aprs.tnc")}: ${value(igate.tnc_enabled)}`);
        parts.push(`${t("set.aprs.protocol")}: ${value(igate.kiss_protocol)}`);
        parts.push(`${t("set.aprs.accept_own")}: ${value(igate.accept_own)}`);
        parts.push(`${t("set.aprs.bridge")}: ${value(igate.bridge)}`);
        parts.push(`${t("set.aprs.rx")}: ${value(igate.rx_active)}`);
        parts.push(`${t("set.aprs.tx")}: ${value(igate.tx_active)}`);
        parts.push(`${t("set.aprs.eco")}: ${value(igate.eco_mode)}`);
      }
      if (data.error) {
        const key = `set.aprs.check_${data.error}`;
        const msg = t(key);
        parts.push(msg === key ? String(data.error) : msg);
      }
      diagnostics.textContent = parts.join(" · ");
    } catch (_) {
      diagnostics.textContent = t("set.aprs.check_failed");
    } finally {
      checkButton.disabled = false;
    }
  });

  box.append(
    toggle("enabled"),
    field(t("set.aprs.callsign"), input("callsign"), t("set.aprs.callsign_hint")),
    effective,
    field(t("set.aprs.passcode"), pass, t("set.aprs.passcode_hint")),
    passHint,
    el("label", { class: "aprs-toggle" }, clear,
      el("span", { text: t("set.aprs.passcode_clear") })),
    el("h3", { text: t("set.aprs.home_title") }),
    el("div", { class: "aprs-grid" },
      field(t("set.aprs.home_lat"), input("home_lat")),
      field(t("set.aprs.home_lon"), input("home_lon")),
      field(t("set.aprs.map_tiles"), tiles)),
    el("h3", { text: t("set.aprs.is_title") }),
    toggle("is_enabled"),
    el("div", { class: "aprs-grid" },
      field(t("set.aprs.is_host"), input("is_host")),
      field(t("set.aprs.is_port"), input("is_port", "number"))),
    field(t("set.aprs.is_filter"), input("is_filter")),
    toggle("is_tx_enabled"),
    el("h3", { text: t("set.aprs.kiss_title") }),
    toggle("kiss_enabled"),
    el("div", { class: "aprs-grid" },
      field(t("set.aprs.kiss_host"), input("kiss_host")),
      field(t("set.aprs.kiss_port"), input("kiss_port", "number"))),
    el("p", { class: "muted", text: t("set.aprs.kiss_hint") }),
    el("div", { class: "segmented" }, checkButton),
    diagnostics,
  );

  function values() {
    const result = {};
    for (const name of bools) result[name] = inputs[name].checked;
    for (const name of texts) result[name] = inputs[name].value;
    if (pass.value) result.passcode = pass.value;
    result.passcode_clear = clear.checked && !pass.value;
    return result;
  }

  function apply(settings) {
    for (const name of bools) inputs[name].checked = !!settings[name];
    for (const name of texts) {
      inputs[name].value = settings[name] == null ? "" : String(settings[name]);
    }
    pass.value = "";
    clear.checked = false;
    pass.placeholder = settings.passcode_set ? t("set.aprs.passcode_set") : "";
    passHint.textContent = settings.passcode_set
      ? ""
      : t("set.aprs.passcode_unset");
    effective.textContent = `${t("set.aprs.effective")}: ${settings.effective_callsign || ""}`;
    loaded = true;
    initial = JSON.stringify(values());
    if (hooks.onChange) hooks.onChange();
  }

  for (const node of Object.values(inputs)) {
    node.addEventListener("input", () => {
      if (hooks.onChange) hooks.onChange();
    });
    node.addEventListener("change", () => {
      if (hooks.onChange) hooks.onChange();
    });
  }
  pass.addEventListener("input", () => {
    if (pass.value) clear.checked = false;
  });
  clear.addEventListener("change", () => {
    if (clear.checked) pass.value = "";
  });

  function validate() {
    const v = values();
    const errors = [];
    const invalid = (condition, key) => {
      if (condition) errors.push(t(key));
    };
    invalid(v.callsign && !/^[A-Za-z0-9]{3,6}(?:-(?:[1-9]|1[0-5]))?$/.test(v.callsign.trim()),
      "set.aprs.invalid_callsign");
    invalid(v.passcode && (!/^[0-9]{1,5}$/.test(v.passcode) || Number(v.passcode) > 32767),
      "set.aprs.invalid_passcode");
    const lat = v.home_lat.trim();
    const lon = v.home_lon.trim();
    invalid(!!lat !== !!lon ||
      (lat && (!Number.isFinite(Number(lat)) || Math.abs(Number(lat)) > 90)) ||
      (lon && (!Number.isFinite(Number(lon)) || Math.abs(Number(lon)) > 180)),
      "set.aprs.invalid_home");
    invalid([v.is_port, v.kiss_port].some(
      (p) => !/^\d+$/.test(p) || Number(p) < 1 || Number(p) > 65535),
      "set.aprs.invalid_port");
    invalid((v.is_enabled && !v.is_host.trim()) ||
      (v.kiss_enabled && !v.kiss_host.trim()) ||
      [v.is_host, v.kiss_host].some(
        (h) => h.trim().length > 255 || /[\s\x00-\x1f\x7f/?#@\\]/.test(h.trim())),
      "set.aprs.invalid_host");
    invalid(v.is_filter.length > 200 || /[\x00-\x1f\x7f]/.test(v.is_filter),
      "set.aprs.invalid_filter");
    return { ok: !errors.length, errors };
  }

  registerSaveParticipant({
    id: "aprs",
    label: t("set.aprs.title"),
    dirty: () => loaded && initial !== JSON.stringify(values()),
    validate,
    async save() {
      try {
        const res = await api("/api/aprs/config", values());
        if (!res.ok || !res.data.ok) {
          return {
            ok: false,
            errors: res.data.errors || [t("set.aprs.save_failed")],
          };
        }
        apply(res.data.settings);
        if (hooks.refresh) hooks.refresh();
        return { ok: true };
      } catch (_) {
        return { ok: false, errors: [t("set.aprs.save_failed")] };
      }
    },
  });

  api("/api/aprs/config").then((res) => {
    if (res.ok && res.data.ok) apply(res.data.settings);
    else diagnostics.textContent = t("set.aprs.load_failed");
  }).catch(() => {
    diagnostics.textContent = t("set.aprs.load_failed");
  });
  return box;
}
