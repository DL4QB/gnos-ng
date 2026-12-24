// Media-Pinnwand ("Media": Bilder + Sprachnachrichten) fuer die
// Notfunk-Datenvernetzung.
// Bild-Kompression vollstaendig offline: AVIF ueber das gebuendelte WASM-Modul
// (vendor/avif, kein CDN, keine externen Importe), WebP als Rueckfall.
// Sprachnachrichten (FreeDV / Codec2) ueber das gebuendelte WASM-Modul
// (vendor/codec2), Mikrofon-Aufnahme im Browser, Vorhoeren vor dem Senden.
// Regel: Daten von aussen nur als Text einsetzen (textContent), nie als HTML.

import { t, el, icon, dateTime, api, toast } from "./core.js";
import { confirmDialog } from "./mail.js";
import encodeAvif from "./vendor/avif/encode.js";
import { encodeCodec2, decodeCodec2ToWav } from "./vendor/codec2/codec2.js";

const MAX_W = 640, MAX_H = 480;        // volle Aufloesung
const ALT_W = 480, ALT_H = 360;        // adaptive Verkleinerung (Schaerfe)
const THUMB_W = 480, THUMB_H = 360;    // 50-%-Vorschau, erstes Herunterskalieren
const THUMB_MIN_W = 320, THUMB_MIN_H = 240; // kleinste Vorschau bei niedriger Qualitaet
const UKW_BPS = 200;                   // ~200 B/s netto bei 2400 Baud
const DEFAULT_MAX_BYTES = 6144;
const DEFAULT_MAX_THUMB_BYTES = 4096;  // Rueckfall, wenn der Server nichts meldet
const VOICE_RATE = 8000;               // Codec2-Abtastrate (Mono)
const VOICE_BITRATE = 3200;            // Codec2-Bitrate (bps), nur 3200
const VOICE_HEADER_BYTES = 4;          // "C2" + 2 Byte Bitrate
const VOICE_SAMPLES_PER_FRAME = 160;   // 20-ms-Frame bei 8 kHz
const VOICE_BYTES_PER_FRAME = 8;       // 64 Bit je Frame
const DEFAULT_MAX_BODY_BYTES = 32768;  // Rueckfall, wenn der Server nichts meldet

// Notfunk-Dringend: schaerfer/rauschaermer fuer Kamerabilder
const avifOpts = (isCamera) => ({
  speed: 4, subsample: 1, tune: 2, denoiseLevel: isCamera ? 8 : 2,
});

function baseCall(call) {
  return String(call || "").trim().toUpperCase().split("-")[0];
}

function sizeKB(n) {
  if (!n) return "0.0 KB";
  return `${(n / 1024).toFixed(1)} KB`;
}

function ukwSeconds(bytes) {
  return Math.max(1, Math.ceil((bytes || 0) / UKW_BPS));
}

// Dauer in Sekunden (eine Nachkommastelle, ohne fuehrende ".0").
function fmtSec(sec) {
  return String(Math.round((Number(sec) || 0) * 10) / 10);
}

// Codec2 3200 bps: 8 Byte je 20-ms-Frame (160 Samples bei 8 kHz).
function voiceFrameSec() {
  return VOICE_SAMPLES_PER_FRAME / VOICE_RATE;
}

function voiceMaxFrames(maxBytes) {
  return Math.max(0, Math.floor((maxBytes - VOICE_HEADER_BYTES) / VOICE_BYTES_PER_FRAME));
}

function voiceMaxSec(maxBytes) {
  return voiceMaxFrames(maxBytes) * voiceFrameSec();
}

// Audiopuffer auf Zielrate (Mono) mischen bzw. neu abtasten.
function resampleToMono(buf, rate) {
  const length = Math.max(1, Math.round(buf.duration * rate));
  const ctx = new OfflineAudioContext(1, length, rate);
  const src = ctx.createBufferSource();
  src.buffer = buf;
  src.connect(ctx.destination);
  src.start();
  return ctx.startRendering();
}

// Float32 [-1..1] -> Int16 (Codec2-Eingabeformat).
function floatToInt16(f32) {
  const out = new Int16Array(f32.length);
  for (let i = 0; i < f32.length; i++) {
    const s = Math.max(-1, Math.min(1, f32[i]));
    out[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
  }
  return out;
}

function bytesToBase64(bytes) {
  let binary = "";
  const step = 0x8000;
  for (let i = 0; i < bytes.length; i += step) {
    binary += String.fromCharCode.apply(null, bytes.subarray(i, i + step));
  }
  return btoa(binary);
}

async function blobToBytes(blob) {
  return new Uint8Array(await blob.arrayBuffer());
}

function canvasToBlob(canvas, type, quality) {
  return new Promise((resolve) => canvas.toBlob((b) => resolve(b), type, quality));
}

// -- Quelle -> Canvas (hochwertige Verkleinerung; EXIF/ICC entfallen) --------
function sourceDims(src) {
  return {
    w: src.videoWidth || src.naturalWidth || src.width || 0,
    h: src.videoHeight || src.naturalHeight || src.height || 0,
  };
}

function drawToCanvas(src, maxW, maxH) {
  const { w, h } = sourceDims(src);
  if (!w || !h) throw new Error("no source");
  const scale = Math.min(1, maxW / w, maxH / h);
  const cw = Math.max(1, Math.round(w * scale));
  const ch = Math.max(1, Math.round(h * scale));
  const canvas = document.createElement("canvas");
  canvas.width = cw;
  canvas.height = ch;
  const ctx = canvas.getContext("2d");
  ctx.imageSmoothingEnabled = true;
  ctx.imageSmoothingQuality = "high";
  ctx.drawImage(src, 0, 0, cw, ch);
  return canvas;
}

function fileToImage(file) {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => { URL.revokeObjectURL(url); resolve(img); };
    img.onerror = () => { URL.revokeObjectURL(url); reject(new Error("image load failed")); };
    img.src = url;
  });
}

