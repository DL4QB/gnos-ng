// Audio-Pegel und Lautstaerkeregler fuer Funkgeraete-Soundkarten.
// Regel: keine Inline-Styles fuer Statik (CSP), el() setzt nur Text, nie HTML.

import { t, el, icon, api, state } from "./core.js";

const POLL_MS = 5000;
const TXTEST_POLL_MS = 1000;
const TXTEST_MIN_S = 3;
const TXTEST_MAX_S = 15;
const TXTEST_DEFAULT_S = 10;
const DEBOUNCE_MS = 400;
const LEVEL_MAX = 120;

function clamp(val, min, max) {
  return Math.max(min, Math.min(max, val));
}

// Geraete mit derselben Soundkarte (`audio`) zu einem Panel zusammenfassen.
function groupDevices(devices) {
  const map = new Map();
  for (const d of devices || []) {
    if (!d || !d.id) continue;
    const key = d.audio ? `audio:${d.audio}` : `id:${d.id}`;
    let grp = map.get(key);
    if (!grp) {
      grp = { key, devices: [] };
      map.set(key, grp);
    }
    grp.devices.push(d);
  }
  const groups = [];
  for (const grp of map.values()) {
    const primary = grp.devices.find((d) => !d.error) || grp.devices[0];
    const ports = [];
    for (const d of grp.devices) {
      if (d.port && !ports.includes(d.port)) ports.push(d.port);
    }
    const baseLabel = primary.label || primary.audio || primary.id;
    const title = grp.devices.length > 1 && ports.length
      ? `${baseLabel} (${ports.join(", ")})`
      : baseLabel;
    const levelDev = grp.devices.find((d) => d.level && d.level.available) || primary;
    const txTestDev = grp.devices.find((d) => d.txtest && d.txtest.available) || primary;
    groups.push({
      key: grp.key,
      devices: grp.devices,
      primary,
      baseLabel,
      title,
      ports,
      error: primary.error || "",
      controls: primary.controls || {},
      level: levelDev.level || null,
      txtest: txTestDev.txtest || null,
      txTestDeviceId: txTestDev.id,
    });
  }
  return groups;
}

function levelBadgeClass(status) {
  if (status === "ok") return "badge badge-ok";
  if (status === "low" || status === "high") return "badge badge-warn";
  if (status === "clip") return "badge badge-err";
  return "badge badge-neutral";
}

function levelStatusText(status) {
  if (status === "low") return t("audio.level.status.low");
  if (status === "ok") return t("audio.level.status.ok");
  if (status === "high") return t("audio.level.status.high");
  if (status === "clip") return t("audio.level.status.clip");
  return t("audio.level.status.none");
}

function levelFillClass(status) {
  if (status === "ok") return "audio-meter-fill is-ok";
  if (status === "low" || status === "high") return "audio-meter-fill is-warn";
  if (status === "clip") return "audio-meter-fill is-err";
  return "audio-meter-fill";
}

