// gnos-ng Weboberflaeche: Rahmen, Anmeldung, Menue, Uebersicht, Live-Ereignisse.
// Regel: Daten von aussen nur als Text einsetzen (textContent), nie als HTML.

import { state, t, el, icon, badge, hhmm, ago, api, toast, toastLines, outputLines, field, go, utf8len,
         countSpecialChars, dateLocale, portKind, initI18n, initSession, renderLoginLang, LANG_KEY } from "./core.js";
import { chatPage } from "./chat.js";
import { mailPage, composeDialog } from "./mail.js";
import { createDock } from "./dock.js";
import { broadcastDockPage, isBroadcastUndocked, initBroadcastDock } from "./broadcast-dock.js";
import { hudPage, dailyCard, askUi, uiChoice, setUi } from "./hud.js";
import { bbsPage, conversPage, filesPage, internetPage, portsPage, mheardPage, meshroutePage,
         monitorPage, mailMonitorPage, mailReviewPage, sfAdminPage, ukwAdminPage, settingsPage } from "./pages.js";
import { imagesPage } from "./images.js";
import { updatePage, syncRestartOverlay, syncUpdateNotice } from "./update.js";
import { quitGnos, syncQuitButton } from "./quit.js";
import { renderBackupPanel } from "./backup.js";
import { initSoundUnlock, notifyNav, resetNavSound, suppressRouteSound } from "./sound.js";
import { radiosPage, syncRadioTrial, syncRadioMismatch } from "./radios.js";
import { aprsPage } from "./aprs.js";

// -- Farbschema -----------------------------------------------------------
function markThemeButtons() {
  const choice = window.gnosTheme ? window.gnosTheme.choice() : "auto";
  for (const b of document.querySelectorAll("button[data-theme-choice]")) {
    b.setAttribute("aria-pressed", String(b.dataset.themeChoice === choice));
    b.title = t(`theme.${b.dataset.themeChoice}`);
  }
}

function setServerThemeDefault(value) {
  if (!window.gnosTheme) return;
  try { localStorage.setItem(window.gnosTheme.KEY_DEFAULT, value || "auto"); } catch (e) { /* privat */ }
  window.gnosTheme.apply();
  markThemeButtons();
}

function setTheme(choice) {
  if (!window.gnosTheme) return;
  try { localStorage.setItem(window.gnosTheme.KEY, choice); } catch (e) { /* privat */ }
  window.gnosTheme.apply(choice);
  markThemeButtons();
}

// -- Oberflaeche: klassisch/Lagezentrum (Code erhalten), Menue-Knopf wechselt Normal <-> Kompakt
function isCompactPage() {
  return document.documentElement.classList.contains("compact-page");
}

function toggleCompactView() {
  const hash = location.hash || "";
  location.assign(isCompactPage() ? `/${hash}` : `/compact${hash}`);
}

function markUiToggle() {
  const compact = isCompactPage();
  const label = t(compact ? "compact.switch.standard" : "compact.switch.compact");
  const text = document.getElementById("ui-toggle-text");
  if (text) text.textContent = label;
  const btn = document.getElementById("ui-toggle");
  if (btn) btn.title = label;
}

function switchUi(value) {
  setUi(value);
  markUiToggle();
  markThemeButtons();
  if (state.route === "overview" && document.getElementById("shell").hidden === false) openPage();
}

function initTheme() {
  document.getElementById("ui-toggle").addEventListener("click", toggleCompactView);
  markUiToggle();
  for (const b of document.querySelectorAll("button[data-theme-choice]")) {
    b.addEventListener("click", () => setTheme(b.dataset.themeChoice));
  }
  markThemeButtons();
}

// -- Anmeldung ------------------------------------------------------------
function resetShellView() {
  resetNavSound();
  if (state.source) { state.source.close(); state.source = null; }
  if (state.page && state.page.destroy) state.page.destroy();
  state.page = null;
  for (const d of document.querySelectorAll("dialog[open]")) d.close();
  syncUpdateNotice(null);
  document.getElementById("shell").hidden = true;
}

function showLogin(message) {
  resetShellView();
  state.csrf = "";
  document.getElementById("login").hidden = false;
  document.getElementById("login-form").hidden = false;
  document.getElementById("force-pw-form").hidden = true;
  const pwErr = document.getElementById("force-pw-error");
  if (pwErr) { pwErr.hidden = true; pwErr.textContent = ""; }
  const err = document.getElementById("login-error");
  err.hidden = !message;
  err.textContent = message || "";
  const oldRetry = document.getElementById("login-retry");
  if (oldRetry) oldRetry.remove();
  document.getElementById("login-password").focus();
}

let forceBackupPanel = null;

function showForcePassword(message) {
  resetShellView();
  if (forceBackupPanel) {
    try { forceBackupPanel.destroy(); } catch (_) { /* schon zu */ }
    forceBackupPanel = null;
  }
  const toggle = document.getElementById("force-restore-toggle");
  if (toggle) toggle.hidden = !["localhost", "127.0.0.1", "[::1]"].includes(location.hostname);
  const restoreCard = document.getElementById("force-restore-card");
  if (restoreCard) restoreCard.hidden = true;
  document.getElementById("login").hidden = false;
  document.getElementById("login-form").hidden = true;
  document.getElementById("force-pw-form").hidden = false;
  const err = document.getElementById("force-pw-error");
  err.hidden = !message;
  err.textContent = message || "";
  const oldRetry = document.getElementById("login-retry");
  if (oldRetry) oldRetry.remove();
  document.getElementById("force-pw-current").focus();
}

state.onUnauthorized = () => {
  const forceForm = document.getElementById("force-pw-form");
  if (forceForm && !forceForm.hidden) {
    state.csrf = "";
    showForcePassword(t("login.expired"));
  } else {
    showLogin(t("login.expired"));
  }
};
state.onPasswordChangeRequired = () => showForcePassword("");

async function login(ev) {
  ev.preventDefault();
  const field_ = document.getElementById("login-password");
  const err = document.getElementById("login-error");
  const res = await api("/api/login", { password: field_.value });
  field_.value = "";
  if (res.ok) {
    state.csrf = res.data.csrf;
    if (res.data.password_change_required) {
      showForcePassword("");
      return;
    }
    await startShell();
    return;
  }
  err.hidden = false;
  if (res.data.error === "locked") err.textContent = t("login.locked", { min: Math.ceil((res.data.seconds || 300) / 60) });
  else if (res.data.error === "wrong_password") err.textContent = t("login.wrong");
  else err.textContent = t("login.failed");
  field_.focus();
}