function imageDataOf(canvas) {
  return canvas.getContext("2d").getImageData(0, 0, canvas.width, canvas.height);
}

async function avifEncode(canvas, quality, isCamera) {
  const buf = await encodeAvif(imageDataOf(canvas), { quality, ...avifOpts(isCamera) });
  return new Uint8Array(buf);
}

// Binaere Suche auf Qualitaet: hoechste Qualitaet, die maxBytes einhaelt.
async function avifFit(canvas, maxBytes, isCamera, maxQuality = 100) {
  const imgData = imageDataOf(canvas);
  let lo = 1, hi = maxQuality, best = null;
  while (lo <= hi) {
    const q = Math.floor((lo + hi) / 2);
    const bytes = new Uint8Array(await encodeAvif(imgData, { quality: q, ...avifOpts(isCamera) }));
    if (bytes.length <= maxBytes) {
      if (!best || q > best.quality) best = { quality: q, bytes };
      lo = q + 1;
    } else {
      hi = q - 1;
    }
  }
  if (!best) {
    const bytes = new Uint8Array(await encodeAvif(imgData, { quality: 1, ...avifOpts(isCamera) }));
    best = { quality: 1, bytes, over: true };
  }
  return best;
}

async function webpFit(canvas, maxBytes) {
  let lo = 0, hi = 1, best = null;
  for (let i = 0; i < 8; i++) {
    const q = (lo + hi) / 2;
    const blob = await canvasToBlob(canvas, "image/webp", q);
    if (blob.size <= maxBytes) { best = { quality: q, blob }; lo = q; }
    else { hi = q; }
  }
  if (!best) best = { quality: 0, blob: await canvasToBlob(canvas, "image/webp", 0) };
  const bytes = await blobToBytes(best.blob);
  return { quality: best.quality, bytes };
}

// Vollbild kodieren: AVIF (mit adaptiver Aufloesung) oder WebP-Rueckfall.
async function encodeFull(src, isCamera, maxBytes) {
  const canvas = drawToCanvas(src, MAX_W, MAX_H);
  try {
    const avif = await avifFit(canvas, maxBytes, isCamera);
    let out = { codec: "avif", mime: "image/avif", bytes: avif.bytes, quality: avif.quality, canvas };
    // Adaptive Aufloesung: faellt die Qualitaet unter 30, liefert 480x360
    // bei gleichem Budget eine bessere Schaerfe/Lesbarkeit.
    if (avif.quality < 30) {
      const smaller = drawToCanvas(src, ALT_W, ALT_H);
      const alt = await avifFit(smaller, maxBytes, isCamera);
      out = { codec: "avif", mime: "image/avif", bytes: alt.bytes, quality: alt.quality, canvas: smaller };
    }
    return out;
  } catch (err) {
    const webp = await webpFit(canvas, maxBytes);
    return { codec: "webp", mime: "image/webp", bytes: webp.bytes, quality: webp.quality, canvas };
  }
}

// 50-%-Vorschau des gesamten Motivs (kein Ausschnitt): halbes Datenbudget
// des Vollbildes.  Wird die Qualitaet zu niedrig, bleibt das ganze Motiv bei
// 480x360 bzw. 320x240 trotzdem lesbar.  Rueckfall: WebP.
async function encodeThumb(src, fullBytes, isCamera, maxThumbBytes) {
  const maxBytes = Math.min(maxThumbBytes,
    Math.max(1024, Math.floor((fullBytes || 0) * 0.5)));
  const canvas = drawToCanvas(src, MAX_W, MAX_H);
  try {
    let fit = await avifFit(canvas, maxBytes, isCamera);
    let used = canvas;
    if (fit.quality < 30) {
      const mid = drawToCanvas(src, THUMB_W, THUMB_H);
      const midFit = await avifFit(mid, maxBytes, isCamera);
      if (midFit.quality >= fit.quality) { fit = midFit; used = mid; }
    }
    if (fit.quality < 20) {
      const small = drawToCanvas(src, THUMB_MIN_W, THUMB_MIN_H);
      const smallFit = await avifFit(small, maxBytes, isCamera);
      if (smallFit.quality >= fit.quality) { fit = smallFit; used = small; }
    }
    return { codec: "avif", mime: "image/avif", bytes: fit.bytes, quality: fit.quality, canvas: used };
  } catch (err) {
    const webp = await webpFit(canvas, maxBytes);
    return { codec: "webp", mime: "image/webp", bytes: webp.bytes, quality: webp.quality, canvas };
  }
}

// Einzeilige Meta-Angabe (Beschriftung + Wert) in Vorschau und Platzhalter.
function imgFact(label, value) {
  return el("span", { class: "img-fact" },
    el("span", { class: "img-fact-label muted", text: label }), el("strong", { text: value }));
}

