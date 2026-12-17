// gnos-ng Weboberflaeche: dezente Hinweistoene ueber die Web-Audio-API.
// Keine Audiodateien, keine externen Bibliotheken.

export const SOUND_KEY = "gnos-sound";
export const MIN_INTERVAL_MS = 3000;

const MAIL_ROUTES = new Set(["mail", "bbs", "internet"]);
const GAIN_PEAK = 0.08;

let audioCtx = null;
let unlockBound = false;
let lastPlayedAt = 0;
let prevMenu = null;
const suppressUntil = new Map();

export function isSoundEnabled() {
  try {
    return localStorage.getItem(SOUND_KEY) !== "off";
  } catch (e) {
    return true;
  }
}

export function setSoundEnabled(enabled) {
  try {
    localStorage.setItem(SOUND_KEY, enabled ? "on" : "off");
  } catch (e) {
    /* privater Modus */
  }
}

function getAudioContextClass() {
  return window.AudioContext || window.webkitAudioContext || null;
}

function unlockAudio() {
  const Ctx = getAudioContextClass();
  if (!Ctx) return null;
  try {
    if (!audioCtx) audioCtx = new Ctx();
    if (audioCtx.state === "suspended" && typeof audioCtx.resume === "function") {
      audioCtx.resume().catch(() => {});
    }
  } catch (e) {
    return null;
  }
  return audioCtx;
}

// Browser-Sperre: AudioContext erst nach einer Nutzeraktion anlegen/fortsetzen
export function initSoundUnlock() {
  if (unlockBound) return;
  unlockBound = true;
  const onGesture = () => { unlockAudio(); };
  window.addEventListener("pointerdown", onGesture, { passive: true });
  window.addEventListener("keydown", onGesture, { passive: true });
}

function playTone(ac, freq, startTime, duration, peak = GAIN_PEAK) {
  const osc = ac.createOscillator();
  const gain = ac.createGain();
  osc.type = "sine";
  osc.frequency.setValueAtTime(freq, startTime);
  gain.gain.setValueAtTime(0.0001, startTime);
  gain.gain.linearRampToValueAtTime(peak, startTime + 0.015);
  gain.gain.exponentialRampToValueAtTime(0.0001, startTime + duration);
  osc.connect(gain);
  gain.connect(ac.destination);
  osc.start(startTime);
  osc.stop(startTime + duration + 0.01);
}

function emitSound(ac, kind) {
  const t0 = typeof ac.currentTime === "number" ? ac.currentTime : 0;
  if (kind === "mail") {
    playTone(ac, 660, t0, 0.12);
    playTone(ac, 880, t0 + 0.13, 0.12);
  } else {
    playTone(ac, 740, t0, 0.15);
  }
}

export function playSound(kind) {
  if (!isSoundEnabled()) return false;
  if (!audioCtx || audioCtx.state === "closed") return false;
  const now = Date.now();
  if (now - lastPlayedAt < MIN_INTERVAL_MS) return false;
  try {
    if (audioCtx.state === "suspended" && typeof audioCtx.resume === "function") {
      audioCtx.resume().catch(() => {});
    }
    lastPlayedAt = now;
    emitSound(audioCtx, kind);
    return true;
  } catch (e) {
    return false;
  }
}

export function playTestSound() {
  const ac = unlockAudio();
  if (!ac || ac.state === "closed") return false;
  try {
    emitSound(ac, "mail");
    return true;
  } catch (e) {
    return false;
  }
}

export function resetNavSound() {
  prevMenu = null;
  suppressUntil.clear();
}

export function suppressRouteSound(route, ms = 2500) {
  if (route) suppressUntil.set(route, Date.now() + ms);
}

// Prueft Menue-Modell auf neue Zaehler/Punkte; Mail hat Vorrang vor Nachricht
export function notifyNav(items, currentRoute) {
  const next = new Map();
  for (const it of items) {
    if (!it.route) continue;
    next.set(it.route, { count: it.count || 0, fresh: !!it.fresh });
  }
  if (prevMenu === null) {
    prevMenu = next;
    return false;
  }
  const now = Date.now();
  let chosen = null;
  for (const [route, cur] of next.entries()) {
    const prev = prevMenu.get(route) || { count: 0, fresh: false };
    const increased = cur.count > prev.count || (!prev.fresh && cur.fresh);
    if (!increased) continue;
    const visibleHere = route === currentRoute && document.visibilityState === "visible";
    if (visibleHere) continue;
    if ((suppressUntil.get(route) || 0) > now) continue;
    if (MAIL_ROUTES.has(route)) chosen = "mail";
    else if (!chosen) chosen = "message";
  }
  prevMenu = next;
  if (!chosen) return false;
  return playSound(chosen);
}
