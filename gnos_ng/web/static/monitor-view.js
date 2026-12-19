// Monitorzeilen live: gemeinsame Ansicht fuer das Dock (jede Seite) und das
// eigene Fenster /monitor.  Format wie in gnos: HH:MM:SS [F] DIR Text.
// Regel: Daten von aussen nur als Text einsetzen (textContent), nie als HTML.

import { t, el, icon, api, dateLocale } from "./core.js";

export const GROUPS = ["TX", "RX", "SYS", "MESH"];
export const MAX_LINES = 2000;      // Puffer im Browser
export const LOAD_LINES = 500;      // beim Oeffnen vom Server
const PREF_KEY = "gnos-monitor";
const MESH_ERR = /\b(error|errors|fail|failed|failure|timeout|timed out|lost|undeliverable|not delivered|refused|offline|unreachable)\b/i;

// -- gemerkte Einstellungen je Browser (localStorage, Fehler still) ----------
export function loadPrefs() {
  try {
    const raw = JSON.parse(window.localStorage.getItem(PREF_KEY) || "{}");
    return raw && typeof raw === "object" ? raw : {};
  } catch (e) { return {}; }
}

export function savePrefs(changes) {
  const prefs = Object.assign(loadPrefs(), changes);
  try { window.localStorage.setItem(PREF_KEY, JSON.stringify(prefs)); } catch (e) { /* privat/voll */ }
  return prefs;
}

export function groupOf(item) {
  const d = (item.dir || "").toUpperCase();
  return GROUPS.includes(d) ? d : "SYS";
}

// Farbregeln wie im klassischen gnos (ui.py _monitor_tag): TX Cyan; bei RX
// Steuerrahmen (SABM/DISC/UA/DM) Gelb, Daten (I) Gruen, UI hell, Rest
// gedaempft; BROADCAST Gelb fett, BEACON Gelb; dazu MESH Magenta und
// Fehlermeldungen Rot.
const CTL_TYPES = new Set(["SABM", "SABME", "DISC", "UA", "DM", "FRMR"]);
const ERR_TEXT = /\b(error|errors|fail|failed|failure|timeout|timed out|lost|undeliverable|not delivered|refused|unreachable|giving up)\b/i;

function lineClass(item) {
  const g = groupOf(item);
  const cls = ["mon-line", `mon-g-${g.toLowerCase()}`];
  const text = item.text || "";
  const type = (item.type || "").toUpperCase();
  if (item.fake) cls.push("mon-fake");
  else if (/^BROADCAST/.test(text)) cls.push("mon-broadcast");
  else if (/^BEACON/.test(text)) cls.push("mon-beacon");
  else if (g === "TX") cls.push("mon-tx");
  else if (g === "RX") {
    if (CTL_TYPES.has(type)) cls.push("mon-ctl");
    else if (type === "I") cls.push("mon-data");
    else if (type === "UI") cls.push("mon-ui");
    else cls.push("mon-sys");
  } else if (g === "MESH") cls.push(MESH_ERR.test(text) ? "mon-mesh-err" : "mon-mesh");
  else cls.push(ERR_TEXT.test(text) ? "mon-err" : "mon-sys");
  return cls.join(" ");
}