// -- Seite --------------------------------------------------------------------
export function imagesPage(main) {
  const page = { destroyed: false, data: null, onImages: null, onImagesProgress: null };
  let stream = null;          // aktive Kamera
  let pending = null;         // { full, url } nach der Kompression
  let progressTimer = null;   // blendet abgeschlossene Uebertragungen aus
  let voiceStream = null;     // aktives Mikrofon (MediaRecorder)
  let mediaRecorder = null;   // laufende Sprachnachricht-Aufnahme
  let voiceChunks = [];       // rohe Audio-Chunks der laufenden Aufnahme
  let voicePending = null;    // { bytes, duration, mode, url } vor dem Senden
  let voiceTimer = null;      // Live-Anzeige (Restzeit/Restgroesse) waehrend der Aufnahme
  let voiceUi = null;         // { remainingEl, freeEl, bar, maxBytes, maxSec, started }
  const wavCache = new Map(); // item.id -> Blob-URL der dekodierten WAV

  const fileInput = el("input", { type: "file", accept: "image/*", hidden: true });
  const toolbar = el("div", { class: "page-actions" },
    el("button", { class: "btn btn-primary", type: "button", onclick: () => fileInput.click() },
      icon("image"), el("span", { text: t("img.add") })),
    el("button", { class: "btn", type: "button", onclick: () => startCamera() },
      icon("camera"), el("span", { text: t("img.camera") })),
    el("button", { class: "btn", type: "button", onclick: () => startVoice() },
      icon("mic"), el("span", { text: t("img.voice") })),
    el("button", { class: "btn", type: "button", onclick: () => syncNow() },
      icon("refresh"), el("span", { text: t("img.sync") })));

  const progressBox = el("div", { class: "img-progress", hidden: true, role: "status", "aria-live": "polite" });
  const composer = el("section", { class: "card img-composer", hidden: true });
  const hint = el("p", { class: "hint img-hint" });
  const grid = el("div", { class: "img-grid" });

  main.replaceChildren(progressBox, toolbar, composer, hint, grid);

  fileInput.addEventListener("change", () => {
    const f = fileInput.files && fileInput.files[0];
    fileInput.value = "";
    if (f) prepareFromFile(f);
  });

  // -- Kamera ---------------------------------------------------------------
  async function startCamera() {
    stopCamera();
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      toast(t("img.camera.error"), "warn");
      return;
    }
    const live = el("video", { class: "img-preview", autoplay: true, playsinline: true, muted: true });
    try {
      stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" } });
    } catch (err) {
      toast(t("img.camera.error"), "warn");
      return;
    }
    live.srcObject = stream;
    setComposer(
      el("div", { class: "img-media" }, live),
      el("p", { class: "muted", text: t("img.camera.hint") }),
      el("div", { class: "dialog-actions" },
        el("button", { class: "btn", type: "button", onclick: () => hideComposer() }, t("img.cancel")),
        el("button", { class: "btn btn-primary", type: "button", onclick: () => captureFrame(live) },
          icon("camera"), el("span", { text: t("img.capture") }))));
  }

  function captureFrame(live) {
    const canvas = document.createElement("canvas");
    canvas.width = live.videoWidth || 640;
    canvas.height = live.videoHeight || 480;
    canvas.getContext("2d").drawImage(live, 0, 0);
    stopCamera();
    prepareFromSource(canvas, true);
  }

  function stopCamera() {
    if (stream) {
      stream.getTracks().forEach((trk) => trk.stop());
      stream = null;
    }
  }

  // -- Sprachnachricht (FreeDV / Codec2) -------------------------------------
  async function startVoice() {
    stopCamera();
    hideComposer();
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || !window.MediaRecorder) {
      toast(t("img.voice.error"), "warn");
      return;
    }
    let micStream;
    try {
      micStream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (err) {
      toast(t("img.voice.error"), "warn");
      return;
    }
    if (page.destroyed) { micStream.getTracks().forEach((trk) => trk.stop()); return; }
    let rec;
    try {
      rec = new MediaRecorder(micStream);
    } catch (err) {
      micStream.getTracks().forEach((trk) => trk.stop());
      toast(t("img.voice.error"), "warn");
      return;
    }
    voiceStream = micStream;
    voiceChunks = [];
    mediaRecorder = rec;
    rec.ondataavailable = (ev) => { if (ev.data && ev.data.size) voiceChunks.push(ev.data); };
    const maxBytes = maxBodyBytes();
    const maxSec = voiceMaxSec(maxBytes);
    if (maxSec <= 0) {
      abortVoiceRecording();
      toast(t("img.voice.error"), "warn");
      return;
    }
    rec.onstop = () => { mediaRecorder = null; processVoice(); };
    rec.start();
    const remainingEl = el("p", { class: "img-voice-remaining" });
    const freeEl = el("p", { class: "img-status muted" });
    const bar = el("progress", { class: "img-progress-bar img-voice-bar", max: "1", value: "0" });
    voiceUi = {
      remainingEl, freeEl, bar, maxBytes, maxSec, started: performance.now(),
    };
    updateVoiceProgress();
    voiceTimer = setInterval(updateVoiceProgress, 100);
    setComposer(
      el("div", { class: "img-media img-media-voice" }, icon("mic")),
      remainingEl, freeEl, bar,
      el("p", { class: "img-status muted", text: t("img.voice.recording") }),
      el("div", { class: "dialog-actions" },
        el("button", { class: "btn", type: "button", onclick: () => cancelVoice() }, t("img.cancel")),
        el("button", { class: "btn btn-primary", type: "button", onclick: () => stopVoice() },
          icon("block"), el("span", { text: t("img.voice.stop") }))));
  }

  // Live-Anzeige der Aufnahme: Restzeit, freie Bytes und Fortschrittsbalken;
  // am Zeitlimit (aus max_body_bytes) stoppt die Aufnahme selbsttaetig.
  function updateVoiceProgress() {
    const ui = voiceUi;
    if (!ui) return;
    const elapsed = Math.max(0, (performance.now() - ui.started) / 1000);
    const remaining = Math.max(0, ui.maxSec - elapsed);
    const maxFrames = voiceMaxFrames(ui.maxBytes);
    const frames = Math.min(maxFrames, Math.floor(elapsed / voiceFrameSec()));
    const used = VOICE_HEADER_BYTES + frames * VOICE_BYTES_PER_FRAME;
    const free = Math.max(0, ui.maxBytes - used);
    ui.remainingEl.textContent = t("img.voice.remaining", { sec: fmtSec(remaining) });
    ui.freeEl.textContent = t("img.voice.free", {
      kb: (free / 1024).toFixed(1), max: sizeKB(ui.maxBytes),
    });
    ui.bar.value = ui.maxSec > 0 ? Math.min(1, elapsed / ui.maxSec) : 1;
    if (remaining <= 0) stopVoice();
  }

  function clearVoiceTimer() {
    if (voiceTimer) { clearInterval(voiceTimer); voiceTimer = null; }
    voiceUi = null;
  }

  // Beendet die Aufnahme normal und kodiert danach (onstop -> processVoice).
  function stopVoice() {
    clearVoiceTimer();
    if (mediaRecorder && mediaRecorder.state !== "inactive") {
      try { mediaRecorder.stop(); } catch (err) { /* bereits gestoppt */ }
    } else {
      if (voiceStream) { voiceStream.getTracks().forEach((trk) => trk.stop()); voiceStream = null; }
      voiceChunks = [];
      hideComposer();
    }
  }

  // Bricht die Aufnahme ab (ohne Kodierung).
  function cancelVoice() {
    abortVoiceRecording();
    hideComposer();
  }

  // Mikrofon und MediaRecorder komplett beenden, ohne zu kodieren.
  function abortVoiceRecording() {
    clearVoiceTimer();
    if (mediaRecorder) {
      mediaRecorder.onstop = null;
      try { mediaRecorder.stop(); } catch (err) { /* bereits gestoppt */ }
      mediaRecorder = null;
    }
    voiceChunks = [];
    if (voiceStream) { voiceStream.getTracks().forEach((trk) => trk.stop()); voiceStream = null; }
  }

  async function processVoice() {
    clearVoiceTimer();
    const micStream = voiceStream;
    const chunks = voiceChunks;
    voiceStream = null;
    voiceChunks = [];
    if (micStream) micStream.getTracks().forEach((trk) => trk.stop());
    if (!chunks.length) {
      hideComposer();
      toast(t("img.voice.error"), "warn");
      return;
    }
    setComposer(el("p", { class: "img-status muted", text: t("img.voice.encoding") }));
    try {
      const blob = new Blob(chunks, { type: chunks[0].type || "audio/webm" });
      const ab = await blob.arrayBuffer();
      const AC = window.AudioContext || window.webkitAudioContext;
      const actx = new AC();
      const buf = await actx.decodeAudioData(ab);
      await actx.close();
      const rendered = await resampleToMono(buf, VOICE_RATE);
      let int16 = floatToInt16(rendered.getChannelData(0));
      const maxSamples = voiceMaxFrames(maxBodyBytes()) * VOICE_SAMPLES_PER_FRAME;
      if (int16.length > maxSamples) int16 = int16.subarray(0, maxSamples);
      if (!int16.length) throw new Error("no samples");
      const mode = VOICE_BITRATE;
      const c2 = await encodeCodec2(int16, mode);
      if (page.destroyed) return;
      const wav = await decodeCodec2ToWav(c2);
      if (page.destroyed) return;
      const url = URL.createObjectURL(wav);
      if (voicePending && voicePending.url) { URL.revokeObjectURL(voicePending.url); }
      voicePending = { bytes: c2, duration: int16.length / VOICE_RATE, mode, url };
      renderVoicePreview();
    } catch (err) {
      hideComposer();
      toast(t("img.voice.error"), "warn");
    }
  }

  function renderVoicePreview() {
    const vp = voicePending;
    const audio = el("audio", { controls: true, src: vp.url, preload: "metadata" });
    const captionIn = el("input", { type: "text", maxlength: "240",
      placeholder: t("img.caption"), "aria-label": t("img.caption") });
    const urgentCheck = el("input", { type: "checkbox" });
    const urgentIn = el("label", { class: "img-urgent" },
      urgentCheck, el("span", { text: t("img.urgent") }));
    const tooLong = vp.bytes.length > maxBodyBytes();
    const warn = tooLong
      ? el("p", { class: "img-warn", text: t("img.voice.toolong",
          { size: sizeKB(vp.bytes.length), max: sizeKB(maxBodyBytes()) }) })
      : null;
    const meta = el("p", { class: "img-meta" },
      imgFact(t("img.voice.duration"), t("img.voice.seconds", { sec: fmtSec(vp.duration) })),
      imgFact(t("img.size"), sizeKB(vp.bytes.length)),
      imgFact(t("img.codec"), `FreeDV / Codec2 ${vp.mode} bps`),
      imgFact(t("img.ukw.label"), t("img.ukw", { sec: ukwSeconds(vp.bytes.length) })));
    const send = el("button", { class: "btn btn-primary", type: "button",
      onclick: () => doSendVoice(captionIn.value, urgentCheck.checked, send) },
      icon("send"), el("span", { text: t("img.send") }));
    send.disabled = tooLong;
    setComposer(
      el("div", { class: "img-media" }, audio),
      meta,
      captionIn, urgentIn, warn,
      el("div", { class: "dialog-actions" },
        el("button", { class: "btn", type: "button", onclick: () => discardVoice() }, t("img.discard")),
        send));
  }

  function discardVoice() {
    if (voicePending && voicePending.url) { URL.revokeObjectURL(voicePending.url); }
    voicePending = null;
    hideComposer();
  }

  async function doSendVoice(text, priorityChecked, sendBtn) {
    const vp = voicePending;
    if (!vp) return;
    sendBtn.disabled = true;
    const res = await api("/api/images/upload", {
      image_b64: bytesToBase64(vp.bytes),
      mime: "audio/codec2",
      text: String(text || "").trim().slice(0, 240),
      priority: priorityChecked ? "urgent" : "normal",
      duration: vp.duration,
    });
    sendBtn.disabled = false;
    if (res.ok && res.data.ok) {
      toast(t("img.voice.sent"), "ok");
      discardVoice();
      load();
    } else {
      const err = res.data && res.data.error ? `: ${res.data.error}` : "";
      toast(`${t("img.voice.send.err")}${err}`, "warn");
    }
  }

  // -- Kompression & Vorschau -----------------------------------------------
  function maxBytes() {
    return (page.data && page.data.config && page.data.config.max_bytes) || DEFAULT_MAX_BYTES;
  }

  // Obergrenze fuer den Rumpf (Sprachnachrichten), siehe [images] max_body_bytes.
  function maxBodyBytes() {
    return (page.data && page.data.config && page.data.config.max_body_bytes) || DEFAULT_MAX_BODY_BYTES;
  }

  // Obergrenze fuer die 50-%-Vorschau, siehe [images] max_thumb_bytes.
  function maxThumbBytes() {
    return (page.data && page.data.config && page.data.config.max_thumb_bytes) || DEFAULT_MAX_THUMB_BYTES;
  }

  function setComposer(...children) {
    composer.replaceChildren(...children);
    composer.hidden = false;
  }

  function hideComposer() {
    clearVoiceTimer();
    stopCamera();
    if (pending && pending.url) { URL.revokeObjectURL(pending.url); pending.url = null; }
    pending = null;
    if (voicePending && voicePending.url) { URL.revokeObjectURL(voicePending.url); }
    voicePending = null;
    composer.hidden = true;
    composer.replaceChildren();
  }

  async function prepareFromFile(file) {
    setComposer(el("p", { class: "img-status muted", text: t("img.processing") }));
    try {
      const img = await fileToImage(file);
      if (page.destroyed) return;
      await prepareFromSource(img, false);
    } catch (err) {
      hideComposer();
      toast(t("img.encode.error"), "warn");
    }
  }

  async function prepareFromSource(source, isCamera) {
    try {
      const full = await encodeFull(source, isCamera, maxBytes());
      if (page.destroyed) return;
      // Bilder bekommen zusaetzlich eine 50-%-Vorschau; Sprachnachrichten
      // (audio/codec2) laufen unveraendert ohne Vorschau.
      let thumb = null;
      try {
        thumb = await encodeThumb(source, full.bytes.length, isCamera, maxThumbBytes());
      } catch (err) {
        thumb = null; // Vorschau ist optional, das Vollbild bleibt nutzbar
      }
      if (page.destroyed) return;
      pending = { full, thumb, url: null };
      renderPreview();
    } catch (err) {
      hideComposer();
      toast(t("img.encode.error"), "warn");
    }
  }

  function renderPreview() {
    const { full } = pending;
    pending.url = URL.createObjectURL(new Blob([full.bytes], { type: full.mime }));
    const img = el("img", { class: "img-preview", src: pending.url, alt: "" });
    const captionIn = el("input", { type: "text", maxlength: "240",
      placeholder: t("img.caption"), "aria-label": t("img.caption") });
    const urgentCheck = el("input", { type: "checkbox" });
    const urgentIn = el("label", { class: "img-urgent" },
      urgentCheck, el("span", { text: t("img.urgent") }));
    const meta = el("p", { class: "img-meta" },
      imgFact(t("img.size"), `${sizeKB(full.bytes.length)} / ${sizeKB(maxBytes())}`),
      imgFact(t("img.resolution"), `${full.canvas.width}\u00d7${full.canvas.height}`),
      imgFact(t("img.codec"), full.codec === "avif" ? "AVIF" : "WebP"),
      imgFact(t("img.ukw.label"), t("img.ukw", { sec: ukwSeconds(full.bytes.length) })));
    const send = el("button", { class: "btn btn-primary", type: "button",
      onclick: () => doSend(captionIn.value, urgentCheck.checked, send) },
      icon("send"), el("span", { text: t("img.send") }));
    setComposer(
      el("div", { class: "img-media" }, img),
      meta, captionIn, urgentIn,
      el("div", { class: "dialog-actions" },
        el("button", { class: "btn", type: "button", onclick: () => hideComposer() }, t("img.discard")),
        send));
  }

  async function doSend(text, priorityChecked, sendBtn) {
    if (!pending) return;
    sendBtn.disabled = true;
    const { full, thumb } = pending;
    const payload = {
      image_b64: bytesToBase64(full.bytes),
      mime: full.mime,
      text: String(text || "").trim().slice(0, 240),
      priority: priorityChecked ? "urgent" : "normal",
    };
    if (thumb && thumb.bytes && thumb.bytes.length && thumb.bytes.length <= maxThumbBytes()) {
      payload.thumb_b64 = bytesToBase64(thumb.bytes);
      payload.thumb_mime = thumb.mime;
    }
    const res = await api("/api/images/upload", payload);
    sendBtn.disabled = false;
    if (res.ok && res.data.ok) {
      toast(t("img.sent"), "ok");
      hideComposer();
      load();
    } else {
      const err = res.data && res.data.error ? `: ${res.data.error}` : "";
      toast(`${t("img.send.err")}${err}`, "warn");
    }
  }

  // -- Liste & Aktionen -------------------------------------------------------
  async function load() {
    const res = await api("/api/images");
    if (!res.ok || page.destroyed) return;
    page.data = res.data;
    renderHint();
    renderProgress(res.data.progress || null);
    renderGrid();
  }

  function renderHint() {
    const cfg = page.data && page.data.config;
    if (!cfg || !cfg.enabled) { hint.hidden = true; hint.textContent = ""; return; }
    hint.hidden = false;
    hint.textContent = t("img.hint", { days: cfg.retention_days, max: sizeKB(cfg.max_bytes || DEFAULT_MAX_BYTES) });
  }

  function renderGrid() {
    const items = (page.data && page.data.items) || [];
    if (!items.length) {
      grid.replaceChildren(el("p", { class: "empty", text: t("img.empty") }));
      return;
    }
    grid.replaceChildren(...items.map((it) => card(it)));
  }

  function canDelete(it) {
    if (!page.data) return false;
    if (page.data.can_delete_all) return true;
    return baseCall(it.sender) === baseCall(page.data.own_call);
  }

  function card(it) {
    const urgent = it.priority === "urgent";
    const node = el("article", { class: urgent ? "img-card img-card-urgent" : "img-card" });

    const head = el("div", { class: "img-card-head" },
      el("span", { class: "img-sender call", text: it.sender }),
      urgent ? el("span", { class: "img-badge", text: t("img.urgent.badge") }) : null,
      el("span", { class: "img-time muted mono", text: dateTime(it.created), title: dateTime(it.created) }));

    const preview = !it.has_body && it.has_thumb;
    let media;
    if (it.mime === "audio/codec2") {
      media = it.has_body ? audioPlayer(it) : audioPlaceholder(it);
    } else if (it.has_body) {
      media = thumbBox(`/api/images/body?id=${encodeURIComponent(it.id)}`, () => openLightbox(it), false);
    } else if (it.has_thumb) {
      // 50-%-Vorschau direkt in der Kachel, ohne Text mitten auf dem Bild.
      // Klick laedt das Vollbild per Funk nach (Live-Fortschrittsbalken).
      media = thumbBox(`/api/images/thumb?id=${encodeURIComponent(it.id)}`, () => fetchBody(it), true);
    } else {
      // Aeltere Versionen ohne thumb_b64: generischer Platzhalter wie bisher.
      media = placeholderMedia(it);
    }

    const foot = el("div", { class: "img-card-foot" },
      el("span", { class: "img-size muted mono", text: preview ? t("img.thumb.note", { size: sizeKB(it.size) }) : sizeKB(it.size) }),
      el("div", { class: "img-card-actions" },
        preview ? el("button", { class: "btn btn-small", type: "button", onclick: () => fetchBody(it), title: t("img.loadfull") },
          icon("download"), el("span", { text: t("img.loadfull") })) : null,
        it.has_body ? el("a", { class: "btn btn-small", href: `/api/images/body?id=${encodeURIComponent(it.id)}&download=1`, title: t("img.download") }, icon("download")) : null,
        page.data && page.data.bbs_admin ? el("button", { class: "btn btn-small img-synclog-btn", type: "button", onclick: () => openSyncLog(it) }, t("img.synclog")) : null,
        canDelete(it) ? el("button", { class: "btn btn-small btn-danger", type: "button", onclick: () => deleteImage(it), title: t("img.delete") }, icon("trash")) : null));

    const text = it.text ? el("p", { class: "img-text", text: it.text }) : null;

    node.append(head, media, text, foot);
    return node;
  }

  // Bildkachel: Vorschau bzw. Vollbild, Klick fuehrt die uebergebene Aktion aus.
  function thumbBox(src, onClick, preview) {
    const wrap = el("div", { class: preview ? "img-thumb-wrap img-thumb-preview" : "img-thumb-wrap" });
    const img = el("img", { class: "img-thumb", src, alt: "", loading: "lazy" });
    img.addEventListener("click", onClick);
    wrap.append(img);
    return wrap;
  }

  // Platzhalter fuer Bilder ohne Rumpf und ohne Vorschau: generisches Icon.
  function placeholderMedia(it) {
    const box = el("div", { class: "img-placeholder" },
      icon("image"),
      el("p", { class: "img-placeholder-note muted", text: t("img.placeholder") }),
      el("p", { class: "img-meta" },
        imgFact(t("img.size"), sizeKB(it.size)),
        imgFact(t("img.ukw.label"), t("img.ukw", { sec: ukwSeconds(it.size) }))),
      el("button", { class: "btn btn-small img-request", type: "button", onclick: () => fetchBody(it) },
        icon("download"), el("span", { text: t("img.request", { size: sizeKB(it.size) }) })));
    return box;
  }

  // Platzhalter fuer Sprachnachrichten ohne Rumpf: Mikrofon-Icon + Metadaten.
  function audioPlaceholder(it) {
    const box = el("div", { class: "img-placeholder img-placeholder-audio" },
      icon("mic"),
      el("p", { class: "img-placeholder-note muted", text: t("img.voice.placeholder") }),
      el("p", { class: "img-meta" },
        imgFact(t("img.size"), sizeKB(it.size)),
        it.duration ? imgFact(t("img.voice.duration"),
          t("img.voice.seconds", { sec: fmtSec(it.duration) })) : null,
        imgFact(t("img.ukw.label"), t("img.ukw", { sec: ukwSeconds(it.size) }))),
      el("button", { class: "btn btn-small img-request", type: "button", onclick: () => fetchBody(it) },
        icon("download"), el("span", { text: t("img.voice.request", { size: sizeKB(it.size) }) })));
    return box;
  }

  // Sprachnachricht mit Rumpf: Codec2 -> WAV dekodieren und als <audio> zeigen.
  function audioPlayer(it) {
    const wrap = el("div", { class: "img-audio" });
    const cached = wavCache.get(it.id);
    if (cached) {
      wrap.append(el("audio", { controls: true, src: cached, preload: "metadata" }));
    } else {
      const note = el("span", { class: "img-audio-note muted", text: t("img.voice.decoding") });
      wrap.append(note);
      decodeAudioBody(it).then((url) => {
        if (page.destroyed || !url) return;
        wrap.replaceChildren(el("audio", { controls: true, src: url, preload: "metadata" }));
      }).catch(() => {
        if (page.destroyed) return;
        wrap.replaceChildren(el("span", { class: "img-audio-note", text: t("img.voice.decode.error") }));
      });
    }
    return wrap;
  }

  // Laedt den Codec2-Rumpf und dekodiert ihn zu einer (zwischengespeicherten) WAV-URL.
  async function decodeAudioBody(it) {
    const cached = wavCache.get(it.id);
    if (cached) return cached;
    const res = await fetch(`/api/images/body?id=${encodeURIComponent(it.id)}`);
    if (page.destroyed) return null;
    if (!res.ok) throw new Error("body fetch failed");
    const buf = await res.arrayBuffer();
    if (page.destroyed) return null;
    const wav = await decodeCodec2ToWav(new Uint8Array(buf));
    if (page.destroyed) return null;
    const already = wavCache.get(it.id);
    if (already) return already;
    const url = URL.createObjectURL(wav);
    wavCache.set(it.id, url);
    return url;
  }

  let lightbox = null;
  function openLightbox(it) {
    if (!lightbox) {
      lightbox = el("dialog", { class: "dialog img-lightbox" });
      document.body.append(lightbox);
    }
    lightbox.replaceChildren(
      el("div", { class: "img-lightbox-head" },
        el("h2", { text: it.sender }), el("span", { class: "muted mono", text: sizeKB(it.size) })),
      el("img", { class: "img-lightbox-img", src: `/api/images/body?id=${encodeURIComponent(it.id)}`, alt: "" }),
      el("div", { class: "dialog-actions" },
        el("a", { class: "btn", href: `/api/images/body?id=${encodeURIComponent(it.id)}&download=1` },
          icon("download"), el("span", { text: t("img.download") })),
        el("button", { class: "btn", type: "button", onclick: () => lightbox.close() }, t("common.close"))));
    if (!lightbox.open) lightbox.showModal();
  }

  let syncLogDialog = null;
  function syncStatusLabel(st) {
    if (st === "complete") return t("img.synclog.status.complete");
    if (st === "header") return t("img.synclog.status.header");
    return t("img.synclog.status.aborted");
  }

  async function openSyncLog(it) {
    const res = await api("/api/images/synclog" + `?id=${encodeURIComponent(it.id)}`);
    if (page.destroyed) return;
    if (!res.ok || !res.data || !res.data.ok) {
      toast(t("img.synclog.err"), "warn");
      return;
    }
    if (!syncLogDialog) {
      syncLogDialog = el("dialog", { class: "dialog dialog-wide img-synclog-dialog" });
      document.body.append(syncLogDialog);
    }
    const entries = res.data.entries || [];
    const n = Number(res.data.complete_count || 0);
    const countText = n === 1 ? t("img.synclog.count.one") : t("img.synclog.count", { n });

    let bodyNode;
    if (!entries.length) {
      bodyNode = el("p", { class: "empty", text: t("img.synclog.empty") });
    } else {
      const rows = entries.map((row) => {
        const st = row.status || "aborted";
        const cls = st === "complete"
          ? "badge img-synclog-status img-synclog-complete"
          : (st === "header" ? "badge img-synclog-status img-synclog-header" : "badge img-synclog-status img-synclog-aborted");
        return el("tr", {},
          el("td", { class: "mono call", text: row.call || "-" }),
          el("td", {},
            el("span", { class: cls, text: syncStatusLabel(st) }),
            st === "aborted" && row.detail ? el("span", { class: "muted mono img-synclog-detail", text: ` (${row.detail})` }) : null),
          el("td", { class: "mono muted", text: row.ts ? dateTime(row.ts) : "-" }),
          el("td", { class: "mono", text: row.way || "-" }));
      });
      bodyNode = el("div", { class: "table-wrap img-synclog-wrap" },
        el("table", { class: "table img-synclog-table" },
          el("thead", {}, el("tr", {},
            el("th", { text: t("img.synclog.col.call") }),
            el("th", { text: t("img.synclog.col.status") }),
            el("th", { text: t("img.synclog.col.time") }),
            el("th", { text: t("img.synclog.col.way") }))),
          el("tbody", {}, rows)));
    }

    syncLogDialog.replaceChildren(
      el("div", { class: "img-synclog-head" },
        el("h2", { text: t("img.synclog.title") }),
        el("span", { class: "muted mono", text: `${it.sender || ""} · ${dateTime(it.created)}` })),
      el("p", { class: "img-synclog-count", text: countText }),
      el("p", { class: "muted img-synclog-note", text: t("img.synclog.note") }),
      bodyNode,
      el("div", { class: "dialog-actions" },
        el("button", { class: "btn", type: "button", onclick: () => syncLogDialog.close() }, t("common.close"))));
    if (!syncLogDialog.open) syncLogDialog.showModal();
  }

  async function fetchBody(it) {
    const res = await api("/api/images/fetch", { id: it.id });
    if (res.ok && res.data.ok) toast(t("img.request.ok"), "ok");
    else {
      const detail = res.data && (res.data.detail || res.data.error) ? `: ${res.data.detail || res.data.error}` : "";
      toast(`${t("img.request.err")}${detail}`, "warn");
    }
  }

  // -- Fortschritt (Live-Abgleich / Bild laden / senden) ----------------------
  function phaseLabel(phase) {
    if (phase === "fetch") return t("img.progress.fetch");
    if (phase === "push") return t("img.progress.push");
    return t("img.progress.sync");
  }

  async function cancelTransfer() {
    const res = await api("/api/images/cancel", {});
    if (res.ok && res.data.ok) {
      if (res.data.progress) renderProgress(res.data.progress);
    } else {
      toast(t("img.progress.cancel.err"), "warn");
    }
  }

  function renderProgress(p) {
    if (progressTimer) { clearTimeout(progressTimer); progressTimer = null; }
    const active = !!(p && p.active);
    const finished = !!(p && !p.active && (p.cancelled || p.status === "cancelled"
      || p.status === "done" || p.status === "failed"));
    if (!active && !finished) {
      progressBox.hidden = true;
      progressBox.replaceChildren();
      return;
    }

    const phase = phaseLabel(p && p.phase);
    const pct = Math.max(0, Math.min(100, Number(p && p.pct) || 0));
    const bar = el("progress", { class: "img-progress-bar", max: "100", value: String(pct),
      "aria-valuemin": "0", "aria-valuemax": "100", "aria-valuenow": String(pct) });

    const total = Number(p && p.total) || 0;
    const received = Number(p && p.received) || 0;
    const counter = total > 0
      ? t("img.progress.bytes", { received: sizeKB(received), total: sizeKB(total) })
      : (pct > 0 ? t("img.progress.pct", { pct }) : "");

    let status = "";
    if (p && (p.cancelled || p.status === "cancelled")) status = t("img.progress.cancelled");
    else if (p && p.status === "done") status = t("img.progress.done");
    else if (p && p.status === "failed") status = t("img.progress.failed");

    const info = el("div", { class: "img-progress-info" },
      el("span", { class: "img-progress-phase", text: phase }),
      counter ? el("span", { class: "img-progress-counter muted mono", text: counter }) : null,
      status ? el("span", { class: "img-progress-status", text: status }) : null);

    const cancelBtn = active
      ? el("button", { class: "btn btn-small btn-danger", type: "button", onclick: () => cancelTransfer() },
          icon("block"), el("span", { text: t("img.progress.cancel") }))
      : null;

    progressBox.replaceChildren(info, bar, cancelBtn);
    progressBox.hidden = false;

    if (finished) {
      progressTimer = setTimeout(() => {
        progressBox.hidden = true;
        progressBox.replaceChildren();
      }, 2500);
    }
  }

  function deleteImage(it) {
    confirmDialog(t("img.delete.q"), t("img.delete"), async () => {
      const res = await api("/api/images/delete", { id: it.id });
      if (res.ok && res.data.ok) { toast(t("img.delete.ok"), "ok"); load(); }
      else toast(t("img.delete.err"), "warn");
    });
  }

  async function syncNow() {
    const res = await api("/api/images/sync", {});
    if (res.ok && res.data.ok) toast(t("img.sync.ok"), "ok");
    else toast(t("img.sync.err"), "warn");
  }

  page.onImages = () => load();
  page.onImagesProgress = (p) => {
    renderProgress(p);
    if (p && !p.active && (p.pct === 100 || p.status === "done")) load();
  };
  page.destroy = () => {
    page.destroyed = true;
    if (progressTimer) { clearTimeout(progressTimer); progressTimer = null; }
    stopCamera();
    abortVoiceRecording();
    if (pending && pending.url) { URL.revokeObjectURL(pending.url); pending.url = null; }
    if (voicePending && voicePending.url) { URL.revokeObjectURL(voicePending.url); }
    voicePending = null;
    wavCache.forEach((url) => URL.revokeObjectURL(url));
    wavCache.clear();
    if (lightbox) {
      try { lightbox.close(); } catch (err) { /* schon zu */ }
      lightbox.remove();
      lightbox = null;
    }
    if (syncLogDialog) {
      try { syncLogDialog.close(); } catch (err) { /* schon zu */ }
      syncLogDialog.remove();
      syncLogDialog = null;
    }
  };

  // Beim Oeffnen gelesen markieren (Punkt/Zaehler im Menue leeren).
  api("/api/images/seen", {});
  load();
  return page;
}
