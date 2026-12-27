// Seiten Funk-Chat und MeshCom: ein Reiter je Fenster des Kerns.
// Eingaben gehen an das Fenster, als waeren sie dort eingetippt.

import { state, t, el, icon, badge, hhmm, api, toastLines, toast, debounce, utf8len, field, stationColorClass, extractCallsign, portKind, snapshotInputs, restoreInputs, isOwnCall, isPlainLine, directOnlyNotice } from "./core.js";

import { encodeCodec2, decodeCodec2ToWav } from "./vendor/codec2/codec2.js";

const voiceCache = new Map();
function voicePlayer(voice) {
  const label = el("span", { text: t("chat.voice.label", { sec: voice.duration.toFixed(1).replace(".", t("chat.voice.decimal")) }) });
  const status = el("span", { class: "muted" });
  const player = el("audio", { controls: true, preload: "none" });
  const button = el("button", { class: "btn btn-small", type: "button", text: t("chat.voice.play") });
  button.onclick = async () => {
    button.disabled = true;
    status.textContent = t("chat.voice.loading");
    try {
      let pending = voiceCache.get(voice.ref);
      if (!pending) {
        pending = (async () => {
          const response = await fetch(`/api/chat/voice?name=${encodeURIComponent(voice.ref)}`, { credentials: "same-origin", cache: "no-store" });
          if (!response.ok) throw new Error("voice fetch");
          return URL.createObjectURL(await decodeCodec2ToWav(new Uint8Array(await response.arrayBuffer())));
        })();
        voiceCache.set(voice.ref, pending);
      }
      player.src = await pending;
      status.textContent = "";
      button.replaceWith(player);
      await player.play();
    } catch (err) {
      voiceCache.delete(voice.ref);
      if (player.isConnected) player.replaceWith(button);
      status.textContent = t("chat.voice.error");
      button.disabled = false;
    }
  };
  return el("div", { class: "chat-voice" }, label, button, status);
}

const STATUS_BADGE = {
  connected: ["ok", "state.connected"],
  calling: ["warn", "state.connecting"],
  incoming: ["warn", "state.connecting"],
  disconnected: ["neutral", "state.disconnected"],
  idle: ["neutral", "state.idle"],
};

function statusBadge(win) {
  const [kind, key] = STATUS_BADGE[win.status] || ["neutral", "state.idle"];
  return badge(kind, t(key));
}

// Rueckfrage in Mesh Live zeigt der Browser als Balken mit Knoepfen;
// die gleichen Zeilen des Kerns im Verlauf werden ausgeblendet.
const LIVE_CONFIRM = [/^\*\*\* Du bist im MeshCom Live Fenster\./, /^ {4}Text: /, /^ {4}1 = ja \(senden\), 2 = Abbruch\.$/];
function hiddenEntry(e, win) {
  return win.kind === "mesh_live" && e.kind === "sys" && LIVE_CONFIRM.some((re) => re.test(e.text));
}

function tabLabel(win) {
  if (win.kind === "room") return win.call || win.target;
  if (win.kind === "mesh_live") return t("mesh.live");
  if (win.kind === "mesh_dm") return t("mesh.dm");
  if (win.kind === "mesh_group") {
    const base = t("mesh.group", { n: win.slot });
    return win.group ? `${base} · ${win.group}` : base;
  }
  if (win.kind === "mesh") return t("mesh.free");
  if (win.target) return win.call || win.target;
  return t("chat.free", { n: win.number });
}

function tabLabelNode(win) {
  if (win.kind === "mesh" && win.target) {
    return el("span", {}, `${t("mesh.free")} · `, el("span", { class: "call", text: win.call || win.target }));
  }
  return el("span", { class: win.target ? "call" : null, text: tabLabel(win) });
}