async function submitForcePassword(ev) {
  ev.preventDefault();
  const cur = document.getElementById("force-pw-current");
  const neu = document.getElementById("force-pw-new");
  const rep = document.getElementById("force-pw-repeat");
  const err = document.getElementById("force-pw-error");
  const showErr = (text) => {
    err.hidden = false;
    err.textContent = text;
  };
  err.hidden = true;
  err.textContent = "";
  if (neu.value.length < 8) {
    showErr(t("forcepw.short"));
    neu.focus();
    return;
  }
  if (countSpecialChars(neu.value) < 2) {
    showErr(t("forcepw.special"));
    neu.focus();
    return;
  }
  if (neu.value !== rep.value) {
    showErr(t("forcepw.mismatch"));
    rep.focus();
    return;
  }
  if (neu.value === cur.value) {
    showErr(t("forcepw.same"));
    neu.focus();
    return;
  }
  if (!state.csrf) {
    const loginRes = await api("/api/login", { password: cur.value });
    if (!loginRes.ok) {
      if (loginRes.data.error === "locked") showErr(t("login.locked", { min: Math.ceil((loginRes.data.seconds || 300) / 60) }));
      else if (loginRes.data.error === "wrong_password") showErr(t("login.wrong"));
      else showErr(t("login.failed"));
      cur.value = "";
      cur.focus();
      return;
    }
    state.csrf = loginRes.data.csrf;
  }
  let r = await api("/api/web/password", { current: cur.value, new: neu.value, repeat: rep.value });
  if (r.status === 401) {
    state.csrf = "";
    const loginRes = await api("/api/login", { password: cur.value });
    if (!loginRes.ok) {
      if (loginRes.data.error === "locked") showErr(t("login.locked", { min: Math.ceil((loginRes.data.seconds || 300) / 60) }));
      else if (loginRes.data.error === "wrong_password") showErr(t("login.wrong"));
      else showErr(t("login.failed"));
      cur.value = "";
      cur.focus();
      return;
    }
    state.csrf = loginRes.data.csrf;
    r = await api("/api/web/password", { current: cur.value, new: neu.value, repeat: rep.value });
  }
  if (!r.ok || !r.data.ok) {
    const msg = (r.data && r.data.lines && r.data.lines.length)
      ? r.data.lines.map((l) => l.text).join(" ")
      : t("login.failed");
    showErr(msg);
    cur.value = "";
    cur.focus();
    return;
  }
  const newPw = neu.value;
  cur.value = "";
  neu.value = "";
  rep.value = "";
  state.csrf = "";
  const relogin = await api("/api/login", { password: newPw });
  if (relogin.ok) {
    state.csrf = relogin.data.csrf;
    toast(t("set.password.done"), "ok");
    await startShell();
    return;
  }
  showLogin(t("set.password.relogin"));
}

async function logout() {
  await api("/api/logout", {});
  showLogin("");
}

// -- Menue ----------------------------------------------------------------
// Motivsaetze im Web-Menue: feste lokale Datumsfenster, hoechste Prioritaet gewinnt.
const MOTIF_SETS = {
  alltag: ["antenna", "radio", "morse", "satellite", "waveform", "globe", "tower", "qsl", "compass", "beam"],
  winter: ["snowflake", "snowman", "mitten", "sled", "icicle", "hotdrink", "scarf", "ski", "fireplace", "pinecone"],
  karneval: ["jester-hat", "mask", "confetti", "balloon", "streamer", "horn", "medal", "clown-nose", "star", "popper"],
  fruehling: ["tulip", "blossom", "butterfly", "bee", "sprout", "bird", "rain-cloud", "rainbow", "watering-can", "daisy"],
  ostern: ["egg", "bunny", "chick", "nest", "daffodil", "painted-egg", "willow", "spring-flower", "easter-candle", "basket"],
  mai: ["maypole", "wreath", "lily-of-valley", "sun", "bicycle", "picnic-basket", "bouquet", "pennant", "streamer-band", "heart"],
  sommer: ["sun", "parasol", "icecream", "sailboat", "watermelon", "sunglasses", "bike", "tent", "swim-ring", "lemonade"],
  herbst: ["leaf", "pumpkin", "mushroom", "acorn", "umbrella", "apple", "harvest-basket", "scarecrow", "rain-cloud", "chestnut"],
  halloween: ["pumpkin-lantern", "ghost", "bat", "spider", "potion", "witch-hat", "moon", "candy", "skeleton", "tombstone"],
  sankt_martin: ["lantern", "goose", "horse", "cloak", "hands", "star", "light", "lantern-parade", "bread", "autumn-leaf"],
  advent: ["wreath", "candle", "door", "star", "fir-branch", "bell", "cookie", "punch", "angel", "gift"],
  weihnachten: ["tree", "star", "bell", "gift", "snowflake", "stocking", "candle", "candy-cane", "ornament", "holly"],
  silvester: ["fireworks", "champagne", "bottle", "clock", "party-hat", "confetti", "balloons", "sparkler", "calendar", "rocket"],
};
const MOTIF_WINDOWS = [
  { set: "weihnachten", from: 1224, to: 1226, prio: 100 },
  { set: "silvester", from: 1227, to: 101, prio: 95 },
  { set: "mai", from: 430, to: 501, prio: 90 },
  { set: "halloween", from: 1025, to: 1102, prio: 85 },
  { set: "ostern", from: 401, to: 415, prio: 80 },
  { set: "karneval", from: 201, to: 215, prio: 70 },
  { set: "sankt_martin", from: 1108, to: 1111, prio: 60 },
  { set: "advent", from: 1201, to: 1223, prio: 50 },
  { set: "fruehling", from: 301, to: 531, prio: 10 },
  { set: "sommer", from: 601, to: 831, prio: 10 },
  { set: "herbst", from: 901, to: 1130, prio: 10 },
  { set: "winter", from: 102, to: 229, prio: 10 },
];
const MOTIF_INTERVAL_MS = 30 * 60 * 1000;

