// Gemeinsame Hilfen der Weboberflaeche.
// Regel: Daten von aussen nur als Text einsetzen (textContent), nie als HTML.

export const LANG_KEY = "gnos-lang";

export const state = {
  t: {},            // Texte aus i18n/<lang>.json (mit Rueckfall auf de.json)
  lang: "de",
  locale: "",
  languages: [{ code: "de", name: "Deutsch" }],
  csrf: "",
  status: null,
  recent: [],
  route: "overview",
  param: "",
  source: null,
  fresh: {},        // Seiten mit Neuem seit dem letzten Besuch (Punkt im Menue)
  page: null,       // aktuelle Unterseite {onEvent(kind, data), destroy()}
  onUnauthorized: null,
  onPasswordChangeRequired: null,
};

export function readLang() {
  try { return localStorage.getItem(LANG_KEY) || ""; } catch (e) { return ""; }
}

export function saveLang(code) {
  try { localStorage.setItem(LANG_KEY, code); } catch (e) { /* privat */ }
}

export function pickLang(languages, def = "de") {
  const codes = new Set((languages || []).map((l) => l.code));
  const saved = readLang();
  if (saved && codes.has(saved)) return saved;
  const nav = (navigator.language || "").toLowerCase();
  if (nav.startsWith("de") && codes.has("de")) return "de";
  if (!nav.startsWith("de") && codes.has("en")) return "en";
  return codes.has(def) ? def : (languages && languages[0] ? languages[0].code : "de");
}

export async function loadLanguage(code) {
  const lang = code || "de";
  let deDict = {};
  try { deDict = await (await fetch("i18n/de.json")).json(); } catch (e) { /* leer */ }
  let ownDict = deDict;
  if (lang !== "de") {
    try { ownDict = await (await fetch(`i18n/${lang}.json`)).json(); } catch (e) { ownDict = {}; }
    state.t = { ...deDict, ...ownDict };
  } else {
    state.t = deDict;
  }
  state.lang = lang;
  state.locale = ownDict["_lang.locale"] || (lang === "en" ? "en-GB" : lang.includes("-") ? lang : `${lang}-${lang.toUpperCase()}`);
  document.documentElement.lang = lang;
}

export async function initI18n() {
  let langs = [{ code: "de", name: "Deutsch" }];
  let def = "de";
  try {
    const res = await fetch("/api/languages", { credentials: "same-origin" });
    if (res.ok) {
      const data = await res.json();
      if (Array.isArray(data.languages) && data.languages.length) langs = data.languages;
      if (data.default) def = data.default;
    }
  } catch (e) { /* Rueckfall */ }
  state.languages = langs;
  const chosen = pickLang(langs, def);
  await loadLanguage(chosen);
  return chosen;
}

export function dateLocale() {
  if (state.locale) return state.locale;
  return state.lang === "en" ? "en-GB" : state.lang.includes("-") ? state.lang : `${state.lang}-${state.lang.toUpperCase()}`;
}

export function portKind(kind) {
  if (!kind) return "";
  return state.t[`kind.${kind}`] ?? kind;
}

export function renderLoginLang(box, onPick) {
  if (!box) return;
  box.setAttribute("aria-label", t("login.lang"));
  box.replaceChildren(...state.languages.map((l) =>
    el("button", {
      type: "button",
      class: "btn btn-small",
      "aria-pressed": String(l.code === state.lang),
      text: l.name,
      onclick: async () => {
        if (l.code === state.lang) return;
        saveLang(l.code);
        await loadLanguage(l.code);
        renderLoginLang(box, onPick);
        if (onPick) onPick(l.code);
      },
    })));
}

export function t(key, vars) {
  let s = state.t[key] ?? key;
  if (vars) for (const [k, v] of Object.entries(vars)) s = s.split(`{${k}}`).join(String(v));
  return s;
}

export function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = v;
    else if (k === "value") { node.value = v; node.defaultValue = v; }
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat(Infinity)) {
    if (c === null || c === undefined || c === false) continue;
    node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return node;
}