// -- Verlauf ----------------------------------------------------------------
function entryNode(e, win) {
  if (e.tag === "sep" && !e.text) return null;
  if (e.plain) {
    // Server markierte die Zeile als Klartext (System, Tabelle, Hilfe)
    return el("li", { class: "line line-plain" }, el("span", { text: e.text }));
  }
  if (win && win.plain && (e.kind === "in" || e.kind === "out")) {
    // Mailbox: Klartext wie im Terminal, ohne Sprechblasen
    return el("li", { class: `line line-plain ${e.kind === "out" ? "line-tx" : ""}` },
      el("span", { text: e.kind === "out" ? `> ${e.text}` : e.text }));
  }
  if (e.kind === "in" && /^\s*\*\*\*/.test(e.text)) {
    // Ansagen eines Convers-Raums (***): Klartext, keine Blase
    return el("li", { class: "line line-plain" }, el("span", { text: e.text }));
  }
  if (e.kind === "in" && win && (win.kind === "room" || win.convers) && isPlainLine(e.text)) {
    // Rueckfall: nicht markierte Systemzeile im Raum (*, Tabelle, Hilfe)
    return el("li", { class: "line line-plain" }, el("span", { text: e.text }));
  }
  if (e.kind === "in" || e.kind === "out") {
    let own = e.kind === "out";
    let sender = e.sender;
    let body = e.text;
    let stnCls = "";
    if (!own && win && win.kind) {
      if (win.kind.startsWith("mesh")) {
        stnCls = stationColorClass(e.sender);
      } else if (win.kind === "room") {
        const parsed = extractCallsign(e.text);
        if (parsed) { sender = parsed.call; body = parsed.rest || e.text; }
        if (parsed && isOwnCall(parsed.call)) own = true;
        else stnCls = stationColorClass(sender);
      }
    }
    return el("li", { class: `bubble ${own ? "bubble-own" : "bubble-in"}${stnCls ? " " + stnCls : ""}` },
      el("div", { class: "bubble-head" },
        el("span", { class: "call", text: own ? t("chat.me") : sender }),
        el("time", { text: hhmm(e.ts) })),
      e.voice ? voicePlayer(e.voice) : el("div", { class: "bubble-text", text: body }),
      own && e.status ? el("div", { class: `bubble-status ${statusClass(e.status)}`, text: statusText(e.status) }) : null);
  }
  const cls = { warn: "line-warn", err: "line-err", ok: "line-ok", tx: "line-tx", rx: "line-rx" }[e.tag] || "";
  return el("li", { class: `line ${cls}` },
    el("time", { text: hhmm(e.ts) }), el("span", { text: e.text }));
}

function statusClass(s) {
  if (s.includes("✓") || s.startsWith("delivered") || s === "acked") return "st-ok";
  if (s === "waiting" || s.includes("queue")) return "st-wait";
  if (s.includes("no ack") || s.includes("fail") || s.includes("error")) return "st-err";
  return "st-wait";
}

function statusText(s) {
  if (s === "waiting") return t("mesh.st.waiting");
  return s;
}