function motifInWindow(key, from, to) {
  return from <= to ? key >= from && key <= to : key >= from || key <= to;
}

function motifSet(date) {
  const key = (date.getMonth() + 1) * 100 + date.getDate();
  let best = "alltag", prio = -1;
  for (const w of MOTIF_WINDOWS) {
    if (w.prio > prio && motifInWindow(key, w.from, w.to)) { best = w.set; prio = w.prio; }
  }
  return MOTIF_SETS[best] ? best : "alltag";
}

function motifSymbol() {
  let set = motifSet(new Date());
  let names = MOTIF_SETS[set];
  if (!Array.isArray(names) || !names.length) { set = "alltag"; names = MOTIF_SETS.alltag; }
  const name = names[Math.floor(Date.now() / MOTIF_INTERVAL_MS) % names.length];
  return { set, name };
}

function motifDelay(now) {
  const untilNext = MOTIF_INTERVAL_MS - (now.getTime() % MOTIF_INTERVAL_MS);
  const midnight = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1, 0, 0, 0, 20);
  return Math.min(untilNext, midnight.getTime() - now.getTime()) + 20;
}

function scheduleMotifSymbol() {
  setTimeout(() => {
    renderNav();
    scheduleMotifSymbol();
  }, motifDelay(new Date()));
}

function menuModel(s) {
  const radio = s.profile !== "meshcom";
  const un = s.unread || { radio: 0, mesh: 0, broadcast: 0 };
  const items = [
    { route: "overview", icon: "home", label: t("nav.overview") },
    { head: t("nav.group.comm") },
  ];
  if (radio) items.push({ route: "radiochat", icon: "chat", label: t("nav.radiochat"), count: un.radio, fresh: true });
  if (s.meshcom.enabled || s.meshcom.live) items.push({ route: "meshcom", icon: "mesh", label: t("nav.meshcom"),
                                      count: un.mesh + (s.dialogs.dm ? 1 : 0), fresh: true });
  if (radio) items.push({ route: "convers", icon: "users", label: t("nav.convers"), fresh: true },
                        { route: "broadcast", icon: "broadcast", label: t("nav.broadcast"),
                          count: (isBroadcastUndocked() || (state.route === "broadcast" && document.visibilityState === "visible")) ? 0 : un.broadcast || 0, fresh: true });
  items.push({ head: t("nav.group.post") },
             { route: "mail", icon: "inbox", label: t("nav.mail"), count: s.mail.unread });
  items.push({ route: "images", icon: "image", label: t("nav.images"),
               count: (s.images && s.images.unread) || 0, urgent: !!(s.images && s.images.urgent) });
  if (s.mail_monitor) items.push({ route: "mailmonitor", icon: "monitor", label: t("nav.mailmonitor") });
  if (s.mail_review) items.push({ route: "mailreview", icon: "list", label: t("nav.mailreview") });
  if (s.bbs) items.push({ route: "bbs", icon: "mail", label: t("nav.bbs") });
  if (s.bbs_admin) items.push({ route: "sfadmin", icon: "settings", label: t("nav.sfadmin") });
  if (s.ukw_admin) items.push({ route: "ukwadmin", icon: "radio", label: t("nav.ukwadmin") });
  if (s.internet_mail) items.push({ route: "internet", icon: "globe", label: t("nav.internet") });
  // Dateien-Menuepunkt ausgeblendet (Dateitausch weiterhin im 1:1-Chat und ueber #files)
  items.push({ head: t("nav.group.station") });
  if (radio) items.push({ route: "radios", icon: "radio", label: t("nav.radios") },
                        { route: "ports", icon: "antenna", label: t("nav.ports") },
                        { route: "mheard", icon: "list", label: t("nav.mheard") },
                        { route: "meshroute", icon: "mesh", label: t("nav.meshroute") });
  if (s.aprs && s.aprs.enabled) items.push({ route: "aprs", icon: "globe", label: t("nav.aprs") });
  items.push({ route: "monitor", icon: "monitor", label: t("nav.monitor") },
             { route: "settings", icon: "settings", label: t("nav.settings") });
  if (s.update) {
    items.push({
      route: "update",
      icon: "download",
      label: t("nav.update"),
      updHighlight: !!s.update.highlight,
      updErr: s.update.state === "failed" || s.update.state === "error" || !!s.update.failed,
    });
    items.push({ motif: motifSymbol() });
  }
  return items;
}

function renderNav() {
  const s = state.status;
  if (!s) return;
  const box = document.getElementById("nav-items");
  const model = menuModel(s);
  // nur neu zeichnen, wenn sich etwas geaendert hat (sonst flackern die Symbole)
  const sig = JSON.stringify([state.route, model.map((it) => [it.head, it.route, it.count,
    it.urgent, it.fresh && !!state.fresh[it.route], !!it.updHighlight, !!it.updErr, it.motif && `${it.motif.set}/${it.motif.name}`])]);
  if (sig === renderNav.sig && box.childElementCount) return;
  renderNav.sig = sig;
  notifyNav(model.map((it) => ({
    route: it.route,
    count: it.count || 0,
    fresh: !!(it.fresh && state.fresh[it.route]),
  })), state.route);
  const nodes = model.map((it) => {
    if (it.head) return el("div", { class: "nav-head", text: it.head });
    if (it.motif) return el("div", { class: "nav-motif", "aria-hidden": "true" },
      el("img", { src: `motifs/${it.motif.set}/${it.motif.name}.svg`, alt: "", width: "112", height: "112",
        onerror: (ev) => {
          const img = ev.currentTarget;
          if (img.dataset.fallback) return;
          img.dataset.fallback = "1";
          img.src = "motifs/alltag/antenna.svg";
        } }));
    const cls = "nav-link" + (it.updHighlight ? (it.updErr ? " nav-update-err" : " nav-update-new") : "");
    const tail = it.updHighlight
      ? el("span", { class: it.updErr ? "nav-upd-badge nav-upd-badge-err" : "nav-upd-badge",
                     text: it.updErr ? "!" : t("upd.badge.new") })
      : it.count ? el("span", { class: it.urgent ? "count count-urgent" : "count", text: String(it.count),
                                "aria-label": t("nav.unread", { n: it.count }) })
        : it.fresh && state.fresh[it.route] ? el("span", { class: "nav-new", title: t("nav.new"),
                                                           "aria-label": t("nav.new") }) : null;
    return el("a", { class: cls, href: `#${it.route}`,
                     "aria-current": state.route === it.route ? "page" : null },
      icon(it.icon), el("span", { class: "label", text: it.label }), tail);
  });
  box.replaceChildren(...nodes);
  document.getElementById("whoami").textContent = t("nav.whoami", { call: s.station });
}

