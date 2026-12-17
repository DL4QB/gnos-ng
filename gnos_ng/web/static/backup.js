// Benutzer-Backup und Wiederherstellung in den Einstellungen und auf der
// Erststart-Passwortseite.  Regel: Texte nur als DOM-Text einsetzen.

import { state, t, el, icon, api, toast, outputLines, dateTime } from "./core.js";
import { confirmDialog } from "./mail.js";

function fmtSize(n) {
  const v = Number(n) || 0;
  if (v < 1024) return `${v} B`;
  if (v < 1024 * 1024) return `${(v / 1024).toFixed(1)} KB`;
  if (v < 1024 * 1024 * 1024) return `${(v / (1024 * 1024)).toFixed(1)} MB`;
  return `${(v / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

function fmtDate(ts) {
  if (!ts) return "-";
  return dateTime(ts);
}

function serverLines(data, fallbackKey = "set.backup.failed") {
  if (data && Array.isArray(data.lines) && data.lines.length) return data.lines;
  const detail = data && data.error ? String(data.error) : "";
  const text = t(fallbackKey) + (detail ? ` (${detail})` : "");
  return [{ text, tag: "warn" }];
}

function errorText(data, fallbackKey = "set.backup.failed") {
  const err = data && data.error ? String(data.error) : "";
  if (err === "newer_version") return t("set.backup.error.newer");
  if (err === "older_version") return t("set.backup.error.older");
  if (err === "unsupported format" || err.startsWith("unsupported")) return t("set.backup.error.format");
  if (data && Array.isArray(data.lines) && data.lines.length) {
    return data.lines.map((x) => x.text).join(" ");
  }
  return t(fallbackKey) + (err ? ` (${err})` : "");
}

function downloadButton(name, label = null) {
  const href = `/api/backup/download?file=${encodeURIComponent(name)}`;
  return el("a", { class: "btn btn-small", href, download: name },
    icon("download"), el("span", { text: label || t("set.backup.download") }));
}

function restoreOverlay(manual) {
  for (const old of document.querySelectorAll(".backup-restore-overlay")) old.remove();
  const msg = el("p", { class: "upd-restart-msg muted",
    text: manual ? t("set.backup.restore.overlay_manual") : t("set.backup.restore.overlay_body") });
  const reload = el("button", { type: "button", class: "btn btn-primary upd-restart-reload",
    hidden: true, text: t("common.reload"), onclick: () => location.reload() });
  const overlay = el("div", {
    class: "upd-restart-overlay backup-restore-overlay",
    role: "alertdialog", "aria-modal": "true", "aria-labelledby": "backup-restore-title",
  }, el("div", { class: "card upd-restart-card" },
    el("div", { class: "upd-spinner", "aria-hidden": "true" }),
    el("h2", { id: "backup-restore-title", text: t("set.backup.restore.overlay_title") }),
    msg,
    el("p", { class: "muted", text: t("set.backup.restore.password_note") }),
    reload));
  document.body.append(overlay);
  if (manual) {
    overlay.querySelector(".upd-spinner").remove();
    reload.hidden = false;
    return;
  }
  const started = Date.now();
  let sawOutage = false;
  const poll = async () => {
    if (!overlay.isConnected) return;
    if (Date.now() - started > 5 * 60 * 1000) {
      msg.textContent = t("set.backup.restore.overlay_timeout");
      reload.hidden = false;
      return;
    }
    try {
      const res = await fetch("/api/ping", { cache: "no-store" });
      if (res.ok) {
        const elapsed = Date.now() - started;
        if (sawOutage || elapsed > 2500) {
          location.reload();
          return;
        }
      } else {
        sawOutage = true;
      }
    } catch (_) {
      sawOutage = true;
    }
    setTimeout(poll, 1500);
  };
  setTimeout(poll, 1200);
}

async function uploadArchive(file) {
  const url = `/api/backup/upload?name=${encodeURIComponent(file.name || "backup.gnosbackup")}`;
  try {
    const res = await fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/octet-stream", "X-CSRF-Token": state.csrf },
      body: file,
    });
    let data = {};
    try { data = await res.json(); } catch (_) { /* leer */ }
    if (res.status === 401 && state.onUnauthorized) state.onUnauthorized();
    return { ok: res.ok, status: res.status, data };
  } catch (err) {
    return { ok: false, status: 0, data: { error: String(err && err.message || err) } };
  }
}

export function renderBackupPanel(container, options = {}) {
  const mode = options.mode === "restore" ? "restore" : "full";
  const page = { destroyed: false, status: null, timer: null, panel: null };
  const alertBox = el("div", { class: "form-out", role: "status", "aria-live": "polite" });
  const pathText = el("p", { class: "mono backup-path" });
  const listBox = el("div", { class: "stack" });
  const jobBox = el("div", { class: "stack" });
  const restoreBox = el("div", { class: "stack" });
  const lastBox = el("div", { class: "stack" });
  const uploadStatus = el("div", { class: "form-out", role: "status", "aria-live": "polite" });

  let folderInput = null;
  let createBtn = null;
  let includeLogs = null;
  let fileInput = null;
  let uploadBtn = null;
  let deleteAllBtn = null;
  let selectedFile = null;

  if (mode === "full") {
    folderInput = el("input", { type: "text", class: "mono", autocomplete: "off", spellcheck: "false",
      "aria-label": t("set.backup.folder") });
    const folderBtn = el("button", { class: "btn", type: "button", onclick: saveFolder },
      icon("file"), el("span", { text: t("set.backup.change") }));
    includeLogs = el("input", { type: "checkbox", checked: true });
    createBtn = el("button", { class: "btn btn-primary", type: "button", onclick: createBackup },
      icon("download"), el("span", { text: t("set.backup.create") }));
    const createRow = el("div", { class: "stack" },
      el("label", { class: "mesh-toggle" }, includeLogs,
        el("span", { text: t("set.backup.include_logs") })),
      el("div", { class: "dialog-actions" }, createBtn),
      jobBox);
    const folderForm = el("div", { class: "stack" },
      el("div", { class: "form-row" },
        el("label", { for: "backup-folder-input", text: t("set.backup.folder") }),
        folderInput,
        el("p", { class: "hint", text: t("set.backup.folder.hint") })),
      el("div", { class: "dialog-actions" }, folderBtn));
    folderInput.id = "backup-folder-input";
    deleteAllBtn = el("button", { class: "btn btn-small btn-danger", type: "button",
      onclick: confirmDeleteAll },
      icon("trash"), el("span", { text: t("set.backup.delete_all") }));
    const listHead = el("div", { class: "backup-list-head" },
      el("h3", { text: t("set.backup.exists") }), deleteAllBtn);

    container.replaceChildren(
      el("div", { class: "stack" },
        el("p", { class: "msg msg-info", text: t("set.backup.hint") }),
        folderForm,
        el("div", { class: "backup-location" },
          el("span", { class: "muted", text: `${t("set.backup.folder")}: ` }),
          pathText),
        createRow,
        alertBox,
        restoreSection(),
        el("div", { class: "stack" }, listHead, listBox),
        lastBox));
  } else {
    deleteAllBtn = el("button", { class: "btn btn-small btn-danger", type: "button",
      onclick: confirmDeleteAll },
      icon("trash"), el("span", { text: t("set.backup.delete_all") }));
    const listHead = el("div", { class: "backup-list-head" },
      el("h3", { text: t("set.backup.exists") }), deleteAllBtn);
    container.replaceChildren(
      el("div", { class: "stack" },
        el("p", { class: "muted", text: t("set.backup.restore.force_hint") }),
        el("div", { class: "backup-location" },
          el("span", { class: "muted", text: `${t("set.backup.folder")}: ` }),
          pathText),
        restoreSection(),
        el("div", { class: "stack" }, listHead, listBox),
        lastBox));
  }

  function restoreSection() {
    fileInput = el("input", { type: "file", accept: ".gnosbackup,application/octet-stream",
      "aria-label": t("set.backup.restore.upload") });
    uploadBtn = el("button", { class: "btn", type: "button", disabled: true, onclick: uploadSelected },
      icon("upload"), el("span", { text: t("set.backup.restore.upload") }));
    fileInput.addEventListener("change", () => {
      selectedFile = (fileInput.files && fileInput.files[0]) || null;
      uploadBtn.disabled = !selectedFile;
      uploadStatus.replaceChildren();
    });
    return el("section", { class: "backup-restore card" },
      el("div", { class: "card-head" }, el("h2", {}, icon("upload"), t("set.backup.restore.title"))),
      el("p", { class: "muted", text: t("set.backup.restore.hint") }),
      el("div", { class: "stack" },
        el("div", { class: "backup-upload-row" },
          fileInput, uploadBtn),
        uploadStatus,
        restoreBox));
  }

  function showAlert(lines) {
    alertBox.replaceChildren(outputLines(lines));
  }

  async function load() {
    if (page.destroyed) return;
    const res = await api("/api/backup");
    if (!res.ok || page.destroyed) {
      if (!res.ok && res.status !== 401) showAlert(serverLines(res.data));
      return;
    }
    page.status = res.data;
    render();
    if (page.status.job && page.status.job.state === "running") {
      page.timer = setTimeout(load, 900);
    }
  }

  function render() {
    const st = page.status;
    if (!st) return;
    pathText.textContent = st.backup_dir || "-";
    if (folderInput && document.activeElement !== folderInput) folderInput.value = st.backup_dir || "";
    renderJob(st.job);
    renderList(st.backups || []);
    renderLast(st.last_restore);
    if (createBtn) createBtn.disabled = !!(st.job && st.job.state === "running");
  }

  function renderJob(job) {
    if (!job) {
      jobBox.replaceChildren();
      return;
    }
    if (job.state === "running") {
      const step = job.step && job.step !== "starting" ? job.step : "";
      jobBox.replaceChildren(el("p", { class: "msg msg-info", text: `${t("set.backup.running")} ${step}` }));
      return;
    }
    if (job.state === "error") {
      jobBox.replaceChildren(el("div", { class: "msg msg-err", role: "alert" },
        el("strong", { text: t("set.backup.failed") }), el("p", { text: job.error || "" })));
      return;
    }
    const r = job.result || {};
    jobBox.replaceChildren(el("div", { class: "msg msg-ok" },
      el("strong", { text: t("set.backup.done") }),
      el("p", {}, el("span", { class: "muted", text: `${t("set.backup.path")}: ` }),
        el("span", { class: "mono backup-path", text: r.path || "" })),
      el("p", { class: "muted", text: `${t("set.backup.size")}: ${fmtSize(r.size)} · ${t("set.backup.version")}: ${r.version || "-"}` }),
      el("div", { class: "dialog-actions" },
        r.name ? downloadButton(r.name) : null)));
  }

  function renderList(items) {
    if (deleteAllBtn) {
      const running = !!(page.status && page.status.job && page.status.job.state === "running");
      deleteAllBtn.hidden = !items.length;
      deleteAllBtn.disabled = !items.length || running;
    }
    if (!items.length) {
      listBox.replaceChildren(el("p", { class: "empty", text: t("set.backup.none") }));
      return;
    }
    listBox.replaceChildren(...items.map((item) => {
      const valid = !!item.valid;
      const meta = valid
        ? `${t("set.backup.date")}: ${fmtDate(item.created || item.mtime)} · ${t("set.backup.version")}: ${item.version || "-"} · ${fmtSize(item.size)} · ${item.platform || "-"}`
        : (item.error === "newer_version" ? t("set.backup.error.newer")
          : item.error === "older_version" ? t("set.backup.error.older")
          : `${t("set.backup.invalid")}: ${item.error || "-"}`);
      const actions = el("div", { class: "segmented backup-actions" });
      if (valid) {
        actions.append(downloadButton(item.name));
        actions.append(el("button", {
          class: "btn btn-small btn-danger", type: "button",
          onclick: () => confirmDialog(t("set.backup.restore.confirm"), t("set.backup.restore"),
            () => doRestore({ file: item.name })),
        }, icon("refresh"), el("span", { text: t("set.backup.restore") })));
      }
      actions.append(el("button", {
        class: "btn btn-small btn-danger", type: "button",
        onclick: () => confirmDialog(t("set.backup.delete.confirm", { name: item.name }),
          t("set.backup.delete"), () => deleteBackup(item.name)),
      }, icon("trash"), el("span", { text: t("set.backup.delete") })));
      return el("div", { class: `backup-item ${valid ? "" : "backup-invalid"}` },
        el("div", { class: "backup-item-main" },
          el("strong", { class: "mono backup-item-name", text: item.name }),
          el("span", { class: `muted ${valid ? "" : "msg-warn"}`, text: meta })),
        actions);
    }));
  }

  function renderLast(last) {
    if (!last) {
      lastBox.replaceChildren();
      return;
    }
    const ok = !!last.ok;
    const lines = [
      el("strong", { text: `${t("set.backup.restore.last")}: ${ok ? t("set.backup.restore.done") : t("set.backup.restore.failed")}` }),
      el("span", { class: "muted", text: ` · ${fmtDate(last.time)}` }),
    ];
    const body = [];
    if (last.archive) body.push(el("p", {}, el("span", { class: "muted", text: `${t("set.backup.file")}: ` }), el("span", { class: "mono backup-path", text: last.archive })));
    if (last.safety) body.push(el("p", {}, el("span", { class: "muted", text: `${t("set.backup.safety")}: ` }), el("span", { class: "mono backup-path", text: last.safety })));
    if (!ok && last.error) body.push(el("p", { class: "msg msg-err", text: last.error }));
    lastBox.replaceChildren(el("div", { class: `backup-last ${ok ? "msg-ok" : "msg-err"}` }, ...lines, ...body));
  }

  async function saveFolder() {
    if (!folderInput) return;
    const r = await api("/api/backup/set_dir", { path: folderInput.value.trim() });
    if (r.ok && r.data.ok) {
      page.status = r.data;
      render();
      toast(t("set.backup.folder.saved"), "ok");
    } else {
      showAlert(serverLines(r.data));
    }
  }

  async function createBackup() {
    if (createBtn) createBtn.disabled = true;
    showAlert([]);
    const r = await api("/api/backup/create", { include_logs: !!(includeLogs && includeLogs.checked) });
    if (r.ok && r.data.ok) {
      if (page.status) page.status.job = r.data.job;
      renderJob(r.data.job);
      if (page.timer) clearTimeout(page.timer);
      page.timer = setTimeout(load, 500);
    } else {
      showAlert(serverLines(r.data));
      if (createBtn) createBtn.disabled = false;
    }
  }

  async function uploadSelected() {
    const file = selectedFile || (fileInput && fileInput.files && fileInput.files[0]);
    if (!file) return;
    if (uploadBtn) uploadBtn.disabled = true;
    uploadStatus.replaceChildren(el("p", { class: "msg msg-info", text: t("set.backup.restore.uploading") }));
    const r = await uploadArchive(file);
    if (page.destroyed) return;
    if (!r.ok || !r.data.ok) {
      uploadStatus.replaceChildren(outputLines(serverLines(r.data, "set.backup.restore.failed")));
      if (uploadBtn) uploadBtn.disabled = false;
      return;
    }
    uploadStatus.replaceChildren(el("p", { class: "msg msg-ok", text: t("set.backup.restore.prepare") }));
    const token = r.data.upload;
    confirmDialog(t("set.backup.restore.confirm"), t("set.backup.restore"),
      () => doRestore({ upload: token }));
    if (uploadBtn) uploadBtn.disabled = false;
  }

  async function deleteBackup(name) {
    const r = await api("/api/backup/delete", { file: name });
    if (page.destroyed) return;
    if (!r.ok || !r.data.ok) {
      const lines = serverLines(r.data, "set.backup.delete.failed");
      if (mode === "full") showAlert(lines);
      toast(lines.map((l) => l.text).join(" "), "warn");
      await load();
      return;
    }
    toast(t("set.backup.delete.done"), "ok");
    await load();
  }

  async function confirmDeleteAll() {
    const items = (page.status && page.status.backups) || [];
    if (!items.length) return;
    confirmDialog(t("set.backup.delete_all.confirm", { n: items.length }),
      t("set.backup.delete_all"), async () => {
        const r = await api("/api/backup/delete_all", {});
        if (page.destroyed) return;
        if (!r.ok || !r.data.ok) {
          const lines = serverLines(r.data, "set.backup.delete_all.failed");
          if (mode === "full") showAlert(lines);
          toast(lines.map((l) => l.text).join(" "), "warn");
        } else {
          toast(t("set.backup.delete_all.done", { n: r.data.deleted || 0 }), "ok");
        }
        await load();
      });
  }

  async function doRestore(body) {
    restoreBox.replaceChildren(el("p", { class: "msg msg-info", text: t("set.backup.restore.prepare") }));
    const r = await api("/api/backup/restore", body);
    if (page.destroyed) return;
    if (!r.ok || !r.data.ok) {
      const lines = serverLines(r.data, "set.backup.restore.failed");
      if (r.data && r.data.blocked) {
        lines.unshift({ text: t("set.backup.restore.blocked"), tag: "warn" });
        lines.push({ text: t("set.backup.restore.forcenot"), tag: "warn" });
      }
      restoreBox.replaceChildren(outputLines(lines));
      toast(t("set.backup.restore.failed"), "warn");
      return;
    }
    restoreBox.replaceChildren(el("p", { class: "msg msg-ok", text: t("set.backup.restore.overlay_body") }));
    restoreOverlay(!!r.data.manual_restart);
  }

  // Enter im Ordnerfeld speichert nicht versehentlich; Formular ist keins.
  page.panel = { load, refresh: load };
  page.destroy = () => {
    page.destroyed = true;
    if (page.timer) clearTimeout(page.timer);
    page.timer = null;
  };
  load();
  return page;
}
