// Station einrichten (Seite Einstellungen).
// Regel: keine Inline-Styles (CSP), el() setzt nur Text.

import { t, el, api, field, toast } from "./core.js";
import { confirmDialog } from "./mail.js";

const PING_MS = 2000;
const PING_TIMEOUT_MS = 180000;
const BAUD_OPTIONS = ["4800", "9600", "19200", "38400", "57600", "115200"];

function toggleHidden(node, hide) {
  if (!node) return;
  node.classList.toggle("is-hidden", Boolean(hide));
}

function fillSelectWithCustom(sel, options, currentVal, emptyLabel) {
  const seen = new Set();
  const nodes = [];
  if (emptyLabel !== null) {
    nodes.push(el("option", { value: "", text: emptyLabel }));
    seen.add("");
  }
  for (const opt of options) {
    const val = String(opt.value || "");
    if (seen.has(val)) continue;
    seen.add(val);
    nodes.push(el("option", { value: val, text: String(opt.label || val) }));
  }
  const cur = String(currentVal || "");
  if (cur && !seen.has(cur)) {
    nodes.push(el("option", { value: cur, text: cur }));
  }
  sel.replaceChildren(...nodes);
  sel.value = cur;
}

export function restartDestination(payload, current = location.href) {
  const web = payload?.web;
  const url = new URL(current);
  if (web?.mode === "off") return { url: null, reason: "off" };
  if (web?.mode === "local" && !["localhost", "127.0.0.1", "[::1]"].includes(url.hostname)) {
    return { url: null, reason: "local" };
  }
  if (web?.port) url.port = String(web.port);
  return { url: url.href, reason: "" };
}

export function startRestartOverlay(destination = { url: location.href }, previousBoot = null) {
  let sawOutage = false;
  const started = Date.now();
  const msg = el("p", { class: "upd-restart-msg muted", text: t("upd.restart.wait") });
  const reloadBtn = el("button", {
    type: "button",
    class: "btn btn-primary upd-restart-reload",
    hidden: true,
    text: t("upd.reload_btn"),
    onclick: () => { if (destination.url) location.assign(destination.url); },
  });
  const overlay = el("div", {
    id: "setup-restart-overlay",
    class: "upd-restart-overlay",
    role: "alertdialog",
    "aria-modal": "true",
    "aria-labelledby": "setup-restart-title",
  }, el("div", { class: "card upd-restart-card" },
    el("div", { class: "upd-spinner", "aria-hidden": "true" }),
    el("h2", { id: "setup-restart-title", text: t("setup.restart.title") }),
    msg,
    reloadBtn));
  if (!destination.url) {
    msg.textContent = t(`setup.restart.${destination.reason}`);
    overlay.querySelector(".upd-spinner").remove();
    document.body.append(overlay);
    return;
  }
  const target = new URL(destination.url);
  const moved = target.origin !== location.origin;
  if (moved) overlay.querySelector(".upd-restart-card").append(
    el("a", { class: "btn btn-primary", href: target.href, text: t("setup.restart.address") }));
  document.body.append(overlay);

  const poll = async () => {
    if (Date.now() - started >= PING_TIMEOUT_MS) {
      msg.textContent = t("upd.restart.timeout");
      msg.classList.add("upd-restart-timeout");
      reloadBtn.hidden = false;
      return;
    }
    try {
      const res = await fetch("/api/ping", { cache: "no-store" });
      if (res.ok) {
        const info = await res.json();
        if (!moved && (previousBoot !== null ? info.boot !== previousBoot : sawOutage)) {
          location.assign(target.href);
          return;
        }
      } else {
        sawOutage = true;
      }
    } catch (_) {
      sawOutage = true;
    }
    if (moved && sawOutage) { location.assign(target.href); return; }
    setTimeout(poll, PING_MS);
  };
  setTimeout(poll, PING_MS);
}