function closeMenu() {
  document.getElementById("nav").classList.remove("open");
  document.getElementById("menu-toggle").setAttribute("aria-expanded", "false");
}

// -- Kopf und Anfragen ------------------------------------------------------
const TITLES = { overview: "nav.overview", radiochat: "nav.radiochat", meshcom: "nav.meshcom",
                 convers: "nav.convers", broadcast: "nav.broadcast", mail: "nav.mail",
                 mailmonitor: "nav.mailmonitor", mailreview: "nav.mailreview", bbs: "nav.bbs",
                 sfadmin: "nav.sfadmin", ukwadmin: "nav.ukwadmin", images: "nav.images",
                 internet: "nav.internet", files: "nav.files", ports: "nav.ports", mheard: "nav.mheard",
                 meshroute: "nav.meshroute", monitor: "nav.monitor", settings: "nav.settings", update: "nav.update",
                 radios: "nav.radios", aprs: "nav.aprs" };

function aprsRouteAllowed(s) {
  return !!(s && s.aprs && s.aprs.enabled);
}

function leaveAprsIfDisabled(s) {
  if (state.route !== "aprs" || aprsRouteAllowed(s)) return false;
  if (state.page && state.page.destroy) state.page.destroy();
  state.page = null;
  history.replaceState(null, "", "#overview");
  state.route = "overview";
  return true;
}

function statusSummary(s) {
  const connected = (s.ports || []).flatMap((p) => p.connected || []);
  if (connected.length) return t("head.connected", { calls: connected.join(", ") });
  if ((s.ports || []).some((p) => p.links)) return t("state.connecting");
  if (s.summary === "angehalten") return t("head.stopped");
  if (s.summary === "bereit") return t("state.ok");
  return s.summary || "";
}

function renderHead() {
  const s = state.status;
  const title = t(TITLES[state.route] || "nav.overview");
  document.getElementById("page-title").textContent = title;
  document.title = `${title} – gnos-ng`;
  const sub = document.getElementById("page-sub");
  if (!s) { sub.textContent = t("head.offline"); return; }
  const parts = [t("head.station", { call: s.station })];
  if (s.mesh_call && s.mesh_call !== s.station) parts.push(t("head.mesh", { call: s.mesh_call }));
  const sum = statusSummary(s);
  if (sum) parts.push(sum);
  sub.textContent = parts.join(" · ");
}

function renderRequests() {
  const s = state.status;
  const box = document.getElementById("requests");
  const out = [];
  if (s && s.dialogs.dm) {
    out.push(el("div", { class: "request" },
      icon("mesh"), el("span", { class: "request-text", text: t("ov.dialog.dm", { call: s.dialogs.dm.call }) }),
      el("button", { class: "btn btn-primary btn-small", type: "button", onclick: () => runQuiet("yes") }, t("ov.dialog.accept")),
      el("button", { class: "btn btn-small", type: "button", onclick: () => runQuiet("no") }, t("ov.dialog.decline"))));
  }
  if (s && s.dialogs.invite && s.dialogs.invite.direction === "in") {
    out.push(el("div", { class: "request" },
      icon("users"), el("span", { class: "request-text", text: t("ov.dialog.invite", { channel: s.dialogs.invite.channel }) }),
      el("button", { class: "btn btn-primary btn-small", type: "button", onclick: () => runQuiet("join") }, t("ov.dialog.accept")),
      el("button", { class: "btn btn-small", type: "button", onclick: () => runQuiet("no") }, t("ov.dialog.decline"))));
  }
  // Hinweis auf das Standard-Passwort steht nur unter Einstellungen (Betreiber 04.12.2026)
  if (s && s.chat_dialog && s.chat_dialog.mode) {
    out.push(el("div", { class: "request request-info" },
      el("span", { class: "request-text", text: t("head.dialog", { title: s.chat_dialog.title }) })));
  }
  const sig = out.map((n) => n.textContent).join("|");
  if (sig === renderRequests.sig) return;      // unveraendert: nicht neu zeichnen
  renderRequests.sig = sig;
  box.replaceChildren(...out);
  box.hidden = !out.length;
}

async function runQuiet(line) {
  const res = await api("/api/command", { line });
  toastLines(res.data.lines);
  refreshStatus();
}

// -- Uebersicht -------------------------------------------------------------
function statCard(iconName, label, value, sub, link) {
  return el("section", { class: "card" },
    el("div", { class: "stat-label" }, icon(iconName), el("span", { text: label })),
    el("p", { class: "stat-value", text: value }),
    el("p", { class: "stat-sub", text: sub }),
    link ? el("a", { class: "card-link", href: link[0], text: link[1] }) : null);
}

function dcdBadge(p) {
  if (!p.running) return badge("neutral", t("state.off"));
  if (p.connected.length) return badge("ok", t("state.connected"));
  if (p.links) return badge("warn", t("state.connecting"));
  if (p.dcd === "busy") return badge("warn", t("state.busy"));
  if (p.dcd === "free") return badge("ok", t("state.free"));
  return badge("neutral", t("state.unknown"));
}

