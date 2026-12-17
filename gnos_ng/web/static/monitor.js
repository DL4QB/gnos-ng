// Eigenes Monitorfenster /monitor (Ausdocken, Lesezeichen, zweiter Bildschirm).
// Gleiche Anmeldung (Sitzungs-Cookie) wie die Weboberflaeche.
// Regel: Daten von aussen nur als Text einsetzen (textContent), nie als HTML.

import { state, t, el, icon, api, initI18n, initSession, renderLoginLang, LANG_KEY } from "./core.js";
import { MonitorView } from "./monitor-view.js";
import { CHANNEL } from "./dock.js";

const channel = "BroadcastChannel" in window ? new BroadcastChannel(CHANNEL) : null;
let view = null;
let source = null;
const note = el("p", { class: "msg msg-info mon-note", hidden: true });

function showLogin(message) {
  if (source) { source.close(); source = null; }
  document.getElementById("monitor").hidden = true;
  document.getElementById("login").hidden = false;
  const err = document.getElementById("login-error");
  err.hidden = !message;
  err.textContent = message || "";
  const oldRetry = document.getElementById("login-retry");
  if (oldRetry) oldRetry.remove();
  document.getElementById("login-password").focus();
}
state.onUnauthorized = () => showLogin(t("login.expired"));

async function login(ev) {
  ev.preventDefault();
  const input = document.getElementById("login-password");
  const err = document.getElementById("login-error");
  const res = await api("/api/login", { password: input.value });
  input.value = "";
  if (res.ok) {
    if (res.data.password_change_required) { location.replace("/"); return; }
    state.csrf = res.data.csrf;
    await start();
    return;
  }
  err.hidden = false;
  if (res.data.error === "locked") err.textContent = t("login.locked", { min: Math.ceil((res.data.seconds || 300) / 60) });
  else if (res.data.error === "wrong_password") err.textContent = t("login.wrong");
  else err.textContent = t("login.failed");
}

function dockBack() {
  if (channel) channel.postMessage({ type: "docked" });
  window.close();
  // direkt geoeffnet (Lesezeichen): der Browser laesst das Schliessen nicht zu
  setTimeout(() => { note.hidden = false; note.textContent = t("dock.closeme"); }, 300);
}

function build() {
  if (view) return;
  const back = el("button", { class: "btn btn-small btn-primary", type: "button", onclick: dockBack },
    icon("download"), el("span", { text: t("dock.redock") }));
  view = new MonitorView({ actions: [back] });
  document.getElementById("monitor").replaceChildren(view.root, note);
}

function connect(last) {
  if (source) source.close();
  source = new EventSource(`/api/events?last=${last || 0}`);
  source.addEventListener("monitor", (ev) => view.push(JSON.parse(ev.data)));
  source.addEventListener("resync", () => view.load(true));
  source.addEventListener("logout", () => showLogin(t("login.expired")));
  source.addEventListener("error", async () => {
    const res = await fetch("/api/session", { credentials: "same-origin" }).catch(() => null);
    if (!res) return;
    const data = await res.json().catch(() => ({}));
    if (!data.authenticated) showLogin(t("login.expired"));
  });
}

async function start() {
  document.getElementById("login").hidden = true;
  document.getElementById("monitor").hidden = false;
  build();
  const data = await view.load();
  connect(data ? data.event_id : 0);
  if (channel) channel.postMessage({ type: "hello" });
}

function applyStaticTexts() {
  for (const node of document.querySelectorAll("[data-t]")) node.textContent = t(node.dataset.t);
}

async function main() {
  await initI18n();
  applyStaticTexts();
  renderLoginLang(document.getElementById("login-lang"), applyStaticTexts);
  window.addEventListener("storage", (ev) => {
    if (ev.key === LANG_KEY) location.reload();
  });
  document.getElementById("login-form").addEventListener("submit", login);
  if (channel) {
    channel.addEventListener("message", (ev) => {
      const msg = ev.data || {};
      if (msg.type === "ping" && view) channel.postMessage({ type: "pong" });
      else if (msg.type === "dock") dockBack();
    });
  }
  // Schliessen dockt im Hauptfenster wieder an
  window.addEventListener("pagehide", () => { if (channel) channel.postMessage({ type: "closed" }); });
  await initSession({
    showLogin,
    onTheme: (theme) => {
      if (window.gnosTheme && theme) {
        try { localStorage.setItem(window.gnosTheme.KEY_DEFAULT, theme); } catch (e) { /* privat */ }
        window.gnosTheme.apply();
      }
    },
    onPasswordChangeRequired: () => location.replace("/"),
    onAuthenticated: () => start(),
  });
}

main();