export function audioPanel() {
  const root = el("section", { class: "card audio-panel", hidden: true });
  let destroyed = false;
  let everConnected = false;
  let timer = null;
  let selectedKey = "";
  let lastGroups = [];
  let cardView = null;
  let tabBar = null;
  let tabButtons = new Map();

  // Zustand pro Regler, damit Polling laufende Eingaben nicht ueberschreibt.
  const sliderStates = new Map();
  const agcInFlight = new Set();

  // Systemweiter Zustand fuer den Sendepegel-Test (es laeuft hoechstens einer).
  const txTest = {
    running: false,
    starting: false,
    stopping: false,
    state: "idle",
    seconds: TXTEST_DEFAULT_S,
    remaining: 0,
    device: "",
    ptt: "",
    error: "",
    finishedMsg: "",
    pollTimer: null,
    pollInFlight: false,
    initialChecked: false,
  };

  function syncActiveTxTest() {
    if (cardView && typeof cardView.syncTxTest === "function") {
      cardView.syncTxTest();
    }
  }

  function stopTxTestPolling() {
    if (txTest.pollTimer) {
      clearInterval(txTest.pollTimer);
      txTest.pollTimer = null;
    }
  }

  function applyTxTestData(data) {
    if (!data || typeof data !== "object") return;
    const wasRunning = txTest.running;
    txTest.running = Boolean(data.running);
    txTest.state = data.state || (txTest.running ? "preparing" : "idle");
    if (typeof data.seconds === "number" && data.seconds > 0) {
      txTest.seconds = data.seconds;
    }
    txTest.remaining = typeof data.remaining === "number" ? Math.max(0, data.remaining) : 0;
    txTest.device = data.device || "";
    txTest.ptt = data.ptt || "";

    if (txTest.running) {
      txTest.finishedMsg = "";
      if (data.error) txTest.error = data.error;
    } else {
      txTest.stopping = false;
      stopTxTestPolling();
      if (wasRunning) {
        if (data.error) {
          txTest.error = data.error;
          txTest.finishedMsg = "";
        } else {
          txTest.error = "";
          txTest.finishedMsg = t("audio.txtest.finished");
        }
      } else if (data.error && !txTest.error) {
        txTest.error = data.error;
      }
    }
    syncActiveTxTest();
  }

  async function pollTxTest() {
    if (destroyed || txTest.pollInFlight) return;
    txTest.pollInFlight = true;
    const r = await api("/api/audio/txtest");
    txTest.pollInFlight = false;
    if (destroyed) return;
    if (r.ok && r.data) {
      applyTxTestData(r.data);
    }
  }

  function startTxTestPolling() {
    if (!txTest.pollTimer) {
      txTest.pollTimer = setInterval(pollTxTest, TXTEST_POLL_MS);
    }
    pollTxTest();
  }

  async function startTxTest(deviceId, seconds) {
    if (txTest.starting || txTest.running) return;
    txTest.starting = true;
    txTest.error = "";
    txTest.finishedMsg = "";
    syncActiveTxTest();

    const r = await api("/api/audio/txtest/start", {
      device: deviceId,
      seconds,
    });
    txTest.starting = false;
    if (destroyed) return;

    if (r.ok && r.data && r.data.ok) {
      txTest.running = true;
      txTest.stopping = false;
      txTest.state = "preparing";
      txTest.seconds = typeof r.data.seconds === "number" ? r.data.seconds : seconds;
      txTest.remaining = txTest.seconds;
      txTest.device = deviceId;
      startTxTestPolling();
      syncActiveTxTest();
      return;
    }

    if (r.status === 409 && r.data && r.data.blocked) {
      txTest.error = t("audio.txtest.error.blocked");
    } else if (r.status === 409 && r.data && r.data.error === "busy") {
      txTest.error = t("audio.txtest.error.busy");
      startTxTestPolling();
    } else {
      txTest.error = (r.data && r.data.error) ? r.data.error : t("audio.txtest.error.start");
    }
    syncActiveTxTest();
  }

  async function stopTxTest() {
    if (!txTest.running || txTest.stopping) return;
    txTest.stopping = true;
    syncActiveTxTest();

    const r = await api("/api/audio/txtest/stop", {});
    if (destroyed) return;
    if (!r.ok) {
      txTest.stopping = false;
      txTest.error = (r.data && r.data.error) ? r.data.error : t("audio.txtest.error.stop");
      syncActiveTxTest();
      return;
    }
    startTxTestPolling();
  }

  function stopTxTestKeepalive() {
    if (!txTest.running && !txTest.starting) return;
    txTest.running = false;
    txTest.starting = false;
    try {
      const headers = { "Content-Type": "application/json" };
      if (state.csrf) headers["X-CSRF-Token"] = state.csrf;
      fetch("/api/audio/txtest/stop", {
        method: "POST",
        credentials: "same-origin",
        headers,
        body: "{}",
        keepalive: true,
      }).catch(() => {});
    } catch (e) { /* best effort beim Verlassen der Seite */ }
  }

  window.addEventListener("pagehide", stopTxTestKeepalive);

  function getSliderState(groupKey, which) {
    const k = `${groupKey}:${which}`;
    let st = sliderStates.get(k);
    if (!st) {
      st = {
        dragging: false,
        inFlight: false,
        timer: null,
        committed: 0,
        pendingValue: null,
        queued: false,
        lastSent: null,
      };
      sliderStates.set(k, st);
    }
    return st;
  }

  function showError(errEl, msg) {
    if (!errEl) return;
    errEl.textContent = msg || "";
    errEl.hidden = !msg;
  }

  async function commitVolume(group, which, slider, pctEl, errEl) {
    const st = getSliderState(group.key, which);
    if (st.timer) {
      clearTimeout(st.timer);
      st.timer = null;
    }
    // Nie zwei Anfragen gleichzeitig: laeuft eine, danach mit dem neuesten Wert wiederholen
    if (st.inFlight) {
      st.queued = true;
      return;
    }
    const targetVal = clamp(Math.round(Number(slider.value) || 0), 0, 100);
    if (st.lastSent === targetVal && st.pendingValue === null) return;
    const prevVal = st.committed;
    st.pendingValue = null;
    st.lastSent = targetVal;
    st.inFlight = true;

    const r = await api("/api/audio/volume", {
      id: group.primary.id,
      which,
      percent: targetVal,
    });
    st.inFlight = false;
    if (destroyed) return;
    if (st.queued) {
      st.queued = false;
      commitVolume(group, which, slider, pctEl, errEl);
      return;
    }

    if (r.ok && r.data && r.data.ok) {
      const finalVal = typeof r.data.percent === "number"
        ? clamp(Math.round(r.data.percent), 0, 100)
        : targetVal;
      st.committed = finalVal;
      if (!st.dragging && st.pendingValue === null && st.timer === null) {
        slider.value = String(finalVal);
        slider.setAttribute("aria-valuenow", String(finalVal));
        pctEl.textContent = `${finalVal}%`;
      }
      showError(errEl, "");
    } else {
      st.lastSent = null;
      if (!st.dragging && st.pendingValue === null && st.timer === null) {
        slider.value = String(prevVal);
        slider.setAttribute("aria-valuenow", String(prevVal));
        pctEl.textContent = `${prevVal}%`;
      }
      const msg = (r.data && r.data.error) ? r.data.error : t("audio.error.volume");
      showError(errEl, msg);
    }
  }

  function buildSliderRow(group, which, labelKey, ariaKey, errEl) {
    const ctrl = (group.controls && group.controls[which]) || {};
    const st = getSliderState(group.key, which);
    const id = `audio-${which}-${Math.random().toString(36).slice(2, 8)}`;

    const pctEl = el("span", { class: "audio-pct mono", text: "–" });
    const muteBadge = el("span", {
      class: "badge badge-warn",
      text: t("audio.muted"),
      hidden: true,
    });
    const slider = el("input", {
      id,
      type: "range",
      min: "0",
      max: "100",
      step: "1",
      class: "audio-slider",
      "aria-label": t(ariaKey, { device: group.title }),
      "aria-valuemin": "0",
      "aria-valuemax": "100",
    });
    const unavailHint = el("p", {
      class: "hint",
      text: t("audio.unavailable"),
      hidden: true,
    });

    const endDrag = () => { st.dragging = false; };
    slider.addEventListener("pointerdown", () => { st.dragging = true; });
    slider.addEventListener("touchstart", () => { st.dragging = true; }, { passive: true });
    slider.addEventListener("pointerup", endDrag);
    slider.addEventListener("pointercancel", endDrag);
    slider.addEventListener("touchend", endDrag);
    slider.addEventListener("blur", endDrag);

    slider.addEventListener("input", () => {
      const val = clamp(Math.round(Number(slider.value) || 0), 0, 100);
      pctEl.textContent = `${val}%`;
      slider.setAttribute("aria-valuenow", String(val));
      st.pendingValue = val;
      if (st.timer) clearTimeout(st.timer);
      st.timer = setTimeout(() => {
        st.timer = null;
        commitVolume(group, which, slider, pctEl, errEl);
      }, DEBOUNCE_MS);
    });

    slider.addEventListener("change", () => {
      st.dragging = false;
      if (st.timer) {
        clearTimeout(st.timer);
        st.timer = null;
      }
      commitVolume(group, which, slider, pctEl, errEl);
    });

    const row = el("div", { class: "audio-ctrl-row" },
      el("div", { class: "audio-ctrl-head" },
        el("label", { for: id, class: "audio-ctrl-label", text: t(labelKey) }),
        el("div", { class: "audio-ctrl-meta" }, muteBadge, pctEl)),
      slider,
      unavailHint);

    const sync = (nextGroup) => {
      const c = (nextGroup.controls && nextGroup.controls[which]) || {};
      const available = c.available !== false && typeof c.percent === "number";
      row.classList.toggle("is-disabled", !available);
      slider.disabled = !available;
      unavailHint.hidden = available;
      muteBadge.hidden = !(available && c.muted === true);
      slider.setAttribute("aria-label", t(ariaKey, { device: nextGroup.title }));

      if (!available) {
        pctEl.textContent = "–";
        slider.removeAttribute("aria-valuenow");
        return;
      }
      const val = clamp(Math.round(c.percent), 0, 100);
      if (!st.dragging && !st.inFlight && st.timer === null && st.pendingValue === null) {
        st.committed = val;
        st.lastSent = null;
        slider.value = String(val);
        slider.setAttribute("aria-valuenow", String(val));
        pctEl.textContent = `${val}%`;
      }
    };

    sync(group);
    return { row, sync };
  }

  function buildAgcRow(group, errEl) {
    const id = `audio-agc-${Math.random().toString(36).slice(2, 8)}`;
    const cb = el("input", { id, type: "checkbox" });
    const label = el("label", { for: id, class: "audio-agc-label" },
      cb,
      el("span", { text: t("audio.agc.label") }));
    const row = el("div", { class: "audio-agc-row" },
      label,
      el("p", { class: "hint", text: t("audio.agc.hint") }));

    cb.addEventListener("change", async () => {
      const nextVal = cb.checked;
      agcInFlight.add(group.key);
      cb.disabled = true;
      const r = await api("/api/audio/agc", { id: group.primary.id, enabled: nextVal });
      agcInFlight.delete(group.key);
      if (destroyed) return;
      cb.disabled = false;
      if (r.ok && r.data && r.data.ok) {
        showError(errEl, "");
      } else {
        cb.checked = !nextVal;
        const msg = (r.data && r.data.error) ? r.data.error : t("audio.error.agc");
        showError(errEl, msg);
      }
    });

    const sync = (nextGroup) => {
      const agc = nextGroup.controls && nextGroup.controls.agc;
      if (!agc || !agc.available) {
        row.hidden = true;
        return;
      }
      row.hidden = false;
      if (!agcInFlight.has(nextGroup.key)) {
        cb.checked = Boolean(agc.enabled);
      }
    };

    sync(group);
    return { row, sync };
  }

  function buildLevelBlock(group) {
    const fill = el("div", { class: "audio-meter-fill" });
    const medianMarker = el("div", { class: "audio-meter-median", "aria-hidden": "true", hidden: true });
    const track = el("div", { class: "audio-meter-track", "aria-hidden": "true" },
      el("div", { class: "audio-meter-zones" },
        el("span", { class: "audio-zone audio-zone-low" }),
        el("span", { class: "audio-zone audio-zone-ok" }),
        el("span", { class: "audio-zone audio-zone-high" }),
        el("span", { class: "audio-zone audio-zone-clip" })),
      fill,
      medianMarker);

    const statusBadge = el("span", { class: "badge badge-neutral" });
    const meterRow = el("div", { class: "audio-meter-row" }, track, statusBadge);
    const statsLine = el("p", { class: "hint audio-level-stats", hidden: true });
    const unavailLine = el("p", { class: "hint", hidden: true });

    const block = el("div", { class: "audio-level-block" },
      el("div", { class: "audio-level-title", text: t("audio.level.title") }),
      meterRow,
      statsLine,
      unavailLine);

    const sync = (nextGroup) => {
      const lvl = nextGroup.level;
      if (!lvl || !lvl.available) {
        meterRow.hidden = true;
        statsLine.hidden = true;
        unavailLine.hidden = false;
        unavailLine.textContent = (lvl && lvl.note) ? lvl.note : t("audio.level.unavailable");
        return;
      }
      meterRow.hidden = false;
      unavailLine.hidden = true;

      const status = lvl.status || "none";
      const count = Number(lvl.count) || 0;
      const hasPackets = count > 0 && status !== "none";

      statusBadge.className = levelBadgeClass(status);
      statusBadge.textContent = levelStatusText(status);

      const lastVal = hasPackets && typeof lvl.last === "number" ? clamp(lvl.last, 0, LEVEL_MAX) : 0;
      fill.className = levelFillClass(hasPackets ? status : "none");
      fill.style.width = `${(lastVal / LEVEL_MAX) * 100}%`;

      if (hasPackets && typeof lvl.median === "number") {
        const medVal = clamp(lvl.median, 0, LEVEL_MAX);
        medianMarker.hidden = false;
        medianMarker.style.left = `${(medVal / LEVEL_MAX) * 100}%`;
        medianMarker.title = t("audio.level.median_title", { median: lvl.median });
      } else {
        medianMarker.hidden = true;
      }

      if (hasPackets) {
        statsLine.hidden = false;
        statsLine.textContent = t("audio.level.stats", {
          last: lvl.last ?? "–",
          median: lvl.median ?? "–",
          max: lvl.max ?? "–",
          age: lvl.age_s ?? "–",
        });
      } else {
        statsLine.hidden = true;
      }
    };

    sync(group);
    return { block, sync };
  }

  function buildTxTestBlock(group) {
    let currentGroup = group;
    let confirmOpen = false;
    let pendingSeconds = TXTEST_DEFAULT_S;

    const durId = `audio-txtest-dur-${Math.random().toString(36).slice(2, 8)}`;
    const durInput = el("input", {
      id: durId,
      type: "number",
      min: String(TXTEST_MIN_S),
      max: String(TXTEST_MAX_S),
      step: "1",
      value: String(TXTEST_DEFAULT_S),
      class: "audio-txtest-duration",
      "aria-label": t("audio.txtest.duration_aria"),
    });
    const durWrap = el("label", { for: durId, class: "audio-txtest-duration-wrap" },
      el("span", { text: t("audio.txtest.duration") }),
      durInput);

    const startBtn = el("button", {
      type: "button",
      class: "btn btn-small",
      text: t("audio.txtest.start"),
    });
    const stopBtn = el("button", {
      type: "button",
      class: "btn btn-small audio-txtest-stop",
      text: t("audio.txtest.stop"),
      hidden: true,
    });
    const ctrlRow = el("div", { class: "audio-txtest-controls" }, durWrap, startBtn, stopBtn);

    const confirmText = el("p", { class: "audio-txtest-status" });
    const confirmSendBtn = el("button", {
      type: "button",
      class: "btn btn-small btn-primary",
      text: t("audio.txtest.confirm_send"),
    });
    const confirmCancelBtn = el("button", {
      type: "button",
      class: "btn btn-small",
      text: t("audio.txtest.confirm_cancel"),
    });
    const confirmBox = el("div", { class: "audio-txtest-confirm", hidden: true },
      confirmText,
      el("div", { class: "audio-txtest-confirm-actions" }, confirmSendBtn, confirmCancelBtn));

    const barFill = el("div", { class: "audio-txtest-bar-fill" });
    const barTrack = el("div", {
      class: "audio-txtest-bar-track",
      role: "progressbar",
      "aria-valuemin": "0",
      "aria-valuemax": String(TXTEST_DEFAULT_S),
      "aria-valuenow": "0",
    }, barFill);
    const statusText = el("p", {
      class: "audio-txtest-status",
      role: "status",
      "aria-live": "polite",
    });
    const progressWrap = el("div", { class: "audio-txtest-progress", hidden: true }, barTrack, statusText);

    const resultStatus = el("p", {
      class: "hint audio-txtest-status",
      role: "status",
      "aria-live": "polite",
      hidden: true,
    });
    const busyOtherHint = el("p", {
      class: "hint",
      text: t("audio.txtest.busy_other"),
      hidden: true,
    });
    const errLine = el("p", {
      class: "msg msg-warn",
      role: "alert",
      hidden: true,
    });

    const controlsWrap = el("div", { class: "stack", hidden: true },
      el("p", { class: "hint", text: t("audio.txtest.desc") }),
      el("p", { class: "hint", text: t("audio.txtest.modem_hint") }),
      ctrlRow,
      confirmBox,
      progressWrap,
      busyOtherHint,
      resultStatus,
      errLine);

    const unavailHint = el("p", { class: "hint", hidden: true });

    const block = el("div", { class: "audio-txtest-block" },
      el("div", { class: "audio-txtest-title", text: t("audio.txtest.title") }),
      unavailHint,
      controlsWrap);

    function readClampedDuration() {
      const raw = Math.round(Number(durInput.value) || TXTEST_DEFAULT_S);
      const sec = clamp(raw, TXTEST_MIN_S, TXTEST_MAX_S);
      durInput.value = String(sec);
      return sec;
    }

    startBtn.addEventListener("click", () => {
      if (txTest.running || txTest.starting) return;
      pendingSeconds = readClampedDuration();
      confirmOpen = true;
      confirmText.textContent = t("audio.txtest.confirm_text", { seconds: pendingSeconds });
      sync(currentGroup);
      confirmSendBtn.focus();
    });

    confirmCancelBtn.addEventListener("click", () => {
      confirmOpen = false;
      sync(currentGroup);
      startBtn.focus();
    });

    confirmSendBtn.addEventListener("click", () => {
      confirmOpen = false;
      const devId = currentGroup.txTestDeviceId || currentGroup.primary.id;
      startTxTest(devId, pendingSeconds);
    });

    stopBtn.addEventListener("click", () => {
      stopTxTest();
    });

    function formatRunningState() {
      if (txTest.state === "stopping" || txTest.stopping) {
        return t("audio.txtest.state.stopping");
      }
      if (txTest.state === "sending") {
        const rem = Math.max(0, Math.ceil(txTest.remaining));
        return t("audio.txtest.state.sending", { remaining: rem });
      }
      return t("audio.txtest.state.preparing");
    }

    function sync(nextGroup) {
      if (nextGroup) currentGroup = nextGroup;
      const info = currentGroup.txtest;
      const available = Boolean(info && info.available);
      if (!available) {
        unavailHint.hidden = false;
        unavailHint.textContent = (info && info.reason) ? info.reason : t("audio.txtest.unavailable");
        controlsWrap.hidden = true;
        confirmOpen = false;
        confirmBox.hidden = true;
        return;
      }

      unavailHint.hidden = true;
      controlsWrap.hidden = false;

      const active = txTest.running;
      const busy = active || txTest.starting;
      if (busy) confirmOpen = false;

      confirmBox.hidden = !confirmOpen;
      startBtn.disabled = busy || confirmOpen;
      durInput.disabled = busy || confirmOpen;

      stopBtn.hidden = !active;
      stopBtn.disabled = !active || txTest.stopping || txTest.state === "stopping";

      if (active) {
        const isThisDevice = currentGroup.devices.some((d) => d.id === txTest.device);
        const total = Math.max(1, Number(txTest.seconds) || TXTEST_DEFAULT_S);
        const rem = clamp(Number(txTest.remaining) || 0, 0, total);
        const elapsed = clamp(total - rem, 0, total);
        const pct = clamp((elapsed / total) * 100, 0, 100);

        progressWrap.hidden = false;
        barTrack.setAttribute("aria-valuemax", String(total));
        barTrack.setAttribute("aria-valuenow", String(Math.round(elapsed)));
        barFill.style.width = `${pct}%`;
        statusText.textContent = formatRunningState();
        busyOtherHint.hidden = isThisDevice || !txTest.device;
        resultStatus.hidden = true;
      } else {
        progressWrap.hidden = true;
        busyOtherHint.hidden = true;
        if (txTest.finishedMsg) {
          resultStatus.hidden = false;
          resultStatus.textContent = txTest.finishedMsg;
        } else {
          resultStatus.hidden = true;
        }
      }

      showError(errLine, txTest.error);
    }

    sync(group);
    return { block, sync };
  }

  function buildCard(group) {
    const titleEl = el("h3", { class: "audio-device-title", text: group.title });
    const errEl = el("p", { class: "msg msg-warn", role: "alert", hidden: true });
    const body = el("div", { class: "stack audio-device-body" });

    if (group.error) {
      showError(errEl, group.error);
      const wrap = el("div", { class: "audio-device" }, titleEl, errEl);
      return {
        key: group.key,
        hasError: true,
        wrap,
        sync(nextGroup) {
          titleEl.textContent = nextGroup.title;
          showError(errEl, nextGroup.error);
        },
      };
    }

    const rxCtrl = buildSliderRow(group, "rx", "audio.rx.label", "audio.rx.aria", errEl);
    const txCtrl = buildSliderRow(group, "tx", "audio.tx.label", "audio.tx.aria", errEl);
    const txTestCtrl = buildTxTestBlock(group);
    const agcCtrl = buildAgcRow(group, errEl);
    const levelCtrl = buildLevelBlock(group);

    const txNote = el("p", { class: "hint", text: t("audio.tx.note") });
    const liveHint = el("p", { class: "hint audio-live-hint", text: t("audio.live_hint") });

    body.append(rxCtrl.row, txCtrl.row, txTestCtrl.block, agcCtrl.row, levelCtrl.block, txNote, liveHint);
    const wrap = el("div", { class: "audio-device" }, titleEl, errEl, body);

    return {
      key: group.key,
      hasError: false,
      wrap,
      sync(nextGroup) {
        titleEl.textContent = nextGroup.title;
        rxCtrl.sync(nextGroup);
        txCtrl.sync(nextGroup);
        txTestCtrl.sync(nextGroup);
        agcCtrl.sync(nextGroup);
        levelCtrl.sync(nextGroup);
      },
      syncTxTest() {
        txTestCtrl.sync();
      },
    };
  }

  function renderTabs(groups) {
    if (groups.length <= 1) {
      if (tabBar) {
        tabBar.remove();
        tabBar = null;
        tabButtons.clear();
      }
      return;
    }
    const keys = groups.map((g) => g.key);
    const sameTabs = tabBar && tabButtons.size === keys.length && keys.every((k) => tabButtons.has(k));
    if (!sameTabs) {
      tabButtons.clear();
      const btns = groups.map((g) => {
        const btn = el("button", {
          type: "button",
          class: "tab",
          role: "tab",
          "aria-selected": String(g.key === selectedKey),
          text: t("audio.soundcard", { name: g.baseLabel }),
          onclick: () => {
            if (selectedKey === g.key) return;
            selectedKey = g.key;
            renderGroups(lastGroups);
          },
        });
        tabButtons.set(g.key, btn);
        return btn;
      });
      if (tabBar) tabBar.remove();
      tabBar = el("div", {
        class: "tabs audio-tabs",
        role: "tablist",
        "aria-label": t("audio.soundcards.aria"),
      }, ...btns);
      root.insertBefore(tabBar, cardView ? cardView.wrap : null);
    } else {
      for (const g of groups) {
        const btn = tabButtons.get(g.key);
        if (!btn) continue;
        btn.setAttribute("aria-selected", String(g.key === selectedKey));
        btn.textContent = t("audio.soundcard", { name: g.baseLabel });
      }
    }
  }

  function renderGroups(groups) {
    lastGroups = groups;
    if (!groups.length) {
      root.hidden = true;
      return;
    }
    root.hidden = false;

    if (!groups.some((g) => g.key === selectedKey)) {
      selectedKey = groups[0].key;
    }
    const active = groups.find((g) => g.key === selectedKey) || groups[0];

    if (!root.firstElementChild) {
      root.append(el("div", { class: "card-head" },
        el("h2", {}, icon("volume"), t("audio.title"))));
    }

    renderTabs(groups);

    const nextHasError = Boolean(active.error);
    if (cardView && cardView.key === active.key && cardView.hasError === nextHasError) {
      cardView.sync(active);
    } else {
      if (cardView) cardView.wrap.remove();
      cardView = buildCard(active);
      root.append(cardView.wrap);
    }
  }

  async function poll() {
    if (destroyed) return;
    if (root.isConnected) everConnected = true;
    else if (everConnected) {
      destroy();
      return;
    }
    if (document.hidden) return;
    const r = await api("/api/audio");
    if (destroyed) return;
    if (root.isConnected) everConnected = true;
    else if (everConnected) {
      destroy();
      return;
    }
    if (!r.ok || !r.data || !Array.isArray(r.data.devices)) {
      if (!lastGroups.length) root.hidden = true;
      return;
    }
    const groups = groupDevices(r.data.devices);
    renderGroups(groups);
    if (!txTest.initialChecked && groups.some((g) => g.txtest && g.txtest.available)) {
      txTest.initialChecked = true;
      pollTxTest().then(() => {
        if (!destroyed && txTest.running) startTxTestPolling();
      });
    }
  }

  function destroy() {
    if (destroyed) return;
    destroyed = true;
    window.removeEventListener("pagehide", stopTxTestKeepalive);
    stopTxTestPolling();
    stopTxTestKeepalive();
    if (timer) {
      clearInterval(timer);
      timer = null;
    }
    for (const st of sliderStates.values()) {
      if (st.timer) {
        clearTimeout(st.timer);
        st.timer = null;
      }
    }
  }

  timer = setInterval(poll, POLL_MS);
  poll();

  root.destroy = destroy;
  return root;
}

export function mountAudioPanel(container) {
  const panel = audioPanel();
  if (container) container.append(panel);
  return panel;
}
