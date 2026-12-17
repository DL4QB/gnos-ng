// Meine Funkgeraete: Profile verwalten und ein neues Geraet einrichten.
// Regel: keine Inline-Styles (CSP), el() setzt nur Text, nie HTML.

import { state, t, el, icon, field, api, toast, go } from "./core.js";
import { confirmDialog } from "./mail.js";

const BAUD_OPTIONS = ["4800", "9600", "19200", "38400", "57600", "115200"];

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
    nodes.push(el("option", { value: val, text: String(opt.label || val) }));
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
    const meta = el("p", { class: "muted",
      text: [p.model_name || p.model, band,
        identName ? t("radios.card.device", { name: identName }) : t("radios.card.unknown")]
        .filter(Boolean).join(" · ") });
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

  function renderList() {
    const nodes = [];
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
    nodes.push(el("div", { class: "dialog-actions" },
      el("button", { class: "btn btn-primary", type: "button",
        onclick: () => startWizard() }, icon("plus"), el("span", { text: t("radios.add") }))));
    root.replaceChildren(...nodes);
  }

  // ---------------------------------------------------------------- Assistent
  function startWizard() {
    const w = {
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
      serial: data.serial_ports || [],
      sounds: data.sound_cards || [],
      models: data.models || [],
    };
    renderWizard(w);
  }

  function renderWizard(w) {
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
    const next = el("button", { class: "btn btn-primary", type: "button",
      onclick: () => { w.step = 2; renderWizard(w); } }, t("radios.wiz.next"));
    return el("div", { class: "stack" },
      el("p", { text: t("radios.wiz.step1") }),
      el("div", { class: "dialog-actions" }, next));
  }

  function step2(w) {
    const out = el("div", { class: "stack" });
    const scanBtn = el("button", { class: "btn btn-primary", type: "button",
      onclick: () => doScan(w, out, scanBtn) }, t("radios.wiz.scan"));
    const manualBtn = el("button", { class: "btn", type: "button",
      onclick: () => startManual(w) }, t("radios.wiz.manual"));
    out.append(el("div", { class: "dialog-actions" }, scanBtn, manualBtn));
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
    if (radios.length === 0) {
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
      out.replaceChildren(
        el("p", { text: t("radios.wiz.found", { name: hit.name }) }),
        el("div", { class: "dialog-actions" },
          el("button", { class: "btn btn-primary", type: "button",
            onclick: () => acceptHit(w, hit) }, t("radios.yes")),
          el("button", { class: "btn", type: "button",
            onclick: () => startManual(w) }, t("radios.no"))));
      return;
    }
    const nodes = [el("p", { text: t("radios.wiz.choose") })];
    for (const hit of radios) {
      nodes.push(el("button", { class: "choice", type: "button",
        onclick: () => acceptHit(w, hit) },
        el("strong", { text: hit.name }), el("span", { text: hit.cat_port })));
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
    fillSelect(modelSel, w.models.map((m) => ({ value: m.id, label: `${m.name}` })), "");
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
    destroy: () => { destroyed = true; },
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
