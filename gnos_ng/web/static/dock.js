// Monitor-Dock unten auf jeder Seite: Hoehe ziehen, einklappen, als eigenes
// Fenster (/monitor) ausdocken und zurueckholen.  Abstimmung mit dem
// Monitorfenster ueber BroadcastChannel (sonst Pruefung von window.closed).
// Regel: Daten von aussen nur als Text einsetzen (textContent), nie als HTML.

import { t, el, icon } from "./core.js";
import { MonitorView, loadPrefs, savePrefs, lineText } from "./monitor-view.js";

export const CHANNEL = "gnos-monitor";
const WINDOW_NAME = "gnos-monitor";
const DEFAULT_LINES = 5;
const OVERVIEW_LINES = 3;
const MIN_LINES = 3;
const MAX_SHARE = 0.45;             // hoechstens 45 % der Fensterhoehe
const NARROW = "(max-width: 900px)";

export function createDock(root) {
  const prefs = loadPrefs();
  const narrow = window.matchMedia ? window.matchMedia(NARROW).matches : false;
  const savedHeight = Number(prefs.height) || 0;
  const dock = {
    collapsed: typeof prefs.collapsed === "boolean" ? prefs.collapsed : narrow,
    undocked: false,
    compact: false,
    userSized: savedHeight > 0,
    height: savedHeight,            // Hoehe der Zeilenliste in px
    newCount: 0,
    popup: null,
    pollTimer: null,
  };

  // -- Bausteine ----------------------------------------------------------------
  const undockBtn = el("button", { class: "btn btn-small mon-icon-btn", type: "button",
                                   title: t("dock.undock"), "aria-label": t("dock.undock"),
                                   onclick: () => undock() },
    icon("external"), el("span", { text: t("dock.undock") }));
  const collapseBtn = el("button", { class: "btn btn-small mon-icon-btn", type: "button", "aria-expanded": "true",
                                     title: t("dock.collapse"), "aria-label": t("dock.collapse"),
                                     onclick: () => setCollapsed(true) },
    icon("chevron-down"), el("span", { text: t("dock.collapse") }));
  const view = new MonitorView({ actions: [undockBtn, collapseBtn] });

  const grip = el("div", { class: "dock-grip", role: "separator", tabindex: "0",
    "aria-orientation": "horizontal", "aria-label": t("dock.grip"), title: t("dock.grip.hint") });
  const barText = el("span", { class: "dock-bar-text mono" });
  const barCount = el("span", { class: "count", hidden: true });
  const bar = el("div", { class: "dock-bar" },
    icon("monitor"), el("strong", { text: t("mon.title") }), barText, barCount,
    el("button", { class: "btn btn-small", type: "button", "aria-expanded": "false",
                   onclick: () => setCollapsed(false) }, icon("chevron-up"), el("span", { text: t("dock.expand") })));
  const blocked = el("p", { class: "dock-blocked msg msg-warn", hidden: true },
    el("span", { text: t("dock.blocked") }), " ",
    el("a", { href: "/monitor", target: WINDOW_NAME, rel: "opener",
              onclick: () => { blocked.hidden = true; setUndocked(true); } }, t("dock.blocked.link")));
  const away = el("div", { class: "dock-bar dock-away" },
    icon("external"), el("span", { text: t("dock.away") }),
    el("button", { class: "btn btn-small", type: "button", onclick: () => redock(true) },
      icon("download"), el("span", { text: t("dock.back") })));
  root.replaceChildren(grip, el("div", { class: "dock-main" }, view.root), bar, away, blocked);
  root.setAttribute("aria-label", t("mon.title"));

  // -- Hoehe -------------------------------------------------------------------
  function lineHeight() {
    const probe = parseFloat(getComputedStyle(view.list).lineHeight);
    return Number.isFinite(probe) && probe > 0 ? probe : 19;
  }
  function chrome() {
    // Kopfzeile + Rahmen; alles ausser der Zeilenliste
    return view.head.offsetHeight + 18;
  }
  function clamp(px) {
    const lh = lineHeight();
    const max = Math.max(MIN_LINES * lh, window.innerHeight * MAX_SHARE - chrome());
    return Math.round(Math.min(max, Math.max(MIN_LINES * lh + 16, px)));
  }
  function defaultHeight() {
    const lines = dock.compact ? OVERVIEW_LINES : DEFAULT_LINES;
    return Math.round(lines * lineHeight() + 16);
  }
  function applyHeight() {
    if (!dock.userSized || !dock.height) dock.height = defaultHeight();
    dock.height = clamp(dock.height);
    root.style.setProperty("--dock-list", `${dock.height}px`);
    grip.setAttribute("aria-valuenow", String(Math.round(dock.height / lineHeight())));
    publishSize();
  }
  function publishSize() {
    // fuer Seiten mit fester Hoehe (Chat, Listen): Platz des Docks abziehen
    document.documentElement.style.setProperty("--dock-h", `${root.offsetHeight}px`);
  }

  let drag = null;
  grip.addEventListener("pointerdown", (ev) => {
    if (dock.collapsed || dock.undocked) return;
    drag = { y: ev.clientY, h: dock.height };
    grip.setPointerCapture(ev.pointerId);
    root.classList.add("dragging");
    ev.preventDefault();
  });
  grip.addEventListener("pointermove", (ev) => {
    if (!drag) return;
    dock.height = clamp(drag.h + (drag.y - ev.clientY));
    root.style.setProperty("--dock-list", `${dock.height}px`);
    publishSize();
  });
  const endDrag = () => {
    if (!drag) return;
    drag = null;
    root.classList.remove("dragging");
    dock.userSized = true;
    applyHeight();
    savePrefs({ height: dock.height });
  };
  grip.addEventListener("pointerup", endDrag);
  grip.addEventListener("pointercancel", endDrag);
  grip.addEventListener("dblclick", () => {
    dock.userSized = false;
    dock.height = defaultHeight();
    applyHeight();
    savePrefs({ height: 0 });
  });
  grip.addEventListener("keydown", (ev) => {
    const step = lineHeight();
    if (ev.key === "ArrowUp") { dock.height += step; dock.userSized = true; }
    else if (ev.key === "ArrowDown") { dock.height -= step; dock.userSized = true; }
    else if (ev.key === "Home") { dock.userSized = false; dock.height = defaultHeight(); }
    else return;
    ev.preventDefault();
    applyHeight();
    savePrefs({ height: dock.userSized ? dock.height : 0 });
  });
  window.addEventListener("resize", () => applyHeight());
  if ("ResizeObserver" in window) new ResizeObserver(() => publishSize()).observe(root);

  // -- Einklappen ------------------------------------------------------------------
  function setCollapsed(value) {
    dock.collapsed = value;
    dock.newCount = 0;
    savePrefs({ collapsed: value });
    renderMode();
    if (!value) view.scrollToEnd();
  }

  function renderBar() {
    const last = view.last();
    barText.textContent = last ? lineText(last) : t("dock.nolines");
    barCount.hidden = !dock.newCount;
    barCount.textContent = String(dock.newCount);
    barCount.setAttribute("aria-label", t("dock.new", { n: dock.newCount }));
  }

  function renderMode() {
    root.dataset.mode = dock.undocked ? "away" : dock.collapsed ? "collapsed" : "open";
    renderBar();
    applyHeight();
  }

  view.onChange((item) => {
    if (item && dock.collapsed) dock.newCount += 1;
    if (dock.collapsed) renderBar();
  });

  // -- Aus- und Andocken -------------------------------------------------------
  const channel = "BroadcastChannel" in window ? new BroadcastChannel(CHANNEL) : null;
  if (channel) {
    channel.addEventListener("message", (ev) => {
      const msg = ev.data || {};
      if (msg.type === "hello" || msg.type === "pong") setUndocked(true);
      else if (msg.type === "closed" || msg.type === "docked") setUndocked(false);
    });
  }

  function setUndocked(value) {
    if (dock.undocked === value) return;
    dock.undocked = value;
    savePrefs({ undocked: value });
    renderMode();
    if (!value) { stopPoll(); view.load(); }
  }

  function startPoll() {
    // Rueckfall ohne BroadcastChannel: Fenster geschlossen?
    stopPoll();
    dock.pollTimer = setInterval(() => {
      if (!dock.popup || dock.popup.closed) setUndocked(false);
    }, 1000);
  }
  function stopPoll() { if (dock.pollTimer) clearInterval(dock.pollTimer); dock.pollTimer = null; }

  function undock() {
    if (dock.popup && !dock.popup.closed) { dock.popup.focus(); return; }
    const win = window.open("/monitor", WINDOW_NAME, "popup,width=1000,height=400");
    if (!win) { blocked.hidden = false; return; }
    blocked.hidden = true;
    dock.popup = win;
    try { win.focus(); } catch (e) { /* egal */ }
    setUndocked(true);
    if (!channel) startPoll();
  }

  function redock(tellWindow) {
    if (tellWindow && channel) channel.postMessage({ type: "dock" });
    if (tellWindow && dock.popup && !dock.popup.closed) {
      try { dock.popup.close(); } catch (e) { /* fremdes Fenster */ }
    }
    dock.popup = null;
    setUndocked(false);
  }

  // Nach dem Neuladen: lebt das Monitorfenster noch?
  if (prefs.undocked && channel) {
    dock.undocked = true;
    channel.postMessage({ type: "ping" });
    setTimeout(() => { if (!dock.answered) setUndocked(false); }, 1500);
    channel.addEventListener("message", (ev) => { if ((ev.data || {}).type === "pong") dock.answered = true; });
  }

  renderMode();

  return {
    view,
    push(item) { if (!dock.undocked) view.push(item); else view.lastSeq = Math.max(view.lastSeq, item.seq || 0); },
    reload() { if (!dock.undocked) view.load(true); else view.lastSeq = 0; },
    expand() { if (dock.undocked) { if (dock.popup && !dock.popup.closed) dock.popup.focus(); return; } setCollapsed(false); },
    setCompact(value) { dock.compact = Boolean(value); if (!dock.userSized) applyHeight(); },
    undock,
    resize: applyHeight,
  };
}