function stamp(ts) {
  return new Date((ts || 0) * 1000).toLocaleTimeString(dateLocale(),
    { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
}

export function lineText(item) {
  return `${stamp(item.ts)} ${item.fake ? "[F]" : "   "} ${(item.dir || "SYS").padEnd(4)} ${item.text || ""}`;
}

function monitorLine(item) {
  return el("li", { class: lineClass(item) },
    el("time", { text: stamp(item.ts) }),
    el("span", { class: "mon-flag", text: item.fake ? "[F]" : "" }),
    el("span", { class: "mon-dir", text: (item.dir || "SYS").toUpperCase() }),
    el("span", { class: "mon-text", text: item.text || "" }));
}

// -- Ansicht ------------------------------------------------------------------
// opts.actions: zusaetzliche Knoepfe rechts in der Kopfzeile (Ausdocken ...)
// opts.onPrefs(prefs): Filter geaendert
export class MonitorView {
  constructor(opts = {}) {
    const prefs = loadPrefs();
    const saved = Array.isArray(prefs.filter) ? prefs.filter.filter((g) => GROUPS.includes(g)) : GROUPS;
    this.filter = new Set(saved);
    this.items = [];
    this.lastSeq = 0;
    this._loadGen = 0;
    this.query = "";
    this.paused = false;
    this.missed = 0;          // waehrend der Pause gesammelt
    this.unseen = 0;          // neue Zeilen, waehrend nach oben gescrollt
    this.follow = true;
    this.listeners = [];
    this.build(opts);
  }

  build(opts) {
    this.list = el("ol", { class: "monitor-log mon-list", "aria-live": "off", tabindex: "0",
                           "aria-label": t("mon.title") });
    this.list.addEventListener("scroll", () => {
      const atBottom = this.list.scrollHeight - this.list.scrollTop - this.list.clientHeight < 24;
      this.follow = atBottom;
      if (atBottom) { this.unseen = 0; this.renderJump(); }
    });
    this.jump = el("button", { class: "btn btn-small mon-jump", type: "button", hidden: true,
                               onclick: () => this.scrollToEnd() });
    this.search = el("input", { type: "search", class: "input-small mon-search", placeholder: t("mon.search"),
                                "aria-label": t("mon.search") });
    let timer = null;
    this.search.addEventListener("input", () => {
      clearTimeout(timer);
      timer = setTimeout(() => { this.query = this.search.value.trim().toLowerCase(); this.render(); }, 200);
    });
    this.filterButtons = GROUPS.map((g) => el("button", {
      class: `btn btn-small mono mon-filter mon-filter-${g.toLowerCase()}`, type: "button",
      "aria-pressed": String(this.filter.has(g)), title: t("mon.filter", { g }),
      onclick: (ev) => {
        if (this.filter.has(g)) this.filter.delete(g); else this.filter.add(g);
        ev.currentTarget.setAttribute("aria-pressed", String(this.filter.has(g)));
        savePrefs({ filter: [...this.filter] });
        this.render();
      } }, g));
    this.pauseBtn = el("button", { class: "btn btn-small mon-icon-btn", type: "button", "aria-pressed": "false",
                                   onclick: () => this.togglePause() });
    this.renderPause();
    const clearBtn = el("button", { class: "btn btn-small mon-icon-btn", type: "button",
                                    title: t("mon.clear.hint"), "aria-label": t("mon.clear"),
                                    onclick: () => this.clear() }, icon("trash"), el("span", { text: t("mon.clear") }));
    this.head = el("div", { class: "mon-head" },
      el("h2", { class: "mon-title" }, icon("monitor"), el("span", { text: t("mon.title") })),
      el("div", { class: "segmented mon-filters", role: "group", "aria-label": t("mon.filters") }, this.filterButtons),
      this.search, this.pauseBtn, clearBtn,
      el("div", { class: "mon-actions" }, opts.actions || []));
    this.root = el("div", { class: "monview" }, this.head,
      el("div", { class: "mon-body" }, this.list, this.jump));
  }

  visible(item) {
    return this.filter.has(groupOf(item)) &&
      (!this.query || `${item.text} ${item.peer} ${item.dir}`.toLowerCase().includes(this.query));
  }

  render() {
    const shown = this.items.filter((i) => this.visible(i));
    this.list.replaceChildren(...shown.map(monitorLine));
    this.unseen = 0;
    this.follow = true;
    this.list.scrollTop = this.list.scrollHeight;
    this.renderJump();
  }

  renderJump() {
    this.jump.hidden = this.follow || !this.unseen;
    this.jump.replaceChildren(el("span", { text: t("mon.jump", { n: this.unseen }) }));
  }

  renderPause() {
    const label = this.paused ? t("mon.resume.n", { n: this.missed }) : t("mon.pause");
    this.pauseBtn.replaceChildren(icon(this.paused ? "play" : "pause"),
      el("span", { text: label }));
    this.pauseBtn.setAttribute("aria-pressed", String(this.paused));
    this.pauseBtn.setAttribute("aria-label", label);
    this.pauseBtn.title = label;
  }

  scrollToEnd() {
    this.list.scrollTop = this.list.scrollHeight;
    this.follow = true;
    this.unseen = 0;
    this.renderJump();
  }

  togglePause() {
    this.paused = !this.paused;
    this.missed = 0;
    this.renderPause();
    if (!this.paused) this.render();
  }

  clear() {
    // nur die Anzeige; gnos behaelt seinen Monitor
    this.items = [];
    this.missed = 0;
    this.renderPause();
    this.render();
    this.emit();
  }

  trim() {
    if (this.items.length > MAX_LINES) this.items.splice(0, this.items.length - MAX_LINES);
  }

  async load(reset = false) {
    const gen = ++this._loadGen;
    if (reset) this.lastSeq = 0;
    const res = await api(`/api/monitor?limit=${LOAD_LINES}`);
    if (!res.ok || gen !== this._loadGen) return null;
    this.items = res.data.items || [];
    this.lastSeq = this.items.length ? (this.items[this.items.length - 1].seq || 0) : 0;
    this.trim();
    this.render();
    this.emit();
    return res.data;
  }

  // neue Zeile aus /api/events
  push(item) {
    if (item.seq && item.seq <= this.lastSeq) return;     // schon geladen
    if (item.seq) this.lastSeq = item.seq;
    this.items.push(item);
    this.trim();
    this.emit(item);
    if (this.paused) { this.missed += 1; this.renderPause(); return; }
    if (!this.visible(item)) return;
    this.list.append(monitorLine(item));
    while (this.list.childElementCount > MAX_LINES) this.list.firstElementChild.remove();
    if (this.follow) this.list.scrollTop = this.list.scrollHeight;
    else { this.unseen += 1; this.renderJump(); }
  }

  last() { return this.items.length ? this.items[this.items.length - 1] : null; }

  onChange(fn) { this.listeners.push(fn); }

  emit(item) { for (const fn of this.listeners) fn(item); }
}