function cardsOverview(s) {
  const cards = [];
  if (s.profile !== "meshcom") {
    const ports = s.ports;
    const total = ports.reduce((n, p) => n + (p.max_links || 1), 0);
    const used = ports.reduce((n, p) => n + p.links, 0);
    const conn = ports.flatMap((p) => p.connected);
    cards.push(statCard("antenna", t("ov.ports"),
      conn.length ? t("state.connected") : ports.length ? t("state.ok") : t("ov.ports.none"),
      conn.length ? t("ov.ports.connected", { calls: conn.join(", ") })
                  : t("ov.ports.free", { n: total - used, m: total }),
      ["#radiochat", t("ov.ports.open")]));
  }
  const m = s.meshcom;
  const meshConfigured = m.enabled && m.node_ip && m.node_call;
  cards.push(statCard("mesh", t("ov.mesh"),
    m.enabled ? (m.active ? t("ov.mesh.active") : t("ov.mesh.inactive")) : t("ov.mesh.off"),
    m.enabled ? t("ov.mesh.on", { node: m.node_call || t("common.none"), ip: m.node_ip || t("common.none") }) : "",
    meshConfigured ? ["#meshcom", t("ov.mesh.open")] : ["#settings", t("ov.mesh.setup")]));
  cards.push(statCard("inbox", t("ov.mail"), t("ov.mail.unread.n", { n: s.mail.unread }),
    t("ov.mail.pending", { n: s.mail.pending }), ["#mail", t("ov.mail.read")]));
  cards.push(statCard("clock", t("ov.queue"),
    t("ov.queue.n", { n: s.mail.pending }),
    !s.mail.pending ? t("ov.queue.empty")
      : s.mail.next_attempt > Date.now() / 1000 ? t("ov.queue.next", { time: hhmm(s.mail.next_attempt) })
      : t("ov.queue.now"),
    s.mail.pending ? ["#mail", t("ov.queue.open")] : null));
  return el("div", { class: "cards" }, cards);
}

function portsBlock(s) {
  const rows = s.ports.map((p) => el("tr", {},
    el("td", {}, p.kind ? el("span", { class: "kind", text: portKind(p.kind) }) : t("common.none")),
    el("td", { class: "mono", text: p.name }),
    el("td", { text: p.modem }),
    el("td", { class: "num", text: `${p.links} / ${p.max_links}` }),
    el("td", {}, dcdBadge(p)),
    el("td", { class: "num" }, el("button", { class: "btn btn-small", type: "button",
      onclick: () => { go("radiochat"); setTimeout(() => state.page && state.page.connectDialog && state.page.connectDialog(), 300); } },
      t("ov.connect")))));
  return el("section", { class: "card" },
    el("div", { class: "card-head" }, el("h2", {}, icon("antenna"), t("ov.portlist"))),
    s.ports.length
      ? el("div", { class: "table-wrap" }, el("table", {},
          el("thead", {}, el("tr", {},
            el("th", { text: t("port.kind") }), el("th", { text: t("port.name") }),
            el("th", { text: t("port.modem") }), el("th", { class: "num", text: t("port.links") }),
            el("th", { text: t("port.channel") }), el("th", { class: "num" }, el("span", { class: "sr", text: t("common.actions") })))),
          el("tbody", {}, rows)))
      : el("p", { class: "empty", text: t("ov.ports.none") }));
}

function mheardBlock(s) {
  const rows = s.mheard.map((h) => el("tr", {},
    el("td", { class: "call", text: h.call }),
    el("td", {}, h.kind ? el("span", { class: "kind", text: portKind(h.kind) }) : el("span", { class: "mono", text: h.port })),
    el("td", { class: "mono muted", text: h.version || "" }),
    el("td", { class: "num muted", text: ago(h.last), title: new Date(h.last * 1000).toLocaleString(dateLocale(), { hour12: false }) })));
  return el("section", { class: "card" },
    el("div", { class: "card-head" }, el("h2", {}, icon("list"), t("ov.mheard"))),
    rows.length
      ? el("div", { class: "table-wrap" }, el("table", {},
          el("thead", {}, el("tr", {}, el("th", { text: t("mh.call") }), el("th", { text: t("mh.port") }),
                                       el("th", { text: t("mh.version") }), el("th", { class: "num", text: t("mh.when") }))),
          el("tbody", {}, rows)))
      : el("p", { class: "empty", text: t("ov.mheard.empty") }));
}

function recentBlock() {
  const items = state.recent.slice(-10).reverse().map((e) => el("li", {},
    el("time", { text: hhmm(e.ts) }),
    e.mail ? el("a", { class: "text", href: `#mail/${e.mail}`, text: e.text }) : el("span", { class: "text", text: e.text })));
  return el("section", { class: "card", id: "recent-card" },
    el("div", { class: "card-head" }, el("h2", {}, icon("monitor"), t("ov.recent"))),
    items.length ? el("ul", { class: "events" }, items)
                 : el("p", { class: "empty", text: t("ov.recent.empty") }));
}

function hamnetBanner(s) {
  const hw = s && s.hamnet_watch;
  if (!hw || !hw.enabled || hw.available) return null;
  const parts = [icon("block"), el("span", { text: t("ov.hamnet.down") })];
  if (hw.since) {
    parts.push(el("span", { class: "hamnet-warn-since", text: t("ov.hamnet.since", { time: hhmm(hw.since) }) }));
  }
  return el("div", { class: "hamnet-warn", role: "alert" }, ...parts);
}

function overviewPage(main) {
  let stats = null;
  const render = () => {
    const s = state.status;
    if (!s) return;
    const blocks = [hamnetBanner(s), cardsOverview(s), dailyCard(stats)].filter(Boolean);
    if (s.profile !== "meshcom") {
      blocks.push(portsBlock(s));
      blocks.push(el("div", { class: "split" }, mheardBlock(s), recentBlock()));
    } else {
      blocks.push(recentBlock());
    }
    main.replaceChildren(...blocks);
  };
  const load = async () => {
    const res = await api("/api/stats");
    if (res.ok) { stats = res.data; render(); }
  };
  render();
  load();
  return {
    onStatus: render,
    onEvent: (kind, data) => {
      if (kind === "stats" && data) {
        stats = data;
        const card = document.getElementById("daily-card");
        const next = dailyCard(stats);
        if (card && next) card.replaceWith(next);
        else render();
      } else if (kind === "activity") {
        const card = document.getElementById("recent-card");
        if (card) card.replaceWith(recentBlock());
      }
    },
  };
}

// Uebersicht je nach Wahl: klassisch oder Lagezentrum
function startPage(main) {
  if (uiChoice() !== "hud") return overviewPage(main);
  return hudPage(main, { status: () => state.status, hamnetBanner, ports: portsBlock, mheard: mheardBlock, recent: recentBlock });
}

// -- Routen -------------------------------------------------------------------
function render() {
  renderHead();
  renderNav();
  renderRequests();
  syncQuitButton();
  syncRadioTrial();
  syncRadioMismatch();
  const st = state.status;
  syncRestartOverlay(st && st.update && st.update.state, st && st.version);
  syncUpdateNotice(st && st.update, st && st.version);
  if (state.page && state.page.onStatus) state.page.onStatus();
}

