// Meine Funkgeraete: Profile verwalten und ein neues Geraet einrichten.
// Regel: keine Inline-Styles (CSP), el() setzt nur Text, nie HTML.

import { state, t, el, icon, field, api, toast, go } from "./core.js";
import { confirmDialog } from "./mail.js";
import { audioPanel } from "./audio.js";

const BAUD_OPTIONS = ["4800", "9600", "19200", "38400", "57600", "115200"];
const GPIO_OPTIONS = ["1", "2", "3", "4", "5", "6", "7", "8"];

function shortHidPath(dev) {
  const s = String(dev || "");
  return s.length > 24 ? `${s.slice(0, 24)}...` : s;
}

function hidOptionLabel(d) {
  const dev = String(d.device || "");
  // Windows-HID-Pfade sind sehr lang; dort nur Label oder gekuerzten Pfad zeigen.
  const isWinPath = dev.startsWith("\\\\?\\");
  const base = isWinPath
    ? (d.label || shortHidPath(dev))
    : (d.label ? `${d.label} (${dev})` : dev);
  const withCard = d.card ? `${base} - ${t("setup.ptt.hid_card", { card: d.card })}` : base;
  return d.writable === false ? `${withCard} (${t("setup.ptt.hid_readonly")})` : withCard;
}

function isWindowsEnv(src) {
  const plat = (src && (src.platform || (src.detected && src.detected.platform))) || "";
  if (plat) return plat === "windows";
  const hid = (src && (src.hid || src.hid_devices || (src.detected && src.detected.hid_devices))) || [];
  if (hid.some((d) => String(d.device || "").startsWith("\\\\?\\"))) return true;
  const serial = (src && (src.serial || src.serial_ports)) || [];
  if (serial.some((p) => /^COM\d+$/i.test(String(p.device || "")))) return true;
  const sounds = (src && (src.sounds || src.sound_cards)) || [];
  if (sounds.some((s) => /^\d+\s+\d+$/.test(String(s.id || "")))) return true;
  return false;
}

function formatCardHid(hidPath, hidDevices) {
  if (!hidPath) return "–";
  const s = String(hidPath);
  if (!s.startsWith("\\\\?\\")) return s;
  const low = s.toLowerCase();
  const match = (hidDevices || []).find((d) => String(d.device || "").toLowerCase() === low);
  if (match && match.label) return match.label;
  return shortHidPath(s);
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
  return `${m.name}`;
}

function interfaceUsedByProfile(iface, profiles) {
  const hid = String((iface && iface.hid) || "").trim().toLowerCase();
  if (!hid) return false;
  return (profiles || []).some((p) => {
    const phid = String((p && p.device && p.device.ptt_hid) || "").trim().toLowerCase();
    return phid && phid === hid;
  });
}

function findUnassignedInterface(interfaces, profiles) {
  const list = (interfaces || []).filter((i) => !interfaceUsedByProfile(i, profiles));
  return list.find((i) => i.id === "digirig-lite") || list[0] || null;
}

function presetForInterface(iface) {
  if (!iface) return null;
  const isDigirig = iface.id === "digirig-lite";
  return {
    hid: iface.hid || "",
    gpio: String(iface.gpio || "3"),
    card: iface.card || "",
    name: isDigirig ? "Digirig Lite" : (iface.name || "CM108"),
    writable: iface.writable,
  };
}

function findCardIdForPreset(card, soundCards) {
  if (!card) return "";
  const direct = (soundCards || []).find((c) => String(c.id || "") === String(card));
  if (direct) return String(direct.id || "");
  return findSoundCardForHid({ card }, soundCards);
}

