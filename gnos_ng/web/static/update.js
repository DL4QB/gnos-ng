// Selbst-Update: Unterseite #update und globales Neustart-Overlay.
// Regel: Daten von aussen nur als Text einsetzen (textContent), nie als HTML.

import { state, t, el, icon, api, dateTime, toast } from "./core.js";

const BUSY_STATES = new Set(["checking", "downloading", "preparing", "waiting", "restarting"]);
const STEP_ICONS = { pending: "\u25cb", running: "\u21bb", ok: "\u2713", failed: "\u2715", skipped: "\u2013" };
const PING_INTERVAL_MS = 2000;
const PING_TIMEOUT_MS = 5 * 60 * 1000;
const ACK_KEY = "gnos-upd-ack";

function formatMb(bytes) {
  const n = Number(bytes) || 0;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

function keycapCombo() {
  return el("span", { class: "upd-kbd-combo" },
    el("kbd", { class: "upd-kbd", text: t("upd.key.ctrl") }),
    el("span", { class: "upd-kbd-plus", text: "+" }),
    el("kbd", { class: "upd-kbd", text: "F5" }));
}

// Bekannte Detailtexte des Servers uebersetzen (z. B. "retry 2/5")
function stepDetail(detail) {
  const m = /^retry (\d+)\/(\d+)$/.exec(String(detail || ""));
  if (m) return t("upd.step.retry", { n: m[1], max: m[2] });
  return detail;
}

function stepLabel(id) {
  const key = `upd.step.${id}`;
  const val = t(key);
  return val === key ? id : val;
}

function blockerLabel(kind) {
  const key = `upd.blocker.${kind}`;
  const val = t(key);
  return val === key ? kind : val;
}

function stateLabel(st) {
  const key = `upd.state.${st}`;
  const val = t(key);
  return val === key ? st : val;
}

function renderChangelog(text) {
  const box = el("div", { class: "upd-changelog" });
  const lines = String(text || "").split(/\r?\n/);
  let list = null;
  const flushList = () => {
    if (list) {
      box.append(list);
      list = null;
    }
  };
  for (const raw of lines) {
    const line = raw.trim();
    if (!line) {
      flushList();
      continue;
    }
    if (line.startsWith("- ") || line.startsWith("* ")) {
      if (!list) list = el("ul", { class: "upd-changelog-list" });
      list.append(el("li", { text: line.slice(2).trim() }));
    } else if (line.startsWith("## ") || line.startsWith("# ")) {
      flushList();
      box.append(el("h3", { class: "upd-changelog-head", text: line.replace(/^#+\s*/, "") }));
    } else {
      flushList();
      box.append(el("p", { text: line }));
    }
  }
  flushList();
  return box;
}

// -- Globales Neustart-Overlay ------------------------------------------------
const restartCtrl = {
  active: false,
  timer: null,
  startedAt: 0,
  sawOutage: false,
  fromVersion: "",
  overlay: null,
  statusNode: null,
  reloadBtn: null,
};

function ensureOverlay() {
  if (restartCtrl.overlay) return restartCtrl.overlay;
  const statusNode = el("p", { class: "upd-restart-msg muted", text: t("upd.restart.wait") });
  const reloadBtn = el("button", {
    type: "button",
    class: "btn btn-primary upd-restart-reload",
    hidden: true,
    text: t("upd.reload_btn"),
    onclick: () => location.reload(),
  });
  const node = el("div", {
    id: "restart-overlay",
    class: "upd-restart-overlay",
    role: "alertdialog",
    "aria-modal": "true",
    "aria-labelledby": "upd-restart-title",
  },
    el("div", { class: "card upd-restart-card" },
      el("div", { class: "upd-spinner", "aria-hidden": "true" }),
      el("h2", { id: "upd-restart-title", text: t("upd.restart.title") }),
      statusNode,
      reloadBtn));
  restartCtrl.overlay = node;
  restartCtrl.statusNode = statusNode;
  restartCtrl.reloadBtn = reloadBtn;
  document.body.append(node);
  return node;
}

async function pollPing() {
  if (!restartCtrl.active) return;
  if (Date.now() - restartCtrl.startedAt >= PING_TIMEOUT_MS) {
    if (restartCtrl.statusNode) {
      restartCtrl.statusNode.textContent = t("upd.restart.timeout");
      restartCtrl.statusNode.classList.add("upd-restart-timeout");
    }
    if (restartCtrl.reloadBtn) {
      restartCtrl.reloadBtn.hidden = false;
      restartCtrl.reloadBtn.focus();
    }
    return;
  }
  try {
    const res = await fetch("/api/ping", { cache: "no-store" });
    if (!res.ok) {
      restartCtrl.sawOutage = true;
    } else {
      const data = await res.json().catch(() => null);
      if (!data) {
        restartCtrl.sawOutage = true;
      } else {
        const verChanged = Boolean(data.version && restartCtrl.fromVersion
          && data.version !== restartCtrl.fromVersion);
        const recovered = restartCtrl.sawOutage && data.update !== "restarting";
        if (verChanged || recovered) {
          location.hash = "#update";
          location.reload();
          return;
        }
      }
    }
  } catch (e) {
    restartCtrl.sawOutage = true;
  }
  if (restartCtrl.active) {
    restartCtrl.timer = setTimeout(pollPing, PING_INTERVAL_MS);
  }
}

export function syncRestartOverlay(updState, currentVersion) {
  if (updState === "restarting") {
    closeUpdateNotice();
    if (restartCtrl.active) return;
    restartCtrl.active = true;
    restartCtrl.startedAt = Date.now();
    restartCtrl.sawOutage = false;
    restartCtrl.fromVersion = String(currentVersion || (state.status && state.status.version) || "");
    ensureOverlay();
    restartCtrl.timer = setTimeout(pollPing, PING_INTERVAL_MS);
    return;
  }
  if (restartCtrl.active) {
    restartCtrl.active = false;
    if (restartCtrl.timer) {
      clearTimeout(restartCtrl.timer);
      restartCtrl.timer = null;
    }
    if (restartCtrl.overlay) {
      restartCtrl.overlay.remove();
      restartCtrl.overlay = null;
      restartCtrl.statusNode = null;
      restartCtrl.reloadBtn = null;
    }
  }
}

// -- Modales Ergebnisfenster nach Neustart ------------------------------------
const noticeCtrl = {
  overlay: null,
  ackKey: "",
};

function readAck() {
  try { return localStorage.getItem(ACK_KEY) || ""; } catch (e) { return ""; }
}

function writeAck(key) {
  try { localStorage.setItem(ACK_KEY, key); } catch (e) { /* privat */ }
}

function closeUpdateNotice() {
  if (noticeCtrl.overlay) {
    noticeCtrl.overlay.remove();
    noticeCtrl.overlay = null;
  }
  noticeCtrl.ackKey = "";
}

export function syncUpdateNotice(statusUpdate, version) {
  if (!statusUpdate || !statusUpdate.result) {
    closeUpdateNotice();
    return;
  }
  // Waehrend des Neustarts kein Ergebnisfenster anzeigen
  if (restartCtrl.active || statusUpdate.state === "restarting"
      || document.getElementById("restart-overlay")) {
    closeUpdateNotice();
    return;
  }
  const shell = document.getElementById("shell");
  if (shell && shell.hidden) {
    closeUpdateNotice();
    return;
  }
  const r = statusUpdate.result;
  const ver = String(version || (state.status && state.status.version) || "");
  const isOk = r.ok === true && String(r.to || "") === ver && ver !== "";
  const isFail = r.ok === false && String(r.from || "") === ver && ver !== "";
  if (!isOk && !isFail) {
    closeUpdateNotice();
    return;
  }
  const ackKey = `${isOk ? "ok" : "fail"}:${r.from || ""}:${r.to || ""}:${r.time ?? ""}`;
  if (readAck() === ackKey) {
    closeUpdateNotice();
    return;
  }
  if (noticeCtrl.overlay && noticeCtrl.ackKey === ackKey) return;

  closeUpdateNotice();
  const reloadBtn = el("button", {
    type: "button",
    class: "btn btn-primary upd-notice-primary",
    text: t("upd.done.reload"),
    onclick: () => {
      writeAck(ackKey);
      location.reload();
    },
  });

  const cardChildren = [
    el("h2", {
      id: "upd-notice-title",
      class: "upd-notice-title",
      text: t(isOk ? "upd.done.title" : "upd.fail.title"),
    }),
    el("p", {
      class: "upd-notice-body",
      text: t(isOk ? "upd.done.body" : "upd.fail.body", { version: ver }),
    }),
  ];

  if (isOk) {
    cardChildren.push(
      el("p", { class: "upd-notice-step", text: t("upd.done.step") }),
      el("div", { class: "upd-notice-actions" }, reloadBtn),
      el("div", { class: "upd-notice-f5" },
        keycapCombo(),
        el("span", { text: t("upd.done.f5_hint") })),
      el("p", { class: "upd-notice-login muted", text: t("upd.done.login_hint") })
    );
  } else {
    const detailsBtn = el("button", {
      type: "button",
      class: "btn upd-notice-secondary",
      text: t("upd.fail.details"),
      onclick: () => {
        writeAck(ackKey);
        closeUpdateNotice();
        location.hash = "#update";
      },
    });
    cardChildren.push(
      el("div", { class: "upd-notice-actions" }, reloadBtn, detailsBtn)
    );
  }

  const overlay = el("div", {
    id: "update-notice-overlay",
    class: `upd-notice-overlay ${isOk ? "upd-notice-ok" : "upd-notice-fail"}`,
    role: "alertdialog",
    "aria-modal": "true",
    "aria-labelledby": "upd-notice-title",
  },
    el("div", { class: "card upd-notice-card" }, ...cardChildren));

  noticeCtrl.overlay = overlay;
  noticeCtrl.ackKey = ackKey;
  document.body.append(overlay);
  reloadBtn.focus();
}

// -- Update-Seite -------------------------------------------------------------
export function updatePage(root) {
  let destroyed = false;
  let data = null;
  let busyAction = false;
  let forceChecked = false;

  async function postAction(endpoint, body = {}) {
    if (busyAction) return;
    busyAction = true;
    renderPage();
    const res = await api(endpoint, body);
    busyAction = false;
    if (destroyed) return;
    if (res.ok && res.data) {
      data = res.data;
      syncRestartOverlay(data.state, data.current);
      renderPage();
      return;
    }
    const msg = (res.data && res.data.error) || t("upd.action.err");
    toast(msg, "err");
    await load();
  }

  function openConfirmDialog(d) {
    const dlg = document.getElementById("form-dialog");
    if (!dlg || !dlg.showModal) {
      postAction("/api/update/prepare");
      return;
    }
    const availVer = (d.available && d.available.version) || "";
    const close = () => { if (dlg.open) dlg.close(); };
    dlg.replaceChildren(
      el("h2", { text: t("upd.confirm.title") }),
      el("p", { class: "muted", text: t("upd.confirm.intro") }),
      el("dl", { class: "upd-meta" },
        el("dt", { text: t("upd.confirm.version") }),
        el("dd", { class: "mono", text: `${d.current || "-"} \u2192 ${availVer || "-"}` }),
        el("dt", { text: t("upd.confirm.dir") }),
        el("dd", { class: "mono", text: d.new_dir || "-" }),
        el("dt", { text: t("upd.confirm.backup") }),
        el("dd", { text: t("upd.confirm.backup_val") }),
        el("dt", { text: t("upd.confirm.restart") }),
        el("dd", { text: t("upd.confirm.restart_val") })),
      el("div", { class: "dialog-actions" },
        el("button", { type: "button", class: "btn", text: t("common.cancel"), onclick: close }),
        el("button", {
          type: "button",
          class: "btn btn-primary",
          text: t("upd.confirm.start"),
          onclick: () => {
            close();
            postAction("/api/update/prepare");
          },
        })));
    dlg.showModal();
  }

  // Bekannte englische Meldungen uebersetzen; Original als Tooltip (title) behalten
  const REASON_RULES = [
    [/^new version exited during start/, "upd.reason.exited"],
    [/^new version did not confirm a healthy start in time/, "upd.reason.timeout"],
    [/^new version failed to start (\d+) times/, "upd.reason.crashloop", (m) => ({ n: m[1] || "" })],
    [/^settings migration failed/, "upd.reason.migrate"],
  ];

  const UNSUPPORTED_RULES = [
    [/^disabled$/, "upd.unsupported.disabled"],
    [/^update disabled by environment \(GNOS_UPDATE_DISABLE\)$/, "upd.unsupported.env"],
    [/^development checkout \(git\) - no self-update$/, "upd.unsupported.git"],
    [/^no write access to (.+)$/, "upd.unsupported.nowrite", (m) => ({ path: m[1] || "" })],
    [/^only the portable Windows package can update itself$/, "upd.unsupported.win_portable"],
  ];

  function translateKnown(raw, rules) {
    const text = String(raw || "");
    for (const [re, key, vars] of rules) {
      const m = re.exec(text);
      if (m) {
        const translated = t(key, vars ? vars(m) : {});
        if (translated !== key) return { text: translated, title: text };
      }
    }
    return { text, title: null };
  }

  function buildNotices(d) {
    const out = [];
    if (d.supported === false) {
      const info = d.reason
        ? translateKnown(d.reason, UNSUPPORTED_RULES)
        : { text: t("upd.unsupported.default"), title: null };
      out.push(el("section", { class: "card upd-notice upd-notice-warn" },
        el("div", { class: "card-head" }, el("h2", { text: t("upd.unsupported.title") })),
        el("p", { text: info.text, title: info.title })));
    }
    if (d.enabled === false) {
      out.push(el("section", { class: "card upd-notice upd-notice-info" },
        el("div", { class: "card-head" }, el("h2", { text: t("upd.disabled.title") })),
        el("p", { text: t("upd.disabled.body") })));
    }
    return out;
  }

  function buildResultCard(d) {
    const r = d.result;
    if (!r) return null;
    if (r.ok) {
      return el("section", { class: "card upd-result upd-result-ok", role: "status" },
        el("div", { class: "card-head" },
          el("h2", { text: t("upd.result.ok_title", { version: r.to || d.current }) })),
        el("div", { class: "upd-f5-inline" },
          keycapCombo(),
          el("span", { text: t("upd.prepared.f5") }),
          el("button", {
            type: "button",
            class: "btn btn-small",
            text: t("upd.reload_btn"),
            onclick: () => location.reload(),
          })),
        el("div", { class: "upd-actions" },
          el("button", {
            type: "button",
            class: "btn",
            disabled: busyAction,
            text: t("upd.dismiss"),
            onclick: () => postAction("/api/update/dismiss"),
          })));
    }
    const errInfo = r.error ? translateKnown(r.error, REASON_RULES) : null;
    return el("section", { class: "card upd-result upd-result-err", role: "alert" },
      el("div", { class: "card-head" },
        el("h2", { text: t("upd.result.err_title", { version: r.from || d.current }) })),
      errInfo ? el("p", { class: "upd-err-text", text: errInfo.text, title: errInfo.title }) : null,
      r.report ? el("p", { class: "muted", text: t("upd.report.hint") }) : null,
      el("div", { class: "upd-actions" },
        r.report ? el("a", {
          class: "btn btn-primary",
          href: "/api/update/report",
          download: "",
        }, icon("download"), el("span", { text: t("upd.report.download") })) : null,
        el("button", {
          type: "button",
          class: "btn",
          disabled: busyAction,
          text: t("upd.dismiss"),
          onclick: () => postAction("/api/update/dismiss"),
        })));
  }

  function buildPreparedCard() {
    const forceBox = el("input", {
      type: "checkbox",
      checked: forceChecked,
      onchange: (ev) => { forceChecked = ev.target.checked; },
    });
    const restartBtn = el("button", {
      type: "button",
      class: "btn btn-primary",
      disabled: true,
      text: t("upd.prepared.restart"),
      onclick: () => postAction("/api/update/restart", { force: forceChecked }),
    });
    const card = el("section", { class: "card upd-prepared", role: "alert" },
      el("div", { class: "upd-prepared-kicker", text: t("upd.prepared.title") }),
      el("div", { class: "upd-prepared-keys" }, keycapCombo()),
      el("p", { class: "upd-prepared-text", text: t("upd.prepared.f5") }),
      el("label", { class: "upd-check-row" },
        forceBox,
        el("span", { text: t("upd.prepared.force") })),
      el("div", { class: "upd-actions" }, restartBtn));
    // Knopf erst aktivieren, nachdem der Hinweisblock angezeigt wurde
    requestAnimationFrame(() => {
      if (!destroyed && !busyAction) restartBtn.disabled = false;
    });
    return card;
  }

  function buildWaitingCard(d) {
    const blockers = Array.isArray(d.blockers) ? d.blockers : [];
    const hasNonTx = blockers.some((b) => b && b.kind !== "tx");
    return el("section", { class: "card upd-waiting" },
      el("div", { class: "card-head" }, el("h2", { text: t("upd.waiting.title") })),
      blockers.length
        ? el("ul", { class: "upd-blocker-list" }, blockers.map((b) =>
            el("li", {},
              el("strong", { text: blockerLabel(b.kind) }),
              b.detail ? el("span", { class: "mono muted", text: ` (${b.detail})` }) : null)))
        : el("p", { class: "muted", text: t("upd.waiting.empty") }),
      el("div", { class: "upd-actions" },
        el("button", {
          type: "button",
          class: "btn",
          disabled: busyAction,
          text: t("upd.cancel"),
          onclick: () => postAction("/api/update/cancel"),
        }),
        hasNonTx ? el("button", {
          type: "button",
          class: "btn btn-danger",
          disabled: busyAction,
          text: t("upd.waiting.force"),
          onclick: () => postAction("/api/update/restart", { force: true }),
        }) : null),
      hasNonTx ? el("p", { class: "muted upd-waiting-hint", text: t("upd.waiting.force_hint") }) : null);
  }

  function buildHeadCard(d) {
    const availVer = d.available && d.available.version ? d.available.version : t("upd.up_to_date");
    const busy = BUSY_STATES.has(d.state) || busyAction;
    // Bei supported=false deaktivieren, ausser es ist nur die Automatik aus ("disabled")
    const checkDisabled = busy || (d.supported === false && d.reason !== "disabled");
    const canCancel = d.state === "downloading" || d.state === "preparing";
    const badgeCls = d.state === "failed" || d.state === "error"
      ? "badge-err"
      : d.state === "ready" || d.state === "prepared"
        ? "badge-ok"
        : "badge-neutral";
    return el("section", { class: "card upd-head-card" },
      el("div", { class: "card-head" },
        el("h2", {}, icon("download"), t("upd.head.title")),
        el("span", { class: `badge ${badgeCls}`, text: stateLabel(d.state || "idle") })),
      el("dl", { class: "upd-meta" },
        el("dt", { text: t("upd.head.current") }),
        el("dd", { class: "mono", text: d.current || "-" }),
        el("dt", { text: t("upd.head.available") }),
        el("dd", { class: "mono", text: availVer }),
        el("dt", { text: t("upd.head.last_check") }),
        el("dd", { text: d.last_check ? dateTime(d.last_check) : t("upd.never") }),
        el("dt", { text: t("upd.head.next_check") }),
        el("dd", { text: d.next_check ? dateTime(d.next_check) : "-" })),
      d.check_error ? el("p", { class: "msg msg-err", text: d.check_error }) : null,
      el("div", { class: "upd-actions" },
        el("button", {
          type: "button",
          class: "btn",
          disabled: checkDisabled,
          text: t("upd.check_now"),
          onclick: () => postAction("/api/update/check"),
        }),
        d.state === "ready" ? el("button", {
          type: "button",
          class: "btn btn-primary",
          disabled: busyAction || d.supported === false,
          text: t("upd.install"),
          onclick: () => openConfirmDialog(d),
        }) : null,
        canCancel ? el("button", {
          type: "button",
          class: "btn",
          disabled: busyAction,
          text: t("upd.cancel"),
          onclick: () => postAction("/api/update/cancel"),
        }) : null));
  }

  function buildDownloadCard(d) {
    const dl = d.download;
    if (!dl && d.state !== "downloading") return null;
    const done = Number(dl && dl.done) || 0;
    const total = Number(dl && dl.total) || 0;
    const pct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0;
    return el("section", { class: "card" },
      el("div", { class: "card-head" },
        el("h2", { text: t("upd.download.title") }),
        el("span", { class: "muted mono", text: total > 0 ? `${pct}%` : stateLabel(d.state) })),
      el("progress", {
        class: "upd-progress",
        max: total > 0 ? total : 100,
        value: total > 0 ? done : 0,
      }),
      el("p", {
        class: "muted mono",
        text: total > 0 ? `${formatMb(done)} / ${formatMb(total)}` : formatMb(done),
      }));
  }

  function buildChangelogCard(d) {
    const children = [
      el("div", { class: "card-head" }, el("h2", { text: t("upd.changelog.title") })),
      d.changelog
        ? renderChangelog(d.changelog)
        : el("p", { class: "muted", text: t("upd.changelog.empty") }),
    ];
    if (d.changelog_kind === "notes" && d.changelog_full) {
      children.push(
        el("details", {},
          el("summary", { class: "muted", text: t("upd.changelog.full") }),
          renderChangelog(d.changelog_full))
      );
    }
    return el("section", { class: "card" }, ...children);
  }

  function buildStepsCard(d) {
    const steps = Array.isArray(d.steps) ? d.steps : [];
    return el("section", { class: "card" },
      el("div", { class: "card-head" }, el("h2", { text: t("upd.steps.title") })),
      steps.length
        ? el("ul", { class: "upd-steps" }, steps.map((s) =>
            el("li", { class: `upd-step upd-step-${s.state || "pending"}` },
              el("span", { class: "upd-step-sym", "aria-hidden": "true",
                text: STEP_ICONS[s.state] || STEP_ICONS.pending }),
              el("span", { class: "upd-step-name", text: stepLabel(s.id) }),
              s.detail ? el("span", { class: "upd-step-detail muted mono", text: stepDetail(s.detail) }) : null)))
        : el("p", { class: "muted", text: t("upd.steps.empty") }));
  }

  function buildDirsCard(d) {
    return el("section", { class: "card" },
      el("div", { class: "card-head" }, el("h2", { text: t("upd.dirs.title") })),
      el("dl", { class: "upd-meta" },
        el("dt", { text: t("upd.dirs.current") }),
        el("dd", { class: "mono upd-path", text: d.install_dir || "-" }),
        el("dt", { text: t("upd.dirs.next") }),
        el("dd", { class: "mono upd-path", text: d.new_dir || "-" })));
  }

  function renderPage() {
    if (destroyed) return;
    if (!data) {
      root.replaceChildren(el("div", { class: "card" }, el("p", { class: "muted", text: t("common.loading") })));
      return;
    }
    const d = data;
    const blocks = [];
    blocks.push(...buildNotices(d));
    const resCard = buildResultCard(d);
    if (resCard) blocks.push(resCard);
    if (d.state === "prepared") blocks.push(buildPreparedCard());
    if (d.state === "waiting") blocks.push(buildWaitingCard(d));

    const grid = el("div", { class: "grid upd-grid" },
      buildHeadCard(d),
      buildDownloadCard(d),
      buildChangelogCard(d),
      buildStepsCard(d),
      buildDirsCard(d));

    blocks.push(grid);
    root.replaceChildren(...blocks);
  }

  async function load() {
    const res = await api("/api/update");
    if (destroyed) return;
    if (res.ok && res.data) {
      data = res.data;
      syncRestartOverlay(data.state, data.current);
    } else {
      root.replaceChildren(el("div", { class: "card" },
        el("p", { class: "msg msg-err", text: t("upd.load.err") })));
      return;
    }
    renderPage();
  }

  renderPage();
  load();

  return {
    onStatus() {
      // Status-Update wird ueber SSE "update" nachgezogen
    },
    onEvent(kind, payload) {
      if (kind === "update" && payload) {
        data = payload;
        renderPage();
      }
    },
    destroy() {
      destroyed = true;
    },
  };
}