function openPage() {
  const main = document.getElementById("main");
  if (state.page && state.page.destroy) state.page.destroy();
  const r = state.route;
  const s = state.status || {};
  const radio = s.profile !== "meshcom";
  if (state.dock && state.dock.setCompact) state.dock.setCompact(r === "overview");
  if (r === "overview") state.page = startPage(main);
  else if (r === "radiochat" && state.status && state.status.profile !== "meshcom") state.page = chatPage(main, "radio");
  else if (r === "meshcom") state.page = chatPage(main, "mesh");
  else if (r === "mail") state.page = mailPage(main);
  else if (r === "images") state.page = imagesPage(main);
  else if (r === "mailmonitor" && s.mail_monitor) state.page = mailMonitorPage(main);
  else if (r === "mailreview" && s.mail_review) state.page = mailReviewPage(main);
  else if (r === "bbs" && s.bbs) state.page = bbsPage(main);
  else if (r === "sfadmin" && s.bbs_admin) state.page = sfAdminPage(main);
  else if (r === "ukwadmin" && s.ukw_admin) state.page = ukwAdminPage(main);
  else if (r === "convers" && radio) state.page = conversPage(main);
  else if (r === "broadcast" && radio) state.page = broadcastDockPage(main);
  else if (r === "files" && radio) state.page = filesPage(main);
  else if (r === "internet" && s.internet_mail) state.page = internetPage(main);
  else if (r === "radios" && radio) state.page = radiosPage(main);
  else if (r === "ports" && radio) state.page = portsPage(main);
  else if (r === "mheard") state.page = mheardPage(main);
  else if (r === "meshroute" && radio) state.page = meshroutePage(main);
  else if (r === "aprs" && aprsRouteAllowed(s)) state.page = aprsPage(main, { refresh: refreshStatus });
  else if (r === "monitor") state.page = monitorPage(main, state.dock);
  else if (r === "settings") state.page = settingsPage(main, {
    setTheme, setUi: switchUi, askUi: async () => { await askUi(true); switchUi(uiChoice()); },
    refresh: refreshStatus, loggedOut: () => showLogin(t("set.password.relogin")) });
  else if (r === "update" && s.update) state.page = updatePage(main);
  else { history.replaceState(null, "", "#overview"); state.route = "overview"; if (state.dock && state.dock.setCompact) state.dock.setCompact(true); render(); state.page = startPage(main); }
}

function onRoute() {
  const raw = (location.hash || "#overview").slice(1);
  const m = /^([a-z]+)(?:\/(\d+))?$/.exec(raw);
  state.route = m && TITLES[m[1]] ? m[1] : "overview";
  state.param = m && m[2] ? m[2] : "";
  closeMenu();
  delete state.fresh[state.route];
  render();
  openPage();
  document.getElementById("main").focus({ preventScroll: true });
}

// -- Befehle ----------------------------------------------------------------
async function runCommand(line) {
  const dlg = document.getElementById("cmd-dialog");
  const out = document.getElementById("cmd-output");
  document.getElementById("cmd-line").textContent = `:${line.replace(/^:/, "")}`;
  out.replaceChildren();
  const res = await api("/api/command", { line });
  if (res.status === 401) return;
  out.replaceChildren(...(res.ok ? outputLines(res.data.lines).childNodes : [el("div", { class: "out-err", text: t("cmd.error") })]));
  if (!dlg.open) dlg.showModal();
  refreshStatus();
}

// -- Suche ---------------------------------------------------------------------
async function runSearch(q) {
  const dlg = document.getElementById("form-dialog");
  const res = await api(`/api/search?q=${encodeURIComponent(q)}`);
  const s = state.status || {};
  const radio = s.profile !== "meshcom";
  const stations = (res.data.stations || []).map((st) => el("li", { class: "result" },
    el("span", { class: "call", text: st.call }),
    el("span", { class: "muted", text: st.source === "mheard" ? `${st.port} · ${ago(st.last)}` : t("search.mailpartner") }),
    el("span", { class: "segmented" },
      el("button", { class: "btn btn-small", type: "button", onclick: () => { dlg.close(); composeDialog({ to: st.call }); } }, t("new.mail")),
      radio ? el("button", { class: "btn btn-small", type: "button", onclick: () => { dlg.close(); connectTo(st.call); } }, t("search.connect")) : null,
      s.meshcom && s.meshcom.enabled ? el("button", { class: "btn btn-small", type: "button", onclick: () => { dlg.close(); meshDialog(st.call); } }, t("new.mesh")) : null)));
  const mails = (res.data.mails || []).map((m) => el("li", { class: "result" },
    el("a", { href: `#mail/${m.id}`, onclick: () => dlg.close(), text: m.subject || t("mail.nosubject") }),
    el("span", { class: "muted mono", text: m.direction === "in" ? m.from : `→ ${m.to}` }),
    el("span", { class: "muted", text: new Date(m.created * 1000).toLocaleDateString(dateLocale()) })));
  dlg.replaceChildren(el("div", { class: "stack" },
    el("h2", { text: t("search.title", { q }) }),
    el("h3", { text: t("search.stations") }),
    stations.length ? el("ul", { class: "results" }, stations) : el("p", { class: "empty", text: t("search.none") }),
    el("h3", { text: t("search.mails") }),
    mails.length ? el("ul", { class: "results" }, mails) : el("p", { class: "empty", text: t("search.none") }),
    el("div", { class: "dialog-actions" }, el("button", { class: "btn", type: "button", onclick: () => dlg.close(), text: t("common.close") }))));
  if (!dlg.open) dlg.showModal();
}

// -- Neue Nachricht -------------------------------------------------------------
function connectTo(call) {
  if (state.route === "radiochat" && state.page && state.page.connectDialog) {
    state.page.connectDialog(call);
    return;
  }
  go("radiochat");
  setTimeout(() => state.page && state.page.connectDialog && state.page.connectDialog(call), 300);
}