// -- Seite --------------------------------------------------------------------
// mode: "radio", "mesh" oder "room" (Convers-Raum als Sysop)
export function chatPage(main, mode) {
  const page = { windows: [], current: null, view: null, destroyed: false, fresh: new Set() };
  let recording = null;
  const tabs = el("div", { class: "tabs", role: "tablist", "aria-label": t(mode === "radio" ? "nav.radiochat" : mode === "room" ? "nav.convers" : "nav.meshcom") });
  const fileIn = el("input", { type: "file", hidden: true, accept: ".txt,.text,.md,.markdown,.csv,.tsv,.log,.json,.xml,.ini,.cfg,.conf,.yaml,.yml,.nmea,.htm,.html,text/*", onchange: () => uploadFile() });
  const progress = el("p", { class: "msg msg-info chat-progress", hidden: true, "aria-live": "polite" });
  const head = el("div", { class: "chat-head" });
  const log = el("ol", { class: "chat-log", "aria-live": "polite" });
  const eventLine = el("p", { class: "chat-event", hidden: true });
  const extra = el("div", { class: "chat-extra" });
  const form = el("form", { class: "chat-input" });
  const body = el("section", { class: "card chat" }, head, progress, extra, log, eventLine, form, fileIn);
  const toolbar = el("div", { class: "page-actions" });
  main.replaceChildren(mode === "room" ? "" : el("div", { class: "tabbar" }, tabs, toolbar), body);

  if (mode === "radio") {
    toolbar.append(el("button", { class: "btn btn-primary", type: "button", onclick: () => connectDialog() },
      icon("plus"), t("chat.connect")));
  }

  const isMine = (w) => mode === "radio" ? w.kind === "radio" : mode === "room" ? w.kind === "room" : w.kind.startsWith("mesh");

  async function loadWindows() {
    const res = await api("/api/windows");
    if (!res.ok || page.destroyed) return;
    page.windows = res.data.windows.filter(isMine);
    if (!page.windows.length) {
      abortRecording();
      main.replaceChildren(el("div", { class: "tabbar" }, el("div", { class: "tabs" }), toolbar), el("section", { class: "card" },
        el("p", { class: "empty", text: t(mode === "radio" ? "chat.none" : mode === "room" ? "conv.room.out" : "mesh.none") })));
      return;
    }
    // MeshCom: ohne Auswahl "Mesh Live" vorbelegen
    const live = mode === "mesh" && !page.current ? page.windows.find((w) => w.kind === "mesh_live") : null;
    const wanted = page.current ?? (Number(state.param) || (live && live.index));
    if (!page.windows.some((w) => w.index === wanted)) {
      abortRecording();
      const busy = page.windows.find((w) => w.status === "connected" || w.unread);
      page.current = (busy || page.windows[0]).index;
    } else {
      page.current = wanted;
    }
    renderTabs();
    await loadView();
  }

  function renderTabs() {
    tabs.replaceChildren(...page.windows.map((w) => el("button", {
      class: "tab", type: "button", role: "tab",
      "aria-selected": String(w.index === page.current),
      onclick: () => { if (page.current !== w.index) abortRecording(); page.current = w.index; page.fresh.delete(w.index); history.replaceState(null, "", `#${state.route}/${w.index}`); renderTabs(); loadView(); },
    }, tabLabelNode(w),
      w.kind === "radio" || w.kind === "mesh" ? el("span", { class: `dot dot-${w.status}`, "aria-hidden": "true" }) : null,
      w.unread && w.index !== page.current ? el("span", { class: "count", text: String(w.unread) })
        : page.fresh.has(w.index) && w.index !== page.current ? el("span", { class: "nav-new", title: t("nav.new") }) : null)));
  }

  let pendingSeen = null;
  function markSeen(index) {
    if (document.visibilityState !== "visible") {
      pendingSeen = index;
      return;
    }
    pendingSeen = null;
    api("/api/window/seen", { index });
  }
  const onVisible = () => {
    if (document.visibilityState === "visible" && !page.destroyed && pendingSeen !== null && pendingSeen === page.current) {
      const idx = pendingSeen;
      pendingSeen = null;
      api("/api/window/seen", { index: idx });
    }
  };
  document.addEventListener("visibilitychange", onVisible);

  async function loadView() {
    const idx = page.current;
    const q = mode === "radio" || mode === "room" ? "&chat_only=1" : "";
    const res = await api(`/api/window?index=${idx}${q}`);
    if (!res.ok || page.destroyed || idx !== page.current) return;
    page.view = res.data;
    const w = res.data.window;
    const i = page.windows.findIndex((x) => x.index === w.index);
    if (i >= 0) page.windows[i] = w;
    if (w.unread) markSeen(w.index);
    renderHead(w);
    armTypingTimer(w);
    renderExtra(w);
    if (recording && (recording.index !== w.index || w.status !== "connected" || w.plain || w.convers)) abortRecording();
    renderForm(w);
    const entries = res.data.entries.filter((e) => !hiddenEntry(e, w));
    const logKey = w.index + "|" + JSON.stringify(entries.map((e) => [e.kind, e.text, e.tag, e.sender,
      e.ts, e.status, e.plain, e.voice ? [e.voice.ref, e.voice.duration, e.voice.own] : null]));
    if (logKey !== page.logKey) {
      const atBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 40;
      log.replaceChildren(...entries.map((e) => entryNode(e, w)).filter(Boolean));
      page.logKey = logKey;
      if (atBottom || !page.scrolled) { log.scrollTop = log.scrollHeight; page.scrolled = true; }
    }
    const ev = w.kind === "mesh_live" && w.confirm ? null : res.data.event;
    eventLine.hidden = !ev;
    renderProgress();
    if (ev) {
      eventLine.className = `chat-event msg msg-${ev.level === "warn" ? "warn" : ev.level === "err" ? "err" : ev.level === "ok" ? "ok" : "info"}`;
      eventLine.textContent = ev.text;
    }
  }

  function armTypingTimer(w) {
    clearTimeout(page.typingTimer);
    page.typingTimer = null;
    if (w.kind === "radio" && w.typing && w.typing_until) {
      const ms = Math.max(200, w.typing_until * 1000 - Date.now() + 150);
      page.typingTimer = setTimeout(() => { if (!page.destroyed) loadView(); }, ms);
    }
  }

  function renderHead(w) {
    const actions = el("div", { class: "segmented" });
    if (w.kind === "radio") {
      if (w.status === "connected" || w.status === "calling" || w.status === "incoming") {
        actions.append(
          el("button", { class: "btn btn-small", type: "button", onclick: () => send(":ping") }, t("chat.ping")),
          w.status === "connected" ? el("button", { class: "btn btn-small", type: "button",
            onclick: () => { if (w.relay) directOnlyNotice(); else fileIn.click(); } },
            icon("file"), t("chat.sendfile")) : null,
          w.status === "connected" ? el("button", { class: "btn btn-small", type: "button", onclick: () => send(":convers") },
            icon("users"), t("chat.invite")) : null,
          el("button", { class: "btn btn-small btn-danger", type: "button", onclick: () => send(":d") }, t("chat.disconnect")));
      } else if (w.target) {
        actions.append(el("button", { class: "btn btn-small", type: "button",
          onclick: () => send(`:c ${w.call || w.target}`) }, t("chat.reconnect")));
      }
    }
    if (w.kind === "room") {
      actions.append(el("button", { class: "btn btn-small btn-danger", type: "button", onclick: async () => { await api("/api/convers/leave", {}); if (state.page && state.page.onEvent) state.page.onEvent("window", { kind: "room", index: w.index }); } }, t("conv.leave")));
    }
    if (w.kind === "mesh" && w.target) {
      actions.append(el("button", { class: "btn btn-small btn-danger", type: "button", onclick: () => send(":d") }, t("mesh.close")));
    }
    if (w.dialog) {
      actions.append(el("button", { class: "btn btn-small", type: "button",
        onclick: async () => { const r = await api("/api/window/cancel", { index: w.index }); toastLines(r.data.lines); loadView(); } },
        t("chat.cancel_dialog")));
    }
    const title = w.kind === "room" ? el("span", { class: "call", text: w.call || w.target })
      : w.kind === "radio"
      ? (w.target ? el("span", { class: "call", text: w.call || w.target }) : t("chat.free.long"))
      : w.kind === "mesh" ? (w.target ? el("span", { class: "call", text: w.call || w.target }) : t("mesh.free.long"))
      : w.kind === "mesh_live" ? t("mesh.live.title", { target: w.stream_target || "*" })
      : w.kind === "mesh_group" ? (w.group
        ? t("mesh.group.title", { n: w.slot, group: w.group })
        : t("mesh.group.none", { n: w.slot }))
      : t("mesh.dm.title", { target: w.dm_target || t("common.none") });
    head.replaceChildren(
      el("div", { class: "chat-title" }, el("h2", {}, title),
        w.kind === "radio" || w.kind === "mesh" ? statusBadge(w) : null,
        w.kind === "radio" && w.typing ? el("span", { class: "typing-indicator", text: t("chat.typing") }) : null,
        w.port ? el("span", { class: "muted mono", text: w.port }) : null),
      actions);
  }

  function appendConfirmBar(w) {
    if (!w.confirm) return;
    const key = w.confirm_target === "*" ? "mesh.live.confirm" : "mesh.live.confirm.group";
    extra.append(el("div", { class: "msg msg-warn confirm" },
      el("div", { class: "confirm-text" },
        el("strong", { text: t(key, { group: w.confirm_target || w.group }) }),
        el("span", { class: "muted", text: w.confirm_text })),
      el("button", { class: "btn btn-small btn-primary", type: "button", onclick: () => send("1") }, t("mesh.live.yes")),
      el("button", { class: "btn btn-small", type: "button", onclick: () => send("2") }, t("common.cancel"))));
  }

  function renderExtra(w) {
    const snap = page.extraWin === w.index ? snapshotInputs(extra) : null;
    page.extraWin = w.index;
    extra.replaceChildren();
    if (w.kind === "mesh_live") {
      const group = el("input", { type: "text", placeholder: t("mesh.live.group"), "aria-label": t("mesh.live.group"),
                                   autocomplete: "off", class: "input-small" });
      extra.append(el("div", { class: "segmented" },
        el("button", { class: "btn btn-small", type: "button", "aria-pressed": String(w.stream_target === "*"),
                       onclick: () => send(":mesh *") }, t("mesh.live.all")),
        el("form", { class: "inline-form", onsubmit: (ev) => { ev.preventDefault(); if (group.value.trim()) send(`:mesh ${group.value.trim()}`); } },
          group, el("button", { class: "btn btn-small", type: "submit" }, t("mesh.live.set"))),
        el("button", { class: "btn btn-small", type: "button", onclick: () => send(w.stream_on ? ":mesh off" : ":mesh on") },
          t(w.stream_on ? "mesh.live.off" : "mesh.live.on"))));
      appendConfirmBar(w);
    }
    if (w.kind === "mesh_group") {
      const group = el("input", { type: "text", value: w.group || "", placeholder: t("mesh.live.group"),
                                   "aria-label": t("mesh.live.group"), autocomplete: "off", class: "input-small" });
      const setBtn = el("button", { class: "btn btn-small", type: "submit" }, t("mesh.group.set"));
      extra.append(el("form", { class: "inline-form", onsubmit: async (ev) => {
        ev.preventDefault();
        setBtn.disabled = true;
        const r = await api("/api/meshgroup/set", { slot: w.slot, group: group.value.trim() });
        setBtn.disabled = false;
        if (!r.ok || r.data.ok === false) toastLines(r.data.lines, t("cmd.error"));
        await loadWindows();
      } }, group, setBtn));
      // Gruppenkanaele senden ohne Rueckfrage (Betreiber 05.12.2026)
    }
    if (w.kind === "mesh_dm" && w.partners && w.partners.length) {
      extra.append(el("div", { class: "segmented chips" },
        el("span", { class: "muted", text: t("mesh.dm.partners") }),
        w.partners.map((p) => el("button", {
          class: "btn btn-small mono", type: "button", "aria-pressed": String(p === w.dm_target),
          onclick: () => send(`:dm ${p}`) }, p))));
    }
    restoreInputs(extra, snap);
  }

  function abortRecording() {
    const r = recording;
    recording = null;
    if (!r) return;
    clearInterval(r.timer);
    if (r.recorder) {
      r.recorder.onstop = null;
      if (r.recorder.state !== "inactive") {
        try { r.recorder.stop(); } catch (err) { /* bereits beendet */ }
      }
    }
    if (r.stream) r.stream.getTracks().forEach((track) => track.stop());
  }

  async function startRecording(w) {
    if (w && w.relay) { directOnlyNotice(); return; }
    if (recording) return;
    const r = { index: w.index, chunks: [] };
    recording = r;
    form.onsubmit = (event) => event.preventDefault();
    try {
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || !window.MediaRecorder) throw new Error("microphone unavailable");
      r.stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      if (recording !== r || page.destroyed || page.current !== r.index) {
        r.stream.getTracks().forEach((track) => track.stop()); return;
      }
      r.recorder = new MediaRecorder(r.stream);
      r.recorder.ondataavailable = (event) => { if (event.data.size) r.chunks.push(event.data); };
      r.recorder.onerror = () => { abortRecording(); toast(t("chat.voice.error"), "warn"); renderForm(w); };
      r.recorder.onstop = async () => {
        clearInterval(r.timer);
        r.stream.getTracks().forEach((track) => track.stop());
        if (recording !== r) return;
        try {
          const AC = window.AudioContext || window.webkitAudioContext;
          const ctx = new AC();
          let decoded;
          try { decoded = await ctx.decodeAudioData(await new Blob(r.chunks).arrayBuffer()); }
          finally { await ctx.close(); }
          const length = Math.min(120000, Math.floor(decoded.duration * 8000 / 160) * 160);
          if (!length) throw new Error("empty recording");
          const offline = new OfflineAudioContext(1, length, 8000);
          const source = offline.createBufferSource();
          source.buffer = decoded; source.connect(offline.destination); source.start();
          const samples = (await offline.startRendering()).getChannelData(0);
          const pcm = new Int16Array(length);
          for (let i = 0; i < length; i++) {
            const sample = Math.max(-1, Math.min(1, samples[i]));
            pcm[i] = sample < 0 ? sample * 32768 : sample * 32767;
          }
          const bytes = await encodeCodec2(pcm, 3200);
          if (recording !== r || page.destroyed || page.current !== r.index) return;
          const response = await fetch(`/api/files/upload?index=${r.index}&name=voice-${Date.now()}.c2`, {
            method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/octet-stream", "X-CSRF-Token": state.csrf }, body: bytes });
          const data = await response.json().catch(() => ({}));
          toastLines(data.lines, response.ok && data.ok !== false ? t("chat.file.started") : t("cmd.error"));
        } catch (err) { if (recording === r) toast(t("chat.voice.error"), "warn"); }
        finally { if (recording === r) { recording = null; renderForm(w); loadView(); } }
      };
      r.recorder.start();
      const remaining = el("span", { "aria-live": "polite" });
      const bar = el("progress", { max: "15", value: "0" });
      const stop = () => {
        if (r.sending) return;
        if (r.recorder.state !== "inactive") {
          r.sending = true;
          clearInterval(r.timer);
          form.replaceChildren(el("div", { class: "chat-voice-recording" },
            el("span", { text: t("chat.voice.sending") })));
          r.recorder.stop();
        }
      };
      const cancel = () => { if (r.sending) return; abortRecording(); renderForm(w); };
      form.onsubmit = (event) => event.preventDefault();
      form.replaceChildren(el("div", { class: "chat-voice-recording" }, remaining, bar,
        el("button", { class: "btn", type: "button", onclick: cancel, text: t("common.cancel") }),
        el("button", { class: "btn btn-primary", type: "button", onclick: stop, text: t("chat.voice.send") })));
      const started = performance.now();
      const tick = () => {
        const elapsed = Math.min(15, (performance.now() - started) / 1000);
        remaining.textContent = t("chat.voice.remaining", { sec: Math.ceil(15 - elapsed) });
        bar.value = elapsed;
        if (elapsed >= 15) stop();
      };
      tick(); r.timer = setInterval(tick, 100);
    } catch (err) {
      if (recording === r) { abortRecording(); toast(t("chat.voice.error"), "warn"); renderForm(w); }
    }
  }

  function renderForm(w) {
    if (recording && recording.index === w.index) return;
    // gleiches Fenster: angefangene Eingabe behalten
    const snap = page.formWin === w.index ? snapshotInputs(form) : null;
    const prevDmTarget = page.formWin === w.index ? page.formDmTarget : undefined;
    page.formWin = w.index;
    const needsCall = w.kind === "mesh" && !w.target;
    const isDm = w.kind === "mesh_dm";
    const dmTarget = isDm ? (w.dm_target || "") : "";
    const noGroup = w.kind === "mesh_group" && !w.group;
    const ro = (w.kind === "mesh_live" || w.kind === "mesh_group") && Boolean(w.readonly);
    const disabled = noGroup || ro;
    const callIn = el("input", { type: "text", autocomplete: "off", spellcheck: "false", class: "mono input-call",
                                 placeholder: isDm ? t("mesh.dm.call") : t("mesh.call"),
                                 "aria-label": isDm ? t("mesh.dm.call") : t("mesh.call"),
                                 value: isDm && dmTarget ? dmTarget : undefined });
    const textIn = el("input", { type: "text", autocomplete: "off", "aria-label": t("chat.text"),
                                 disabled,
                                 placeholder: ro ? t("mesh.live.readonly", { server: w.sync_server || "server" })
                                   : t(noGroup ? "mesh.group.need"
                                   : w.kind === "radio" && w.status !== "connected" ? "chat.placeholder.cmd" : "chat.placeholder") });
    const counter = el("span", { class: "bytes muted", "aria-live": "off" });
    const max = w.max_bytes || 0;
    const notifyTyping = () => {
      if (!textIn.value.trim() || w.kind !== "radio" || w.status !== "connected"
          || w.plain || w.convers) return;
      const now = Date.now();
      if (page.typingSentWin === w.index && now - page.typingSentAt < 10000) return;
      page.typingSentWin = w.index;
      page.typingSentAt = now;
      api("/api/window/typing", { index: w.index }).catch(() => {});
    };
    const update = () => {
      if (max) {
        const n = utf8len(textIn.value);
        counter.textContent = t("mesh.bytes", { n, max });
        counter.classList.toggle("over", n > max);
      }
      notifyTyping();
    };
    textIn.addEventListener("input", update);
    const button = el("button", { class: "btn btn-primary", type: "submit", disabled }, icon("send"), el("span", { text: t("chat.send") }));
    const prevFocus = document.activeElement && form.contains(document.activeElement);
    const mic = w.kind === "radio" && w.status === "connected" && !w.plain && !w.convers
      ? el("button", { class: "btn chat-voice-mic", type: "button", title: t("chat.voice.record"), "aria-label": t("chat.voice.record"), onclick: () => { if (w.relay) directOnlyNotice(); else startRecording(w); } }, icon("mic")) : null;
    form.replaceChildren(...[needsCall || isDm ? callIn : null, textIn, max ? counter : null, mic, button].filter(Boolean));
    const kept = restoreInputs(form, snap);
    // Das Ziel-Feld folgt einem tatsaechlichen Zielwechsel (Chip, :dm,
    // gesendete DM); eine laufende Eingabe bleibt sonst erhalten.
    if (isDm && prevDmTarget !== dmTarget) callIn.value = dmTarget;
    if (isDm) page.formDmTarget = dmTarget;
    update();
    form.onsubmit = async (ev) => {
      ev.preventDefault();
      if (disabled) return;
      let text = textIn.value;
      if (needsCall) {
        if (!callIn.value.trim()) { callIn.focus(); return; }
        if (!text.trim()) return;
        text = `${callIn.value.trim()} ${text}`;
      } else if (isDm) {
        const target = callIn.value.trim().toUpperCase();
        if (!target) { callIn.focus(); return; }
        callIn.value = target;
        if (!text.trim()) {
          if (target === dmTarget) return;
          text = `:dm ${target}`;
        } else if (target !== dmTarget) {
          // Ziel setzen und in einem Schritt senden
          text = `@${target} ${text}`;
        }
      } else if (!text.trim()) {
        return;
      }
      // vor dem Senden leeren: ein Neuaufbau waehrend des Sendens soll den
      // gesendeten Text nicht als angefangene Eingabe zurueckholen
      textIn.value = "";
      update();
      button.disabled = true;
      await send(text);
      button.disabled = false;
      if (textIn.isConnected) textIn.focus();
      else { const cur = form.querySelector("input[aria-label]:not(.input-call)"); if (cur) cur.focus(); }
    };
    if (prevFocus && !kept && !noGroup) ((needsCall || isDm) && !callIn.value ? callIn : textIn).focus();
  }

  async function send(text) {
    const res = await api("/api/window/input", { index: page.current, text });
    if (!res.ok || res.data.ok === false) toastLines(res.data.lines, t("cmd.error"));
    else if (text.startsWith(":")) toastLines(res.data.lines);
    await loadView();
  }

  function renderProgress() {
    const list = ((state.status && state.status.transfers) || []).filter((x) => x.window === page.current);
    progress.hidden = !list.length;
    progress.textContent = list.length ? t("chat.progress", { text: list.map((x) => x.text).join(" · ") }) : "";
  }

  async function uploadFile() {
    const file = fileIn.files && fileIn.files[0];
    fileIn.value = "";
    if (!file) return;
    let res;
    try {
      const r = await fetch(`/api/files/upload?index=${page.current}&name=${encodeURIComponent(file.name)}`, {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/octet-stream", "X-CSRF-Token": state.csrf }, body: file });
      res = { ok: r.ok, data: await r.json().catch(() => ({})) };
    } catch (e) { res = { ok: false, data: {} }; }
    toastLines(res.data.lines, res.ok ? t("chat.file.started") : t("cmd.error"));
    loadView();
  }

  async function connectDialog(call = "") {
    const dlg = document.getElementById("form-dialog");
    const ports = (state.status && state.status.ports) || [];
    const callIn = el("input", { type: "text", class: "mono", autocomplete: "off", spellcheck: "false",
                                 required: true, value: call || (state.status && state.status.connect_default) || "",
                                 placeholder: "DL4QB-11" });
    const quick = ((state.status && state.status.connect_targets) || []).map((c) =>
      el("button", { class: "btn btn-small", type: "button", onclick: () => { callIn.value = c.call; callIn.focus(); } },
        `${t(`chat.quick.${c.kind}`)} ${c.call}`));
    // Digipeater (Betreiber 05.12.2026): z. B. DL4QB-2, hoechstens zwei
    const viaIn = el("input", { type: "text", class: "mono", autocomplete: "off", spellcheck: "false",
                                placeholder: "DL4QB-2", "aria-label": t("chat.via") });
    const relayChk = el("input", { type: "checkbox", "aria-label": t("chat.relay") });
    const portSel = el("select", {}, el("option", { value: "", text: t("chat.port.auto") }),
      ports.map((p) => el("option", { value: p.name, text: `${p.name} (${p.kind ? portKind(p.kind) : p.modem})` })));
    const out = el("div", { class: "form-out" });
    const submit = el("button", { class: "btn btn-primary", type: "submit", text: t("chat.connect.go") });
    const form2 = el("form", { class: "stack", onsubmit: async (ev) => {
      ev.preventDefault();
      submit.disabled = true;
      const res = await api("/api/radio/connect", {
        call: callIn.value.trim(), port: portSel.value,
        via: viaIn.value.trim(), relay: relayChk.checked,
      });
      submit.disabled = false;
      if (res.data.ok && res.data.window) {
        dlg.close();
        toastLines(res.data.lines);
        page.current = res.data.window;
        history.replaceState(null, "", `#${state.route}/${res.data.window}`);
        await loadWindows();
      } else {
        out.replaceChildren(el("p", { class: "msg msg-warn", text: (res.data.lines || []).map((l) => l.text).join(" ") || t("cmd.error") }));
      }
    } }, el("h2", { text: t("chat.connect.title") }),
      field(t("mh.call"), callIn), quick.length ? el("div", { class: "segmented" }, quick) : null,
      field(t("chat.via"), viaIn, t("chat.via.hint")),
      el("div", { class: "stack" },
        el("label", { class: "mesh-toggle" }, relayChk, el("span", { text: t("chat.relay") })),
        el("p", { class: "muted", text: t("chat.relay.hint") })),
      ports.length > 1 ? field(t("port.name"), portSel) : null, out,
      el("div", { class: "dialog-actions" },
        el("button", { class: "btn", type: "button", onclick: () => dlg.close(), text: t("common.cancel") }), submit));
    dlg.replaceChildren(form2);
    dlg.showModal();
    callIn.focus();
    callIn.select();
  }
  page.connectDialog = connectDialog;

  const reload = debounce(() => loadView(), 150);
  const relist = debounce(() => loadWindows(), 300);
  page.onEvent = (kind, data) => {
    if (kind !== "window") return;
    const known = page.windows.find((w) => w.index === data.index);
    if (!known && isMine(data)) { relist(); return; }
    if (!known) return;
    const fresh = data.index !== page.current && data.seq !== known.seq && data.news !== false && !page.fresh.has(data.index);
    if (fresh) page.fresh.add(data.index);
    const changedTab = fresh || known.target !== data.target || known.status !== data.status
      || known.group !== data.group
      || (known.unread !== data.unread && data.index !== page.current) || known.title !== data.title;
    Object.assign(known, data);
    if (changedTab) renderTabs();
    if (data.index === page.current) reload();
  };
  page.onStatus = () => renderProgress();
  page.destroy = () => { page.destroyed = true; abortRecording(); clearTimeout(page.typingTimer); document.removeEventListener("visibilitychange", onVisible); };
  page.reload = () => loadWindows();
  loadWindows();
  return page;
}
