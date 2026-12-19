// Station einrichten (Seite Einstellungen).
// Regel: keine Inline-Styles (CSP), el() setzt nur Text.

import { t, el, api, field, toast } from "./core.js";
import { confirmDialog } from "./mail.js";

const PING_MS = 2000;
const PING_TIMEOUT_MS = 180000;
const BAUD_OPTIONS = ["4800", "9600", "19200", "38400", "57600", "115200"];
const GPIO_OPTIONS = ["1", "2", "3", "4", "5", "6", "7", "8"];

function fillPttMethods(sel, includeCm108) {
  const opts = [
    el("option", { value: "cat", text: t("setup.ptt.cat") }),
    el("option", { value: "serial", text: t("setup.ptt.serial") }),
    el("option", { value: "vox", text: t("setup.ptt.vox") }),
  ];
  if (includeCm108) {
    opts.push(el("option", { value: "cm108", text: t("setup.ptt.cm108") }));
  }
  sel.replaceChildren(...opts);
}

function hidOptionLabel(d) {
  const dev = String(d.device || "");
  // Windows-HID-Pfade sind sehr lang; dort nur Label oder gekuerzten Pfad zeigen.
  const isWinPath = dev.startsWith("\\\\?\\");
  const base = isWinPath
    ? (d.label || (dev.length > 24 ? `${dev.slice(0, 24)}...` : dev))
    : (d.label ? `${d.label} (${dev})` : dev);
  const withCard = d.card ? `${base} - ${t("setup.ptt.hid_card", { card: d.card })}` : base;
  return d.writable === false ? `${withCard} (${t("setup.ptt.hid_readonly")})` : withCard;
}

// Passende Soundkarte zu einem HID-Geraet ueber Kennung oder ALSA-Kartennamen suchen
function findSoundCardForHid(hidDev, soundCards) {
  if (!hidDev || !hidDev.card) return "";
  const card = String(hidDev.card).toLowerCase();
  const match = (soundCards || []).find((c) => {
    const cid = String(c.id || "").toLowerCase();
    const clabel = String(c.label || "").toLowerCase();
    const cname = String(c.name || "").toLowerCase();
    return cid === card || cid.includes(`card=${card},`) || cid.endsWith(`card=${card}`)
      || clabel.startsWith(`${card}:`) || cname === card;
  });
  return match ? String(match.id || "") : "";
}

function modelOptionLabel(m) {
  if (m && m.id === "digirig-lite") return t("setup.cat.model_digirig_lite");
  return `${m.name} (${m.id})`;
}

function pickCm108Interface(interfaces) {
  if (!interfaces || !interfaces.length) return null;
  return interfaces.find((x) => x.id === "digirig-lite") || interfaces[0];
}

function findCardIdForInterface(iface, soundCards) {
  if (!iface || !iface.card) return "";
  const direct = (soundCards || []).find((c) => String(c.id || "") === String(iface.card));
  if (direct) return String(direct.id || "");
  return findSoundCardForHid({ card: iface.card }, soundCards);
}

function cardDisplayName(cardId, soundCards) {
  if (!cardId) return t("common.none");
  const found = (soundCards || []).find((c) => String(c.id || "") === String(cardId));
  return found ? (found.label || found.name || found.id) : String(cardId);
}