async function meshDialog(call = "") {
  const dlg = document.getElementById("form-dialog");
  const max = 0;
  const callIn = el("input", { type: "text", class: "mono", autocomplete: "off", spellcheck: "false", required: true, value: call });
  const text = el("input", { type: "text", autocomplete: "off", required: true });
  const counter = el("p", { class: "hint" });
  const out = el("div", { class: "form-out" });
  const res = await api("/api/windows");
  const wins = (res.data.windows || []);
  const dm = wins.find((w) => w.kind === "mesh_dm");
  const limit = (dm || wins.find((w) => w.kind === "mesh") || { max_bytes: max }).max_bytes || 0;
  const update = () => { counter.textContent = limit ? t("mesh.bytes", { n: utf8len(text.value), max: limit }) : ""; };
  text.addEventListener("input", update);
  update();
  dlg.replaceChildren(el("form", { class: "stack", onsubmit: async (ev) => {
    ev.preventDefault();
    const c = callIn.value.trim().toUpperCase();
    suppressRouteSound("meshcom");
    let r;
    if (dm) {
      r = await api("/api/window/input", { index: dm.index, text: `@${c} ${text.value}` });
    } else {
      const free = wins.find((w) => w.kind === "mesh" && (!w.target || w.target.toUpperCase() === c));
      if (!free) { out.replaceChildren(el("p", { class: "msg msg-warn", text: t("mesh.nofree") })); return; }
      r = await api("/api/window/input", { index: free.index, text: free.target ? text.value : `${c} ${text.value}` });
    }
    if (r.ok && r.data.ok !== false) { dlg.close(); toastLines(r.data.lines, t("mesh.sent")); go(dm ? `meshcom/${dm.index}` : "meshcom"); }
    else out.replaceChildren(outputLines(r.data.lines));
  } }, el("h2", { text: t("new.mesh") }),
    field(t("mesh.call"), callIn), field(t("chat.text"), text), counter, out,
    el("div", { class: "dialog-actions" },
      el("button", { class: "btn", type: "button", onclick: () => dlg.close(), text: t("common.cancel") }),
      el("button", { class: "btn btn-primary", type: "submit", text: t("chat.send") }))));
  dlg.showModal();
  (call ? text : callIn).focus();
}

function newMessage() {
  const s = state.status || { meshcom: {}, profile: "advanced" };
  const dlg = document.getElementById("form-dialog");
  const opts = [["mail", "new.mail", "new.mail.sub", () => composeDialog({})]];
  if (s.meshcom && s.meshcom.enabled) opts.push(["mesh", "new.mesh", "new.mesh.sub", () => meshDialog()]);
  if (s.profile !== "meshcom") opts.push(["chat", "new.radio", "new.radio.sub", () => connectTo("")]);
  dlg.replaceChildren(el("div", { class: "stack" },
    el("h2", { text: t("new.title") }),
    el("div", { class: "choices" }, opts.map(([ic, k, sub, fn]) => el("button", {
      class: "choice", type: "button", onclick: () => { dlg.close(); fn(); },
    }, icon(ic), el("div", {}, el("strong", { text: t(k) }), el("span", { text: t(sub) }))))),
    el("div", { class: "dialog-actions" },
      el("button", { class: "btn", type: "button", onclick: () => dlg.close(), text: t("common.cancel") }))));
  dlg.showModal();
}

// -- Daten und Live-Ereignisse ----------------------------------------------
async function refreshStatus() {
  const res = await api("/api/status");
  if (!res.ok) return false;
  state.status = res.data;
  state.recent = res.data.recent || [];
  const leftAprs = leaveAprsIfDisabled(state.status);
  const ver = document.getElementById("brand-version");
  if (ver && res.data.version) ver.textContent = `v${res.data.version}`;
  setServerThemeDefault(res.data.theme);
  render();
  if (leftAprs) openPage();
  return true;
}

function connectEvents() {
  if (state.source) state.source.close();
  // ab dem Stand von /api/status weiter; beim Neuverbinden gilt Last-Event-ID
  const last = (state.status && state.status.event_id) || 0;
  const src = new EventSource(`/api/events?last=${last}`);
  state.source = src;
  src.addEventListener("status", (ev) => {
    state.status = Object.assign(state.status || {}, JSON.parse(ev.data));
    const leftAprs = leaveAprsIfDisabled(state.status);
    render();
    if (leftAprs) openPage();
  });
  src.addEventListener("activity", (ev) => {
    const item = JSON.parse(ev.data);
    const same = (x) => (item.seq ? x.seq === item.seq : x.ts === item.ts && x.text === item.text);
    if (state.recent.some(same)) return;
    state.recent.push(item);
    if (state.recent.length > 50) state.recent.splice(0, state.recent.length - 50);
    if (state.page && state.page.onEvent) state.page.onEvent("activity");
  });
  src.addEventListener("monitor", (ev) => {
    if (state.dock) state.dock.push(JSON.parse(ev.data));
  });
  // Bild-Pinnwand: Zaehler im Menue aktualisieren, offene Seite neu laden
  src.addEventListener("images", (ev) => {
    state.status = Object.assign(state.status || {}, { images: JSON.parse(ev.data) });
    renderNav();
    if (state.route === "images" && state.page && state.page.onImages) state.page.onImages();
  });
  // Bild-Pinnwand: Live-Fortschritt einer Bilduebertragung (Abgleich/Fetch/Push)
  src.addEventListener("images_progress", (ev) => {
    if (state.route !== "images" || !state.page || !state.page.onImagesProgress) return;
    state.page.onImagesProgress(JSON.parse(ev.data));
  });
  // Selbst-Update: Menue und offene Seite live aktualisieren
  src.addEventListener("update", (ev) => {
    const upd = JSON.parse(ev.data);
    const avail = upd.available && upd.available.version ? upd.available.version : null;
    const res = upd.result && typeof upd.result === "object"
      ? { ok: !!upd.result.ok, from: String(upd.result.from || ""),
          to: String(upd.result.to || ""), time: upd.result.time ?? null }
      : null;
    state.status = Object.assign(state.status || {}, {
      update: { highlight: !!upd.highlight, state: upd.state || "idle", available: avail,
                failed: !!(upd.result && upd.result.ok === false), result: res },
    });
    syncRestartOverlay(upd.state, upd.current);
    syncUpdateNotice(state.status.update, upd.current || state.status.version);
    renderNav();
    if (state.page && state.page.onEvent) state.page.onEvent("update", upd);
  });
  for (const kind of ["window", "mail", "monitor", "stats"]) {
    src.addEventListener(kind, (ev) => {
      if (state.page && state.page.onEvent) state.page.onEvent(kind, JSON.parse(ev.data));
    });
  }
  // Neues auf einer Seite, die gerade nicht offen ist: Punkt im Menue
  src.addEventListener("window", (ev) => {
    const d = JSON.parse(ev.data);
    const route = d.kind === "broadcast" ? "broadcast"
      : (d.kind || "").startsWith("mesh") ? "meshcom"
      : (d.kind === "room" || d.kind === "room_history" || d.convers) ? "convers"
      : d.kind === "radio" ? "radiochat" : "";
    // ausgedocktes Rundruf-Fenster uebernimmt die Anzeige: kein Zaehler/Ton
    if (route === "broadcast" && isBroadcastUndocked()) return;
    if (!route || (state.route === route && document.visibilityState === "visible") || state.fresh[route]) return;
    // nur Statuszeilen (im Browser ausgeblendet) oder Zustand: kein Punkt
    if (d.news === false) return;
    // Convers ueber Funk laeuft in einem Funkfenster: auf der sichtbaren
    // Convers-Seite nicht zusaetzlich "Funk-Chat" markieren (kein Ton)
    if (route === "radiochat" && state.route === "convers" && document.visibilityState === "visible") return;
    state.fresh[route] = true;
    renderNav();
  });
  src.addEventListener("resync", () => { refreshStatus(); openPage(); if (state.dock) state.dock.reload(); });
  src.addEventListener("logout", () => showLogin(t("login.expired")));
  src.addEventListener("error", async () => {
    // EventSource verbindet selbst neu (mit Last-Event-ID); abgelaufene
    // Sitzung erkennen und dann zur Anmeldung
    const res = await fetch("/api/session", { credentials: "same-origin" }).catch(() => null);
    if (!res) { document.getElementById("page-sub").textContent = t("head.offline"); return; }
    const data = await res.json().catch(() => ({}));
    if (!data.authenticated) showLogin(t("login.expired"));
  });
}