// Fremdtexte bleiben DOM-Text; nur vollstaendige HTTPS-Adressen werden Links.
export function linkifyText(value, render = (text) => document.createTextNode(text)) {
  const text = String(value || "");
  const fragment = document.createDocumentFragment();
  let pos = 0;
  for (const match of text.matchAll(/https:\/\/[^\s<>"'\\\u0000-\u001f\u007f]+/gi)) {
    let address = match[0].replace(/[.,!?;:…»”’]+$/, "");
    // Satzklammern abtrennen, ausgeglichene Klammern innerhalb der URL erhalten.
    for (const [open, close] of [["(", ")"], ["[", "]"], ["{", "}"]]) {
      while (address.endsWith(close) && address.split(close).length > address.split(open).length) {
        address = address.slice(0, -1).replace(/[.,!?;:…»”’]+$/, "");
      }
    }
    let url;
    try { url = new URL(address); } catch { continue; }
    if (url.protocol !== "https:" || !url.hostname) continue;
    fragment.append(render(text.slice(pos, match.index)),
      el("a", { href: url.href, target: "_blank", rel: "noopener noreferrer" }, render(address)));
    pos = match.index + address.length;
  }
  fragment.append(render(text.slice(pos)));
  return fragment;
}

// Eingabefelder beim Neuaufbau eines Formulars erhalten: eine neue Zeile im
// Verlauf baut das Formular neu, angefangener Text und Cursor bleiben
// (Betreiber 05.12.2026). Schluessel ist aria-label bzw. die Position.
const INPUT_SEL = "input[type=text], input:not([type]), textarea";
function inputKey(inp, i) { return inp.getAttribute("aria-label") || `#${i}`; }
export function snapshotInputs(box) {
  const values = new Map();
  let focus = null;
  if (!box) return { values, focus };
  box.querySelectorAll(INPUT_SEL).forEach((inp, i) => {
    const key = inputKey(inp, i);
    if (inp.value !== inp.defaultValue) values.set(key, { value: inp.value, start: inp.selectionStart, end: inp.selectionEnd });
    if (document.activeElement === inp) focus = key;
  });
  return { values, focus };
}
export function restoreInputs(box, snap) {
  if (!box || !snap) return false;
  let focused = false;
  box.querySelectorAll(INPUT_SEL).forEach((inp, i) => {
    const key = inputKey(inp, i);
    const s = snap.values.get(key);
    if (s && !inp.disabled) inp.value = s.value;
    if (snap.focus === key && !inp.disabled) {
      inp.focus();
      focused = true;
      if (s) { try { inp.setSelectionRange(s.start, s.end); } catch (_) { /* Feldart ohne Auswahl */ } }
    }
  });
  return focused;
}

const SVGNS = "http://www.w3.org/2000/svg";
export function icon(name) {
  const svg = document.createElementNS(SVGNS, "svg");
  svg.setAttribute("class", "icon");
  svg.setAttribute("aria-hidden", "true");
  const use = document.createElementNS(SVGNS, "use");
  use.setAttribute("href", `icons.svg#${name}`);
  svg.append(use);
  return svg;
}

export function badge(kind, text) {
  return el("span", { class: `badge badge-${kind}`, text });
}

export function hhmm(ts) {
  if (!ts) return "";
  return new Date(ts * 1000).toLocaleTimeString(dateLocale(), { hour: "2-digit", minute: "2-digit", hour12: false });
}

export function dateTime(ts) {
  if (!ts) return "";
  return new Date(ts * 1000).toLocaleString(dateLocale(), {
    day: "2-digit", month: "2-digit", year: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false });
}

export function shortDate(ts) {
  if (!ts) return "";
  const d = new Date(ts * 1000);
  const today = new Date();
  if (d.toDateString() === today.toDateString()) return hhmm(ts);
  return d.toLocaleDateString(dateLocale(), { day: "2-digit", month: "2-digit" });
}

export function ago(ts) {
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 60) return t("ago.now");
  if (s < 3600) return t("ago.min", { n: Math.floor(s / 60) });
  if (s < 86400) return t("ago.h", { n: Math.floor(s / 3600) });
  return t("ago.d", { n: Math.floor(s / 86400) });
}

export function utf8len(text) {
  return new TextEncoder().encode(text).length;
}

export function countSpecialChars(text) {
  const m = String(text || "").match(/[^\p{L}\p{N}\s]/gu);
  return m ? m.length : 0;
}

export async function api(path, body) {
  const opts = { credentials: "same-origin", headers: {} };
  if (body !== undefined) {
    opts.method = "POST";
    opts.headers["Content-Type"] = "application/json";
    opts.headers["X-CSRF-Token"] = state.csrf;
    opts.body = JSON.stringify(body);
  }
  let res;
  try {
    res = await fetch(path, opts);
  } catch (e) {
    return { ok: false, status: 0, data: {} };
  }
  let data = {};
  try { data = await res.json(); } catch (e) { /* leer */ }
  if (res.status === 401 && path !== "/api/login" && state.onUnauthorized) {
    state.onUnauthorized();
  } else if (res.status === 403 && data && data.error === "password_change_required" && state.onPasswordChangeRequired) {
    state.onPasswordChangeRequired();
  }
  return { ok: res.ok, status: res.status, data };
}

// Ausgabezeilen des Kerns (englisch, wie an der Konsole) als Liste
export function outputLines(lines) {
  return el("div", { class: "cmd-output" }, (lines || []).map((l) => {
    const cls = l.tag === "warn" ? "out-warn" : l.tag === "err" ? "out-err" : l.tag === "ok" ? "out-ok" : null;
    return el("div", { class: cls, text: l.text });
  }));
}

// Kurze Rueckmeldung unten rechts
export function toast(text, kind = "info") {
  let box = document.getElementById("toasts");
  if (!box) {
    box = el("div", { id: "toasts", class: "toasts", role: "status", "aria-live": "polite" });
    document.body.append(box);
  }
  const node = el("div", { class: `toast msg msg-${kind}`, text });
  box.append(node);
  setTimeout(() => node.remove(), 6000);
}

// Rueckmeldung aus Kernzeilen: letzte aussagekraeftige Zeile als Toast
export function toastLines(lines, fallback) {
  const list = (lines || []).filter((l) => l.text.trim());
  if (!list.length) { if (fallback) toast(fallback, "ok"); return; }
  const worst = list.find((l) => l.tag === "warn" || l.tag === "err");
  const pick = worst || list[list.length - 1];
  toast(pick.text.replace(/^\*\*\* /, ""), worst ? "warn" : "ok");
}

export function debounce(fn, ms) {
  let timer = null;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), ms);
  };
}