export function renderStationSetup(container, hooks = {}) {
  const form = el("form", { class: "stack setup-form", onsubmit: (ev) => ev.preventDefault() });
  const statusArea = el("div", { class: "stack" });
  const previewArea = el("div", { class: "stack" });
  container.replaceChildren(el("p", { class: "muted", text: t("setup.loading") }));

  let data = null;
  let lastPayload = null;
  let initialPayload = null;
  let originalCall = "";
  let originalSsid = 0;

  // Eingabefelder
  const callInput = el("input", { type: "text", class: "mono", autocomplete: "off", spellcheck: "false", maxlength: "12" });
  const ssidSel = el("select", { "aria-label": t("setup.ssid") },
    Array.from({ length: 16 }, (_, i) => i).filter((i) => i !== 7).map((i) =>
      el("option", { value: String(i), text: String(i) })));

  const installSel = el("select", { "aria-label": t("setup.install_type") }, [
    el("option", { value: "meshcom", text: t("setup.type.meshcom") }),
    el("option", { value: "radio", text: t("setup.type.radio") }),
    el("option", { value: "hamnet", text: t("setup.type.hamnet") }),
  ]);

  const radioModeSel = el("select", { "aria-label": t("setup.radio_mode") }, [
    el("option", { value: "hf", text: t("setup.rmode.hf") }),
    el("option", { value: "vhf", text: t("setup.rmode.vhf") }),
    el("option", { value: "both", text: t("setup.rmode.both") }),
    el("option", { value: "auto", text: t("setup.rmode.auto") }),
  ]);
  const ax25BaudSel = el("select", { "aria-label": t("setup.ax25_baud") }, [
    el("option", { value: "2400", text: "2400 Bd (FX.25 QPSK)" }),
    el("option", { value: "1200", text: "1200 Bd (FX.25 AFSK)" }),
  ]);

  const hfAudioSel = el("select", { "aria-label": t("setup.audio.hf") });
  const vhfAudioSel = el("select", { "aria-label": t("setup.audio.vhf") });

  const modelSel = el("select", { "aria-label": t("setup.cat.model") });
  const catSerialSel = el("select", { "aria-label": t("setup.cat.serial") });
  const catBaudSel = el("select", { "aria-label": t("setup.cat.baud") }, [
    el("option", { value: "", text: t("setup.cat.baud_auto") }),
    ...BAUD_OPTIONS.map((b) => el("option", { value: b, text: b })),
  ]);
  const rigAddrInput = el("input", { type: "text", class: "mono", placeholder: "127.0.0.1:4532", spellcheck: "false" });
  const civInput = el("input", { type: "text", class: "mono", placeholder: "COM3:19200:88", spellcheck: "false" });

  const pttMethodSel = el("select", { "aria-label": t("setup.ptt.method") }, [
    el("option", { value: "cat", text: t("setup.ptt.cat") }),
    el("option", { value: "serial", text: t("setup.ptt.serial") }),
    el("option", { value: "vox", text: t("setup.ptt.vox") }),
  ]);
  const pttSerialSel = el("select", { "aria-label": t("setup.ptt.serial_port") });
  const pttLineSel = el("select", { "aria-label": t("setup.ptt.serial_line") }, [
    el("option", { value: "RTS", text: "RTS" }),
    el("option", { value: "DTR", text: "DTR" }),
  ]);

  const pttHfMethodSel = el("select", { "aria-label": t("setup.ptt.method") }, [
    el("option", { value: "cat", text: t("setup.ptt.cat") }),
    el("option", { value: "serial", text: t("setup.ptt.serial") }),
    el("option", { value: "vox", text: t("setup.ptt.vox") }),
  ]);
  const pttHfSerialSel = el("select", { "aria-label": t("setup.ptt.serial_port") });
  const pttHfLineSel = el("select", { "aria-label": t("setup.ptt.serial_line") }, [
    el("option", { value: "RTS", text: "RTS" }),
    el("option", { value: "DTR", text: "DTR" }),
  ]);

  const hnEnabledCb = el("input", { type: "checkbox" });
  const hnHostInput = el("input", { type: "text", class: "mono", placeholder: "dl4qb.ikev2.hamnet.cloud", spellcheck: "false" });
  const hnPortInput = el("input", { type: "number", class: "mono", min: "1", max: "65535" });
  const hnSecretInput = el("input", { type: "password", autocomplete: "new-password" });
  const hnClearCb = el("input", { type: "checkbox" });
  const hnClearWrap = el("label", { class: "mesh-toggle" }, hnClearCb, el("span", { text: t("setup.hamnet.clear_key") }));

  const webModeSel = el("select", { "aria-label": t("setup.web.mode") }, [
    el("option", { value: "local", text: t("setup.web.local") }),
    el("option", { value: "lan", text: t("setup.web.lan") }),
    el("option", { value: "off", text: t("setup.web.off") }),
  ]);
  const webPortInput = el("input", { type: "number", class: "mono", min: "1", max: "65535" });

  // Gruppencontainer fuer gezieltes Ein-/Ausblenden
  const customNotice = el("div", { class: "msg msg-info is-hidden" });
  const radioSection = el("div", { class: "stack setup-section" });
  const ax25Wrap = field(t("setup.ax25_baud"), ax25BaudSel);
  const hfAudioWrap = field(t("setup.audio.hf"), hfAudioSel);
  const vhfAudioWrap = field(t("setup.audio.vhf"), vhfAudioSel);
  const rigAddrWrap = field(t("setup.cat.rig_addr"), rigAddrInput);
  const civWrap = field(t("setup.cat.civ"), civInput);
  const pttHeading = el("h4", { text: t("setup.section.ptt") });
  const pttSerialWrap = el("div", { class: "setup-grid" },
    field(t("setup.ptt.serial_port"), pttSerialSel),
    field(t("setup.ptt.serial_line"), pttLineSel));
  const pttHfSerialWrap = el("div", { class: "setup-grid" },
    field(t("setup.ptt.serial_port"), pttHfSerialSel),
    field(t("setup.ptt.serial_line"), pttHfLineSel));
  const pttHfBlock = el("div", { class: "stack" },
    el("h4", { text: t("setup.section.ptt_hf") }),
    field(t("setup.ptt.method"), pttHfMethodSel),
    pttHfSerialWrap);
  const hamnetSection = el("div", { class: "stack setup-section" });
  const hamnetFields = el("div", { class: "stack" });

  function updateVisibility() {
    if (!data) return;
    const itype = installSel.value;
    const rmode = radioModeSel.value;
    const isRadio = itype === "radio";
    const isWin = data.detected && data.detected.platform === "windows";
    toggleHidden(radioSection, !isRadio);
    toggleHidden(ax25Wrap, !isRadio || !["vhf", "both", "auto"].includes(rmode));
    toggleHidden(hfAudioWrap, !isRadio || !["hf", "both", "auto"].includes(rmode));
    toggleHidden(vhfAudioWrap, !isRadio || !["vhf", "both", "auto"].includes(rmode));
    toggleHidden(rigAddrWrap, isWin);
    toggleHidden(civWrap, !isWin);
    const isBoth = rmode === "both";
    pttHeading.textContent = isBoth ? t("setup.section.ptt_vhf") : t("setup.section.ptt");
    toggleHidden(pttSerialWrap, pttMethodSel.value !== "serial");
    toggleHidden(pttHfBlock, !isBoth);
    toggleHidden(pttHfSerialWrap, pttHfMethodSel.value !== "serial");

    const hnLocked = itype === "hamnet";
    if (hnLocked) hnEnabledCb.checked = true;
    hnEnabledCb.disabled = hnLocked;
    toggleHidden(hamnetFields, !hnEnabledCb.checked);
    toggleHidden(hamnetSection, Boolean(data.state && data.state.has_hamnet_server));
  }

  function buildPayload() {
    const itype = installSel.value;
    const payload = {
      callsign: callInput.value.trim().toUpperCase(),
      ssid: Number(ssidSel.value || 0),
      install_type: itype,
      web: {
        mode: webModeSel.value,
        port: Number(webPortInput.value || 8780),
      },
    };
    if (itype === "radio") {
      payload.radio_mode = radioModeSel.value;
      payload.ax25_baud = ax25BaudSel.value;
      payload.audio = {
        hf_device: hfAudioSel.value,
        vhf_device: vhfAudioSel.value,
      };
      payload.cat = {
        model: modelSel.value,
        serial_port: catSerialSel.value,
        serial_baud: catBaudSel.value,
        rig_addr: rigAddrInput.value.trim(),
        civ: civInput.value.trim(),
      };
      payload.ptt = {
        method: pttMethodSel.value,
        serial_port: pttSerialSel.value,
        serial_line: pttLineSel.value,
      };
      if (radioModeSel.value === "both") {
        payload.ptt_hf = {
          method: pttHfMethodSel.value,
          serial_port: pttHfSerialSel.value,
          serial_line: pttHfLineSel.value,
        };
      }
    }
    if (!data.state.has_hamnet_server) {
      payload.hamnet = {
        enabled: itype === "hamnet" ? true : hnEnabledCb.checked,
        host: hnHostInput.value.trim(),
        port: Number(hnPortInput.value || 8093),
        secret: hnSecretInput.value,
        clear_secret: hnClearCb.checked,
      };
    }
    if (payload.callsign === originalCall && payload.ssid === originalSsid) {
      delete payload.callsign;
      delete payload.ssid;
    }
    return payload;
  }

  function renderHints(hints) {
    if (!hints || !hints.length) return [];
    return hints.map((h) => el("pre", { class: "msg msg-warn setup-hint mono", text: h }));
  }

  async function doRestart(force, out) {
    const before = await api("/api/ping");
    const destination = restartDestination(lastPayload);
    const r = await api("/api/setup/restart", { force: Boolean(force) });
    if (r.ok && r.data.manual_restart) {
      out.replaceChildren(el("p", { class: "msg msg-warn", text: t("setup.restart.manual") }));
      return false;
    }
    if (r.ok && r.data.restarting) {
      startRestartOverlay(destination, before.data?.boot ?? null);
      return true;
    }
    if (r.status === 409 && r.data && r.data.blocked) {
      const items = (r.data.blockers || []).map((b) =>
        el("li", { text: b.detail ? `${b.kind}: ${b.detail}` : t("setup.restart.tx_busy") }));
      const nodes = [
        el("p", { class: "msg msg-warn", text: t("setup.restart.blocked") }),
        el("ul", { class: "setup-changes" }, ...items),
      ];
      if (r.data.can_force) {
        nodes.push(el("button", {
          type: "button",
          class: "btn btn-danger",
          text: t("setup.restart.force"),
          onclick: async (ev) => { ev.currentTarget.disabled = true; await doRestart(true, out); },
        }));
      }
      out.replaceChildren(...nodes);
      return false;
    }
    toast(t("cmd.error"), "warn");
    out.replaceChildren(el("p", { class: "msg msg-warn", text: t("cmd.error") }));
    return false;
  }

  async function runPreview() {
    const payload = buildPayload();
    if (payload.web && payload.web.mode === "off" && data.state.web.mode !== "off") {
      confirmDialog(t("setup.web.off_confirm"), t("setup.preview"), () => fetchPreview(payload));
    } else {
      await fetchPreview(payload);
    }
  }

  async function fetchPreview(payload) {
    lastPayload = payload;
    previewArea.replaceChildren(el("p", { class: "muted", text: t("setup.checking") }));
    const r = await api("/api/setup/preview", payload);
    if (!r.ok || !r.data.ok) {
      const errs = (r.data && r.data.errors) || [t("cmd.error")];
      previewArea.replaceChildren(...errs.map((e) => el("p", { class: "msg msg-warn", text: e })));
      return { ok: false, errors: errs };
    }
    const changes = r.data.changes || [];
    const hints = r.data.hints || [];
    const nodes = [];
    if (changes.length) {
      nodes.push(el("h3", { text: t("setup.changes.title") }));
      nodes.push(el("ul", { class: "setup-changes" }, ...changes.map((c) =>
        el("li", {},
          el("span", { class: "mono", text: `${c.file}: ${c.label || c.key}` }),
          el("span", { text: ` (${c.old || "–"} \u2192 ${c.new || "–"})` })))));
      nodes.push(el("p", { class: "msg msg-info", text: r.data.restart_required
        ? t("setup.apply_restart") : t("setup.apply") }));
    } else {
      nodes.push(el("p", { class: "msg msg-info", text: t("setup.changes.none") }));
    }
    nodes.push(...renderHints(hints));
    previewArea.replaceChildren(...nodes);
    return { ok: true, data: r.data };
  }

  async function runApply() {
    if (!lastPayload) return;
    const r = await api("/api/setup/apply", lastPayload);
    if (!r.ok || !r.data.ok) {
      const errs = (r.data && r.data.errors) || [t("cmd.error")];
      previewArea.replaceChildren(...errs.map((e) => el("p", { class: "msg msg-warn", text: e })));
      return { ok: false, errors: errs };
    }
    toast(t("setup.saved"), "ok");
    const nodes = [el("p", { class: "msg msg-ok", text: t("setup.saved") })];
    if (r.data.backups && r.data.backups.length) {
      nodes.push(el("p", { class: "muted mono", text: t("setup.backups", { files: r.data.backups.join(", ") }) }));
    }
    nodes.push(...renderHints(r.data.hints || []));
    if (r.data.restart_required) {
      previewArea.replaceChildren(...nodes, el("p", { class: "msg msg-info", text: t("setup.restart.needed") }));
      const restarted = await doRestart(false, previewArea);
      return { ok: true, restart_required: true, restarting: restarted };
    }
    previewArea.replaceChildren(...nodes);
    originalCall = callInput.value.trim().toUpperCase();
    originalSsid = Number(ssidSel.value || 0);
    initialPayload = buildPayload();
    return { ok: true, restart_required: false };
  }

  function populate() {
    const st = data.state;
    const det = data.detected || {};
    const models = data.models || [];

    callInput.value = st.callsign || "";
    ssidSel.value = String(st.ssid || 0);
    installSel.value = st.install_type || "radio";

    if (st.radio_mode === "custom") {
      if (![...radioModeSel.options].some((o) => o.value === "custom")) {
        radioModeSel.append(el("option", { value: "custom", text: t("setup.rmode.custom") }));
      }
      customNotice.textContent = t("setup.custom_notice", { ports: (st.custom_ports || []).join(", ") });
      toggleHidden(customNotice, false);
    } else {
      toggleHidden(customNotice, true);
    }
    radioModeSel.value = st.radio_mode || "hf";
    ax25BaudSel.value = st.ax25_baud || "2400";

    const cardOpts = (det.sound_cards || []).map((c) => ({ value: c.id, label: c.label || c.name || c.id }));
    fillSelectWithCustom(hfAudioSel, cardOpts, st.audio.hf_device, t("common.none"));
    fillSelectWithCustom(vhfAudioSel, cardOpts, st.audio.vhf_device, t("common.none"));

    const modelOpts = models.map((m) => ({ value: m.id, label: `${m.name} (${m.id})` }));
    fillSelectWithCustom(modelSel, modelOpts, st.cat.model, t("setup.cat.none"));

    const serOpts = (det.serial_ports || []).map((p) => ({ value: p.device, label: p.label ? `${p.label} (${p.device})` : p.device }));
    fillSelectWithCustom(catSerialSel, serOpts, st.cat.serial_port, t("common.none"));
    catBaudSel.value = st.cat.serial_baud || "";
    rigAddrInput.value = st.cat.rig_addr || "";
    civInput.value = st.cat.civ || "";

    pttMethodSel.value = st.ptt.method || "vox";
    fillSelectWithCustom(pttSerialSel, serOpts, st.ptt.serial_port, t("common.none"));
    pttLineSel.value = st.ptt.serial_line || "RTS";

    const pttHf = st.ptt_hf || st.ptt;
    pttHfMethodSel.value = pttHf.method || "vox";
    fillSelectWithCustom(pttHfSerialSel, serOpts, pttHf.serial_port, t("common.none"));
    pttHfLineSel.value = pttHf.serial_line || "RTS";

    hnEnabledCb.checked = Boolean(st.hamnet.enabled);
    hnHostInput.value = st.hamnet.host || "";
    hnPortInput.value = String(st.hamnet.port || 8093);
    hnSecretInput.value = "";
    hnSecretInput.placeholder = st.hamnet.key_set ? t("set.secret.set") : t("set.secret.empty");
    hnClearCb.checked = false;
    toggleHidden(hnClearWrap, !st.hamnet.key_set);

    webModeSel.value = st.web.mode || "local";
    webPortInput.value = String(st.web.port || 8780);

    updateVisibility();
  }

  installSel.addEventListener("change", updateVisibility);
  radioModeSel.addEventListener("change", updateVisibility);
  pttMethodSel.addEventListener("change", updateVisibility);
  pttHfMethodSel.addEventListener("change", updateVisibility);
  hnEnabledCb.addEventListener("change", updateVisibility);

  radioSection.replaceChildren(
    el("h3", { text: t("setup.section.radio") }),
    el("div", { class: "setup-grid" },
      field(t("setup.radio_mode"), radioModeSel, t("setup.rmode.hint")),
      ax25Wrap),
    el("div", { class: "setup-grid" }, hfAudioWrap, vhfAudioWrap),
    el("h4", { text: t("setup.section.cat") }),
    el("div", { class: "setup-grid" },
      field(t("setup.cat.model"), modelSel),
      field(t("setup.cat.serial"), catSerialSel),
      field(t("setup.cat.baud"), catBaudSel),
      rigAddrWrap,
      civWrap),
    pttHeading,
    field(t("setup.ptt.method"), pttMethodSel),
    pttSerialWrap,
    pttHfBlock);

  hamnetFields.replaceChildren(
    el("div", { class: "setup-grid" },
      field(t("setup.hamnet.host"), hnHostInput),
      field(t("setup.hamnet.port"), hnPortInput)),
    field(t("setup.hamnet.key"), hnSecretInput),
    hnClearWrap);

  hamnetSection.replaceChildren(
    el("h3", { text: t("setup.section.hamnet") }),
    el("label", { class: "mesh-toggle" }, hnEnabledCb, el("span", { text: t("setup.hamnet.enabled") })),
    el("p", { class: "msg msg-warn", text: t("setup.hamnet.requirements") }),
    el("a", { href: "mailto:dl4qb@darc.de?subject=HAMNET-Aktivierungsschl%C3%BCssel", text: t("setup.hamnet.request_key") }),
    hamnetFields);

  form.replaceChildren(
    customNotice,
    el("div", { class: "setup-grid" },
      field(t("setup.callsign"), callInput),
      field(t("setup.ssid"), ssidSel),
      field(t("setup.install_type"), installSel)),
    radioSection,
    hamnetSection,
    el("div", { class: "stack setup-section" },
      el("h3", { text: t("setup.section.web") }),
      el("div", { class: "setup-grid" },
        field(t("setup.web.mode"), webModeSel),
        field(t("setup.web.port"), webPortInput))),
    statusArea,
    previewArea);
  if (typeof hooks.onChange === "function") {
    form.addEventListener("input", hooks.onChange);
    form.addEventListener("change", hooks.onChange);
  }

  let loadGen = 0;
  function setLoadState(nextState) {
    if (typeof hooks.onStateChange === "function") hooks.onStateChange(nextState);
  }
  function loadSetup() {
    const gen = ++loadGen;
    setLoadState("loading");
    container.replaceChildren(el("p", { class: "muted", text: t("setup.loading") }));
    return api("/api/setup").then((r) => {
      if (gen !== loadGen) return;
      if (!r.ok || !r.data || !r.data.ok) {
        setLoadState("error");
        container.replaceChildren(
          el("div", { class: "stack" },
            el("p", { class: "msg msg-warn", text: t("cmd.error") }),
            el("div", {},
              el("button", { type: "button", class: "btn btn-small", onclick: loadSetup }, t("common.reload")))));
        return;
      }
      data = r.data;
      container.replaceChildren(form);
      populate();
      originalCall = String(data.state.callsign || "").toUpperCase();
      originalSsid = Number(data.state.ssid || 0);
      initialPayload = buildPayload();
      if (typeof hooks.registerSave === "function") {
      hooks.registerSave({
        id: "station-setup",
        label: t("setup.title"),
        dirty: () => JSON.stringify(buildPayload()) !== JSON.stringify(initialPayload),
        validate: async () => {
          const payload = buildPayload();
          const result = await fetchPreview(payload);
          if (!result || !result.ok) return { ok: false, errors: (result && result.errors) || [t("cmd.error")] };
          const confirmations = [];
          if (payload.web && payload.web.mode === "off" && data.state.web.mode !== "off") {
            confirmations.push(t("setup.web.off_confirm"));
          }
          const hamnetEnabled = payload.install_type === "hamnet"
            || Boolean(payload.hamnet && payload.hamnet.enabled);
          const hamnetChanged = payload.install_type === "hamnet"
            || Boolean(payload.hamnet && (
              payload.hamnet.enabled !== data.state.hamnet.enabled
              || payload.hamnet.host !== data.state.hamnet.host
              || Number(payload.hamnet.port) !== Number(data.state.hamnet.port)
              || Boolean(payload.hamnet.secret)
            ));
          const enabling = hamnetEnabled && hamnetChanged;
          if (enabling) {
            const check = await api("/api/setup/hamnet-check", payload);
            if (!check.ok || !check.data.ok) {
              return { ok: false, errors: [(check.data && check.data.error) || t("setup.hamnet.check.failed")] };
            }
            if (check.data.key_valid === false) {
              return { ok: false, errors: [t("setup.hamnet.key.invalid")] };
            }
            if (check.data.reachable) {
              previewArea.append(el("p", { class: "msg msg-ok", text: t("setup.hamnet.check.ok") }));
            } else {
              const lines = (check.data.results || []).map((item) => `${item.level.toUpperCase()}: ${item.text}`);
              previewArea.append(
                el("p", { class: "msg msg-warn", text: t("setup.hamnet.check.warn") }),
                el("ul", { class: "setup-changes" }, ...lines.map((line) => el("li", { text: line }))));
              confirmations.push(t("setup.hamnet.check.confirm", { results: lines.join("\n") }));
            }
          }
          return confirmations.length ? { ok: true, confirmation: confirmations } : { ok: true };
        },
        save: runApply,
      });
    }
    setLoadState("ready");
    });
  }
  loadSetup();
}