async function startShell() {
  const ok = await refreshStatus();
  if (!ok) return;
  document.getElementById("login").hidden = true;
  document.getElementById("force-pw-form").hidden = true;
  document.getElementById("shell").hidden = false;
  initBroadcastDock();
  // keine Abfrage beim ersten Aufruf mehr: Vorgabe Lagezentrum, Wechsel
  // unter Einstellungen (Betreiber 05.12.2026)
  if (!state.dock) state.dock = createDock(document.getElementById("dock"));
  state.dock.reload();
  connectEvents();
  onRoute();
}

// -- Start ------------------------------------------------------------------
function applyStaticTexts() {
  for (const node of document.querySelectorAll("[data-t]")) node.textContent = t(node.dataset.t);
  const nav = document.getElementById("nav");
  if (nav) nav.setAttribute("aria-label", t("nav.main"));
  const searchIn = document.getElementById("search-input");
  if (searchIn) searchIn.placeholder = t("search.placeholder");
  const newBtn = document.getElementById("new-message");
  if (newBtn) {
    newBtn.setAttribute("aria-label", t("new.button"));
    newBtn.title = t("new.button");
  }
  markThemeButtons();
  markUiToggle();
}

function initChrome() {
  document.getElementById("login-form").addEventListener("submit", login);
  document.getElementById("force-pw-form").addEventListener("submit", submitForcePassword);
  const forceRestoreBtn = document.getElementById("force-restore-toggle");
  if (forceRestoreBtn) {
    forceRestoreBtn.addEventListener("click", () => {
      const card = document.getElementById("force-restore-card");
      const panel = document.getElementById("force-restore-panel");
      if (!card || !panel) return;
      if (card.hidden) {
        card.hidden = false;
        if (!forceBackupPanel) {
          forceBackupPanel = renderBackupPanel(panel, { mode: "restore" });
        } else {
          forceBackupPanel.panel.load();
        }
        card.scrollIntoView({ block: "start" });
      } else {
        card.hidden = true;
      }
    });
  }
  document.getElementById("logout").addEventListener("click", logout);
  document.getElementById("quit-gnos").addEventListener("click", quitGnos);
  document.getElementById("menu-toggle").addEventListener("click", () => {
    const nav = document.getElementById("nav");
    const open = nav.classList.toggle("open");
    document.getElementById("menu-toggle").setAttribute("aria-expanded", String(open));
  });
  document.querySelector(".page").addEventListener("click", (ev) => {
    // Klick auf den Menueknopf selbst nicht als "ausserhalb" werten
    if (ev.target.closest("#menu-toggle")) return;
    if (document.getElementById("nav").classList.contains("open")) closeMenu();
  });
  document.getElementById("search").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const inp = document.getElementById("search-input");
    const v = inp.value.trim();
    if (!v) return;
    if (v.startsWith(":")) { runCommand(v.slice(1)); inp.value = ""; }
    else runSearch(v);
  });
  document.getElementById("new-message").addEventListener("click", newMessage);
  for (const btn of document.querySelectorAll("dialog [data-close]")) {
    btn.addEventListener("click", () => btn.closest("dialog").close());
  }
  window.addEventListener("hashchange", onRoute);
  window.addEventListener("storage", (ev) => {
    if (ev.key === LANG_KEY) location.reload();
  });
  const syncLangPickers = () => {
    const onPick = () => { applyStaticTexts(); syncLangPickers(); };
    renderLoginLang(document.getElementById("login-lang"), onPick);
    renderLoginLang(document.getElementById("force-pw-lang"), onPick);
  };
  syncLangPickers();
  initTheme();
  initSoundUnlock();
  scheduleMotifSymbol();
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") renderNav();
    if (document.visibilityState === "visible" && state.route && state.fresh[state.route]) {
      delete state.fresh[state.route];
      renderNav();
    }
  });
}

async function main() {
  await initI18n();
  applyStaticTexts();
  initChrome();
  await initSession({
    showLogin,
    onTheme: (theme) => setServerThemeDefault(theme),
    onPasswordChangeRequired: () => showForcePassword(""),
    onAuthenticated: () => startShell(),
  });
}

main();