function fillHidSelect(sel, hidOpts, currentVal, customInput) {
  const seen = new Set();
  const nodes = [el("option", { value: "", text: t("common.none") })];
  seen.add("");
  for (const opt of hidOpts) {
    const val = String(opt.value || "");
    if (seen.has(val)) continue;
    seen.add(val);
    nodes.push(el("option", { value: val, text: String(opt.label || val), title: opt.title || null }));
  }
  nodes.push(el("option", { value: "__custom", text: t("radios.wiz.cm108.hid_custom") }));
  sel.replaceChildren(...nodes);
  const cur = String(currentVal || "");
  if (cur && !seen.has(cur)) {
    sel.value = "__custom";
    if (customInput) customInput.value = cur;
  } else {
    sel.value = cur;
    if (customInput) customInput.value = "";
  }
}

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
    nodes.push(el("option", { value: val, text: String(opt.label || val), title: opt.title || null }));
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

  const pttMethodSel = el("select", { "aria-label": t("setup.ptt.method") });
  fillPttMethods(pttMethodSel, false);
  const pttSerialSel = el("select", { "aria-label": t("setup.ptt.serial_port") });
  const pttLineSel = el("select", { "aria-label": t("setup.ptt.serial_line") }, [
    el("option", { value: "RTS", text: "RTS" }),
    el("option", { value: "DTR", text: "DTR" }),
  ]);
  const pttHidSel = el("select", { "aria-label": t("setup.ptt.hid_device") });
  const pttGpioSel = el("select", { "aria-label": t("setup.ptt.gpio") },
    GPIO_OPTIONS.map((g) => el("option", { value: g, text: g })));
  pttGpioSel.value = "3";

  const pttHfMethodSel = el("select", { "aria-label": t("setup.ptt.method") });
  fillPttMethods(pttHfMethodSel, false);
  const pttHfSerialSel = el("select", { "aria-label": t("setup.ptt.serial_port") });
  const pttHfLineSel = el("select", { "aria-label": t("setup.ptt.serial_line") }, [
    el("option", { value: "RTS", text: "RTS" }),
    el("option", { value: "DTR", text: "DTR" }),
  ]);
  const pttHfHidSel = el("select", { "aria-label": t("setup.ptt.hid_device") });
  const pttHfGpioSel = el("select", { "aria-label": t("setup.ptt.gpio") },
    GPIO_OPTIONS.map((g) => el("option", { value: g, text: g })));
  pttHfGpioSel.value = "3";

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
  const digirigBanner = el("div", { class: "msg msg-info is-hidden" });
  const radioSection = el("div", { class: "stack setup-section" });
  const ax25Wrap = field(t("setup.ax25_baud"), ax25BaudSel);
  const hfAudioWrap = field(t("setup.audio.hf"), hfAudioSel);
  const vhfAudioWrap = field(t("setup.audio.vhf"), vhfAudioSel);
  const rigAddrWrap = field(t("setup.cat.rig_addr"), rigAddrInput);
  const civWrap = field(t("setup.cat.civ"), civInput);
  const pttHeading = el("h4", { text: t("setup.section.ptt") });
  // Funkgeraet-Auswahl bleibt auch bei CM108-PTT sichtbar (dort steht "Digirig Lite");
  // nur die CAT-Felder (Port, Baud, Adresse) entfallen ohne CAT
  const catDetailWrap = el("div", { class: "setup-grid" },
    field(t("setup.cat.serial"), catSerialSel),
    field(t("setup.cat.baud"), catBaudSel),
    rigAddrWrap,
    civWrap);
  const catBlock = el("div", { class: "stack" },
    el("h4", { text: t("setup.section.cat") }),
    el("div", { class: "setup-grid" }, field(t("setup.cat.model"), modelSel)),
    catDetailWrap);
  const pttSerialWrap = el("div", { class: "setup-grid" },
    field(t("setup.ptt.serial_port"), pttSerialSel),
    field(t("setup.ptt.serial_line"), pttLineSel));
  const pttHidCustomIn = el("input", {
    type: "text",
    class: "mono",
    maxlength: "260",
    autocomplete: "off",
    spellcheck: "false",
    "aria-label": t("radios.wiz.cm108.hid_path"),
  });
  const pttHidCustomWrap = field(t("radios.wiz.cm108.hid_path"), pttHidCustomIn);
  const pttHidWarn = el("p", { class: "msg msg-warn is-hidden", text: t("setup.ptt.hid_not_writable") });
  const pttHidNoneWin = el("p", { class: "msg msg-info is-hidden", text: t("setup.ptt.hid_none_win") });
  const pttDigirigMissingWarn = el("p", { class: "msg msg-warn is-hidden", text: t("setup.digirig.not_found") });
  const pttCm108Wrap = el("div", { class: "stack is-hidden" },
    el("div", { class: "setup-grid" },
      field(t("setup.ptt.hid_device"), pttHidSel),
      field(t("setup.ptt.gpio"), pttGpioSel)),
    pttHidCustomWrap,
    pttDigirigMissingWarn,
    pttHidWarn,
    pttHidNoneWin,
    el("p", { class: "msg msg-info", text: t("setup.ptt.cm108_hint") }));
  const pttHfSerialWrap = el("div", { class: "setup-grid" },
    field(t("setup.ptt.serial_port"), pttHfSerialSel),
    field(t("setup.ptt.serial_line"), pttHfLineSel));
  const pttHfHidWarn = el("p", { class: "msg msg-warn is-hidden", text: t("setup.ptt.hid_not_writable") });
  const pttHfHidNoneWin = el("p", { class: "msg msg-info is-hidden", text: t("setup.ptt.hid_none_win") });
  const pttHfCm108Wrap = el("div", { class: "stack is-hidden" },
    el("div", { class: "setup-grid" },
      field(t("setup.ptt.hid_device"), pttHfHidSel),
      field(t("setup.ptt.gpio"), pttHfGpioSel)),
    pttHfHidWarn,
    pttHfHidNoneWin,
    el("p", { class: "msg msg-info", text: t("setup.ptt.cm108_hint") }));
  const pttHfBlock = el("div", { class: "stack" },
    el("h4", { text: t("setup.section.ptt_hf") }),
    field(t("setup.ptt.method"), pttHfMethodSel),
    pttHfSerialWrap,
    pttHfCm108Wrap);
  const hamnetSection = el("div", { class: "stack setup-section" });
  const hamnetFields = el("div", { class: "stack" });

  let pttAutoFromDigirig = false;
  let pttBeforeDigirig = "vox";
  let digirigMissingMode = false;

  function currentPttHid() {
    return pttHidSel.value === "__custom" ? pttHidCustomIn.value.trim() : pttHidSel.value;
  }

  function suggestVhfAudioForCm108(force = false) {
    if (!data || pttMethodSel.value !== "cm108") return;
    if (!force && vhfAudioSel.value) return;
    const det = data.detected || {};
    const interfaces = det.cm108_interfaces || [];
    const curHid = currentPttHid();
    const iface = interfaces.find((x) => x.hid === curHid) || (!curHid ? pickCm108Interface(interfaces) : null);
    if (iface) {
      const cardId = findCardIdForInterface(iface, det.sound_cards);
      if (cardId) {
        vhfAudioSel.value = cardId;
        return;
      }
    }
    const hidList = det.hid_devices || [];
    const dev = hidList.find((d) => d.device === curHid)
      || (!curHid && hidList.length === 1 ? hidList[0] : null);
    if (!dev) return;
    const cardId = findSoundCardForHid(dev, det.sound_cards);
    if (cardId) vhfAudioSel.value = cardId;
  }

  function applyDigirigSelection(iface) {
    const hasCm108 = [...pttMethodSel.options].some((o) => o.value === "cm108");
    if (hasCm108) {
      if (!pttAutoFromDigirig) pttBeforeDigirig = pttMethodSel.value || "vox";
      pttMethodSel.value = "cm108";
      pttAutoFromDigirig = true;
    }
    if (!radioModeSel.value || radioModeSel.value === "hf") {
      radioModeSel.value = "vhf";
    }
    if (iface) {
      digirigMissingMode = false;
      if (iface.hid) {
        if (![...pttHidSel.options].some((o) => o.value === iface.hid)) {
          const customOpt = pttHidSel.querySelector('option[value="__custom"]');
          pttHidSel.insertBefore(el("option", { value: iface.hid, text: iface.hid }), customOpt);
        }
        pttHidSel.value = iface.hid;
      }
      const gpio = String(iface.gpio || "3");
      pttGpioSel.value = GPIO_OPTIONS.includes(gpio) ? gpio : "3";
      suggestVhfAudioForCm108(true);
    } else {
      digirigMissingMode = true;
      const hidList = (data && data.detected && data.detected.hid_devices) || [];
      if (hidList.length === 0) pttHidSel.value = "__custom";
    }
    updateVisibility();
  }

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
    const isCm108 = pttMethodSel.value === "cm108";
    const isHfCm108 = pttHfMethodSel.value === "cm108";
    const hideCat = isCm108 && (!isBoth || isHfCm108);
    toggleHidden(catDetailWrap, hideCat);
    if (hideCat && [...modelSel.options].some((o) => o.value === "digirig-lite")) {
      // CM108-PTT bedeutet kein CAT: die Auswahl zeigt das passende Geraet
      if (modelSel.value !== "digirig-lite") modelSel.value = "digirig-lite";
    }
    pttHeading.textContent = isBoth ? t("setup.section.ptt_vhf") : t("setup.section.ptt");
    toggleHidden(pttSerialWrap, pttMethodSel.value !== "serial");
    toggleHidden(pttCm108Wrap, !isCm108);
    toggleHidden(pttHidCustomWrap, !isCm108 || pttHidSel.value !== "__custom");
    toggleHidden(pttDigirigMissingWarn, !isCm108 || !digirigMissingMode);
    toggleHidden(pttHfBlock, !isBoth);
    toggleHidden(pttHfSerialWrap, pttHfMethodSel.value !== "serial");
    toggleHidden(pttHfCm108Wrap, !isHfCm108);

    const isLinux = Boolean(data.detected && data.detected.platform === "linux");
    const hidList = (data.detected && data.detected.hid_devices) || [];
    const interfaces = (data.detected && data.detected.cm108_interfaces) || [];
    const curHid = currentPttHid();
    const selHid = hidList.find((d) => d.device === curHid);
    const selIface = interfaces.find((x) => x.hid === curHid);
    const hidReadonly = (selHid && selHid.writable === false) || (selIface && selIface.writable === false);
    toggleHidden(pttHidWarn, !isLinux || !isCm108 || !hidReadonly);
    toggleHidden(pttHidNoneWin, !isWin || !isCm108 || hidList.length > 0 || digirigMissingMode);
    const selHfHid = hidList.find((d) => d.device === pttHfHidSel.value);
    toggleHidden(pttHfHidWarn, !isLinux || !isHfCm108 || !selHfHid || selHfHid.writable !== false);
    toggleHidden(pttHfHidNoneWin, !isWin || !isHfCm108 || hidList.length > 0);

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
      const isBoth = radioModeSel.value === "both";
      const hideCat = pttMethodSel.value === "cm108" && (!isBoth || pttHfMethodSel.value === "cm108");
      payload.cat = hideCat ? {
        model: modelSel.value === "digirig-lite" ? "digirig-lite" : "",
        serial_port: "",
        serial_baud: "",
        rig_addr: "",
        civ: "",
      } : {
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
        hid_device: currentPttHid(),
        gpio: pttGpioSel.value,
      };
      if (isBoth) {
        payload.ptt_hf = {
          method: pttHfMethodSel.value,
          serial_port: pttHfSerialSel.value,
          serial_line: pttHfLineSel.value,
          hid_device: pttHfHidSel.value,
          gpio: pttHfGpioSel.value,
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

    const modelOpts = models.map((m) => ({ value: m.id, label: modelOptionLabel(m) }));
    fillSelectWithCustom(modelSel, modelOpts, st.cat.model, t("setup.cat.none"));

    const serOpts = (det.serial_ports || []).map((p) => ({ value: p.device, label: p.label ? `${p.label} (${p.device})` : p.device }));
    fillSelectWithCustom(catSerialSel, serOpts, st.cat.serial_port, t("common.none"));
    catBaudSel.value = st.cat.serial_baud || "";
    rigAddrInput.value = st.cat.rig_addr || "";
    civInput.value = st.cat.civ || "";

    const hasCm108 = det.platform === "linux" || det.platform === "windows";
    fillPttMethods(pttMethodSel, hasCm108);
    fillPttMethods(pttHfMethodSel, hasCm108);
    const hidOpts = (det.hid_devices || []).map((d) => ({ value: d.device, label: hidOptionLabel(d), title: d.device || "" }));

    pttAutoFromDigirig = false;
    digirigMissingMode = false;
    toggleHidden(digirigBanner, true);
    pttHidCustomIn.placeholder = det.platform === "windows"
      ? "\\\\?\\hid#vid_0d8c&pid_0012&mi_03#..."
      : "/dev/hidraw0";

    const ptt = st.ptt || {};
    pttMethodSel.value = (ptt.method === "cm108" && !hasCm108) ? "vox" : (ptt.method || "vox");
    fillSelectWithCustom(pttSerialSel, serOpts, ptt.serial_port, t("common.none"));
    pttLineSel.value = ptt.serial_line || "RTS";
    fillHidSelect(pttHidSel, hidOpts, ptt.hid_device || "", pttHidCustomIn);
    pttGpioSel.value = GPIO_OPTIONS.includes(String(ptt.gpio || "")) ? String(ptt.gpio) : "3";

    const pttHf = st.ptt_hf || ptt;
    pttHfMethodSel.value = (pttHf.method === "cm108" && !hasCm108) ? "vox" : (pttHf.method || "vox");
    fillSelectWithCustom(pttHfSerialSel, serOpts, pttHf.serial_port, t("common.none"));
    pttHfLineSel.value = pttHf.serial_line || "RTS";
    fillSelectWithCustom(pttHfHidSel, hidOpts, pttHf.hid_device || "", t("common.none"));
    pttHfGpioSel.value = GPIO_OPTIONS.includes(String(pttHf.gpio || "")) ? String(pttHf.gpio) : "3";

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
  modelSel.addEventListener("change", () => {
    if (!data) return;
    if (modelSel.value === "digirig-lite") {
      const interfaces = (data.detected && data.detected.cm108_interfaces) || [];
      applyDigirigSelection(pickCm108Interface(interfaces));
      return;
    }
    digirigMissingMode = false;
    if (pttAutoFromDigirig) {
      pttMethodSel.value = pttBeforeDigirig || "vox";
      pttAutoFromDigirig = false;
    }
    updateVisibility();
  });
  pttMethodSel.addEventListener("change", () => {
    pttAutoFromDigirig = false;
    if (pttMethodSel.value !== "cm108") {
      digirigMissingMode = false;
      // ohne CM108-PTT ist "Digirig Lite" nicht mehr passend: Auswahl leeren
      if (modelSel.value === "digirig-lite") modelSel.value = "";
    }
    suggestVhfAudioForCm108();
    updateVisibility();
  });
  pttHidSel.addEventListener("change", () => {
    if (pttHidSel.value && pttHidSel.value !== "__custom") digirigMissingMode = false;
    suggestVhfAudioForCm108();
    updateVisibility();
  });
  pttHfMethodSel.addEventListener("change", updateVisibility);
  pttHfHidSel.addEventListener("change", updateVisibility);
  hnEnabledCb.addEventListener("change", updateVisibility);

  radioSection.replaceChildren(
    el("h3", { text: t("setup.section.radio") }),
    digirigBanner,
    el("div", { class: "setup-grid" },
      field(t("setup.radio_mode"), radioModeSel, t("setup.rmode.hint")),
      ax25Wrap),
    el("div", { class: "setup-grid" }, hfAudioWrap, vhfAudioWrap),
    catBlock,
    pttHeading,
    field(t("setup.ptt.method"), pttMethodSel),
    pttSerialWrap,
    pttCm108Wrap,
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
      // Frische Installation: Digirig Lite automatisch vorwaehlen, ohne zu speichern
      const st = data.state || {};
      const det = data.detected || {};
      const interfaces = det.cm108_interfaces || [];
      const noCat = !st.cat || !st.cat.model;
      const noPtt = !st.ptt || !st.ptt.method || st.ptt.method === "vox";
      if (installSel.value === "radio" && noCat && noPtt && interfaces.length > 0) {
        const digirig = interfaces.find((x) => x.id === "digirig-lite");
        if (digirig) {
          if ([...modelSel.options].some((o) => o.value === "digirig-lite")) {
            modelSel.value = "digirig-lite";
          }
          applyDigirigSelection(digirig);
          const cardName = cardDisplayName(vhfAudioSel.value || digirig.card, det.sound_cards);
          digirigBanner.replaceChildren(
            el("p", { text: t("setup.digirig.detected", { gpio: pttGpioSel.value || "3", card: cardName }) }),
          );
          toggleHidden(digirigBanner, false);
          if (typeof hooks.onChange === "function") hooks.onChange();
        } else {
          const gen = interfaces[0];
          digirigBanner.replaceChildren(
            el("p", { text: t("setup.cm108.detected", { name: gen.name || "CM108" }) }),
            el("div", { class: "dialog-actions" },
              el("button", {
                type: "button",
                class: "btn btn-primary",
                text: t("setup.cm108.setup_btn"),
                onclick: () => {
                  applyDigirigSelection(gen);
                  toggleHidden(digirigBanner, true);
                  if (typeof hooks.onChange === "function") hooks.onChange();
                },
              })),
          );
          toggleHidden(digirigBanner, false);
        }
      }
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