function parseEndpoint(raw) {
  const s = String(raw || "").trim();
  if (!s) return null;
  const m = /^(\[[0-9a-fA-F:]+\]|[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?):([0-9]{1,5})$/.exec(s);
  if (!m) return null;
  const port = Number(m[2]);
  if (!Number.isInteger(port) || port < 1 || port > 65535) return null;
  return `${m[1]}:${port}`;
}

function fillSelect(sel, options, current) {
  const seen = new Set();
  const nodes = [];
  if (current === null || current === undefined) {
    nodes.push(el("option", { value: "", text: t("common.none") }));
  }
  for (const opt of options) {
    const val = String(opt.value || "");
    if (seen.has(val)) continue;
    seen.add(val);
    nodes.push(el("option", { value: val, text: String(opt.label || val), title: opt.title || null }));
  }
  const cur = String(current || "");
  if (cur && !seen.has(cur)) {
    nodes.push(el("option", { value: cur, text: cur }));
  }
  sel.replaceChildren(...nodes);
  sel.value = cur;
}

function mhz(freqHZ) {
  return ((freqHZ || 0) / 1e6).toFixed(3);
}

// Neustart abwarten und die Seite neu laden (wie beim Setup).
function waitAndReload(out) {
  const started = Date.now();
  let seenDown = false;      // erst nach dem Ausfall zaehlt eine Antwort als "wieder da"
  let boot0 = null;          // Startzeit des laufenden gnos; neue Zeit = Neustart erfolgt
  const btn = el("button", {
    type: "button", class: "btn btn-primary", text: t("common.reload"),
    onclick: () => location.reload(),
  });
  const msg = el("p", { class: "msg msg-info", text: t("radios.restart.wait") });
  out.replaceChildren(msg, btn);
  btn.hidden = true;
  const poll = async () => {
    const age = Date.now() - started;
    if (age >= 180000) {
      btn.hidden = false;
      msg.textContent = t("radios.restart.timeout");
      return;
    }
    try {
      const res = await fetch("/api/ping", { cache: "no-store" });
      if (res.ok) {
        const js = await res.json().catch(() => ({}));
        if (boot0 === null) boot0 = js.boot || 0;
        if (seenDown || (js.boot && boot0 && js.boot !== boot0) || age >= 40000) {
          location.reload(); return;
        }
      }
    } catch (_) { seenDown = true; }
    if (age >= 30000) btn.hidden = false;
    setTimeout(poll, 1000);
  };
  setTimeout(poll, 1000);
}

export function radiosPage(main) {
  const root = el("div", { class: "stack" });
  main.replaceChildren(root);
  let data = null;
  let destroyed = false;
  let audioView = null;

  function cleanupAudio() {
    if (audioView && typeof audioView.destroy === "function") audioView.destroy();
    audioView = null;
  }

  async function load() {
    const r = await api("/api/radios");
    if (destroyed) return;
    if (!r.ok || !r.data || !r.data.ok) {
      root.replaceChildren(el("p", { class: "msg msg-warn", text: t("cmd.error") }));
      return;
    }
    data = r.data;
    renderList();
  }

  function hintBanner() {
    const h = data.hint;
    if (!h) return null;
    const node = el("div", { class: "msg msg-info", role: "status" });
    node.append(
      el("p", { text: t("radios.hint.banner", { name: h.name }) }),
      el("div", { class: "dialog-actions" },
        el("button", { class: "btn btn-primary", type: "button",
          onclick: () => doSwitch(h.profile_id, node) }, t("radios.hint.switch")),
        el("button", { class: "btn", type: "button",
          onclick: () => node.remove() }, t("radios.hint.no"))));
    return node;
  }

  function cardFor(p) {
    const band = !p.band ? "" : p.band === "hf" ? t("radios.band.hf") : t("radios.band.vhf");
    const head = el("div", { class: "card-head" },
      el("h2", {}, icon("radio"), el("span", { text: p.name })));
    if (p.active) head.append(badgeAktiv());
    const identName = p.ident && p.ident.model ? p.ident.name : "";
    const isCm108 = p.device && p.device.ptt_method === "cm108";
    const hidList = data.hid_devices || (data.detected && data.detected.hid_devices) || [];
    const metaText = isCm108
      ? [band, t("radios.card.cm108", {
          gpio: p.device.ptt_gpio || "3",
          hid: formatCardHid(p.device.ptt_hid, hidList),
        })].filter(Boolean).join(" · ")
      : [p.model_name || p.model, band,
          identName ? t("radios.card.device", { name: identName }) : t("radios.card.unknown")]
          .filter(Boolean).join(" · ");
    const meta = el("p", { class: "muted", text: metaText });
    const askBox = el("div", { class: "stack" });
    const actions = el("div", { class: "segmented" },
      el("button", { class: "btn btn-primary", type: "button", disabled: p.active,
        onclick: () => doSwitch(p.id) }, t("radios.use")),
      el("button", { class: "btn", type: "button",
        onclick: () => doRename(p) }, t("radios.rename")),
      el("button", { class: "btn", type: "button",
        onclick: () => doAssign(p, askBox) }, t("radios.assign")),
      el("button", { class: "btn btn-danger", type: "button", disabled: p.active,
        onclick: () => doDelete(p) }, t("radios.delete")));
    return el("section", { class: "card" }, head, meta, actions, askBox);
  }

  // Gerät einem bestehenden Eintrag zuordnen: nur auf ausdruecklichen Knopf
  async function doAssign(p, box) {
    box.replaceChildren(el("p", { class: "msg msg-info", text: t("radios.wiz.scanning") }));
    const r = await api("/api/radios/scan", {});
    const found = r.ok && r.data && r.data.radios ? r.data.radios : [];
    if (found.length !== 1) {
      box.replaceChildren(el("p", { class: "msg msg-warn",
        text: t(found.length ? "radios.assign.many" : "radios.assign.none") }));
      return;
    }
    const hit = found[0];
    box.replaceChildren(
      el("p", { text: t("radios.assign.ask", { name: hit.name, profile: p.name }) }),
      el("div", { class: "dialog-actions" },
        el("button", { class: "btn btn-primary", type: "button",
          onclick: () => setIdent(p.id, hit) }, t("radios.assign.yes")),
        el("button", { class: "btn", type: "button",
          onclick: () => box.replaceChildren() }, t("radios.assign.no"))));
  }

  function badgeAktiv() {
    return el("span", { class: "badge badge-ok", text: t("radios.active") });
  }

  async function doSwitch(profileId, bannerNode) {
    const r = await api("/api/radios/activate", { profile_id: profileId });
    if (r.status === 409 && r.data && r.data.blocked) {
      handleBlocked(r, bannerNode, profileId);
      return;
    }
    if (r.status === 409 && r.data && r.data.missing) {
      handleMissing(r, profileId);
      return;
    }
    if (r.ok && r.data && r.data.manual_restart) {
      toast(t("radios.manual_restart"), "warn");
      if (bannerNode) bannerNode.remove();
      load();
      return;
    }
    if (r.ok && r.data && r.data.restarting) {
      const box = el("div", { class: "stack" });
      root.replaceChildren(box);
      waitAndReload(box);
      return;
    }
    toast(r.data && r.data.error ? r.data.error : t("radios.error"), "warn");
  }

  function missingFoundText(m) {
    return (m.found && m.found.length) ? m.found.join(", ") : t("radios.missing.none");
  }

  function handleMissing(r, profileId) {
    const m = r.data.missing;
    root.replaceChildren(el("div", { class: "msg msg-warn" },
      el("p", { text: t("radios.missing.banner", { name: m.name, found: missingFoundText(m) }) }),
      el("div", { class: "dialog-actions" },
        el("button", { class: "btn", type: "button",
          onclick: () => load() }, t("radios.no")),
        el("button", { class: "btn btn-danger", type: "button",
          onclick: () => doSwitchAcceptMissing(profileId) }, t("radios.force")))));
  }

  async function doSwitchAcceptMissing(profileId) {
    const r = await api("/api/radios/activate", { profile_id: profileId, accept_missing: true });
    if (r.status === 409 && r.data && r.data.blocked) {
      handleBlocked(r, null, profileId);
      return;
    }
    if (r.ok && r.data && r.data.manual_restart) { toast(t("radios.manual_restart"), "warn"); load(); return; }
    if (r.ok && r.data && r.data.restarting) {
      const box = el("div", { class: "stack" });
      root.replaceChildren(box);
      waitAndReload(box);
      return;
    }
    toast(r.data && r.data.error ? r.data.error : t("radios.error"), "warn");
  }

  function handleBlocked(r, bannerNode, profileId) {
    const lines = (r.data.blockers || []).map((b) =>
      el("li", { text: b.detail ? `${b.kind}: ${b.detail}` : t("radios.tx_busy") }));
    const box = el("div", { class: "msg msg-warn" },
      el("p", { text: t("radios.blocked") }), el("ul", { class: "setup-changes" }, ...lines));
    if (r.data.can_force) {
      box.append(el("button", { class: "btn btn-danger", type: "button",
        onclick: () => doSwitchForce(profileId) }, t("radios.force")));
    }
    if (bannerNode) bannerNode.replaceChildren(box);
    else root.replaceChildren(box);
  }

  async function doSwitchForce(profileId) {
    const r = await api("/api/radios/activate", { profile_id: profileId, force: true });
    if (r.ok && r.data && r.data.restarting) {
      const box = el("div", { class: "stack" });
      root.replaceChildren(box);
      waitAndReload(box);
      return;
    }
    if (r.ok && r.data && r.data.manual_restart) { toast(t("radios.manual_restart"), "warn"); load(); return; }
    toast(t("radios.error"), "warn");
  }

  function doRename(p) {
    const dlg = document.getElementById("form-dialog");
    const input = el("input", { type: "text", value: p.name, maxlength: "60",
      autocomplete: "off", spellcheck: "false" });
    const out = el("div", { class: "form-out" });
    const form = el("form", { class: "stack", onsubmit: async (ev) => {
      ev.preventDefault();
      const r = await api("/api/radios/rename", { profile_id: p.id, name: input.value });
      if (r.ok && r.data.ok) { dlg.close(); toast(t("radios.renamed"), "ok"); load(); }
      else out.replaceChildren(el("p", { class: "msg msg-warn",
        text: r.data && r.data.error ? r.data.error : t("radios.error") }));
    } }, el("h2", { text: t("radios.rename.title") }), field(t("radios.name"), input), out,
      el("div", { class: "dialog-actions" },
        el("button", { class: "btn", type: "button", onclick: () => dlg.close(),
          text: t("common.cancel") }),
        el("button", { class: "btn btn-primary", type: "submit", text: t("common.save") })));
    dlg.replaceChildren(form);
    dlg.showModal();
    input.focus();
  }

  function doDelete(p) {
    confirmDialog(t("radios.delete.confirm"), t("radios.delete"), async () => {
      const r = await api("/api/radios/delete", { profile_id: p.id });
      if (r.ok && r.data.ok) { toast(t("radios.deleted"), "ok"); load(); }
      else toast(r.data && r.data.error ? r.data.error : t("radios.error"), "warn");
    });
  }

  function digirigBannerNode(iface, onStart) {
    const isDigirig = iface.id === "digirig-lite";
    const title = isDigirig
      ? t("radios.digirig.banner_title")
      : t("radios.cm108.banner_title", { name: iface.name || "CM108" });
    const btnText = isDigirig ? t("radios.digirig.banner_btn") : t("radios.cm108.banner_btn");
    const box = el("div", { class: "msg msg-info stack", role: "status" },
      el("strong", { text: title }));
    if (isDigirig) box.append(el("p", { text: t("radios.digirig.banner_desc") }));
    box.append(el("div", { class: "dialog-actions" },
      el("button", { class: "btn btn-primary", type: "button", onclick: onStart }, btnText)));
    return box;
  }

  function renderList() {
    const nodes = [];
    const unassigned = findUnassignedInterface(data.interfaces, data.profiles);
    if (unassigned) {
      nodes.push(digirigBannerNode(unassigned, () => {
        const w = createWizardState();
        startCm108(w, presetForInterface(unassigned));
      }));
    }
    const hint = hintBanner();
    if (hint) nodes.push(hint);
    if (data.profiles.length) {
      nodes.push(el("div", { class: "cards" }, data.profiles.map(cardFor)));
    } else {
      nodes.push(el("p", { class: "empty", text: t("radios.empty") }));
    }
    if (data.previous) {
      const prev = data.profiles.find((p) => p.id === data.previous);
      nodes.push(el("div", { class: "msg msg-info", role: "status" },
        el("p", { text: t("radios.back.hint", { name: prev ? prev.name : "" }) }),
        el("button", { class: "btn", type: "button",
          onclick: () => doSwitch(data.previous) }, t("radios.back"))));
    }
    cleanupAudio();
    audioView = audioPanel();
    nodes.push(audioView);
    nodes.push(el("div", { class: "dialog-actions" },
      el("button", { class: "btn btn-primary", type: "button",
        onclick: () => startWizard() }, icon("plus"), el("span", { text: t("radios.add") }))));
    root.replaceChildren(...nodes);
  }

  // ---------------------------------------------------------------- Assistent
  function createWizardState() {
    return {
      step: 1,
      hit: null,            // Treffer der Suche
      manual: null,         // manuelle Angaben
      shared: false,        // geteiltes rigctld (host:port)
      model: "", name: "",
      catPort: "", catBaud: "", civAddr: "",
      pttPort: "", pttLine: "RTS", audio: "", audioName: "",
      band: "vhf", speed: "2400",
      candidates: [],
      checks: { freq: false, audio: false, ptt: false },
      freqHz: 0,
      freqText: "",
      modelHints: [],
      platform: data.platform || (data.detected && data.detected.platform) || "",
      serial: data.serial_ports || [],
      hid: data.hid_devices || (data.detected && data.detected.hid_devices) || [],
      interfaces: data.interfaces || [],
      sounds: data.sound_cards || [],
      models: data.models || [],
    };
  }

  function startWizard() {
    renderWizard(createWizardState());
  }

  function renderWizard(w) {
    cleanupAudio();
    const box = el("div", { class: "stack" });
    const cancel = el("button", { class: "btn", type: "button",
      onclick: () => load() }, t("radios.wiz.cancel"));
    box.append(el("div", { class: "card-head" },
      el("h2", { text: t("radios.wiz.title") }), cancel));
    if (w.step === 1) box.append(step1(w));
    else if (w.step === 2) box.append(step2(w));
    else if (w.step === 3) box.append(step3(w));
    else if (w.step === 4) box.append(step4(w));
    else if (w.step === 5) box.append(step5(w));
    root.replaceChildren(box);
  }

  function step1(w) {
    const nodes = [];
    const unassigned = findUnassignedInterface(w.interfaces, data.profiles);
    if (unassigned) {
      nodes.push(digirigBannerNode(unassigned, () => startCm108(w, presetForInterface(unassigned))));
    }
    const next = el("button", { class: "btn btn-primary", type: "button",
      onclick: () => { w.step = 2; renderWizard(w); } }, t("radios.wiz.next"));
    nodes.push(el("p", { text: t("radios.wiz.step1") }),
      el("div", { class: "dialog-actions" }, next));
    return el("div", { class: "stack" }, ...nodes);
  }

  function step2(w) {
    const out = el("div", { class: "stack" });
    const scanBtn = el("button", { class: "btn btn-primary", type: "button",
      onclick: () => doScan(w, out, scanBtn) }, t("radios.wiz.scan"));
    const manualBtn = el("button", { class: "btn", type: "button",
      onclick: () => startManual(w) }, t("radios.wiz.manual"));
    const cm108Btn = el("button", { class: "btn", type: "button",
      onclick: () => startCm108(w) }, t("radios.wiz.cm108"));
    out.append(el("div", { class: "dialog-actions" }, scanBtn, manualBtn, cm108Btn));
    return out;
  }

  async function doScan(w, out, scanBtn) {
    scanBtn.disabled = true;
    out.replaceChildren(el("p", { class: "msg msg-info", text: t("radios.wiz.scanning") }));
    const r = await api("/api/radios/scan", {});
    if (!r.ok) {
      out.replaceChildren(el("p", { class: "msg msg-warn", text: t("radios.wiz.none") }),
        el("p", { class: "hint", text: t("radios.wiz.tips") }),
        el("div", { class: "dialog-actions" },
          el("button", { class: "btn btn-primary", type: "button",
            onclick: () => doScan(w, out, scanBtn) }, t("radios.wiz.again")),
          el("button", { class: "btn", type: "button",
            onclick: () => startManual(w) }, t("radios.wiz.manual"))));
      return;
    }
    const radios = r.data.radios || [];
    const interfaces = r.data.interfaces || w.interfaces || [];
    const iface = interfaces.find((x) => x.id === "digirig-lite") || interfaces[0] || null;
    if (radios.length === 0) {
      if (iface) {
        out.replaceChildren(
          el("p", { text: t("radios.wiz.digirig_found") }),
          el("div", { class: "dialog-actions" },
            el("button", { class: "btn btn-primary", type: "button",
              onclick: () => startCm108(w, presetForInterface(iface)) }, t("radios.yes")),
            el("button", { class: "btn", type: "button",
              onclick: () => startManual(w) }, t("radios.no"))));
        return;
      }
      out.replaceChildren(el("p", { class: "msg msg-warn", text: t("radios.wiz.none") }),
        ...(r.data.scan_id ? [el("p", { class: "muted",
          text: t("radios.wiz.scan_id", { id: r.data.scan_id }) })] : []),
        ...(r.data.warnings || []).map((x) => el("p", { class: "msg msg-warn", text: x })),
        el("p", { class: "hint", text: t("radios.wiz.tips") }),
        el("div", { class: "dialog-actions" },
          el("button", { class: "btn btn-primary", type: "button",
            onclick: () => doScan(w, out, scanBtn) }, t("radios.wiz.again")),
          el("button", { class: "btn", type: "button",
            onclick: () => startManual(w) }, t("radios.wiz.manual"))));
      return;
    }
    if (radios.length === 1) {
      const hit = radios[0];
      const nodes = [
        el("p", { text: t("radios.wiz.found", { name: hit.name }) }),
        el("div", { class: "dialog-actions" },
          el("button", { class: "btn btn-primary", type: "button",
            onclick: () => acceptHit(w, hit) }, t("radios.yes")),
          el("button", { class: "btn", type: "button",
            onclick: () => startManual(w) }, t("radios.no"))),
      ];
      if (iface) {
        const btnText = iface.id === "digirig-lite" ? t("radios.digirig.banner_btn") : t("radios.cm108.banner_btn");
        nodes.push(
          el("p", { class: "muted", text: t("radios.wiz.digirig_alt") }),
          el("div", { class: "dialog-actions" },
            el("button", { class: "btn", type: "button",
              onclick: () => startCm108(w, presetForInterface(iface)) }, btnText)));
      }
      out.replaceChildren(...nodes);
      return;
    }
    const nodes = [el("p", { text: t("radios.wiz.choose") })];
    for (const hit of radios) {
      nodes.push(el("button", { class: "choice", type: "button",
        onclick: () => acceptHit(w, hit) },
        el("strong", { text: hit.name }), el("span", { text: hit.cat_port })));
    }
    if (iface) {
      const label = iface.id === "digirig-lite" ? "Digirig Lite" : (iface.name || "CM108");
      nodes.push(el("button", { class: "choice", type: "button",
        onclick: () => startCm108(w, presetForInterface(iface)) },
        el("strong", { text: label }), el("span", { text: t("radios.wiz.cm108") })));
    }
    out.replaceChildren(...nodes);
  }

  async function setIdent(profileId, hit) {
    const r = await api("/api/radios/ident", {
      profile_id: profileId, model: String(hit.model || ""),
      name: hit.name || "", civ_addr: hit.civ_addr || "",
    });
    if (r.ok && r.data && r.data.ok) { toast(t("radios.ident.set"), "ok"); load(); }
    else toast(r.data && r.data.error ? r.data.error : t("radios.error"), "warn");
  }

  // Voreinstellung Band: Frequenz am Geraet (unter 30 MHz = Kurzwelle),
  // sonst nach Modell (reine KW-/KW-Hauptgeraete); der Benutzer kann aendern
  const HF_MODELS = ["3073", "3078", "3088", "1049", "1036", "1042", "1040",
    "1044", "1016", "1015", "1023", "1022", "1032", "1034", "2031", "2037", "2041"];
  function guessBand(model, freqHz) {
    if (freqHz && freqHz > 0) return freqHz < 30000000 ? "hf" : "vhf";
    return HF_MODELS.includes(String(model)) ? "hf" : "vhf";
  }

  function acceptHit(w, hit) {
    w.hit = hit;
    w.shared = !!(hit.shared || parseEndpoint(hit.cat_port));
    w.band = guessBand(hit.model, hit.freq_hz);
    w.model = String(hit.model || "");
    w.catPort = hit.cat_port || "";
    w.catBaud = String(hit.cat_baud || "");
    w.civAddr = hit.civ_addr || "";
    w.candidates = hit.ptt_candidates || [];
    w.audio = hit.audio || "";
    w.audioName = soundNameFor(w, w.audio);
    w.audioSure = !!hit.audio_sure;
    w.checks.audio = !!(hit.audio && hit.audio_sure);
    w.modelHints = hit.hints || {};
    w.step = 3;
    renderWizard(w);
  }

  function startManual(w) {
    w.manual = {};
    const modelSel = el("select", { "aria-label": t("radios.manual.model") });
    fillSelect(modelSel, w.models.map((m) => ({ value: m.id, label: modelOptionLabel(m) })), "");
    modelSel.append(el("option", { value: "__other", text: t("radios.manual.other") }));
    const hamlibIn = el("input", { type: "text", inputmode: "numeric", maxlength: "6",
      placeholder: "3085", "aria-label": t("radios.manual.hamlib_id") });
    const otherName = el("input", { type: "text", maxlength: "40",
      placeholder: "Kenwood TS-480", "aria-label": t("radios.manual.other_name") });
    const otherBox = el("div", { class: "setup-grid" },
      field(t("radios.manual.hamlib_id"), hamlibIn),
      field(t("radios.manual.other_name"), otherName));
    otherBox.hidden = true;
    const otherHint = el("p", { class: "muted", text: t("radios.manual.other_hint") });
    otherHint.hidden = true;
    const catSel = el("select", { "aria-label": t("radios.manual.cat_port") });
    fillSelect(catSel, w.serial.map((p) => ({ value: p.device, label: p.label || p.device })), "");
    const catEndpointIn = el("input", { type: "text", maxlength: "120",
      autocomplete: "off", spellcheck: "false", placeholder: "127.0.0.1:4534",
      "aria-label": t("radios.manual.cat_endpoint") });
    const catEndpointHint = el("p", { class: "muted", text: t("radios.manual.cat_endpoint_hint") });
    const baudSel = el("select", { "aria-label": t("radios.manual.baud") });
    fillSelect(baudSel, BAUD_OPTIONS.map((b) => ({ value: b, label: b })), "19200");
    const pttSel = el("select", { "aria-label": t("radios.manual.ptt_port") });
    fillSelect(pttSel, w.serial.map((p) => ({ value: p.device, label: p.label || p.device })), null);
    const lineSel = el("select", { "aria-label": t("radios.manual.ptt_line") },
      el("option", { value: "RTS", text: "RTS" }), el("option", { value: "DTR", text: "DTR" }));
    const audioSel = el("select", { "aria-label": t("radios.manual.audio") });
    fillSelect(audioSel, w.sounds.map((s) => ({ value: s.id, label: s.label || s.name || s.id })), "");

    const applyModel = () => {
      if (modelSel.value === "digirig-lite") {
        const iface = findUnassignedInterface(w.interfaces, data.profiles)
          || (w.interfaces || [])[0] || null;
        startCm108(w, iface ? presetForInterface(iface) : { name: "Digirig Lite" });
        return;
      }
      const isOther = modelSel.value === "__other";
      otherBox.hidden = !isOther;
      otherHint.hidden = !isOther;
      const m = w.models.find((x) => String(x.id) === modelSel.value);
      if (m) {
        baudSel.value = m.baud || "19200";
        w.civAddr = m.civ || "";
      }
    };
    modelSel.addEventListener("change", applyModel);

    const syncEndpointMode = () => {
      const hasEndpoint = catEndpointIn.value.trim() !== "";
      catSel.disabled = hasEndpoint;
      baudSel.disabled = hasEndpoint;
      pttSel.disabled = hasEndpoint;
      lineSel.disabled = hasEndpoint;
    };
    catEndpointIn.addEventListener("input", syncEndpointMode);

    const out = el("div", { class: "form-out" });
    const form = el("form", { class: "stack", onsubmit: (ev) => {
      ev.preventDefault();
      out.textContent = "";
      const rawEndpoint = catEndpointIn.value.trim();
      const endpoint = rawEndpoint ? parseEndpoint(rawEndpoint) : null;
      if (rawEndpoint && !endpoint) {
        out.textContent = t("radios.manual.cat_endpoint_bad");
        return;
      }
      const isOther = modelSel.value === "__other";
      const m = w.models.find((x) => String(x.id) === modelSel.value) || {};
      if (isOther) {
        const num = hamlibIn.value.trim();
        if (!/^[0-9]{1,6}$/.test(num)) {
          out.textContent = t("radios.manual.hamlib_bad");
          return;
        }
        w.model = num;
        w.name = otherName.value.trim();
      } else {
        w.model = modelSel.value;
      }
      w.manual = true;
      w.shared = !!endpoint;
      w.band = guessBand(w.model, 0);
      if (endpoint) {
        w.catPort = endpoint;
        w.catBaud = "";
        w.civAddr = "";
        w.pttPort = "";
        w.pttLine = "";
      } else {
        w.catPort = catSel.value;
        w.catBaud = baudSel.value;
        w.civAddr = m.civ || "";
        w.pttPort = pttSel.value;
        w.pttLine = lineSel.value;
      }
      w.audio = audioSel.value;
      w.audioName = soundNameFor(w, w.audio);
      w.candidates = [];
      w.audioSure = true;      // der Benutzer hat die Karte selbst gewaehlt
      w.checks.audio = !!w.audio;
      w.modelHints = {};
      w.step = 4;
      renderWizard(w);
    } },
      el("div", { class: "setup-grid" },
        field(t("radios.manual.model"), modelSel),
        field(t("radios.manual.cat_port"), catSel),
        field(t("radios.manual.baud"), baudSel)),
      field(t("radios.manual.cat_endpoint"), catEndpointIn),
      catEndpointHint,
      el("div", { class: "setup-grid" },
        field(t("radios.manual.ptt_port"), pttSel),
        field(t("radios.manual.ptt_line"), lineSel),
        field(t("radios.manual.audio"), audioSel)),
      otherBox, otherHint,
      out,
      el("div", { class: "dialog-actions" },
        el("button", { class: "btn", type: "button", onclick: () => load(),
          text: t("radios.wiz.cancel") }),
        el("button", { class: "btn btn-primary", type: "submit", text: t("radios.wiz.next") })));
    root.replaceChildren(el("div", { class: "stack" },
      el("div", { class: "card-head" }, el("h2", { text: t("radios.wiz.manual") }),
        el("button", { class: "btn", type: "button", onclick: () => load(),
          text: t("radios.wiz.cancel") })),
      form));
  }

  // Assistent-Zweig fuer USB-Interfaces mit CM108-GPIO-PTT ohne CAT
  function startCm108(w, preset = null) {
    const audioSel = el("select", { "aria-label": t("radios.manual.audio") });
    fillSelect(audioSel, w.sounds.map((s) => ({ value: s.id, label: s.label || s.name || s.id })), null);

    const isWin = isWindowsEnv(w);
    const hidSel = el("select", { "aria-label": t("radios.wiz.cm108.hid") });
    const hidOpts = w.hid.map((d) => ({ value: d.device, label: hidOptionLabel(d), title: d.device || "" }));
    if (preset && preset.hid && !hidOpts.some((o) => o.value === preset.hid)) {
      hidOpts.unshift({ value: preset.hid, label: preset.hid, title: preset.hid });
    }
    fillSelect(hidSel, hidOpts, null);
    hidSel.append(el("option", { value: "__custom", text: t("radios.wiz.cm108.hid_custom") }));
    if (preset && preset.hid) hidSel.value = preset.hid;
    else if (w.hid.length === 0) hidSel.value = "__custom";
    else hidSel.value = w.hid[0].device;   // erstes erkanntes Geraet vorwaehlen

    const hidCustomIn = el("input", { type: "text", class: "mono", maxlength: "260",
      autocomplete: "off", spellcheck: "false",
      placeholder: isWin ? "\\\\?\\hid#vid_0d8c&pid_0012&mi_03#..." : "/dev/hidraw0",
      "aria-label": t("radios.wiz.cm108.hid_path") });
    const hidCustomWrap = field(t("radios.wiz.cm108.hid_path"), hidCustomIn);
    const hidWarn = el("p", { class: "msg msg-warn", text: t("setup.ptt.hid_not_writable") });
    const hidNoneWin = el("p", { class: "msg msg-info", text: t("setup.ptt.hid_none_win") });
    hidNoneWin.hidden = !isWin || w.hid.length > 0;

    const gpioSel = el("select", { "aria-label": t("radios.wiz.cm108.gpio") },
      GPIO_OPTIONS.map((g) => el("option", { value: g, text: g })));
    const presetGpio = preset && preset.gpio ? String(preset.gpio) : "";
    gpioSel.value = GPIO_OPTIONS.includes(presetGpio) ? presetGpio : "3";

    const nameIn = el("input", { type: "text", maxlength: "60", autocomplete: "off",
      spellcheck: "false", placeholder: t("radios.wiz.cm108.name_placeholder"),
      "aria-label": t("radios.name") });
    if (preset && preset.name) nameIn.value = preset.name;
    if (preset && preset.card) {
      const cardId = findCardIdForPreset(preset.card, w.sounds);
      if (cardId) audioSel.value = cardId;
    }

    const currentHid = () => (hidSel.value === "__custom" ? hidCustomIn.value.trim() : hidSel.value);

    const syncHidState = () => {
      const isCustom = hidSel.value === "__custom";
      hidCustomWrap.hidden = !isCustom;
      const dev = !isCustom ? w.hid.find((d) => d.device === hidSel.value) : null;
      const presetRo = Boolean(preset && preset.hid && hidSel.value === preset.hid && preset.writable === false);
      hidWarn.hidden = isWin || ((!dev || dev.writable !== false) && !presetRo);
      if (dev && !audioSel.value) {
        const cardId = findSoundCardForHid(dev, w.sounds);
        if (cardId) audioSel.value = cardId;
      }
    };
    hidSel.addEventListener("change", syncHidState);
    syncHidState();

    const audioOut = el("div", { class: "stack" });
    const audioTestBtn = el("button", { class: "btn", type: "button",
      onclick: async () => {
        if (!audioSel.value) {
          audioOut.replaceChildren(el("p", { class: "msg msg-warn", text: t("radios.wiz.audio.choose") }));
          return;
        }
        audioTestBtn.disabled = true;
        audioOut.replaceChildren(el("p", { class: "msg msg-info", text: t("radios.checking") }));
        const r = await api("/api/radios/test", { kind: "audio", audio: audioSel.value });
        audioTestBtn.disabled = false;
        if (r.ok && r.data && r.data.ok) {
          const msg = r.data.text ? `${t("radios.wiz.audio.ok")} (${r.data.text})` : t("radios.wiz.audio.ok");
          audioOut.replaceChildren(el("p", { class: "msg msg-ok", text: msg }));
          return;
        }
        const err = (r.data && (r.data.error || r.data.text)) || t("radios.wiz.cm108.audio_fail");
        audioOut.replaceChildren(el("p", { class: "msg msg-err", text: err }));
      } }, t("radios.wiz.cm108.test_audio"));

    const pttOut = el("div", { class: "stack" });
    const pttTestBtn = el("button", { class: "btn", type: "button",
      onclick: async () => {
        const hid = currentHid();
        if (!hid) {
          pttOut.replaceChildren(el("p", { class: "msg msg-warn", text: t("radios.wiz.cm108.missing_fields") }));
          return;
        }
        pttTestBtn.disabled = true;
        pttOut.replaceChildren(el("p", { class: "msg msg-info", text: t("radios.checking") }));
        const r = await api("/api/radios/test", {
          kind: "ptt", ptt_method: "cm108", ptt_hid: hid, ptt_gpio: gpioSel.value,
        });
        pttTestBtn.disabled = false;
        if (!r.ok || !r.data || !r.data.ok) {
          pttOut.replaceChildren(el("p", { class: "msg msg-err",
            text: (r.data && r.data.error) || t("radios.wiz.ptt.fail") }));
          return;
        }
        pttOut.replaceChildren(
          el("p", { text: t("radios.wiz.cm108.ptt_asked") }),
          el("div", { class: "dialog-actions" },
            el("button", { class: "btn btn-primary", type: "button", onclick: () => {
              pttOut.replaceChildren(el("p", { class: "msg msg-ok", text: t("radios.wiz.ptt.ok") }));
            } }, t("radios.yes")),
            el("button", { class: "btn", type: "button", onclick: () => {
              pttOut.replaceChildren(el("p", { class: "msg msg-warn", text: t("radios.wiz.ptt.fail") }));
            } }, t("radios.no"))));
      } }, t("radios.wiz.cm108.test_ptt"));

    const formOut = el("div", { class: "form-out" });
    const saveBtn = el("button", { class: "btn btn-primary", type: "submit", text: t("radios.wiz.save") });

    const form = el("form", { class: "stack", onsubmit: async (ev) => {
      ev.preventDefault();
      formOut.replaceChildren();
      const audio = audioSel.value;
      const hid = currentHid();
      const name = nameIn.value.trim();
      if (!audio || !hid || !name) {
        formOut.replaceChildren(el("p", { class: "msg msg-warn", text: t("radios.wiz.cm108.missing_fields") }));
        return;
      }
      saveBtn.disabled = true;
      const r = await api("/api/radios/add", {
        name, model: "", cat_port: "", cat_baud: "", civ_addr: "",
        ptt_method: "cm108", ptt_hid: hid, ptt_gpio: gpioSel.value,
        ptt_hid_usb_path: ((w.hid.find((d) => d.device === hid) || {}).usb_path || ""),
        audio, audio_name: soundNameFor(w, audio), band: "vhf", ax25_baud: "2400",
      });
      if (!r.ok || !r.data || !r.data.ok) {
        saveBtn.disabled = false;
        formOut.replaceChildren(el("p", { class: "msg msg-warn",
          text: r.data && r.data.error ? r.data.error : t("radios.error") }));
        return;
      }
      await activateNewProfile(r.data.profile && r.data.profile.id, saveBtn);
    } },
      el("p", { class: "msg msg-info", text: t("setup.ptt.cm108_hint") }),
      el("div", { class: "setup-grid" },
        field(t("radios.manual.audio"), audioSel),
        field(t("radios.wiz.cm108.hid"), hidSel),
        field(t("radios.wiz.cm108.gpio"), gpioSel),
        field(t("radios.name"), nameIn)),
      hidCustomWrap,
      hidWarn,
      hidNoneWin,
      el("div", { class: "dialog-actions" }, audioTestBtn),
      audioOut,
      el("div", { class: "dialog-actions" },
        el("span", { class: "muted", text: t("radios.wiz.cm108.ptt_hint") }),
        pttTestBtn),
      pttOut,
      formOut,
      el("div", { class: "dialog-actions" },
        el("button", { class: "btn", type: "button", onclick: () => load(),
          text: t("radios.wiz.cancel") }),
        saveBtn));

    root.replaceChildren(el("div", { class: "stack" },
      el("div", { class: "card-head" }, el("h2", { text: t("radios.wiz.cm108") }),
        el("button", { class: "btn", type: "button", onclick: () => load(),
          text: t("radios.wiz.cancel") })),
      form));
  }

  function step3(w) {
    const hints = (w.modelHints && w.modelHints[state.lang === "en" ? "en" : "de"]) || [];
    const nodes = [el("p", { text: t("radios.wiz.hints") })];
    if (hints.length) {
      nodes.push(el("ul", { class: "setup-changes" },
        hints.map((h) => el("li", { text: h }))));
    }
    nodes.push(el("div", { class: "dialog-actions" },
      el("button", { class: "btn btn-primary", type: "button",
        onclick: () => { w.step = 4; renderWizard(w); } }, t("radios.wiz.next"))));
    return el("div", { class: "stack" }, ...nodes);
  }

  function step4(w) {
    const box = el("div", { class: "stack" });
    box.append(el("h3", { text: t("radios.wiz.checks") }));

    const freqBox = el("div", { class: "stack" });
    const freqBtn = el("button", { class: "btn", type: "button",
      onclick: () => checkFreq(w, freqBox) }, t("radios.wiz.freq"));
    freqBox.append(freqBtn);

    const audioBox = el("div", { class: "stack" });
    audioBox.append(renderAudio(w, audioBox));

    const pttBox = el("div", { class: "stack" });
    pttBox.append(renderPtt(w, pttBox));

    const bandSel = el("select", { "aria-label": t("radios.wiz.band") },
      el("option", { value: "vhf", text: t("radios.band.vhf.long") }),
      el("option", { value: "hf", text: t("radios.band.hf.long") }));
    bandSel.value = w.band;
    const bandHint = el("p", { class: "muted", text: t("radios.band.hint") });
    const speedSel = el("select", { "aria-label": t("radios.wiz.speed") },
      el("option", { value: "2400", text: "2400 Bd (FX.25 QPSK)" }),
      el("option", { value: "1200", text: "1200 Bd (FX.25 AFSK)" }));
    speedSel.value = w.speed;
    speedSel.addEventListener("change", () => { w.speed = speedSel.value; });
    const speedField = field(t("radios.wiz.speed"), speedSel);
    const showSpeed = () => { speedField.hidden = w.band === "hf"; };
    bandSel.addEventListener("change", () => { w.band = bandSel.value; showSpeed(); });
    showSpeed();

    box.append(freqBox, audioBox, pttBox,
      el("div", { class: "setup-grid" },
        field(t("radios.wiz.band"), bandSel), speedField),
      bandHint,
      el("div", { class: "dialog-actions" },
        el("button", { class: "btn btn-primary", type: "button",
          onclick: () => { if (allGreen(w)) { w.step = 5; renderWizard(w); } }
        }, t("radios.wiz.next"))));

    // Frequenz gleich beim Eintritt lesen
    checkFreq(w, freqBox);
    return box;
  }

  function allGreen(w) {
    return w.checks.freq && w.checks.audio && (w.shared || w.checks.ptt);
  }

  async function checkFreq(w, box) {
    box.replaceChildren(el("p", { class: "msg msg-info", text: t("radios.checking") }));
    const r = await api("/api/radios/test", {
      kind: "cat", cat_port: w.catPort, cat_baud: w.catBaud, civ_addr: w.civAddr,
    });
    if (r.ok && r.data.ok && r.data.freq_hz) {
      w.checks.freq = true;
      w.freqHz = r.data.freq_hz;
      box.replaceChildren(el("p", { class: "msg msg-ok",
        text: t("radios.wiz.freq.result", { mhz: mhz(r.data.freq_hz) }) }));
      return;
    }
    w.checks.freq = false;
    box.replaceChildren(el("p", { class: "msg msg-err", text: t("radios.wiz.freq.fail") }),
      el("button", { class: "btn", type: "button",
        onclick: () => checkFreq(w, box) }, t("common.refresh")));
  }

  function soundLabel(w) {
    const s = w.sounds.find((x) => x.id === w.audio);
    return s ? (s.label || s.name || s.id) : w.audio;
  }

  // Name der gewaehlten Soundkarte (Mercury braucht ihn unter Windows)
  function soundNameFor(w, id) {
    const s = (w.sounds || []).find((x) => String(x.id) === String(id));
    return s ? (s.name || "") : "";
  }

  function renderAudio(w, box) {
    const title = el("h4", { text: t("radios.wiz.audio") });
    if (w.checks.audio) {
      return el("div", { class: "stack" }, title,
        el("p", { class: "msg msg-ok", text: t("radios.wiz.audio.ok") }),
        el("p", { class: "muted", text: soundLabel(w) }));
    }
    const sel = el("select", { "aria-label": t("radios.manual.audio") });
    const opts = (w.hit && w.hit.audio_candidates && w.hit.audio_candidates.length
      ? w.sounds.filter((s) => w.hit.audio_candidates.includes(s.id))
      : w.sounds);
    fillSelect(sel, opts.map((s) => ({ value: s.id, label: s.label || s.name || s.id })), "");
    sel.addEventListener("change", () => {
      w.audio = sel.value;
      w.audioName = soundNameFor(w, w.audio);
      if (w.audio) w.checks.audio = true;
      renderWizard(w);
    });
    return el("div", { class: "stack" }, title,
      el("p", { class: "msg msg-warn", text: t("radios.wiz.audio.hint") }),
      field(t("radios.wiz.audio.choose"), sel));
  }

  function renderPtt(w, box) {
    if (w.shared) {
      return el("div", { class: "stack" }, el("h4", { text: t("radios.wiz.ptt") }),
        el("p", { class: "msg msg-info", text: t("radios.wiz.ptt.shared") }));
    }
    if (w.checks.ptt) {
      return el("div", { class: "stack" }, el("h4", { text: t("radios.wiz.ptt") }),
        el("p", { class: "msg msg-ok", text: t("radios.wiz.ptt.ok") }));
    }
    const warn = el("p", { class: "msg msg-warn", text: t("radios.wiz.ptt.warn") });
    const goBtn = el("button", { class: "btn btn-danger", type: "button",
      onclick: () => runPtt(w, box) }, t("radios.wiz.ptt.go"));
    return el("div", { class: "stack" }, el("h4", { text: t("radios.wiz.ptt") }),
      warn, el("div", { class: "dialog-actions" }, goBtn));
  }

  async function runPtt(w, box) {
    box.replaceChildren(el("h4", { text: t("radios.wiz.ptt") }),
      el("p", { class: "msg msg-info", text: t("radios.wiz.scanning") }));
    const r = await api("/api/radios/test", {
      kind: "ptt", cat_port: w.catPort, cat_baud: w.catBaud, civ_addr: w.civAddr,
      ptt_port: w.pttPort, ptt_line: w.pttLine, ptt_candidates: w.candidates,
    });
    if (r.ok && r.data && r.data.keyed === true) {
      w.checks.ptt = true;
      if (r.data.ptt_port) { w.pttPort = r.data.ptt_port; w.pttLine = r.data.ptt_line || "RTS"; }
      box.replaceChildren(el("h4", { text: t("radios.wiz.ptt") }),
        el("p", { class: "msg msg-ok", text: t("radios.wiz.ptt.ok") }));
      return;
    }
    if (r.ok && r.data && r.data.keyed === null) {
      // Geraet meldet den Sendezustand nicht: den Benutzer fragen
      box.replaceChildren(el("h4", { text: t("radios.wiz.ptt") }),
        el("p", { text: t("radios.wiz.ptt.asked") }),
        el("div", { class: "dialog-actions" },
          el("button", { class: "btn btn-primary", type: "button", onclick: () => {
            w.checks.ptt = true; renderWizard(w);
          } }, t("radios.yes")),
          el("button", { class: "btn", type: "button",
            onclick: () => { w.checks.ptt = false; renderWizard(w); } }, t("radios.no"))));
      return;
    }
    box.replaceChildren(el("h4", { text: t("radios.wiz.ptt") }),
      el("p", { class: "msg msg-err", text: t("radios.wiz.ptt.fail") }),
      el("button", { class: "btn", type: "button",
        onclick: () => { w.checks.ptt = false; renderWizard(w); } }, t("common.refresh")));
  }

  function step5(w) {
    const known = w.models.find((x) => String(x.id) === String(w.model));
    const suggested = w.hit ? w.hit.name : (w.name || (known ? known.name : ""));
    const input = el("input", { type: "text", value: suggested, maxlength: "60",
      autocomplete: "off", spellcheck: "false" });
    w.name = suggested;
    input.addEventListener("input", () => { w.name = input.value; });
    const out = el("div", { class: "form-out" });
    const saveBtn = el("button", { class: "btn btn-primary", type: "button",
      onclick: () => doSave(w, input, saveBtn, out) }, t("radios.wiz.save"));
    const form = el("form", { class: "stack", onsubmit: (ev) => {
      ev.preventDefault(); doSave(w, input, saveBtn, out);
    } },
      el("p", { text: t("radios.wiz.name.hint") }),
      field(t("radios.name"), input),
      out,
      el("div", { class: "dialog-actions" },
        el("button", { class: "btn", type: "button", onclick: () => load(),
          text: t("radios.wiz.cancel") }), saveBtn));
    return form;
  }

  async function doSave(w, input, saveBtn, out) {
    if (!allGreen(w)) {
      out.replaceChildren(el("p", { class: "msg msg-warn", text: t("radios.wiz.notready") }));
      return;
    }
    saveBtn.disabled = true;
    const r = await api("/api/radios/add", {
      name: w.name, model: w.model, cat_port: w.catPort, cat_baud: w.catBaud,
      civ_addr: w.civAddr, ptt_port: w.pttPort, ptt_line: w.pttLine,
      audio: w.audio, audio_name: w.audioName, band: w.band, ax25_baud: w.speed,
    });
    if (!r.ok || !r.data.ok) {
      saveBtn.disabled = false;
      out.replaceChildren(el("p", { class: "msg msg-warn",
        text: r.data && r.data.error ? r.data.error : t("radios.error") }));
      return;
    }
    const id = r.data.profile && r.data.profile.id;
    await activateNewProfile(id, saveBtn);
  }

  async function activateNewProfile(id, saveBtn) {
    const a = await api("/api/radios/activate", { profile_id: id });
    if (a.status === 409 && a.data && a.data.blocked) {
      saveBtn.disabled = false;
      handleBlocked(a, null, id);
      return;
    }
    if (a.ok && a.data && a.data.manual_restart) {
      toast(t("radios.manual_restart"), "warn");
      load();
      return;
    }
    if (a.ok && a.data && a.data.restarting) {
      const box = el("div", { class: "stack" });
      root.replaceChildren(box);
      waitAndReload(box);
      return;
    }
    saveBtn.disabled = false;
    toast(t("radios.error"), "warn");
  }

  load();
  return {
    onEvent: () => {},
    destroy: () => { destroyed = true; cleanupAudio(); },
  };
}

// ---------------------------------------------------------------- Probebetrieb
// Balken auf jeder Seite (app.js ruft syncRadioTrial bei jedem Status auf).
let trialBox = null;
let trialTimer = null;

function trialRemaining(trial) {
  if (trial.deadline) return Math.max(0, Math.ceil(trial.deadline - Date.now() / 1000));
  return null;
}

function mmss(sec) {
  const s = Math.max(0, Math.ceil(sec));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

export function syncRadioTrial() {
  const trial = state.status && state.status.radio_trial;
  if (!trial) {
    if (trialBox) trialBox.hidden = true;
    if (trialTimer) { clearInterval(trialTimer); trialTimer = null; }
    return;
  }
  if (!trialBox) {
    trialBox = el("div", { id: "radio-trial", class: "radio-trial", role: "alert" });
    const page = document.querySelector(".page");
    const main = document.getElementById("main");
    if (page && main) page.insertBefore(trialBox, main);
    else document.body.append(trialBox);
  }
  trialBox.hidden = false;
  const count = el("span", { class: "radio-trial-count" });
  const left = trialRemaining(trial);
  count.textContent = left === null ? "" : mmss(left);
  trialBox.replaceChildren(
    el("span", { class: "radio-trial-text", text: t("radios.trial.banner", { name: trial.name }) }),
    count,
    el("span", { class: "radio-trial-hint", text: t("radios.trial.hint") }),
    el("button", { class: "btn btn-primary btn-small", type: "button",
      onclick: confirmTrial }, t("radios.trial.keep")),
    el("button", { class: "btn btn-small", type: "button",
      onclick: revertTrial }, t("radios.trial.back")));
  if (trialTimer) { clearInterval(trialTimer); trialTimer = null; }
  if (left !== null) {
    trialTimer = setInterval(() => {
      const now = trialRemaining(trial);
      if (now === null) { clearInterval(trialTimer); trialTimer = null; return; }
      count.textContent = mmss(now);
      if (now <= 0) { clearInterval(trialTimer); trialTimer = null; location.reload(); }
    }, 1000);
  }
}

async function confirmTrial() {
  const r = await api("/api/radios/confirm", {});
  if (r.ok && r.data && r.data.ok) { location.reload(); return; }
  toast(t("radios.error"), "warn");
}

async function revertTrial() {
  const r = await api("/api/radios/revert", {});
  if (r.status === 409 && r.data && r.data.blocked) { toast(t("radios.blocked"), "warn"); return; }
  if (r.status === 409 && r.data && r.data.missing) {
    const m = r.data.missing;
    const found = (m.found && m.found.length) ? m.found.join(", ") : t("radios.missing.none");
    if (trialBox) trialBox.replaceChildren(
      el("span", { class: "radio-trial-text",
        text: t("radios.missing.banner", { name: m.name, found }) }),
      el("button", { class: "btn btn-danger btn-small", type: "button",
        onclick: revertTrialAcceptMissing }, t("radios.force")),
      el("button", { class: "btn btn-small", type: "button",
        onclick: () => location.reload() }, t("radios.no")));
    return;
  }
  if (r.ok && r.data && r.data.manual_restart) { toast(t("radios.manual_restart"), "warn"); }
  if (r.ok && r.data && r.data.restarting && trialBox) waitAndReload(trialBox);
}

async function revertTrialAcceptMissing() {
  const r = await api("/api/radios/revert", { accept_missing: true });
  if (r.status === 409 && r.data && r.data.blocked) { toast(t("radios.blocked"), "warn"); return; }
  if (r.ok && r.data && r.data.manual_restart) { toast(t("radios.manual_restart"), "warn"); }
  if (r.ok && r.data && r.data.restarting && trialBox) waitAndReload(trialBox);
}

// ---------------------------------------------------------------- Abweichung
// Roter Balken auf jeder Seite, wenn das eingestellte Geraet nicht am
// Anschluss haengt (app.js ruft syncRadioMismatch bei jedem Status auf).
let mismatchBox = null;

export function syncRadioMismatch() {
  const mm = state.status && state.status.radio_mismatch;
  if (!mm) {
    if (mismatchBox) mismatchBox.hidden = true;
    return;
  }
  if (!mismatchBox) {
    mismatchBox = el("div", { id: "radio-mismatch", class: "radio-mismatch", role: "alert" });
    const page = document.querySelector(".page");
    const main = document.getElementById("main");
    if (page && main) page.insertBefore(mismatchBox, main);
    else document.body.append(mismatchBox);
  }
  mismatchBox.hidden = false;
  const found = (mm.found && mm.found.length) ? mm.found.join(", ") : t("radios.mismatch.none");
  const nodes = [el("span", { class: "radio-mismatch-text",
    text: t("radios.mismatch.banner", { expected: mm.expected, found }) })];
  if (mm.profile_id) {
    // Fuer das gefundene Geraet gibt es schon ein Profil: Umschalten anbieten
    nodes.push(el("button", { class: "btn btn-primary btn-small", type: "button",
      onclick: async () => {
        await api("/api/radios/activate",
          { profile_id: mm.profile_id, accept_missing: true, force: true });
        go("radios");
      } }, t("radios.mismatch.switch", { name: mm.profile_name })));
  } else if (mm.found && mm.found.length) {
    nodes.push(el("button", { class: "btn btn-primary btn-small", type: "button",
      onclick: () => go("radios") }, t("radios.mismatch.setup")));
  }
  nodes.push(el("button", { class: "btn btn-small", type: "button",
    onclick: () => go("radios") }, t("radios.mismatch.manage")));
  mismatchBox.replaceChildren(...nodes);
}
