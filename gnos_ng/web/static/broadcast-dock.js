// Rundruf & Bake: als eigenes Fenster (/broadcast) ausdocken und zurueckholen.
// Abstimmung mit dem Rundruf-Fenster ueber BroadcastChannel (sonst Pruefung
// von popup.closed).  Die Seite selbst ist pages.broadcastPage (wiederverwendet).
// Regel: Daten von aussen nur als Text einsetzen (textContent), nie als HTML.

import { t, el, icon } from "./core.js";
import { broadcastPage } from "./pages.js";

export const CHANNEL = "gnos-broadcast";
const WINDOW_NAME = "gnos-broadcast";
const PREF_KEY = "gnos-broadcast";

// -- persistenter Zustand (ueberlebt Seitenwechsel und Neuladen) ----------
// app.js fragt isBroadcastUndocked() ab, um Zaehler/Ton zu unterdruecken,
// solange das Rundruf-Fenster die Anzeige uebernimmt.  Der Kanal lebt auf
// Modulebene, damit "closed"/"docked" auch ankommen, wenn gerade eine andere
// Seite offen ist.  Initialisiert wird er einmal in app.js (startShell).
let undocked = false;
let channel = null;
let initialized = false;
const subs = new Set();

export function isBroadcastUndocked() {
  return undocked;
}

function loadUndocked() {
  try { return localStorage.getItem(PREF_KEY) === "true"; }
  catch (e) { return false; }
}

function saveUndocked(value) {
  try { localStorage.setItem(PREF_KEY, value ? "true" : "false"); }
  catch (e) { /* privat */ }
}

function setBroadcastUndocked(value) {
  if (undocked === value) return;
  undocked = value;
  saveUndocked(value);
  for (const fn of [...subs]) fn(value);
}

function subscribeBroadcast(fn) {
  subs.add(fn);
  return () => subs.delete(fn);
}

export function initBroadcastDock() {
  if (initialized) return;
  initialized = true;
  channel = "BroadcastChannel" in window ? new BroadcastChannel(CHANNEL) : null;
  if (channel) {
    channel.addEventListener("message", (ev) => {
      const msg = ev.data || {};
      if (msg.type === "hello" || msg.type === "pong") setBroadcastUndocked(true);
      else if (msg.type === "closed" || msg.type === "docked") setBroadcastUndocked(false);
    });
  }
  undocked = channel ? loadUndocked() : false;
}

// -- Seite im Hauptfenster --------------------------------------------------
export function broadcastDockPage(main) {
  const inner = el("div", { class: "bc-dock-page" });
  const undockBtn = el("button", { class: "btn btn-small", type: "button", onclick: () => undock() },
    icon("external"), el("span", { text: t("dock.undock") }));
  const head = el("div", { class: "page-actions bc-dock-head" }, undockBtn);
  const away = el("div", { class: "card bc-away" },
    el("p", { class: "bc-away-text" }, icon("external"), el("span", { text: t("bc.undocked") })),
    el("button", { class: "btn btn-small", type: "button", onclick: () => redock(true) },
      icon("download"), el("span", { text: t("dock.back") })));
  const blocked = el("p", { class: "msg msg-warn bc-blocked", hidden: true },
    el("span", { text: t("bc.blocked") }), " ",
    el("a", { href: "/broadcast", target: WINDOW_NAME, rel: "opener",
              onclick: () => { blocked.hidden = true; setBroadcastUndocked(true); } }, t("bc.blocked.link")));

  let page = null;                       // broadcastPage-Instanz
  const dock = { popup: null, pollTimer: null, answered: false };

  function mount() {
    if (page) page.destroy();
    page = broadcastPage(inner);
  }

  function render() {
    if (undocked) {
      head.replaceChildren();
      main.replaceChildren(blocked, away);
    } else {
      head.replaceChildren(undockBtn);
      main.replaceChildren(head, blocked, inner);
    }
  }

  function apply(value) {
    if (value) {
      if (page) { page.destroy(); page = null; }
    } else {
      stopPoll();
      mount();
    }
    render();
  }

  const unsubscribe = subscribeBroadcast(apply);
  let destroyed = false;
  let pingTimer = null;

  // eigener Kanal nur fuer pong (Neuladen: lebt das Fenster noch?)
  const onChannelMessage = (ev) => {
    if ((ev.data || {}).type === "pong") dock.answered = true;
  };
  if (channel) channel.addEventListener("message", onChannelMessage);

  function startPoll() {
    // Rueckfall ohne BroadcastChannel: Fenster geschlossen?
    stopPoll();
    dock.pollTimer = setInterval(() => {
      if (!dock.popup || dock.popup.closed) setBroadcastUndocked(false);
    }, 1000);
  }
  function stopPoll() { if (dock.pollTimer) clearInterval(dock.pollTimer); dock.pollTimer = null; }

  function undock() {
    if (dock.popup && !dock.popup.closed) { dock.popup.focus(); return; }
    const win = window.open("/broadcast", WINDOW_NAME, "popup,width=900,height=800");
    if (!win) { blocked.hidden = false; return; }
    blocked.hidden = true;
    dock.popup = win;
    try { win.focus(); } catch (e) { /* egal */ }
    setBroadcastUndocked(true);
    if (!channel) startPoll();
  }

  function redock(tellWindow) {
    if (tellWindow && channel) channel.postMessage({ type: "dock" });
    if (tellWindow && dock.popup && !dock.popup.closed) {
      try { dock.popup.close(); } catch (e) { /* fremdes Fenster */ }
    }
    dock.popup = null;
    setBroadcastUndocked(false);
  }

  // Nach dem Neuladen: lebt das Rundruf-Fenster noch?
  if (undocked && channel) {
    render();
    dock.answered = false;
    channel.postMessage({ type: "ping" });
    pingTimer = setTimeout(() => {
      pingTimer = null;
      if (!destroyed && !dock.answered) setBroadcastUndocked(false);
    }, 1500);
  } else {
    mount();
    render();
  }

  return {
    onEvent(kind, data) { if (page) page.onEvent(kind, data); },
    destroy() {
      destroyed = true;
      if (pingTimer) { clearTimeout(pingTimer); pingTimer = null; }
      if (channel) channel.removeEventListener("message", onChannelMessage);
      if (page) page.destroy();
      page = null;
      stopPoll();
      unsubscribe();
    },
    undock,
    redock,
  };
}
