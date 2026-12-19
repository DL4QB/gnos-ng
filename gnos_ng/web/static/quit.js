// "gnos beenden": Knopf im Seitenmenue ganz unten und unter Einstellungen.
// Regel: Daten von aussen nur als Text einsetzen (textContent), nie als HTML.

import { state, t, el, icon, api, toast } from "./core.js";

const PING_INTERVAL_MS = 3000;

function closeDialogs() {
  for (const d of document.querySelectorAll("dialog[open]")) d.close();
}

function startQuitOverlay() {
  // SSE schliessen: keine Fehlermeldung/Reconnect-Versuche waehrend des Overlays
  if (state.source) {
    try { state.source.close(); } catch (_) { /* schon zu */ }
    state.source = null;
  }
  closeDialogs();
  const msg = el("p", { class: "upd-restart-msg", text: t("quit.overlay.body") });
  const overlay = el("div", {
    id: "quit-overlay",
    class: "upd-restart-overlay",
    role: "alertdialog",
    "aria-modal": "true",
    "aria-labelledby": "quit-overlay-title",
  }, el("div", { class: "card upd-restart-card" },
    el("h2", { id: "quit-overlay-title", text: t("quit.overlay.title") }),
    msg,
    el("p", { class: "muted", text: t("quit.overlay.hint") })));
  document.body.append(overlay);

  // Beobachtet nur die Erreichbarkeit der Weboberflaeche (kein Prozess-Nachweis).
  // Wird gnos wieder gestartet, laedt die Seite von selbst neu.
  let wasDown = false;
  const markDown = () => {
    if (wasDown) return;
    wasDown = true;
    msg.textContent = t("quit.overlay.unavailable");
  };
  const poll = async () => {
    try {
      const res = await fetch("/api/ping", { cache: "no-store" });
      if (res.ok && wasDown) { location.reload(); return; }
      if (!res.ok) markDown();
    } catch (_) { markDown(); }
    setTimeout(poll, PING_INTERVAL_MS);
  };
  setTimeout(poll, PING_INTERVAL_MS);
}

async function doQuit() {
  const res = await api("/api/quit", {});
  if (res.ok && res.data && res.data.quitting) {
    startQuitOverlay();
    return;
  }
  if (res.status === 409 && res.data && res.data.service) {
    toast(t("quit.service"), "warn");
    return;
  }
  toast(t("cmd.error"), "warn");
}

export function quitGnos() {
  const dlg = document.getElementById("form-dialog");
  dlg.replaceChildren(el("form", { class: "stack", onsubmit: (ev) => {
    ev.preventDefault();
    dlg.close();
    doQuit();
  } },
    el("h2", { text: t("quit.title") }),
    el("p", { text: t("quit.confirm") }),
    el("div", { class: "dialog-actions" },
      el("button", { class: "btn", type: "button", onclick: () => dlg.close(), text: t("common.cancel") }),
      el("button", { class: "btn btn-danger", type: "submit", text: t("quit.button") }))));
  dlg.showModal();
}

// Menueknopf unten im Seitenmenue sichtbar schalten (nur bei can_quit).
export function syncQuitButton() {
  const btn = document.getElementById("quit-gnos");
  if (!btn) return;
  btn.hidden = !(state.status && state.status.can_quit);
}

// Karte "gnos beenden" fuer die Seite Einstellungen (null ohne can_quit).
export function quitCard() {
  if (!state.status || !state.status.can_quit) return null;
  return el("section", { class: "card stack" },
    el("div", { class: "card-head" }, el("h2", {}, icon("power"), t("quit.title"))),
    el("p", { class: "muted", text: t("quit.settings.hint") }),
    el("div", { class: "dialog-actions" },
      el("button", { class: "btn btn-danger", type: "button", onclick: quitGnos },
        icon("power"), el("span", { text: t("quit.button") }))));
}