export function field(labelText, input, hint) {
  const id = input.id || `f-${Math.random().toString(36).slice(2, 9)}`;
  input.id = id;
  return el("div", { class: "form-row" },
    el("label", { for: id, text: labelText }), input,
    hint ? el("p", { class: "hint", text: hint }) : null);
}

export function go(route) {
  if (location.hash !== `#${route}`) location.hash = route;
}

// Stabile Farbklasse .stn-c0 .. .stn-c9 aus dem Grundrufzeichen
export function stationColorClass(call) {
  const base = String(call || "").trim().toUpperCase().split("-")[0];
  if (!base) return "";
  let h = 2166136261;
  for (let i = 0; i < base.length; i++) {
    h ^= base.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return `stn-c${(h >>> 0) % 10}`;
}

// Rufzeichen am Anfang einer Convers-Zeile erkennen (<CALL>: Text oder CALL Text)
// Zeile der eigenen Station (gleiches Grundrufzeichen)? Der Convers-Raum
// gibt eigene Zeilen als "CALL> Text" zurueck; sie werden als eigene Blase
// eingerueckt wie in MeshCom (Betreiber 05.12.2026).
export function isOwnCall(call) {
  const own = String((state.status && state.status.station) || "").toUpperCase().split("-")[0];
  return !!own && String(call || "").toUpperCase().split("-")[0] === own;
}

export function extractCallsign(text) {
  const m = String(text || "").match(/^(?:\d{2}\.\d{2}\s+\d{2}:\d{2}\s+)?<?([A-Z0-9]{1,3}[0-9][A-Z0-9]{1,4}(?:-[0-9]{1,2})?)>?(?::|\s+)\s*(.*)$/i);
  if (!m) return null;
  return { call: m[1].toUpperCase(), rest: m[2] };
}

// Klartext statt Sprechblase (Rueckfall, falls der Server eine Zeile nicht
// als "plain" markiert hat): eine Teilnehmer-Chatzeile traegt am Anfang
// <CALL>: bzw. <CALL>> (auch [Kanal] <CALL>>); alles andere - Systemzeilen
// (*, ***), Tabellen, Hilfe, Begruessung, eingerueckte Fortsetzungen - ist
// Klartext (Auftrag O1).
const CALL_RE = "[A-Z0-9]{1,3}[0-9][A-Z0-9]{1,4}(?:-[0-9]{1,2})?";
const CHAT_LINE_RE = new RegExp(
  "^(?:\\d{1,2}\\.\\d{1,2}(?:\\.\\d{2})?\\s+\\d{1,2}:\\d{2}\\s+)?" +
  "(?:\\[\\S+?\\]\\s+)?" +
  "(?:<" + CALL_RE + ">|<[^<>]+:" + CALL_RE + ">|" + CALL_RE + ")" +
  "\\s*[:>]\\s+",
  "i"
);
export function isPlainLine(text) {
  return !CHAT_LINE_RE.test(String(text || "").replace(/^\s+/, ""));
}

export async function fetchSession() {
  try {
    const res = await fetch("/api/session", { credentials: "same-origin" });
    if (!res.ok) return { ok: false, data: null };
    const data = await res.json();
    if (!data || typeof data !== "object") return { ok: false, data: null };
    return { ok: true, data };
  } catch (e) {
    return { ok: false, data: null };
  }
}

export async function initSession({ showLogin, onAuthenticated, onTheme, onPasswordChangeRequired }) {
  const clearRetry = () => {
    const old = document.getElementById("login-retry");
    if (old) old.remove();
  };
  const attempt = async () => {
    clearRetry();
    const { ok, data } = await fetchSession();
    if (!ok) {
      showLogin(t("head.offline"));
      const errEl = document.getElementById("login-error");
      if (errEl && errEl.parentNode) {
        const btn = el("button", {
          id: "login-retry",
          type: "button",
          class: "btn btn-small",
          onclick: () => attempt(),
        }, t("common.reload"));
        errEl.insertAdjacentElement("afterend", btn);
      }
      return false;
    }
    if (onTheme) onTheme(data.theme);
    if (data.authenticated) {
      state.csrf = data.csrf;
      if (data.password_change_required && onPasswordChangeRequired) {
        onPasswordChangeRequired(data);
      } else {
        await onAuthenticated(data);
      }
    } else if (data.password_change_required && onPasswordChangeRequired) {
      onPasswordChangeRequired(data);
    } else {
      showLogin("");
    }
    return true;
  };
  return attempt();
}


/** Hinweis: Dateien/Sprachnachrichten nur in direkter 1:1-Verbindung. */
export function directOnlyNotice() {
  const dlg = document.getElementById("form-dialog");
  if (!dlg) return;
  dlg.replaceChildren(el("div", { class: "stack" },
    el("h2", { text: t("chat.relay_file.title") }),
    el("p", { text: t("chat.relay_file.text") }),
    el("div", { class: "dialog-actions" },
      el("button", { class: "btn btn-primary", type: "button", onclick: () => dlg.close(), text: t("common.close") }))));
  if (!dlg.open) dlg.showModal();
}
