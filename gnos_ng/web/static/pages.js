// Seiten der Phase 3: Mailbox, Convers, Rundruf & Bake, Dateien,
// Internet-Mail, Funk-Ports & Modem, Gehoerte Stationen, Monitor & Logs,
// Einstellungen.  Aktionen laufen ueber die Befehle des Kerns.
// Regel: Daten von aussen nur als Text einsetzen (textContent), nie als HTML.

import { state, t, el, icon, badge, hhmm, dateTime, dateLocale, shortDate, ago, api, toast, toastLines,
         outputLines, debounce, field, go, stationColorClass, extractCallsign, isOwnCall, portKind, saveLang, isPlainLine, linkifyText, countSpecialChars, directOnlyNotice } from "./core.js";
import { chatPage } from "./chat.js";
import { confirmDialog, composeDialog } from "./mail.js";
import { isSoundEnabled, setSoundEnabled, playTestSound } from "./sound.js";
import { renderStationSetup } from "./setup.js";
import { quitCard } from "./quit.js";
import { renderBackupPanel } from "./backup.js";
import { aprsSettingsSection } from "./aprs.js";

// -- Hilfen ----------------------------------------------------------------------
function card(title, iconName, ...children) {
  return el("section", { class: "card stack" },
    title ? el("div", { class: "card-head" }, el("h2", {}, iconName ? icon(iconName) : null, title)) : null,
    ...children);
}

function cardWithActions(title, iconName, actions, ...children) {
  return el("section", { class: "card stack" },
    el("div", { class: "card-head" }, el("h2", {}, iconName ? icon(iconName) : null, title), actions),
    ...children);
}

function table(headers, rows, empty, cls = null) {
  if (!rows.length) return el("p", { class: "empty", text: empty || t("common.empty") });
  return el("div", { class: "table-wrap" }, el("table", { class: cls },
    el("thead", {}, el("tr", {}, headers.map((h) => typeof h === "string"
      ? el("th", { text: h }) : el("th", { class: h[1], text: h[0], title: h[2] || null })))),
    el("tbody", {}, rows)));
}

function btn(label, onclick, cls = "btn btn-small", iconName = null) {
  return el("button", { class: cls, type: "button", onclick }, iconName ? icon(iconName) : null, el("span", { text: label }));
}

function size(n) {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1048576).toFixed(1)} MB`;
}

async function post(path, body, fallback) {
  const res = await api(path, body);
  toastLines(res.data.lines, res.ok ? fallback : t("cmd.error"));
  return res;
}

function formDialog(title, fields, submitText, onSubmit, wide = false) {
  const dlg = document.getElementById("form-dialog");
  const out = el("div", { class: "form-out" });
  const submit = el("button", { class: "btn btn-primary", type: "submit", text: submitText });
  dlg.replaceChildren(el("form", { class: `stack${wide ? " compose" : ""}`, onsubmit: async (ev) => {
    ev.preventDefault();
    submit.disabled = true;
    const res = await onSubmit();
    submit.disabled = false;
    if (res && res.ok && res.data.ok !== false) { dlg.close(); toastLines(res.data.lines, t("cmd.done")); }
    else out.replaceChildren(outputLines(res && res.data.lines && res.data.lines.length ? res.data.lines
      : [{ text: t("cmd.error"), tag: "warn" }]));
  } }, el("h2", { text: title }), ...fields, out,
    el("div", { class: "dialog-actions" },
      el("button", { class: "btn", type: "button", onclick: () => dlg.close(), text: t("common.cancel") }), submit)));
  dlg.showModal();
  const first = dlg.querySelector("input:not([type=hidden]), textarea, select");
  if (first) first.focus();
}

// -- Mailbox ---------------------------------------------------------------------
function compareNames(a, b) {
  return String(a || "").localeCompare(String(b || ""), dateLocale(),
    { sensitivity: "base", numeric: true });
}

export function bbsPage(main) {
  const page = { info: null, rubric: Number(state.param) || null, msgs: [], current: null, destroyed: false,
                 view: "rubric", since: null, check: null, last: 0,
                 rubricHideEmpty: false,
                 sevenPlus: [], sevenPlusId: null, sevenPlusCount: 0 };
  const head = el("div", { class: "tabbar bbs-topbar" });
  const rubricBar = el("div", { class: "bbs-rubric-bar" });
  const rubricPickerBtn = el("button", {
    type: "button", class: "btn bbs-rubric-picker", "aria-haspopup": "dialog",
    onclick: openRubricPicker,
  });
  rubricBar.append(rubricPickerBtn);
  const list = el("div", { class: "mail-list", role: "list" });
  const reader = el("section", { class: "card mail-reader", "aria-live": "polite" });
  const syncLine = el("p", { class: "muted" });
  main.replaceChildren(head, syncLine, rubricBar,
    el("div", { class: "mail-split bbs-split" }, el("section", { class: "card mail-list-card" }, list), reader));

  function sortedRubrics() {
    const raw = (page.info && Array.isArray(page.info.rubrics)) ? page.info.rubrics : [];
    return raw.slice().sort((a, b) => compareNames(a.name, b.name));
  }

  function renderRubricPicker() {
    const rubrics = sortedRubrics();
    const active = page.rubric ? rubrics.find((r) => r.id === page.rubric) : null;
    rubricBar.hidden = !rubrics.length;
    rubricPickerBtn.disabled = !rubrics.length;
    if (!rubrics.length) {
      rubricPickerBtn.replaceChildren(el("span", { text: t("bbs.norubric") }));
      return;
    }
    rubricPickerBtn.replaceChildren(
      icon("list"),
      el("span", { class: "bbs-rubric-picker-label", text: t("bbs.rubric") }),
      active ? el("span", { class: "bbs-rubric-picker-name", text: active.name }) : null,
      active ? el("span", { class: "bbs-rubric-count", text: String(active.count) }) : null,
      el("span", { class: "bbs-rubric-picker-caret", "aria-hidden": "true", text: "▾" }));
    const label = active
      ? t("bbs.rubrics.open", { name: active.name, n: active.count })
      : t("bbs.rubrics.choose");
    rubricPickerBtn.setAttribute("aria-label", label);
    rubricPickerBtn.title = label;
  }

  function selectRubric(id) {
    if (!sortedRubrics().some((r) => r.id === id)) return;
    page.view = "rubric";
    page.rubric = id;
    page.current = null;
    history.replaceState(null, "", `#bbs/${id}`);
    renderHead();
    loadList();
  }

  function openRubricPicker() {
    const rubrics = sortedRubrics();
    if (!rubrics.length) return;
    const dlg = document.getElementById("form-dialog");
    if (!dlg) return;
    const filterInput = el("input", {
      type: "search", class: "input-small bbs-rubric-dialog-filter",
      autocomplete: "off", spellcheck: "false",
      placeholder: t("bbs.rubrics.filter"),
      "aria-label": t("bbs.rubrics.filter"),
    });
    const hideEmptyBox = el("input", { type: "checkbox" });
    hideEmptyBox.checked = Boolean(page.rubricHideEmpty);
    const hideEmptyLabel = el("label", { class: "bbs-rubric-hide-empty" },
      hideEmptyBox, el("span", { text: t("bbs.rubrics.only_nonempty") }));
    const dialogList = el("div", {
      class: "bbs-rubric-dialog-list", role: "listbox", "aria-label": t("bbs.rubrics.choose"),
    });
    const renderList = () => {
      const q = filterInput.value.trim().toLowerCase();
      const shown = rubrics.filter((r) => {
        if (q && !String(r.name || "").toLowerCase().includes(q)) return false;
        if (!hideEmptyBox.checked) return true;
        return Boolean(r.count) || r.id === page.rubric;
      });
      if (!shown.length) {
        dialogList.replaceChildren(el("p", { class: "empty bbs-rubric-empty", text: t("bbs.rubrics.filter.empty") }));
        return;
      }
      dialogList.replaceChildren(...shown.map((r) => el("button", {
        class: `bbs-rubric-dialog-item${r.count ? "" : " is-empty"}`,
        type: "button",
        role: "option",
        "aria-selected": String(page.view === "rubric" && r.id === page.rubric),
        onclick: () => { dlg.close(); selectRubric(r.id); },
      },
      el("span", { class: "bbs-rubric-name", text: r.name }),
      el("span", { class: "bbs-rubric-count", text: String(r.count) }))));
    };
    const chooseFirst = () => {
      const first = dialogList.querySelector(".bbs-rubric-dialog-item");
      if (first) first.click();
    };
    filterInput.addEventListener("input", renderList);
    hideEmptyBox.addEventListener("change", () => {
      page.rubricHideEmpty = hideEmptyBox.checked;
      renderList();
    });
    filterInput.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") { ev.preventDefault(); chooseFirst(); }
      else if (ev.key === "ArrowDown") {
        const first = dialogList.querySelector(".bbs-rubric-dialog-item");
        if (first) { ev.preventDefault(); first.focus(); }
      }
    });
    dlg.replaceChildren(el("div", { class: "stack bbs-rubric-dialog-body" },
      el("div", { class: "bbs-rubric-dialog-head" },
        el("h2", { text: t("bbs.rubrics.choose") }),
        el("span", { class: "badge badge-neutral", text: t("bbs.rubrics.count", { n: rubrics.length }) })),
      el("div", { class: "bbs-rubric-dialog-tools" }, filterInput, hideEmptyLabel),
      dialogList,
      el("div", { class: "dialog-actions" },
        el("button", { class: "btn", type: "button", text: t("common.close"), onclick: () => dlg.close() }))));
    renderList();
    dlg.showModal();
    filterInput.focus();
  }

  async function load() {
    if (page.since === null) {
      // Besuch vermerken wie ein Connect: "c" zeigt, was seitdem neu ist
      const v = await api("/api/bbs/visit", {});
      page.since = v.ok ? v.data.since || 0 : 0;
    }
    const res = await api("/api/bbs");
    if (!res.ok || page.destroyed) return;
    page.info = res.data;
    const c = await api(`/api/bbs/check?since=${page.since}`);
    if (c.ok) page.newCount = c.data.count;
    const sp = await api("/api/bbs/7plus");
    if (sp.ok && Array.isArray(sp.data.packages)) {
      page.sevenPlus = sp.data.packages;
      page.sevenPlusCount = page.sevenPlus.length;
    }
    const rubrics = sortedRubrics();
    if (!rubrics.some((r) => r.id === page.rubric)) page.rubric = rubrics.length ? rubrics[0].id : null;
    renderHead();
    await loadList();
  }

  function renderHead() {
    const i = page.info;
    const newTab = el("button", { class: "tab", type: "button", role: "tab", "aria-selected": String(page.view === "new"),
      title: t("bbs.check.hint"), onclick: () => { page.view = "new"; page.last = 0; renderHead(); loadList(); } },
      el("span", { text: t("bbs.check") }),
      el("span", { class: page.newCount ? "count" : "count count-muted", text: String(page.newCount || 0) }));
    const spTab = el("button", { class: "tab", type: "button", role: "tab", "aria-selected": String(page.view === "7plus"),
      title: t("bbs.7plus.title"), onclick: () => { page.view = "7plus"; renderHead(); loadList(); } },
      el("span", { text: t("bbs.7plus.tab") }),
      el("span", { class: page.sevenPlusCount ? "count" : "count count-muted", text: String(page.sevenPlusCount || 0) }));
    const tabs = el("div", { class: "tabs", role: "tablist", "aria-label": t("nav.bbs") }, newTab, spTab);
    const actions = el("div", { class: "page-actions" },
      i.sync.target ? btn(t("bbs.sync.now"), () => post("/api/bbs/sync", {}, t("cmd.done")), "btn", "refresh") : null,
      i.sync.target ? btn(t("bbs.sync.rubrics"), editSyncRubrics, "btn", "list") : null,
      btn(t("bbs.mybbs"), editMybbs, "btn", "settings"),
      i.may_create ? btn(t("bbs.rubric.new"), newRubric, "btn", "plus") : null,
      page.rubric ? btn(t("bbs.new"), () => write({}), "btn btn-primary", "plus") : null);
    head.replaceChildren(tabs, actions);
    syncLine.textContent = [t("bbs.call", { call: i.call }),
      i.sync.target ? i.sync.line : t("bbs.local"),
      i.keep_days ? t("bbs.keep", { n: i.keep_days }) : ""].filter(Boolean).join(" · ");
    renderRubricPicker();
  }

  let listGen = 0;
  let openGen = 0;

  async function loadCheck() {
    const gen = ++listGen;
    ++openGen;
    const q = page.last ? `last=${page.last}` : `since=${page.since || 0}`;
    const res = await api(`/api/bbs/check?${q}`);
    if (!res.ok || page.destroyed || gen !== listGen) return;
    const d = res.data;
    const head = d.mode === "latest" ? t("bbs.check.latest", { n: d.messages.length })
      : d.mode === "nothing_new" ? t("bbs.check.none", { n: d.messages.length })
      : t("bbs.check.new", { n: d.messages.length });
    const pick = el("select", { class: "input-small", "aria-label": t("bbs.check.range"),
      onchange: (ev) => { page.last = Number(ev.target.value); loadCheck(); } },
      [[0, t("bbs.check.since")], [10, t("bbs.check.n", { n: 10 })], [20, t("bbs.check.n", { n: 20 })],
       [50, t("bbs.check.n", { n: 50 })]].map(([v, l]) => el("option", { value: String(v), text: l, selected: v === page.last ? true : null })));
    list.replaceChildren(el("div", { class: "list-actions stack" }, el("strong", { text: head }), pick),
      ...(d.messages.length ? d.messages.map((m) => el("button", {
        class: "mail-row", type: "button", role: "listitem",
        onclick: () => { page.view = "rubric"; page.rubric = m.rubric; page.current = m.no;
                         history.replaceState(null, "", `#bbs/${m.rubric}`); renderHead(); loadList(); } },
        el("span", { class: "mail-row-top" }, el("span", { class: "call", text: `${m.rubric_name} ${m.no} · ${m.creator}` }),
          el("time", { text: shortDate(m.created) })),
        el("span", { class: "mail-row-subject", text: m.title }),
        m.att_name ? el("span", { class: "mail-row-meta muted" }, icon("file"), el("span", { text: m.att_name })) : null))
        : [el("p", { class: "empty", text: t("bbs.check.empty") })]));
    reader.replaceChildren(el("p", { class: "empty", text: t("bbs.choose") }));
  }

  async function load7Plus(rescan = false) {
    const gen = ++listGen;
    ++openGen;
    const res = rescan ? await api("/api/bbs/7plus/scan", {}) : await api("/api/bbs/7plus");
    if (!res.ok || page.destroyed || gen !== listGen) return;
    page.sevenPlus = res.data.packages || [];
    page.sevenPlusCount = page.sevenPlus.length;
    renderHead();
    const headerRow = el("div", { class: "list-actions stack" },
      el("strong", { text: t("bbs.7plus.title") }),
      btn(t("bbs.7plus.scan"), () => load7Plus(true), "btn btn-small", "refresh"));
    list.replaceChildren(headerRow,
      ...(page.sevenPlus.length ? page.sevenPlus.map((pkg) => {
        const present = (pkg.present_parts || []).length;
        const total = pkg.total_parts || 1;
        return el("button", {
          class: "mail-row", type: "button", role: "listitem",
          "aria-current": pkg.id === page.sevenPlusId ? "true" : null,
          onclick: () => open7Plus(pkg) },
          el("span", { class: "mail-row-top" },
            el("span", { class: "call", text: pkg.filename }),
            el("span", { class: pkg.complete ? "sp-badge sp-badge-ok" : "sp-badge sp-badge-warn",
              text: pkg.complete ? t("bbs.7plus.complete") : `${present}/${total}` })),
          el("span", { class: "mail-row-subject muted",
            text: `${pkg.rubric || "-"} · ${pkg.creator || "-"} · ${size(pkg.total_bytes || 0)}` }),
          el("progress", { class: "sp-progress", max: String(total), value: String(present) }));
      }) : [el("p", { class: "empty", text: t("bbs.7plus.empty") })]));
    const active = page.sevenPlus.find((p) => p.id === page.sevenPlusId) || page.sevenPlus[0];
    if (active) open7Plus(active);
    else reader.replaceChildren(el("p", { class: "empty", text: t("bbs.7plus.choose") }));
  }

  function open7Plus(pkg) {
    page.sevenPlusId = pkg.id;
    for (const row of list.querySelectorAll(".mail-row")) row.removeAttribute("aria-current");
    const idx = page.sevenPlus.findIndex((p) => p.id === pkg.id);
    const rows = list.querySelectorAll(".mail-row");
    if (idx >= 0 && rows[idx]) rows[idx].setAttribute("aria-current", "true");
    const present = (pkg.present_parts || []).length;
    const total = pkg.total_parts || 1;
    const missing = pkg.missing_parts || [];
    const dlUrl = `/api/bbs/7plus/download?id=${encodeURIComponent(pkg.id)}`;
    const dlBtn = pkg.complete ? el("a", { class: "btn btn-small btn-primary", href: dlUrl, download: pkg.filename },
      icon("download"), el("span", { text: t("bbs.7plus.download") })) : null;
    const delBtn = btn(t("bbs.7plus.delete"), () => confirmDialog(t("bbs.7plus.delete.q", { name: pkg.filename }), t("bbs.7plus.delete"), async () => {
      const r = await post("/api/bbs/7plus/delete", { id: pkg.id }, t("cmd.done"));
      if (r.data.ok) { page.sevenPlusId = null; load(); }
    }), "btn btn-small btn-danger", "trash");
    const headActions = el("div", { class: "segmented" }, dlBtn, delBtn);
    const pills = [];
    for (let p = 1; p <= total; p++) {
      const det = pkg.parts_detail && pkg.parts_detail[String(p)];
      if (det) {
        pills.push(el("button", {
          type: "button", class: "sp-part sp-part-ok",
          title: `${det.rubric_name} #${det.no}`,
          onclick: () => {
            page.view = "rubric";
            page.rubric = det.rubric_id;
            page.current = det.no;
            history.replaceState(null, "", `#bbs/${det.rubric_id}`);
            renderHead();
            loadList();
          } }, String(p)));
      } else {
        pills.push(el("span", { class: "sp-part sp-part-miss" }, String(p)));
      }
    }
    reader.replaceChildren(
      el("div", { class: "card-head" }, el("h2", { text: pkg.filename }), headActions),
      el("dl", { class: "facts" },
        el("dt", { text: t("bbs.rubric") }), el("dd", { class: "mono", text: pkg.rubric || "-" }),
        el("dt", { text: t("mail.from") }), el("dd", { class: "mono", text: pkg.creator || "-" }),
        el("dt", { text: t("mail.date") }), el("dd", { text: dateTime(pkg.created) }),
        el("dt", { text: t("bbs.7plus.parts") }),
        el("dd", {},
          el("span", { class: pkg.complete ? "sp-badge sp-badge-ok" : "sp-badge sp-badge-warn",
            text: pkg.complete ? t("bbs.7plus.complete") : t("bbs.7plus.incomplete", { present, total }) }),
          missing.length ? el("span", { class: "muted", text: ` · ${t("bbs.7plus.missing", { parts: missing.join(", ") })}` }) : null)),
      el("progress", { class: "sp-progress", max: String(total), value: String(present) }),
      el("div", { class: "sp-parts" }, ...pills),
      pkg.complete && pkg.is_image ? el("img", { class: "sp-preview", src: dlUrl, alt: pkg.filename }) : null);
    if (window.matchMedia("(max-width: 900px)").matches) reader.scrollIntoView({ block: "start" });
  }

  async function loadList() {
    if (page.view === "new") { await loadCheck(); return; }
    if (page.view === "7plus") { await load7Plus(); return; }
    const gen = ++listGen;
    ++openGen;
    if (!page.rubric) {
      list.replaceChildren(el("p", { class: "empty", text: t("bbs.norubric") }));
      reader.replaceChildren();
      return;
    }
    const res = await api(`/api/bbs/list?rubric=${page.rubric}`);
    if (!res.ok || page.destroyed || gen !== listGen) return;
    page.msgs = res.data.messages;
    list.replaceChildren(...(page.msgs.length ? page.msgs.map((m) => el("button", {
      class: "mail-row", type: "button", role: "listitem", "aria-current": m.no === page.current ? "true" : null,
      onclick: () => open(m.no) },
      el("span", { class: "mail-row-top" }, el("span", { class: "call", text: `${m.no} · ${m.creator}` }), el("time", { text: shortDate(m.created) })),
      el("span", { class: "mail-row-subject", text: m.title }),
      m.att_name ? el("span", { class: "mail-row-meta muted" }, icon("file"), el("span", { text: m.att_name })) : null))
      : [el("p", { class: "empty", text: t("bbs.empty") })]));
    if (page.current && page.msgs.some((m) => m.no === page.current)) open(page.current);
    else reader.replaceChildren(el("p", { class: "empty", text: t("bbs.choose") }));
  }

  async function open(no) {
    const gen = ++openGen;
    page.current = no;
    for (const row of list.querySelectorAll(".mail-row")) row.removeAttribute("aria-current");
    const idx = page.msgs.findIndex((m) => m.no === no);
    if (idx >= 0) list.querySelectorAll(".mail-row")[idx].setAttribute("aria-current", "true");
    const res = await api(`/api/bbs/msg?rubric=${page.rubric}&no=${no}`);
    if (!res.ok || page.destroyed || gen !== openGen) return;
    const m = res.data;
    const actions = el("div", { class: "segmented" },
      btn(t("mail.reply"), () => write({ title: m.title.startsWith("Re:") ? m.title : `Re: ${m.title}`,
        body: `\n\n${m.creator} schrieb:\n${m.body.split("\n").map((l) => `> ${l}`).join("\n")}` }), "btn btn-small btn-primary", "reply"),
      m.deletable ? btn(t("mail.delete"), () => confirmDialog(t("bbs.delete.q", { no: m.no }), t("mail.delete"), async () => {
        const r = await post("/api/bbs/delete", { rubric: page.rubric, no: m.no }, t("cmd.done"));
        if (r.data.ok) { page.current = null; load(); }
      }), "btn btn-small btn-danger", "trash") : null);
    const sp = m.sevenplus;
    const spBanner = sp ? el("div", { class: "sp-banner" },
      el("div", {},
        el("strong", { text: t("bbs.7plus.part_banner", { name: sp.filename, part: sp.part_no, total: sp.total_parts, present: sp.present_count }) }),
        !sp.complete && sp.missing_parts && sp.missing_parts.length
          ? el("div", { class: "muted", text: t("bbs.7plus.missing", { parts: sp.missing_parts.join(", ") }) }) : null),
      el("div", { class: "segmented" },
        sp.complete ? el("a", { class: "btn btn-small btn-primary", href: `/api/bbs/7plus/download?id=${encodeURIComponent(sp.id)}`, download: sp.filename },
          icon("download"), el("span", { text: t("bbs.7plus.download") })) : null,
        btn(t("bbs.7plus.open_mgr"), () => { page.view = "7plus"; page.sevenPlusId = sp.id; renderHead(); loadList(); }, "btn btn-small", "list"))) : null;
    reader.replaceChildren(
      el("div", { class: "card-head" }, el("h2", { text: m.title }), actions),
      el("dl", { class: "facts" },
        el("dt", { text: t("bbs.no") }), el("dd", { class: "mono", text: `${m.rubric_name} ${m.no}` }),
        el("dt", { text: t("mail.from") }), el("dd", { class: "mono", text: m.creator }),
        el("dt", { text: t("mail.date") }), el("dd", { text: dateTime(m.created) }),
        m.att_name ? [el("dt", { text: t("bbs.attachment") }), el("dd", {},
          el("a", { href: `/api/bbs/attachment?rubric=${page.rubric}&no=${m.no}`, download: m.att_name },
            icon("download"), el("span", { text: `${m.att_name} (${size(m.att_size)})` })))] : null),
      spBanner,
      el("pre", { class: "mail-body", text: m.body }));
    if (window.matchMedia("(max-width: 900px)").matches) reader.scrollIntoView({ block: "start" });
  }

  function write(prefill) {
    const rubric = el("select", {}, sortedRubrics().map((r) => el("option", { value: String(r.id), text: r.name,
      selected: r.id === page.rubric ? true : null })));
    const dist = el("select", {}, [
      el("option", { value: "", text: t("bbs.dist.default") }),
      el("option", { value: "DL", text: t("bbs.dist.dl") }),
      el("option", { value: "WW", text: t("bbs.dist.ww") }),
      el("option", { value: "EU", text: t("bbs.dist.eu") }),
      el("option", { value: "LOCAL", text: t("bbs.dist.local") }),
    ]);
    const title = el("input", { type: "text", required: true, maxlength: "200", value: prefill.title || "" });
    const body = el("textarea", { rows: "12", required: true });
    body.value = prefill.body || "";
    const maxNormal = page.info.max_attach || 0;
    const max7p = page.info.max_attach_7plus || (500 * 1024);
    const file = el("input", { type: "file", hidden: true, accept: ".txt,.text,.md,.markdown,.csv,.tsv,.log,.json,.xml,.ini,.cfg,.conf,.yaml,.yml,.nmea,.htm,.html,text/*" });
    const fname = el("span", { class: "file-name muted", text: t("files.none") });
    const clear = btn(t("bbs.att.remove"), () => { file.value = ""; showFile(); }, "btn btn-small", "trash");
    const encode7p = el("input", { type: "checkbox", checked: true });
    const activeMax = () => (encode7p.checked ? max7p : maxNormal);
    const attHint = el("p", { class: "field-hint muted", text: t("bbs.att.hint", { max: size(activeMax()) }) });
    const splitMode = el("select", { class: "input-small" },
      el("option", { value: "auto", text: t("bbs.7plus.split_auto") }),
      el("option", { value: "parts", text: t("bbs.7plus.split_parts") }),
      el("option", { value: "lines", text: t("bbs.7plus.split_lines") }));
    const splitNum = el("input", { type: "number", class: "input-small", min: "1", max: "500", value: "3", hidden: true });
    const splitPreview = el("div", { class: "muted" });
    const spBox = el("div", { class: "sp-upload-box", hidden: true },
      el("label", { class: "sp-upload-row" }, encode7p, el("span", { text: t("bbs.7plus.encode") })),
      el("div", { class: "sp-upload-row" }, el("span", { text: `${t("bbs.7plus.split")}:` }), splitMode, splitNum),
      splitPreview);
    const update7pPreview = () => {
      const f = file.files && file.files[0];
      spBox.hidden = !f;
      body.required = !(f && encode7p.checked);
      if (!f) return;
      const mode = splitMode.value;
      splitMode.disabled = !encode7p.checked;
      splitNum.hidden = !encode7p.checked || mode === "auto";
      if (!encode7p.checked) { splitPreview.textContent = ""; return; }
      if (mode === "parts") {
        if (Number(splitNum.value) < 1) splitNum.value = "1";
        if (Number(splitNum.value) > 99) splitNum.value = "99";
      } else if (mode === "lines") {
        if (Number(splitNum.value) < 10) splitNum.value = "60";
      }
      const totalLines = Math.max(1, Math.ceil(f.size / 62));
      let parts = 1;
      let linesPer = totalLines;
      if (mode === "auto") {
        linesPer = 60;
        parts = Math.max(1, Math.ceil(totalLines / linesPer));
      } else if (mode === "parts") {
        parts = Math.max(1, Math.min(99, Number(splitNum.value) || 1));
        linesPer = Math.max(1, Math.ceil(totalLines / parts));
        parts = Math.max(1, Math.ceil(totalLines / linesPer));
      } else {
        linesPer = Math.max(10, Math.min(500, Number(splitNum.value) || 60));
        parts = Math.max(1, Math.ceil(totalLines / linesPer));
      }
      splitPreview.textContent = t("bbs.7plus.preview", { parts, lines: Math.min(linesPer, totalLines) });
    };
    encode7p.addEventListener("change", () => {
      attHint.textContent = t("bbs.att.hint", { max: size(activeMax()) });
      const f = file.files && file.files[0];
      if (f && f.size > activeMax()) { toast(t("bbs.att.toolarge", { max: size(activeMax()) }), "warn"); file.value = ""; showFile(); return; }
      update7pPreview();
    });
    splitMode.addEventListener("change", () => {
      splitNum.value = splitMode.value === "lines" ? "60" : "3";
      update7pPreview();
    });
    splitNum.addEventListener("input", update7pPreview);
    const showFile = () => {
      const f = file.files && file.files[0];
      fname.textContent = f ? `${f.name} (${size(f.size)})` : t("files.none");
      clear.hidden = !f;
      update7pPreview();
    };
    file.addEventListener("change", () => {
      const f = file.files && file.files[0];
      if (f && f.size > activeMax()) { toast(t("bbs.att.toolarge", { max: size(activeMax()) }), "warn"); file.value = ""; }
      showFile();
    });
    showFile();
    const pick = el("div", { class: "file-pick" }, btn(t("files.choose"), () => file.click(), "btn", "file"), fname, clear, file);
    formDialog(t(prefill.title ? "bbs.reply.title" : "bbs.new.title"),
      [field(t("bbs.rubric"), rubric), field(t("bbs.dist"), dist), field(t("bbs.title"), title),
       field(t("mail.body"), body),
       field(t("bbs.attachment"), el("div", {}, pick, spBox, attHint))],
      t("bbs.save"), async () => {
        const f = file.files && file.files[0];
        const msg = { rubric: Number(rubric.value), dist: dist.value, title: title.value, body: body.value };
        if (f) {
          let up;
          try {
            const upUrl = encode7p.checked ? "/api/bbs/upload?mode=7plus" : "/api/bbs/upload";
            const resp = await fetch(upUrl, { method: "POST", credentials: "same-origin",
              headers: { "Content-Type": "application/octet-stream", "X-CSRF-Token": state.csrf }, body: f });
            up = { ok: resp.ok, status: resp.status, data: await resp.json().catch(() => ({})) };
          } catch (e) { up = { ok: false, data: {} }; }
          if (up.status === 401 && state.onUnauthorized) { state.onUnauthorized(); return up; }
          if (!up.ok || !up.data.token) return up;
          msg.attachment = up.data.token;
          msg.att_name = f.name;
          if (encode7p.checked) {
            msg.parts = splitMode.value === "parts" ? (Number(splitNum.value) || 0) : 0;
            msg.max_lines = splitMode.value === "lines" ? (Number(splitNum.value) || 60) : 60;
            const res = await api("/api/bbs/7plus/post", msg);
            if (res.data.ok) { page.rubric = Number(rubric.value); page.current = res.data.no; load(); }
            return res;
          }
        }
        const res = await api("/api/bbs/post", msg);
        if (res.data.ok) { page.rubric = Number(rubric.value); page.current = res.data.no; load(); }
        return res;
      }, true);
    if (prefill.title) { body.focus(); body.setSelectionRange(0, 0); }
  }

  function editSyncRubrics() {
    const sync = (page.info && page.info.sync) || {};
    const subscribed = new Set((sync.rubrics || []).map((s) => String(s).trim().toLowerCase()).filter(Boolean));
    // Alle bekannten Rubriken zusammenfuehren (Serverliste, lokale Rubriken und
    // bereits bestellte Namen), case-insensitiv eindeutig. Zaehler bevorzugt vom
    // Server, Rueckfall lokale Zaehlung, sonst "-".
    const map = new Map();
    const add = (name, count) => {
      const clean = String(name == null ? "" : name).trim();
      if (!clean) return;
      const key = clean.toLowerCase();
      const cur = map.get(key);
      if (!cur) map.set(key, { name: clean, count: count == null ? null : count });
      else if (cur.count == null && count != null) cur.count = count;
    };
    (sync.server_rubrics || []).forEach((r) => add(r && r.name, r && r.count));
    ((page.info && page.info.rubrics) || []).forEach((r) => add(r && r.name, r && r.count));
    (sync.rubrics || []).forEach((n) => add(n, null));
    const merged = [...map.values()].sort((a, b) => compareNames(a.name, b.name));

    const boxes = [];
    const list = el("div", { class: "sync-rubric-list" }, merged.map((r) => {
      const box = el("input", { type: "checkbox", value: r.name });
      box.checked = subscribed.has(r.name.toLowerCase());
      boxes.push(box);
      return el("label", { class: "sync-rubric-item" },
        box,
        el("span", { class: "sync-rubric-name", text: r.name }),
        el("span", { class: "count count-muted", text: r.count == null ? "-" : String(r.count) }));
    }));

    const tools = el("div", { class: "sync-rubric-tools" },
      btn(t("bbs.sync.rubrics.all"), () => boxes.forEach((b) => { b.checked = true; })),
      btn(t("bbs.sync.rubrics.none"), () => boxes.forEach((b) => { b.checked = false; })));

    const extra = el("input", { type: "text", class: "mono", autocomplete: "off", spellcheck: "false" });

    formDialog(t("bbs.sync.rubrics"), [
      merged.length ? tools : null,
      merged.length ? list : el("p", { class: "muted", text: t("bbs.sync.rubrics.empty") }),
      field(t("bbs.sync.rubrics.extra"), extra, t("bbs.sync.rubrics.extra_hint")),
    ], t("bbs.save"), async () => {
      const items = [];
      const seen = new Set();
      const push = (s) => {
        const clean = String(s == null ? "" : s).trim();
        if (!clean) return;
        const key = clean.toLowerCase();
        if (seen.has(key)) return;
        seen.add(key);
        items.push(clean);
      };
      boxes.forEach((b) => { if (b.checked) push(b.value); });
      extra.value.split(/[\s,;]+/).forEach(push);
      const res = await api("/api/bbs/sync_rubrics", { rubrics: items });
      if (res.ok && res.data.ok) load();
      return res;
    });
  }

  function newRubric() {
    const name = el("input", { type: "text", required: true, maxlength: "30", class: "mono" });
    formDialog(t("bbs.rubric.new"), [field(t("bbs.rubric"), name, t("bbs.rubric.hint"))], t("bbs.rubric.create"), async () => {
      const res = await api("/api/bbs/rubric", { name: name.value });
      if (res.data.ok) { page.rubric = res.data.id; load(); }
      return res;
    });
  }

  function editMybbs() {
    const inp = el("input", { type: "text", class: "mono", required: true, maxlength: "40",
      value: (page.info && page.info.mybbs) || "" });
    formDialog(t("bbs.mybbs"), [field(t("bbs.mybbs.label"), inp, t("bbs.mybbs.hint"))], t("bbs.save"), async () => {
      const res = await api("/api/bbs/mybbs", { mybbs: inp.value.trim().toUpperCase() });
      if (res.ok && res.data.ok) load();
      return res;
    });
  }

  page.onEvent = debounce((kind) => { if (kind === "activity") load(); }, 1500);
  page.destroy = () => { page.destroyed = true; };
  load();
  return page;
}

// -- Convers ---------------------------------------------------------------------
const CONV_BADGE = {
  connected: ["ok", "state.connected"],
  calling: ["warn", "state.connecting"],
  incoming: ["warn", "state.connecting"],
  disconnected: ["neutral", "state.disconnected"],
  idle: ["neutral", "state.idle"],
};

function convBubble(e) {
  let own = e.kind === "out";
  let sender = e.sender;
  let body = e.text;
  let stnCls = "";
  if (!own) {
    const parsed = extractCallsign(e.text);
    if (parsed) { sender = parsed.call; body = parsed.rest || e.text; }
    if (parsed && isOwnCall(parsed.call)) own = true;
    else stnCls = stationColorClass(sender);
  }
  return el("li", { class: `bubble ${own ? "bubble-own" : "bubble-in"}${stnCls ? " " + stnCls : ""}` },
    el("div", { class: "bubble-head" },
      el("span", { class: "call", text: own ? t("chat.me") : sender }),
      el("time", { text: hhmm(e.ts) })),
    el("div", { class: "bubble-text", text: body }));
}

// Eintrag einer Funkverbindung zum Convers-Raum: Chat-Eintraege als Blase,
// Raumzeilen (Textzeilen mit Tag rx/tx/info) als Blase bzw. Verlaufszeile
const HIST_RE = /^\d{2}\.\d{2}\.?(\d{2})?\s+\d{2}:\d{2}\s/;
function convEntry(e) {
  // Server markierte Klartextzeile (System, Tabelle, Hilfe): keine Blase
  if (e.plain) return el("li", { class: "conv-plain", text: e.text });
  // Ansagen des Raums (***) nie als Blase, auch wenn sie vor dem HELLO als
  // Chat-Eintrag ankamen
  if (e.kind === "in" && /^\s*\*\*\*/.test(e.text)) return el("li", { class: "conv-info", text: e.text });
  if (e.kind === "in" || e.kind === "out") return convBubble(e);
  if (e.tag === "info") return el("li", { class: "conv-info", text: e.text });
  if (e.tag === "tx") {
    const parsed = extractCallsign(e.text);
    return convBubble({ kind: "out", text: parsed ? parsed.rest : e.text, ts: e.ts });
  }
  if (e.tag === "rx" && isPlainLine(e.text)) {
    // Raumzeile ohne Teilnehmer-Chatform (*, Tabelle, Fortsetzung): Klartext
    return el("li", { class: "conv-plain", text: e.text });
  }
  if (HIST_RE.test(e.text)) {
    const li = convHistoryNode(e.text);
    li.classList.add("conv-line");
    return li;
  }
  return convBubble({ kind: "in", sender: "", text: e.text, ts: e.ts });
}

function convHistoryNode(line) {
  const parsed = extractCallsign(line);
  if (!parsed) return el("li", { text: line });
  const cls = stationColorClass(parsed.call);
  return el("li", { class: cls || null },
    el("span", { class: "stn-call mono", text: parsed.call }), " ", el("span", { text: parsed.rest }));
}

export function conversPage(main) {
  const page = { destroyed: false, chat: null, data: null, radioWin: null, radioStatus: null, convTarget: "", scrolled: false };
  const roomCard = el("div", { class: "stack" });
  const radioCard = el("div");
  const radioLog = el("ol", { class: "chat-log", "aria-live": "polite" });
  const radioForm = el("form", { class: "chat-input" });
  const radioHead = el("div", { class: "chat-head" });
  main.replaceChildren(roomCard, radioCard);

  async function load() {
    const [res, winsRes] = await Promise.all([api("/api/convers"), api("/api/windows")]);
    if (!res.ok || page.destroyed) return;
    const d = res.data;
    const wasJoined = page.data && page.data.joined;
    page.data = d;
    const targets = d.connect_targets || (state.status && state.status.connect_targets) || [];
    const convTarget = (targets.find((c) => c.kind === "convers") || {}).call
      || d.connect_default || (state.status && state.status.connect_default) || "";
    page.convTarget = convTarget;
    const radioWins = (winsRes.ok && winsRes.data.windows || []).filter((w) => w.kind === "radio");
    let match = null;
    if (convTarget) {
      const base = convTarget.toUpperCase().split("-")[0];
      match = radioWins.find((w) => (w.call || w.target || "").toUpperCase().split("-")[0] === base
        && (w.status === "connected" || w.status === "calling" || w.status === "incoming"))
        || (page.radioWin !== null ? radioWins.find((w) => w.index === page.radioWin) : null)
        || radioWins.find((w) => (w.call || w.target || "").toUpperCase().split("-")[0] === base)
        || null;
      page.radioWin = match ? match.index : null;
      page.radioStatus = match ? match.status : null;
    }
    renderRadio(d, convTarget, match);
    if (!d.room_enabled) {
      if (page.chat) { page.chat.destroy(); page.chat = null; }
      if (convTarget) roomCard.replaceChildren();
      else roomCard.replaceChildren(card(t("conv.room"), "users", el("p", { class: "msg msg-info", text: t("conv.room.off") })));
      return;
    }
    const info = el("div", { class: "room-info" },
      el("p", {}, el("strong", { text: t("conv.channel") }), " ", el("span", { class: "mono", text: d.channel }),
        " · ", el("span", { class: "mono", text: d.room_call })),
      el("p", {}, el("strong", { text: t("conv.topic") }), " ", el("span", { text: d.topic || t("common.none") })),
      el("div", { class: "segmented chips" }, el("span", { class: "muted", text: t("conv.members", { n: d.members.length }) }),
        d.members.map((n) => el("span", { class: "chip mono", text: n }))));
    if (d.joined) {
      if (!page.chat || !wasJoined) {
        const box = el("div", { class: "conv-chat" });
        roomCard.replaceChildren(cardWithActions(t("conv.room"), "users", null, info), box);
        if (page.chat) page.chat.destroy();
        page.chat = chatPage(box, "room");
        page.info = info;
      } else {
        page.info.replaceWith(info);
        page.info = info;
      }
      return;
    }
    if (page.chat) { page.chat.destroy(); page.chat = null; }
    // neueste Zeilen unten und sichtbar (die Liste scrollt in sich);
    // wer hochgeblaettert hat, bleibt dort
    const old = roomCard.querySelector(".plain-log");
    const keep = old && old.scrollHeight - old.scrollTop - old.clientHeight > 40 ? old.scrollTop : null;
    const histList = d.history.length ? el("ol", { class: "plain-log" }, d.history.map(convHistoryNode)) : null;
    roomCard.replaceChildren(cardWithActions(t("conv.room"), "users",
      btn(t("conv.join"), join, "btn btn-primary", "plus"), info,
      el("h3", { text: t("conv.history") }),
      histList || el("p", { class: "empty", text: t("conv.history.empty") })));
    if (histList) histList.scrollTop = keep !== null ? keep : histList.scrollHeight;
  }

  function renderRadio(d, convTarget, win) {
    if (!convTarget) {
      if (d.radio_channels && d.radio_channels.length) {
        radioCard.replaceChildren(card(t("conv.radio"), "radio",
          el("p", { class: "muted", text: t("conv.radio.active", { channels: d.radio_channels.join(", ") }) })));
      } else {
        radioCard.replaceChildren();
      }
      return;
    }
    const status = win ? win.status : "idle";
    const active = status === "connected" || status === "calling" || status === "incoming";
    const [bKind, bKey] = CONV_BADGE[status] || ["neutral", "state.idle"];
    const actionBtn = active
      ? btn(t("chat.disconnect"), () => disconnectRadio(win.index), "btn btn-small btn-danger")
      : btn(t("conv.radio.join"), () => joinRadio(convTarget), "btn btn-small btn-primary", "plus");
    radioHead.replaceChildren(
      el("div", { class: "chat-title" },
        el("span", { class: "call", text: (win && (win.call || win.target)) || convTarget }),
        badge(bKind, t(bKey))),
      el("div", { class: "segmented" }, actionBtn));
    if (win) {
      renderRadioForm(win);
      // Karte nur beim Fensterwechsel neu bauen: Umhaengen des Formulars
      // nimmt dem Eingabefeld sonst den Fokus
      if (page.cardWin !== win.index || !radioCard.contains(radioForm)) {
        page.cardWin = win.index;
        radioCard.replaceChildren(card(t("conv.radio"), "radio",
          el("div", { class: "conv-chat" }, el("div", { class: "chat" }, radioHead, radioLog, radioForm))));
      }
      loadRadioView();
    } else {
      page.cardWin = null;
      page.formWin = null;
      radioCard.replaceChildren(card(t("conv.radio"), "radio",
        radioHead));
    }
  }

  function renderRadioForm(win) {
    // gleiches Fenster: Formular behalten, sonst ginge der angefangene Satz
    // bei jeder neuen Zeile im Raum verloren (Betreiber 05.12.2026)
    if (page.formWin === win.index && radioForm.querySelector("input")) return;
    page.formWin = win.index;
    const textIn = el("input", { type: "text", autocomplete: "off", "aria-label": t("chat.text"),
      placeholder: t("chat.placeholder") });
    const submit = el("button", { class: "btn btn-primary", type: "submit" }, icon("send"), el("span", { text: t("chat.send") }));
    const prevFocus = document.activeElement && radioForm.contains(document.activeElement);
    radioForm.replaceChildren(textIn, submit);
    radioForm.onsubmit = async (ev) => {
      ev.preventDefault();
      const text = textIn.value;
      if (!text.trim()) return;
      textIn.value = "";
      submit.disabled = true;
      const r = await api("/api/window/input", { index: win.index, text });
      submit.disabled = false;
      if (!r.ok || r.data.ok === false) toastLines(r.data.lines, t("cmd.error"));
      textIn.focus();
      await loadRadioView();
    };
    if (prevFocus) textIn.focus();
  }

  async function loadRadioView() {
    if (page.radioWin === null || page.destroyed) return;
    const idx = page.radioWin;
    const res = await api(`/api/window?index=${idx}&chat_only=1`);
    if (!res.ok || page.destroyed || idx !== page.radioWin) return;
    const w = res.data.window;
    if (w.unread) api("/api/window/seen", { index: w.index });
    if (w.status !== page.radioStatus) {
      page.radioStatus = w.status;
      const active = w.status === "connected" || w.status === "calling" || w.status === "incoming";
      const [bKind, bKey] = CONV_BADGE[w.status] || ["neutral", "state.idle"];
      const actionBtn = active
        ? btn(t("chat.disconnect"), () => disconnectRadio(w.index), "btn btn-small btn-danger")
        : btn(t("conv.radio.join"), () => joinRadio(page.convTarget || w.call || w.target), "btn btn-small btn-primary", "plus");
      radioHead.replaceChildren(
        el("div", { class: "chat-title" },
          el("span", { class: "call", text: w.call || w.target || page.convTarget || "" }),
          badge(bKind, t(bKey))),
        el("div", { class: "segmented" }, actionBtn));
    }
    const atBottom = radioLog.scrollHeight - radioLog.scrollTop - radioLog.clientHeight < 40;
    radioLog.replaceChildren(...res.data.entries.map(convEntry));
    if (atBottom || !page.scrolled) { radioLog.scrollTop = radioLog.scrollHeight; page.scrolled = true; }
  }

  async function joinRadio(call) {
    const res = await api("/api/radio/connect", { call, port: "" });
    if (!res.ok || res.data.ok === false) {
      toastLines(res.data.lines, t("cmd.error"));
      return;
    }
    if (res.data.window) page.radioWin = res.data.window;
    await load();
  }

  async function disconnectRadio(idx) {
    const res = await api("/api/window/input", { index: idx, text: ":d" });
    if (!res.ok || res.data.ok === false) toastLines(res.data.lines, t("cmd.error"));
    await load();
  }

  async function join() {
    const res = await post("/api/convers/join", {}, t("conv.joined"));
    if (res.data.ok) load();
  }

  const reload = debounce(load, 800);
  const reloadRadio = debounce(loadRadioView, 150);
  page.onEvent = (kind, data) => {
    if (page.chat && page.chat.onEvent) page.chat.onEvent(kind, data);
    if (kind === "window") {
      if (page.radioWin !== null && data.index === page.radioWin) reloadRadio();
      if (data.kind === "room" || (data.kind === "room_history" && !(page.data && page.data.joined))
        || (page.data && data.index === page.data.window)) reload();
    }
  };
  page.onStatus = () => { if (page.chat && page.chat.onStatus) page.chat.onStatus(); };
  page.destroy = () => { page.destroyed = true; if (page.chat) page.chat.destroy(); };
  load();
  return page;
}

// -- Rundruf & Bake ------------------------------------------------------------------
const BC_FILTER_KEY = "gnos-bc-filter";

function localDateStr(d = new Date()) {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

// Suchwoerter im Rundruftext als <mark class="bc-hit"> hervorheben (nur DOM-Knoten).
function highlightText(text, query) {
  const words = [...new Set(String(query || "").trim().toLowerCase().split(/\s+/).filter(Boolean))];
  if (!words.length || !text) return el("span", { text });
  const lower = text.toLowerCase();
  const spans = [];
  for (const w of words) {
    let idx = 0;
    while ((idx = lower.indexOf(w, idx)) !== -1) {
      spans.push([idx, idx + w.length]);
      idx += w.length;
    }
  }
  if (!spans.length) return el("span", { text });
  spans.sort((a, b) => a[0] - b[0] || b[1] - a[1]);
  const merged = [];
  for (const [s, e] of spans) {
    const last = merged[merged.length - 1];
    if (last && s <= last[1]) last[1] = Math.max(last[1], e);
    else merged.push([s, e]);
  }
  const nodes = [];
  let pos = 0;
  for (const [s, e] of merged) {
    if (s > pos) nodes.push(document.createTextNode(text.slice(pos, s)));
    nodes.push(el("mark", { class: "bc-hit", text: text.slice(s, e) }));
    pos = e;
  }
  if (pos < text.length) nodes.push(document.createTextNode(text.slice(pos)));
  return el("span", {}, ...nodes);
}

export function broadcastPage(main) {
  const page = { destroyed: false, pinTimer: null };
  let reqSeq = 0;
  const listBox = el("div", { class: "bc-list" });
  const blockList = el("div", { class: "bc-block-list" });
  const blockSection = el("details", { class: "bc-block", hidden: true },
    el("summary", { text: t("bc.block.title") }), blockList);
  const digi = el("span");
  const text = el("input", { type: "text", maxlength: "200", autocomplete: "off", "aria-label": t("bc.text"), placeholder: t("bc.text") });
  const prioChk = el("input", { type: "checkbox" });
  const prioLbl = el("label", { class: "bc-prio-chk" }, prioChk, el("span", { text: t("bc.prio") }));
  const beacon = el("input", { type: "text", maxlength: "200", autocomplete: "off", "aria-label": t("bc.beacon.text"), placeholder: t("bc.beacon.default") });

  const qInput = el("input", {
    type: "search",
    class: "bc-filter-q input-small",
    maxlength: "80",
    autocomplete: "off",
    placeholder: t("bc.filter.q"),
    "aria-label": t("bc.filter.q"),
  });
  const callList = el("datalist", { id: "bc-filter-calls" });
  const callInput = el("input", {
    type: "text",
    class: "bc-filter-call input-small",
    maxlength: "20",
    autocomplete: "off",
    spellcheck: "false",
    list: "bc-filter-calls",
    placeholder: t("bc.filter.call"),
    "aria-label": t("bc.filter.call"),
    title: t("bc.filter.call.hint"),
  });
  const andSpan = el("span", {
    class: "bc-filter-and",
    text: "+",
    title: t("bc.filter.and"),
    "aria-label": t("bc.filter.and"),
  });
  const call2Input = el("input", {
    type: "text",
    class: "bc-filter-call input-small",
    maxlength: "20",
    autocomplete: "off",
    spellcheck: "false",
    list: "bc-filter-calls",
    placeholder: t("bc.filter.call2"),
    "aria-label": t("bc.filter.call2"),
    title: t("bc.filter.call.hint"),
  });
  const fromInput = el("input", { type: "date", "aria-label": t("bc.filter.from.aria") });
  const toInput = el("input", { type: "date", "aria-label": t("bc.filter.to.aria") });
  const todayBtn = btn(t("bc.filter.today"), () => setDatePreset("today"), "btn btn-small");
  const weekBtn = btn(t("bc.filter.week"), () => setDatePreset("week"), "btn btn-small");
  const allBtn = btn(t("bc.filter.all"), () => setDatePreset("all"), "btn btn-small");
  const resetBtn = btn(t("bc.filter.reset"), () => clearFilter(), "btn btn-small bc-filter-clear");
  const countSpan = el("span", { class: "bc-filter-count mono muted" });

  const filterBar = el("div", { class: "bc-filter", role: "search", "aria-label": t("bc.filter.bar") },
    qInput,
    el("div", { class: "bc-filter-calls" }, callInput, andSpan, call2Input),
    callList,
    el("label", { class: "bc-filter-date" }, el("span", { text: t("bc.filter.from") }), fromInput),
    el("label", { class: "bc-filter-date" }, el("span", { text: t("bc.filter.to") }), toInput),
    el("div", { class: "segmented bc-filter-presets" }, todayBtn, weekBtn, allBtn),
    resetBtn,
    countSpan);

  try {
    const saved = JSON.parse(sessionStorage.getItem(BC_FILTER_KEY) || "null");
    if (saved && typeof saved === "object") {
      if (typeof saved.q === "string") qInput.value = saved.q;
      if (typeof saved.call === "string") callInput.value = saved.call.toUpperCase();
      if (typeof saved.call2 === "string") call2Input.value = saved.call2.toUpperCase();
      if (typeof saved.from === "string") fromInput.value = saved.from;
      if (typeof saved.to === "string") toInput.value = saved.to;
    }
  } catch (e) { /* privat */ }

  function currentFilter() {
    return {
      q: qInput.value.trim(),
      call: callInput.value.trim().toUpperCase(),
      call2: call2Input.value.trim().toUpperCase(),
      from: fromInput.value,
      to: toInput.value,
    };
  }

  function saveFilter() {
    const f = currentFilter();
    try {
      if (f.q || f.call || f.call2 || f.from || f.to) sessionStorage.setItem(BC_FILTER_KEY, JSON.stringify(f));
      else sessionStorage.removeItem(BC_FILTER_KEY);
    } catch (e) { /* privat */ }
  }

  function updateFilterUi() {
    const f = currentFilter();
    const hasFilter = !!(f.q || f.call || f.call2 || f.from || f.to);
    const today = localDateStr();
    const weekStartDate = new Date();
    weekStartDate.setDate(weekStartDate.getDate() - 6);
    const weekStart = localDateStr(weekStartDate);
    todayBtn.setAttribute("aria-pressed", String(f.from === today && f.to === today));
    weekBtn.setAttribute("aria-pressed", String(f.from === weekStart && f.to === today));
    allBtn.setAttribute("aria-pressed", String(!f.from && !f.to));
    resetBtn.hidden = !hasFilter;
    resetBtn.disabled = !hasFilter;
  }

  function clearInvalid(inputs = [qInput, callInput, call2Input, fromInput, toInput]) {
    for (const inp of inputs) inp.removeAttribute("aria-invalid");
  }

  function setDatePreset(kind) {
    if (kind === "today") {
      const today = localDateStr();
      fromInput.value = today;
      toInput.value = today;
    } else if (kind === "week") {
      const d = new Date();
      const today = localDateStr(d);
      d.setDate(d.getDate() - 6);
      fromInput.value = localDateStr(d);
      toInput.value = today;
    } else {
      fromInput.value = "";
      toInput.value = "";
    }
    clearInvalid([fromInput, toInput]);
    saveFilter();
    updateFilterUi();
    load();
  }

  function clearFilter() {
    qInput.value = "";
    callInput.value = "";
    call2Input.value = "";
    fromInput.value = "";
    toInput.value = "";
    clearInvalid();
    saveFilter();
    updateFilterUi();
    load();
  }

  const debouncedLoad = debounce(() => load(), 300);
  qInput.addEventListener("input", () => {
    clearInvalid([qInput]);
    saveFilter();
    updateFilterUi();
    debouncedLoad();
  });
  qInput.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter") { ev.preventDefault(); load(); }
    else if (ev.key === "Escape") {
      ev.preventDefault();
      qInput.value = "";
      clearInvalid([qInput]);
      saveFilter();
      updateFilterUi();
      load();
    }
  });
  for (const inp of [callInput, call2Input]) {
    inp.addEventListener("input", () => {
      clearInvalid([inp]);
      saveFilter();
      updateFilterUi();
      debouncedLoad();
    });
    inp.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") { ev.preventDefault(); load(); }
    });
  }
  for (const inp of [fromInput, toInput]) {
    inp.addEventListener("change", () => {
      clearInvalid([fromInput, toInput]);
      saveFilter();
      updateFilterUi();
      load();
    });
  }
  updateFilterUi();

  main.replaceChildren(
    el("div", { class: "split" },
      card(t("bc.send"), "broadcast",
        el("form", { class: "cmdbox", onsubmit: async (ev) => {
          ev.preventDefault();
          if (!text.value.trim()) return;
          const r = await post("/api/broadcast/send", { text: text.value, prio: prioChk.checked }, t("bc.sent"));
          if (r.data.ok) { text.value = ""; prioChk.checked = false; load(); }
        } }, text, prioLbl, el("button", { class: "btn btn-primary", type: "submit" }, icon("send"), el("span", { text: t("chat.send") }))),
        el("p", { class: "hint", text: t("bc.hint") })),
      card(t("bc.beacon"), "radio",
        el("form", { class: "cmdbox", onsubmit: async (ev) => {
          ev.preventDefault();
          await post("/api/beacon/send", { text: beacon.value }, t("bc.beacon.sent"));
          beacon.value = "";
        } }, beacon, el("button", { class: "btn", type: "submit", text: t("bc.beacon.go") })),
        el("p", { class: "hint", text: t("bc.beacon.hint") }), digi)),
    cardWithActions(t("bc.list"), "list",
      btn(t("bc.clear"), () => confirmDialog(t("bc.clear.q"), t("bc.clear"), async () => { await post("/api/broadcast/clear", {}); load(); }),
        "btn btn-small btn-danger bc-action-compact", "trash"),
      filterBar,
      listBox,
      blockSection));

  async function load() {
    const seq = ++reqSeq;
    const f = currentFilter();
    const params = new URLSearchParams();
    if (f.q) params.set("q", f.q);
    if (f.call) params.set("call", f.call);
    if (f.call2) params.set("call2", f.call2);
    if (f.from) params.set("from", f.from);
    if (f.to) params.set("to", f.to);
    const qs = params.toString();
    const res = await api(qs ? `/api/broadcasts?${qs}` : "/api/broadcasts");
    if (page.destroyed || seq !== reqSeq) return;
    if (!res.ok) {
      if (res.status === 400) {
        const errField = res.data && res.data.error;
        clearInvalid();
        if (errField === "q") {
          qInput.setAttribute("aria-invalid", "true");
        } else if (errField === "call") {
          callInput.setAttribute("aria-invalid", "true");
        } else if (errField === "call2") {
          call2Input.setAttribute("aria-invalid", "true");
        } else if (errField === "date") {
          if (f.from) fromInput.setAttribute("aria-invalid", "true");
          if (f.to) toInput.setAttribute("aria-invalid", "true");
          if (!f.from && !f.to) {
            fromInput.setAttribute("aria-invalid", "true");
            toInput.setAttribute("aria-invalid", "true");
          }
        }
      }
      return;
    }
    clearInvalid();
    const d = res.data;
    const calls = Array.isArray(d.calls) ? d.calls : [];
    callList.replaceChildren(...calls.map((c) =>
      el("option", { value: c.call, text: `${c.call} (${c.count})` })));
    const total = d.total ?? d.broadcasts.length;
    const shown = d.shown ?? d.broadcasts.length;
    countSpan.textContent = t("bc.filter.count", { shown, total });
    const hasFilter = !!(f.q || f.call || f.call2 || f.from || f.to);
    const activeQ = (d.filter && d.filter.q) || "";

    digi.replaceChildren(el("div", { class: "segmented" }, el("span", { class: "muted", text: t("bc.digipeat") }),
      el("button", { class: "btn btn-small", type: "button", "aria-pressed": String(d.digipeat),
        onclick: async () => { await post("/api/digipeat", { on: !d.digipeat }); load(); } }, t(d.digipeat ? "common.on" : "common.off"))));
    const isAdmin = d.admin === true;
    const headers = [t("common.time"), t("mh.call"), t("bc.text"), [t("bc.dir"), "num"]];
    headers.push(t("common.actions"));
    listBox.replaceChildren(table(headers,
      d.broadcasts.map((b) => {
        const stnCls = b.dir !== "TX" ? stationColorClass(b.call) : "";
        const rowCls = [b.prio ? "row-prio" : "", b.pinned ? "row-pinned" : "", b.new ? "row-new" : "", b.uv ? "row-uv" : "", stnCls].filter(Boolean).join(" ") || null;
        const baseCall = String(b.call || "").trim().toUpperCase().split("-")[0];
        const cells = [
          el("td", { class: "mono muted", text: dateTime(b.ts) }),
          el("td", { class: "call" }, baseCall
            ? el("button", {
                type: "button",
                class: "bc-call-btn",
                text: b.call,
                title: t("bc.filter.bycall", { call: baseCall }),
                onclick: () => {
                  const c1 = callInput.value.trim().toUpperCase();
                  const c2 = call2Input.value.trim().toUpperCase();
                  if (c1 && c1 !== baseCall && !c2) {
                    call2Input.value = baseCall;
                    call2Input.removeAttribute("aria-invalid");
                  } else {
                    callInput.value = baseCall;
                    callInput.removeAttribute("aria-invalid");
                  }
                  saveFilter();
                  updateFilterUi();
                  load();
                },
              })
            : b.call),
          el("td", { class: "wrap" },
            b.prio ? badge("err", b.pinned ? `${t("bc.prio")} · 📌` : t("bc.prio")) : null, b.prio ? " " : null,
            b.new ? badge("warn", t("bc.new")) : null, b.new ? " " : null,
            linkifyText(b.text, (part) => highlightText(part, activeQ)),
            // wie im Terminal: Haken = vom Digipeater wiederholt, Pfeil = per Abgleich nachgeholt
            b.rep ? el("span", { class: "bc-rep", text: " ✓", title: t("bc.rep"), "aria-label": t("bc.rep") }) : null,
            b.sync ? el("span", { class: "bc-sync", text: " ↺", title: t("bc.sync"), "aria-label": t("bc.sync") }) : null,
            // ohne gnos-Pruefziffer (aeltere Version): blass mit Hinweis
            b.uv ? el("span", { class: "bc-uv", text: " (?)", title: t("bc.unverified"), "aria-label": t("bc.unverified") }) : null),
          el("td", { class: "num" }, badge(b.dir === "TX" ? "ok" : "neutral", b.dir === "TX" ? t("bc.tx") : t("bc.rx"))),
        ];
        cells.push(el("td", { class: "actions" },
          btn(t("bc.delete"), () => confirmDialog(t("bc.delete.q"), t("bc.delete"), async () => {
            await post("/api/broadcast/delete", { call: b.call, text: b.text, ts: b.ts });
            load();
          }), "btn btn-small bc-action-compact"),
          isAdmin ? btn(t("bc.block"), () => confirmDialog(t("bc.block.q"), t("bc.block"), async () => {
            await post("/api/broadcast/block", { call: b.call, text: b.text });
            load();
          }), "btn btn-small btn-danger bc-action-compact") : null));
        return el("tr", { class: rowCls }, ...cells);
      }),
      hasFilter ? t("bc.filter.empty") : t("bc.empty")));
    if (isAdmin) {
      blockSection.hidden = false;
      const blocks = Array.isArray(d.blocks) ? d.blocks : [];
      if (blocks.length) {
        blockList.replaceChildren(...blocks.map((blk) =>
          el("div", { class: "bc-block-row" },
            el("span", { class: "call", text: String(blk.call || "").trim().toUpperCase() || "?" }),
            el("span", { class: "wrap", text: String(blk.text || "") }),
            el("span", { class: "mono muted", text: dateTime(blk.ts) }),
            btn(t("bc.unblock"), () => confirmDialog(t("bc.unblock.q"), t("bc.unblock"), async () => {
              await post("/api/broadcast/unblock", { pattern: blk.pattern });
              load();
            }), "btn btn-small"))));
      } else {
        blockList.replaceChildren(el("p", { class: "empty", text: t("bc.block.empty") }));
      }
    } else {
      blockSection.hidden = true;
      blockList.replaceChildren();
    }
    if (page.pinTimer) { clearTimeout(page.pinTimer); page.pinTimer = null; }
    const nowSec = Date.now() / 1000;
    const prioTtl = 8 * 3600;
    const nextExp = d.broadcasts.filter((b) => b.pinned && b.ts)
      .map((b) => (b.ts + prioTtl) - nowSec)
      .filter((s) => s > 0)
      .sort((a, b) => a - b)[0];
    if (nextExp !== undefined) {
      page.pinTimer = setTimeout(() => { if (!page.destroyed) load(); }, Math.ceil((nextExp + 1) * 1000));
    }
    markSeen();
  }

  let pendingSeen = false;
  function markSeen() {
    if (document.visibilityState !== "visible") {
      pendingSeen = true;
      return;
    }
    pendingSeen = false;
    api("/api/broadcast/seen", {});
  }
  const onVisible = () => {
    if (document.visibilityState === "visible" && !page.destroyed && pendingSeen) {
      pendingSeen = false;
      api("/api/broadcast/seen", {});
    }
  };
  document.addEventListener("visibilitychange", onVisible);

  const reload = debounce(load, 150);
  page.onEvent = (kind, data) => { if (kind === "window" && data.kind === "broadcast") reload(); };
  page.destroy = () => {
    page.destroyed = true;
    document.removeEventListener("visibilitychange", onVisible);
    if (page.pinTimer) { clearTimeout(page.pinTimer); page.pinTimer = null; }
  };
  load();
  return page;
}

// -- Dateien -----------------------------------------------------------------------
export function filesPage(main) {
  const page = { destroyed: false };
  const sendBox = el("div", { class: "stack" });
  const progress = el("div");
  const listBox = el("div");
  const dirLine = el("p", { class: "muted mono" });
  main.replaceChildren(
    card(t("files.send"), "upload", sendBox, progress),
    cardWithActions(t("files.received"), "download", btn(t("common.reload"), () => load(), "btn btn-small", "refresh"), dirLine, listBox));

  async function load() {
    const [res, wins] = await Promise.all([api("/api/files"), api("/api/windows")]);
    if (!res.ok || page.destroyed) return;
    const d = res.data;
    dirLine.replaceChildren(
      el("span", { text: `${t("files.dir.label")} ` }),
      el("button", { class: "btn-link mono", type: "button", onclick: () => openDirModal() }, d.dir));
    const connected = (wins.data.windows || []).filter((w) => w.kind === "radio" && w.status === "connected");
    const sel = el("select", { "aria-label": t("files.to") }, connected.map((w) => el("option", { value: String(w.index), text: w.call || w.target })));
    const file = el("input", { type: "file", hidden: true });
    const fname = el("span", { class: "file-name muted", text: t("files.none") });
    file.addEventListener("change", () => { fname.textContent = file.files && file.files[0] ? `${file.files[0].name} (${size(file.files[0].size)})` : t("files.none"); });
    const pick = el("div", { class: "file-pick" }, btn(t("files.choose"), () => file.click(), "btn", "file"), fname, file);
    sendBox.replaceChildren(...(connected.length ? [
      el("form", { class: "cmdbox", onsubmit: async (ev) => {
        ev.preventDefault();
        const f = file.files && file.files[0];
        if (!f) return;
        const chosen = (wins.data.windows || []).find((w) => String(w.index) === sel.value);
        if (chosen && chosen.relay) { directOnlyNotice(); return; }
        if (f.size > d.max_size) { toast(t("files.toolarge", { max: size(d.max_size) }), "warn"); return; }
        let r;
        try {
          const resp = await fetch(`/api/files/upload?index=${sel.value}&name=${encodeURIComponent(f.name)}`, {
            method: "POST", credentials: "same-origin",
            headers: { "Content-Type": "application/octet-stream", "X-CSRF-Token": state.csrf }, body: f });
          r = { ok: resp.ok, data: await resp.json().catch(() => ({})) };
        } catch (e) { r = { ok: false, data: {} }; }
        toastLines(r.data.lines, r.ok ? t("chat.file.started") : t("cmd.error"));
        file.value = "";
        fname.textContent = t("files.none");
      } }, sel, pick, el("button", { class: "btn btn-primary", type: "submit" }, icon("send"), el("span", { text: t("files.send.go") }))),
      el("p", { class: "hint", text: t("files.send.hint", { max: size(d.max_size) }) })]
      : [el("p", { class: "empty", text: t("files.noconn") }), el("div", {}, btn(t("conv.radio.open"), () => go("radiochat"), "btn", "chat"))]));
    renderProgress();
    listBox.replaceChildren(table([t("files.name"), [t("files.size"), "num"], t("common.time"), ["", "num"]],
      d.files.map((f) => el("tr", {},
        el("td", { class: "mono wrap", text: f.name }),
        el("td", { class: "num", text: size(f.size) }),
        el("td", { class: "muted", text: dateTime(f.mtime) }),
        el("td", { class: "num" }, el("a", { class: "btn btn-small", href: `/api/files/get?name=${encodeURIComponent(f.name)}`, download: f.name },
          icon("download"), el("span", { text: t("files.download") }))))),
      t("files.empty")));
  }

  async function openDirModal() {
    const res = await api("/api/files");
    if (!res.ok || page.destroyed) return;
    const d = res.data;
    const dlg = document.getElementById("form-dialog");
    const content = d.files.length
      ? table([t("files.name"), [t("files.size"), "num"], t("common.time"), ["", "num"]],
          d.files.map((f) => el("tr", {},
            el("td", { class: "mono wrap", text: f.name }),
            el("td", { class: "num", text: size(f.size) }),
            el("td", { class: "muted", text: dateTime(f.mtime) }),
            el("td", { class: "num" }, el("a", { class: "btn btn-small", href: `/api/files/get?name=${encodeURIComponent(f.name)}`, download: f.name },
              icon("download"), el("span", { text: t("files.download") }))))))
      : el("p", { class: "empty", text: t("files.empty") });
    dlg.replaceChildren(el("div", { class: "stack" },
      el("h2", { text: t("files.received") }),
      el("p", { class: "muted mono wrap", text: d.dir }),
      content,
      el("div", { class: "dialog-actions" },
        el("button", { class: "btn", type: "button", onclick: () => dlg.close(), text: t("common.close") }))));
    dlg.showModal();
  }

  function renderProgress() {
    const list = (state.status && state.status.transfers) || [];
    progress.replaceChildren(...list.map((x) => el("p", { class: "msg msg-info" },
      el("span", { class: "call", text: x.call }), " ", el("span", { text: x.text }))));
  }

  page.onStatus = renderProgress;
  page.onEvent = debounce((kind) => { if (kind === "activity" || kind === "window") load(); }, 2000);
  page.destroy = () => { page.destroyed = true; };
  load();
  return page;
}

// -- Internet-Mail -------------------------------------------------------------------
export function internetPage(main) {
  const page = { destroyed: false };
  const prefill = state.internetPrefill || null;
  delete state.internetPrefill;
  const statusBox = el("div");
  const queueBox = el("div");
  const sysopBox = el("div");
  const to = el("input", { type: "email", required: true, autocomplete: "off", spellcheck: "false",
    placeholder: "name@example.org", value: (prefill && prefill.to) || "" });
  const subject = el("input", { type: "text", autocomplete: "off",
    value: (prefill && prefill.subject) || "" });
  const body = el("textarea", { rows: "8", required: true });
  const file = el("input", { type: "file", onchange: () => {
    file.setCustomValidity(file.files[0] && file.files[0].size > 20000 ? t("mail.attachment.limit") : "");
    file.reportValidity();
  } });
  const out = el("div", { class: "form-out" });
  const submit = el("button", { class: "btn btn-primary", type: "submit" }, icon("send"), el("span", { text: t("mail.send") }));
  const viaLine = el("p", { class: "hint" });
  main.replaceChildren(
    el("div", { class: "split" },
      card(t("inet.send"), "globe", el("form", { class: "stack", onsubmit: async (ev) => {
        ev.preventDefault();
        if (!ev.currentTarget.reportValidity()) return;
        submit.disabled = true;
        let attachment = null;
        const selected = file.files[0];
        if (selected) {
          if (selected.size > 20000) { file.setCustomValidity(t("mail.attachment.limit")); file.reportValidity(); submit.disabled = false; return; }
          const bytes = new Uint8Array(await selected.arrayBuffer());
          let binary = "";
          for (const byte of bytes) binary += String.fromCharCode(byte);
          attachment = { name: selected.name, data: btoa(binary) };
        }
        const r = await api("/api/internet/send", { to: to.value, subject: subject.value, body: body.value, attachment });
        submit.disabled = false;
        if (r.data.ok) { toastLines(r.data.lines, t("mail.saved")); to.value = ""; subject.value = ""; body.value = ""; file.value = ""; out.replaceChildren(); load(); }
        else out.replaceChildren(outputLines(r.data.lines && r.data.lines.length ? r.data.lines : [{ text: t("cmd.error"), tag: "warn" }]));
      } }, field(t("inet.to"), to), field(t("mail.subject"), subject), field(t("mail.body"), body),
      field(t("mail.attachment"), el("div", { class: "stack" }, file,
        el("p", { class: "hint", text: t("mail.attachment.limit") }))), viaLine, out,
        el("div", { class: "dialog-actions" }, submit))),
      el("div", { class: "stack" }, card(t("inet.status"), "monitor", statusBox), queueBox)),
    sysopBox);

  async function load() {
    const res = await api("/api/internet");
    if (!res.ok || page.destroyed) return;
    const d = res.data;
    viaLine.textContent = d.local ? t("inet.local") : d.forward ? t("inet.via", { call: d.forward }) : t("inet.none");
    statusBox.replaceChildren(outputLines(d.status));
    queueBox.replaceChildren(...(d.local ? [card(t("inet.queue"), "clock", outputLines(d.queue))] : []));
    if (!d.local) { sysopBox.replaceChildren(); return; }
    const call = el("input", { type: "text", class: "mono input-small", autocomplete: "off", placeholder: "DL1ABC", "aria-label": t("mh.call") });
    const sender = el("input", { type: "email", class: "input-small", autocomplete: "off", spellcheck: "false", placeholder: "name@example.org", "aria-label": t("inet.address") });
    const action = async (a, arg) => {
      const r = await api("/api/internet/action", { action: a, arg: arg || "" });
      result.replaceChildren(outputLines(r.data.lines || []));
      if (["enable", "disable", "reload", "grant", "reject", "allow", "deny"].includes(a)) load();
    };
    const result = el("div");
    const rejected = d.rejected && d.rejected.length
      ? outputLines(d.rejected)
      : el("p", { class: "empty", text: t("inet.rejected.none") });
    const userRows = (d.users || []).map((u) => el("tr", {},
      el("td", { class: "mono", text: u.call }),
      el("td", {}, badge(u.send ? "ok" : "muted", t(u.send ? "inet.users.send" : "inet.users.nosend"))),
      el("td", { text: u.daily_limit == null ? "-" : String(u.daily_limit) }),
      el("td", { text: (u.allowed_senders || []).join(", ") || "-" })));
    sysopBox.replaceChildren(el("div", { class: "stack" },
      card(t("inet.users"), "users",
        el("p", { class: "hint", text: t("inet.users.hint") }),
        table([t("inet.users.call"), t("inet.users.status"), t("inet.users.limit"), t("inet.users.allowed")],
          userRows, t("inet.users.none"))),
      card(t("inet.sysop"), "settings",
        el("div", { class: "segmented wrap-row" },
          ["status", "queue", "list", "requests", "test", "fetch"].map((a) => btn(t(`inet.a.${a}`), () => action(a))),
          btn(t("inet.a.enable"), () => action("enable"), "btn btn-small"),
          btn(t("inet.a.disable"), () => confirmDialog(t("inet.disable.q"), t("inet.a.disable"), () => action("disable")), "btn btn-small btn-danger"),
          btn(t("inet.a.reload"), () => action("reload"))),
        el("form", { class: "segmented wrap-row", onsubmit: (ev) => ev.preventDefault() },
          el("span", { class: "muted", text: t("inet.user") }), call,
          ["grant", "reject"].map((a) => btn(t(`inet.a.${a}`), () => { if (call.value.trim()) action(a, call.value.trim().toUpperCase()); }))),
        el("form", { class: "segmented wrap-row", onsubmit: (ev) => ev.preventDefault() },
          el("span", { class: "muted", text: t("inet.address") }), sender,
          ["allow", "deny"].map((a) => btn(t(`inet.a.${a}`), () => {
            const address = sender.value.trim();
            if (!address) return;
            const target = call.value.trim().toUpperCase();
            action(a, target ? `${target} ${address}` : address);
          }))),
        el("p", { class: "hint", text: t("inet.sysop.hint") }), result),
      card(t("inet.rejected"), "monitor",
        el("p", { class: "hint", text: t("inet.rejected.hint") }), rejected)));
  }

  page.onEvent = debounce((kind) => { if (kind === "mail") load(); }, 1000);
  page.destroy = () => { page.destroyed = true; };
  load();
  if (prefill && (prefill.to || prefill.subject)) {
    (prefill.to ? (prefill.subject ? body : subject) : to).focus();
  }
  return page;
}

// -- Funk-Ports & Modem -------------------------------------------------------------
function dcdBadge(p) {
  if (!p.running) return badge("neutral", t("state.off"));
  if (p.connected.length) return badge("ok", t("state.connected"));
  if (p.links) return badge("warn", t("state.connecting"));
  if (p.dcd === "busy") return badge("warn", t("state.busy"));
  if (p.dcd === "free") return badge("ok", t("state.free"));
  return badge("neutral", t("state.unknown"));
}

function showHamnetKeyDialog(call, secret) {
  const dlg = document.getElementById("form-dialog");
  const keyBox = el("div", { class: "hn-key-box mono", tabindex: "0", text: secret });
  const selectKeyText = () => {
    const range = document.createRange();
    range.selectNodeContents(keyBox);
    const sel = window.getSelection();
    if (sel) { sel.removeAllRanges(); sel.addRange(range); }
  };
  const copyBtn = btn(t("hn.copy"), async () => {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      try {
        await navigator.clipboard.writeText(secret);
        toast(t("hn.copied"), "ok");
        return;
      } catch (e) { /* Rueckfall: Text markieren */ }
    }
    selectKeyText();
    toast(t("hn.copy.select"), "info");
  }, "btn btn-primary");
  dlg.replaceChildren(el("div", { class: "stack" },
    el("h2", { text: t("hn.key.title", { call }) }),
    keyBox,
    el("p", { class: "hint", text: t("hn.key.hint") }),
    el("div", { class: "dialog-actions" },
      copyBtn,
      el("button", { class: "btn", type: "button", onclick: () => dlg.close(), text: t("common.close") }))));
  dlg.showModal();
}

function hamnetClientState(c) {
  if (c.state === "no_key") return badge("neutral", t("hn.state.no_key"));
  if (c.login === "refused") return badge("err", t("hn.state.refused"));
  if (c.connected && c.login === "ok") return badge("ok", t("hn.state.ok"));
  if (c.connected) return badge("warn", t("hn.state.connected"));
  return badge("neutral", t("hn.state.disconnected"));
}

export function portsPage(main) {
  const page = { destroyed: false };
  const portsBox = el("div", { class: "stack" });
  const out = el("div");
  const hamnetBox = el("div", { class: "stack" });
  const blockBox = el("div", { class: "stack" });
  let hamnetData = null;
  let blockData = null;
  let lastHamnetLoad = 0;
  let lastBlockLoad = 0;
  let reloadTimer = null;

  const setupHint = card("", null, el("p", { class: "msg msg-info" },
    el("span", { text: t("port.setup_hint") + " " }),
    el("a", { href: "#settings", text: t("port.setup_link") })));

  main.replaceChildren(setupHint, portsBox, out, hamnetBox, blockBox);

  const renderPorts = () => {
    const ports = (state.status && state.status.ports) || [];
    portsBox.replaceChildren(...(ports.length ? ports.map((p) => {
      const sel = el("select", { "aria-label": t("port.modem.set") }, ["auto", "mercury", "direwolf"].map((m) =>
        el("option", { value: m, text: t(`port.m.${m}`), selected: p.setting === m ? true : null })));
      return cardWithActions(p.name, "antenna",
        el("div", { class: "segmented" }, dcdBadge(p),
          btn(t(p.running ? "port.off" : "port.on"), async () => {
            if (p.running) confirmDialog(t("port.off.q", { name: p.name }), t("port.off"), () => post("/api/ports/action", { port: p.name, action: "off" }));
            else await post("/api/ports/action", { port: p.name, action: "on" });
          }, p.running ? "btn btn-small btn-danger" : "btn btn-small btn-primary")),
        el("dl", { class: "facts" },
          el("dt", { text: t("port.kind") }), el("dd", { text: portKind(p.kind) || t("common.none") }),
          el("dt", { text: t("port.modem") }), el("dd", { text: p.modem }),
          el("dt", { text: t("port.links") }), el("dd", { text: `${p.links} / ${p.max_links}` }),
          el("dt", { text: t("port.peers") }), el("dd", { class: "mono", text: p.peers.join(", ") || t("common.none") }),
          el("dt", { text: t("port.channel") }), el("dd", { text: p.dcd === "busy" ? t("state.busy") : p.dcd === "free" ? t("state.free") : t("state.unknown") })),
        // HAMNET hat kein Modem: keine Modem-Auswahl
        p.kind === "HAMNET" ? null : el("form", { class: "segmented", onsubmit: async (ev) => { ev.preventDefault();
          const r = await post("/api/modem", { port: p.name, mode: sel.value }); out.replaceChildren(outputLines(r.data.lines || [])); } },
          el("label", { class: "muted", text: t("port.modem.set") }), sel, el("button", { class: "btn btn-small", type: "submit", text: t("common.apply") })),
        p.kind === "HAMNET" ? null : el("p", { class: "hint", text: t("port.modem.hint") }));
    }) : [card("", null, el("p", { class: "empty", text: t("ov.ports.none") }))]));
  };

  const renderHamnet = () => {
    if (page.destroyed) return;
    const cards = [];
    const srv = hamnetData && hamnetData.server;
    if (srv) {
      const stations = srv.stations || [];
      const callInput = el("input", {
        type: "text", class: "mono input-small", autocomplete: "off",
        spellcheck: "false", placeholder: "DL3MC", "aria-label": t("hn.call")
      });
      const addBtn = el("button", { class: "btn btn-primary btn-small", type: "submit", text: t("hn.add") });
      const stationAction = async (action, call) => {
        const res = await api("/api/hamnet/station", { action, call });
        if (!res.ok || res.data.ok === false) {
          toast((res.data && res.data.error) || t("cmd.error"), "err");
          return;
        }
        if (action === "remove") toast(t("hn.removed", { call: res.data.call || call }), "ok");
        else if (res.data.key) showHamnetKeyDialog(res.data.call || call, res.data.key);
        loadHamnet();
      };
      cards.push(card(t("hn.server.title"), "key",
        table([t("hn.col.call"), t("hn.col.key"), t("hn.col.online"), t("hn.col.actions")],
          stations.map((s) => el("tr", {},
            el("td", { class: "call", text: s.call }),
            el("td", {}, badge(s.key ? "ok" : "neutral", s.key ? t("hn.yes") : t("hn.no"))),
            el("td", {}, s.online
              ? [badge("ok", t("hn.online")), s.addr ? " " : null, s.addr ? el("span", { class: "mono muted", text: s.addr }) : null]
              : badge("neutral", t("hn.offline"))),
            el("td", {}, el("div", { class: "segmented wrap-row" },
              btn(t("hn.renew"), () => confirmDialog(t("hn.renew.q", { call: s.call }), t("hn.renew"), () => stationAction("renew", s.call))),
              btn(t("hn.remove"), () => confirmDialog(t("hn.remove.q", { call: s.call }), t("hn.remove"), () => stationAction("remove", s.call)), "btn btn-small btn-danger"))))),
          t("hn.empty")),
        el("form", { class: "segmented wrap-row", onsubmit: async (ev) => {
          ev.preventDefault();
          const call = callInput.value.trim().toUpperCase();
          if (!call) { callInput.focus(); return; }
          addBtn.disabled = true;
          const res = await api("/api/hamnet/station", { action: "add", call });
          addBtn.disabled = false;
          if (!res.ok || res.data.ok === false) {
            toast((res.data && res.data.error) || t("cmd.error"), "err");
            return;
          }
          callInput.value = "";
          if (res.data.key) showHamnetKeyDialog(res.data.call || call, res.data.key);
          loadHamnet();
        } }, el("label", { class: "muted", text: t("hn.call") }), callInput, addBtn)));
    }
    const cli = hamnetData && hamnetData.client;
    if (cli) {
      const secretInput = el("input", {
        type: "password", autocomplete: "off", class: "mono",
        placeholder: t("hn.secret.placeholder"), "aria-label": t("hn.secret")
      });
      const saveBtn = el("button", { class: "btn btn-primary btn-small", type: "submit", text: t("common.save") });
      const scheduleReload = () => {
        if (reloadTimer) clearTimeout(reloadTimer);
        reloadTimer = setTimeout(() => { if (!page.destroyed) loadHamnet(); }, 3000);
      };
      const sendSecret = async (secret, cleared) => {
        saveBtn.disabled = true;
        const res = await api("/api/hamnet/secret", { secret });
        saveBtn.disabled = false;
        if (!res.ok || res.data.ok === false) {
          toast((res.data && res.data.error) || t("cmd.error"), "err");
          return;
        }
        secretInput.value = "";
        if (res.data && res.data.restart_required) {
          toast(t("hn.restart.required"), "warn");
          loadHamnet();
          return;
        }
        toast(t(cleared ? "hn.secret.cleared" : "hn.secret.saved"), "ok");
        loadHamnet();
        scheduleReload();
      };
      cards.push(card(t("hn.client.title"), "key",
        el("dl", { class: "facts" },
          el("dt", { text: t("hn.target") }), el("dd", { class: "mono", text: `${cli.host}:${cli.kiss_port}` }),
          el("dt", { text: t("hn.state") }), el("dd", {}, hamnetClientState(cli),
            cli.error ? el("span", { class: "hn-err", text: cli.error }) : null),
          el("dt", { text: t("hn.key_set") }), el("dd", {}, badge(cli.key_set ? "ok" : "neutral", cli.key_set ? t("hn.yes") : t("hn.no")))),
        cli.key_set ? null : el("p", { class: "hint", text: t("hn.no_key.hint") }),
        el("form", { class: "segmented wrap-row", onsubmit: async (ev) => {
          ev.preventDefault();
          const val = secretInput.value.trim();
          if (!val) { secretInput.focus(); return; }
          await sendSecret(val, false);
        } },
          el("label", { class: "muted", text: t("hn.secret") }),
          secretInput,
          saveBtn,
          cli.key_set ? btn(t("hn.secret.clear"), () => confirmDialog(t("hn.secret.clear.q"), t("hn.secret.clear"), () => sendSecret("", true)), "btn btn-small btn-danger") : null)));
    }
    hamnetBox.replaceChildren(...cards);
  };

  async function loadHamnet() {
    if (page.destroyed) return;
    lastHamnetLoad = Date.now();
    const res = await api("/api/hamnet");
    if (!res.ok || page.destroyed) return;
    hamnetData = res.data;
    renderHamnet();
  }

  const doBlock = async (action, call) => {
    const r = await api("/api/blocklist", { action, call });
    if (!r.ok || r.data.ok === false) {
      toast((r.data && r.data.error) || t("cmd.error"), "err");
      return;
    }
    toast(t(action === "block" ? "blk.blocked" : "blk.unblocked", { call: r.data.call || call }), "ok");
    loadBlocklist();
  };

  const renderBlocklist = () => {
    if (page.destroyed) return;
    if (!blockData || !blockData.enabled) {
      blockBox.replaceChildren();
      return;
    }
    const calls = blockData.calls || [];
    const callInput = el("input", {
      type: "text", class: "mono input-small", autocomplete: "off",
      spellcheck: "false", placeholder: "DL0XYZ", "aria-label": t("blk.call")
    });
    const blockBtn = el("button", { class: "btn btn-danger btn-small", type: "submit", text: t("blk.block") });
    blockBox.replaceChildren(card(t("blk.title"), "block",
      el("p", { class: "hint", text: t("blk.hint") }),
      table([t("blk.call"), t("blk.actions")],
        calls.map((c) => el("tr", {},
          el("td", { class: "call", text: c }),
          el("td", {}, btn(t("blk.unblock"), () => confirmDialog(t("blk.unblock.q", { call: c }), t("blk.unblock"), () => doBlock("unblock", c)), "btn btn-small")))),
        t("blk.none")),
      el("form", { class: "segmented wrap-row", onsubmit: (ev) => {
        ev.preventDefault();
        const call = callInput.value.trim().toUpperCase();
        if (!call) { callInput.focus(); return; }
        confirmDialog(t("blk.block.q", { call }), t("blk.block"), async () => {
          callInput.value = "";
          await doBlock("block", call);
        });
      } }, el("label", { class: "muted", text: t("blk.call") }), callInput, blockBtn)));
  };

  async function loadBlocklist() {
    if (page.destroyed) return;
    lastBlockLoad = Date.now();
    const res = await api("/api/blocklist");
    if (!res.ok || page.destroyed) return;
    blockData = res.data;
    renderBlocklist();
  }

  renderPorts();
  loadHamnet();
  loadBlocklist();
  return {
    onStatus: () => {
      renderPorts();
      if (!page.destroyed && Date.now() - lastHamnetLoad >= 10000) loadHamnet();
      if (!page.destroyed && Date.now() - lastBlockLoad >= 10000) loadBlocklist();
    },
    destroy: () => {
      page.destroyed = true;
      if (reloadTimer) { clearTimeout(reloadTimer); reloadTimer = null; }
    }
  };
}

// -- Gehoerte Stationen -----------------------------------------------------------
export function mheardPage(main) {
  const page = { destroyed: false };
  const renderRows = (items) => table(
    [t("mh.call"), t("mh.port"), t("mh.via"), t("mh.version"), [t("mh.when"), "num"]],
    (items || []).map((h) => el("tr", {},
      el("td", { class: "call", text: h.call }),
      el("td", {}, h.kind ? el("span", { class: "kind", text: portKind(h.kind) }) : null, " ", el("span", { class: "mono muted", text: h.port })),
      el("td", { class: "mono muted", text: h.via || "" }),
      el("td", { class: "mono muted", text: h.version || "" }),
      el("td", { class: "num muted", text: ago(h.last), title: dateTime(h.last) }))),
    t("ov.mheard.empty"));
  async function load() {
    const radio = !state.status || state.status.profile !== "meshcom";
    if (!radio) {
      main.replaceChildren(card(t("mh.radio"), "antenna", el("p", { class: "empty", text: t("ov.mheard.empty") })));
      return;
    }
    const res = await api("/api/mheard");
    if (!res.ok || page.destroyed) return;
    const d = res.data;
    const localCard = cardWithActions(t("mh.local"), "antenna",
      btn(t("mh.clear"), () => confirmDialog(t("mh.clear.q"), t("mh.clear"), async () => { await post("/api/mheard/clear", {}); load(); }),
        "btn btn-small btn-danger", "trash"),
      el("div", { class: "mh-list" }, renderRows(d.radio)));
    const remoteCard = cardWithActions(t("mh.remote", { call: d.remote_call || "DB0SEP" }), "antenna",
      btn(t("mh.request"), async () => { await post("/api/mheard/request", {}, t("mh.requested")); },
        "btn btn-small", "refresh"),
      el("div", { class: "mh-list" }, renderRows(d.remote)));
    main.replaceChildren(el("div", { class: "split" }, localCard, remoteCard));
  }
  const page2 = { onEvent: debounce((kind) => { if (kind === "activity") load(); }, 5000),
                  destroy: () => { page.destroyed = true; } };
  load();
  return page2;
}

// -- Mesh-Routing -----------------------------------------------------------------
function mrAge(sec) {
  const s = Math.max(0, Number(sec) || 0);
  return ago(Date.now() / 1000 - s);
}

function mrDuration(sec) {
  const s = Math.max(0, Math.round(Number(sec) || 0));
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.floor(s / 60)} min`;
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  return m ? `${h} h ${m} min` : `${h} h`;
}

function mrQualityBar(val) {
  // Kein Inline-Style (Content-Security-Policy): Balken als kleines SVG.
  const q = Math.max(0, Math.min(1, Number(val) || 0));
  const pct = Math.round(q * 100);
  const cls = q >= 0.7 ? "mr-qfill" : (q >= 0.4 ? "mr-qfill mr-qfill-warn" : "mr-qfill mr-qfill-err");
  const bar = mrSvgEl("svg", { class: "mr-qbar", viewBox: "0 0 64 8", width: 64, height: 8, "aria-hidden": "true" });
  bar.append(mrSvgEl("rect", { class: "mr-qback", x: 0, y: 0, width: 64, height: 8, rx: 4 }));
  if (pct > 0) bar.append(mrSvgEl("rect", { class: cls, x: 0, y: 0, width: (64 * q).toFixed(1), height: 8, rx: 4 }));
  return el("div", { class: "mr-qwrap", title: `${pct}%` }, bar,
    el("span", { class: "mono muted", text: `${pct}%` }));
}

function mrMediumColor(medium) {
  const m = String(medium || "").toUpperCase();
  if (m === "UKW") return "var(--accent)";
  if (m === "HAMNET") return "var(--ok)";
  if (m === "KW") return "var(--warn)";
  return "var(--muted)";
}

function mrSvgEl(tag, attrs = {}, text = null) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v !== null && v !== undefined && v !== false) node.setAttribute(k, String(v));
  }
  if (text !== null && text !== undefined) node.textContent = String(text);
  return node;
}

function mrBaseCall(call) {
  const clean = String(call || "").trim().toUpperCase();
  return clean.split("-")[0] || "";
}

function mrNormMedium(medium) {
  const m = String(medium || "").trim().toUpperCase();
  if (!m) return "";
  const head = m.split(":")[0];
  return head === "VHF" ? "UKW" : head;
}

function mrTopology(d) {
  const ownRaw = d.own_call || (state.status && state.status.station) || t("mroute.topo.own");
  const own = mrBaseCall(ownRaw) || t("mroute.topo.own");
  const ownKey = `${own}|own`;
  const neighbors = Array.isArray(d.neighbors) ? d.neighbors : [];
  // 0.47.92: gesperrte Routen nicht als Knoten in die Topologie zeichnen
  // (Tabelle und API zeigen sie weiter zur Diagnose).
  const routes = (Array.isArray(d.routes) ? d.routes : []).filter((r) => !r || !r.blocked);
  const downLinks = Array.isArray(d.down_links) ? d.down_links : [];

  const ringOf = new Map();
  ringOf.set(ownKey, 0);
  const nbByKey = new Map();
  const nodeMedium = new Map([[ownKey, ""]]);
  const nodeLabel = new Map([[ownKey, own]]);
  const directByBase = new Map();
  const nodeFor = (base, med, suffix) => {
    const key = `${base}|${suffix || med || "via"}`;
    nodeMedium.set(key, med);
    nodeLabel.set(key, base);
    return key;
  };
  const neighborKey = (call, medium) => {
    const base = mrBaseCall(call);
    if (!base) return null;
    if (base === own) return ownKey;
    const med = mrNormMedium(medium) || "?";
    const key = nodeFor(base, med);
    let list = directByBase.get(base);
    if (!list) { list = []; directByBase.set(base, list); }
    if (!list.some((it) => it.key === key)) list.push({ key, med });
    return key;
  };

  for (const n of neighbors) {
    const key = neighborKey(n.call, n.medium);
    if (!key || key === ownKey) continue;
    const prevLvl = ringOf.get(key);
    if (prevLvl === undefined || 1 < prevLvl) ringOf.set(key, 1);
    const prev = nbByKey.get(key);
    if (!prev || (n.bidir && !prev.bidir)) nbByKey.set(key, n);
  }

  // 0.47.93: Nur die beste nicht gesperrte Route je Ziel in die Topologie
  // (Alternativen bleiben in Tabelle/API). Ein Stationsknoten wird bevorzugt
  // ueber sein direkt bekanntes Medium gefuehrt; Medium nur fuer den ersten
  // Hop faerben, unbekannte Folgestationen neutral darstellen.
  const routeByDest = new Map();
  for (const r of routes) {
    // Vollstaendiges Ziel (inkl. SSID) wie im Backend; Knotenanzeige bleibt Basisruf.
    const destKey = String(r.dest || "").trim().toUpperCase();
    if (!destKey) continue;
    const cur = routeByDest.get(destKey);
    if (!cur || (cur.alt && !r.alt)) routeByDest.set(destKey, r);
  }
  const routeKey = (call, routeMedium, idx) => {
    const base = mrBaseCall(call);
    if (!base) return null;
    if (base === own) return ownKey;
    const routeMed = mrNormMedium(routeMedium) || "?";
    const dirs = directByBase.get(base) || [];
    if (idx === 0) {
      const exact = dirs.find((it) => it.med === routeMed);
      return exact ? exact.key : nodeFor(base, routeMed);
    }
    if (dirs.length) {
      const exact = dirs.find((it) => it.med === routeMed);
      return (exact || dirs[0]).key;
    }
    return nodeFor(base, "", "via");
  };
  for (const r of routeByDest.values()) {
    const path = Array.isArray(r.path) ? r.path : [];
    path.forEach((call, idx) => {
      const key = routeKey(call, r.medium, idx);
      if (!key || key === ownKey) return;
      const hop = Math.min(3, idx + 1);
      const prevLvl = ringOf.get(key);
      if (prevLvl === undefined || hop < prevLvl) ringOf.set(key, hop);
    });
  }

  const rings = { 1: [], 2: [], 3: [] };
  for (const [key, lvl] of ringOf.entries()) {
    if (key !== ownKey && lvl >= 1 && lvl <= 3) rings[lvl].push(key);
  }
  if (!rings[1].length && !rings[2].length && !rings[3].length) {
    return el("p", { class: "empty", text: t("mroute.topo.empty") });
  }

  const W = 640, H = 440, CX = 320, CY = 220;
  const RADII = { 1: 110, 2: 165, 3: 205 };
  const pos = new Map([[ownKey, { x: CX, y: CY }]]);
  for (const lvl of [1, 2, 3]) {
    const list = rings[lvl];
    const r = RADII[lvl];
    list.forEach((key, i) => {
      const angle = (2 * Math.PI * i) / list.length - Math.PI / 2 + (lvl * 0.35);
      pos.set(key, { x: CX + r * Math.cos(angle), y: CY + r * Math.sin(angle) });
    });
  }

  const downBasePair = new Set();
  const downMedPair = new Set();
  for (const dl of downLinks) {
    const a = mrBaseCall(dl.a), b = mrBaseCall(dl.b);
    if (!a || !b) continue;
    const pair = a < b ? `${a}|${b}` : `${b}|${a}`;
    const med = mrNormMedium(dl.medium);
    if (med) downMedPair.add(`${pair}|${med}`);
    else downBasePair.add(pair);
  }

  const edges = new Map();
  const addEdge = (a, b, medium, solid, blocked) => {
    if (!a || !b || a === b || !pos.has(a) || !pos.has(b)) return;
    const key = a < b ? `${a}|${b}` : `${b}|${a}`;
    const med = medium === undefined
      ? (mrNormMedium(nodeMedium.get(a)) || mrNormMedium(nodeMedium.get(b)))
      : mrNormMedium(medium);
    const la = nodeLabel.get(a) || "", lb = nodeLabel.get(b) || "";
    const pair = la < lb ? `${la}|${lb}` : `${lb}|${la}`;
    const isDown = blocked || downBasePair.has(pair) || (!!med && downMedPair.has(`${pair}|${med}`));
    const cur = edges.get(key);
    if (!cur) {
      edges.set(key, { a, b, medium: med, solid, blocked: isDown });
    } else {
      if (solid && !cur.solid) cur.solid = true;
      if (cur.blocked && !isDown) cur.blocked = false;
      if (!cur.medium && med) cur.medium = med;
    }
  };

  for (const n of neighbors) {
    const key = neighborKey(n.call, n.medium);
    if (key) addEdge(ownKey, key, n.medium, !!n.bidir, false);
  }
  for (const r of routeByDest.values()) {
    const path = Array.isArray(r.path) ? r.path : [];
    const routeMed = mrNormMedium(r.medium) || "?";
    let prev = ownKey;
    path.forEach((call, idx) => {
      const key = routeKey(call, r.medium, idx);
      if (!key || key === ownKey) return;
      // Nur der erste Hop traegt das Medium der Route; Folgeschritte sind
      // neutral (ihr Medium geht aus der Route nicht hervor; der Zielknoten
      // traegt weiterhin sein bekanntes Medium).
      const edgeMed = idx === 0 ? routeMed : "";
      const solid = prev === ownKey
        ? !!(nbByKey.get(key) && nbByKey.get(key).bidir)
        : !r.blocked;
      addEdge(prev, key, edgeMed, solid, !!r.blocked);
      prev = key;
    });
  }

  const svg = mrSvgEl("svg", {
    class: "mr-topo-svg",
    viewBox: `0 0 ${W} ${H}`,
    role: "img",
    "aria-label": t("mroute.topo.title"),
  });

  for (const lvl of [1, 2, 3]) {
    if (!rings[lvl].length) continue;
    svg.append(mrSvgEl("circle", {
      cx: CX, cy: CY, r: RADII[lvl],
      fill: "none", stroke: "var(--border)", "stroke-width": 1, "stroke-dasharray": "3 4",
    }));
  }

  for (const e of edges.values()) {
    const p1 = pos.get(e.a), p2 = pos.get(e.b);
    const stroke = e.blocked ? "var(--err)" : mrMediumColor(e.medium);
    svg.append(mrSvgEl("line", {
      x1: p1.x.toFixed(1), y1: p1.y.toFixed(1),
      x2: p2.x.toFixed(1), y2: p2.y.toFixed(1),
      stroke,
      "stroke-width": e.blocked ? 2.4 : 2,
      "stroke-dasharray": e.solid ? null : "5 4",
      "stroke-opacity": e.blocked ? 0.9 : 0.85,
    }));
  }

  for (const [key, pt] of pos.entries()) {
    const isOwn = key === ownKey;
    const nb = nbByKey.get(key);
    const med = nodeMedium.get(key) || (nb && mrNormMedium(nb.medium));
    const label = nodeLabel.get(key) || key.split("|")[0];
    const nodeColor = isOwn ? "var(--accent)" : (nb ? mrMediumColor(nb.medium) : mrMediumColor(med));
    svg.append(mrSvgEl("circle", {
      cx: pt.x.toFixed(1), cy: pt.y.toFixed(1),
      r: isOwn ? 20 : 14,
      fill: isOwn ? "var(--accent)" : "var(--card)",
      stroke: nodeColor,
      "stroke-width": isOwn ? 2 : 2.2,
    }));
    svg.append(mrSvgEl("text", {
      x: pt.x.toFixed(1),
      y: (pt.y + (isOwn ? 38 : 31)).toFixed(1),
      "text-anchor": "middle",
      fill: "var(--text)",
      "font-family": "var(--mono)",
      "font-size": isOwn ? 16 : 15,
      "font-weight": isOwn ? 700 : 600,
    }, label));
  }

  const legend = el("div", { class: "mr-topo-legend" },
    el("span", { class: "mr-legend-item" },
      el("span", { class: "mr-legend-swatch mr-sw-ukw" }), portKind("UKW")),
    el("span", { class: "mr-legend-item" },
      el("span", { class: "mr-legend-swatch mr-sw-hamnet" }), portKind("HAMNET")),
    el("span", { class: "mr-legend-item" },
      el("span", { class: "mr-legend-swatch mr-sw-kw" }), portKind("KW")),
    el("span", { class: "mr-legend-item" },
      el("span", { class: "mr-legend-swatch mr-sw-unknown" }), t("mroute.topo.unknown")),
    el("span", { class: "mr-legend-item" },
      el("span", { class: "mr-legend-swatch mr-sw-bidir" }), t("mroute.nb.bidir")),
    el("span", { class: "mr-legend-item" },
      el("span", { class: "mr-legend-dashed" }), t("mroute.nb.heard_only")),
    el("span", { class: "mr-legend-item" },
      el("span", { class: "mr-legend-swatch mr-sw-blocked" }), t("mroute.route.blocked")));

  return el("div", { class: "mr-topo-wrap" }, svg, legend);
}

function mrFormatRoute(own, route) {
  if (!Array.isArray(route) || !route.length) return "–";
  const parts = own && route[0] !== own ? [own, ...route] : route;
  return parts.filter(Boolean).join(" > ") || "–";
}

function mrFindFeedback(res, target, own) {
  if (!res.ok) {
    if (res.status === 403 && res.data && res.data.error === "profile") {
      return { kind: "err", text: t("mroute.radio_only") };
    }
    const msg = (res.data && res.data.error) || t("cmd.error");
    return { kind: "err", text: t("mroute.find.error", { msg }) };
  }
  const d = res.data || {};
  if (!d.ok) {
    if (d.error === "invalid") return { kind: "err", text: t("mroute.find.invalid") };
    if (d.error === "unavailable") return { kind: "err", text: t("mroute.find.unavailable") };
    return { kind: "err", text: t("mroute.find.error", { msg: d.error || t("cmd.error") }) };
  }
  const r = d.result || {};
  const st = r.state || "";
  if (st === "found") return { kind: "ok", text: t("mroute.find.res.found", { call: target, route: mrFormatRoute(own, r.route) }) };
  if (st === "cached") return { kind: "ok", text: t("mroute.find.res.cached", { call: target, route: mrFormatRoute(own, r.route) }) };
  if (st === "searching") return { kind: "warn", text: t("mroute.find.res.searching", { call: target }) };
  if (st === "backoff") return { kind: "warn", text: t("mroute.find.res.backoff", { call: target, time: mrDuration(r.retry_in) }) };
  if (st === "rate_limited") return { kind: "warn", text: t("mroute.find.res.rate_limited", { call: target }) };
  if (st === "failed") return { kind: "err", text: t("mroute.find.res.failed", { call: target }) };
  if (st === "error") return { kind: "err", text: t("mroute.find.res.error", { msg: r.error || t("cmd.error") }) };
  return { kind: "", text: String(st) };
}

export function meshroutePage(main) {
  const page = { destroyed: false };
  let timer = null;
  let lastOwnCall = "";
  let findBusy = false;
  let findResult = null;
  const findInput = el("input", {
    type: "text",
    class: "mr-find-input",
    placeholder: t("mroute.find.placeholder"),
    "aria-label": t("mroute.find.placeholder"),
    maxlength: 12,
    autocomplete: "off",
    autocapitalize: "characters",
  });

  function scheduleRefresh(ms) {
    if (timer) { clearTimeout(timer); timer = null; }
    if (page.destroyed) return;
    timer = setTimeout(() => {
      if (!page.destroyed && document.visibilityState === "visible") load();
      else scheduleRefresh(ms);
    }, ms);
  }

  async function doKick() {
    const res = await api("/api/meshroute/kick", {});
    if (page.destroyed) return;
    if (!res.ok || !res.data || !res.data.ok) { toast(t("mroute.kick.error"), "warn"); return; }
    const d = res.data;
    toast(t(d.limited ? "mroute.kick.limited" : "mroute.kick.done", { hello: d.hello, mails: d.mails }), d.limited ? "info" : "ok");
    await load();
  }

  async function doRefresh() {
    await load();
    if (!page.destroyed) toast(t("mroute.refreshed"), "info");
  }

  async function submitFind() {
    if (findBusy || page.destroyed) return;
    const raw = findInput.value.trim().toUpperCase();
    findInput.value = raw;
    findBusy = true;
    const res = await api("/api/meshroute/find", { call: raw });
    findBusy = false;
    if (page.destroyed) return;
    findResult = mrFindFeedback(res, raw, lastOwnCall);
    await load();
  }

  async function load() {
    const radio = !state.status || state.status.profile !== "meshcom";
    if (!radio) {
      main.replaceChildren(card(t("nav.meshroute"), "mesh", el("p", { class: "empty", text: t("mroute.radio_only") })));
      return;
    }
    const res = await api("/api/meshroute");
    if (!res.ok || page.destroyed) {
      scheduleRefresh(10000);
      return;
    }
    const d = res.data || {};
    const stats = d.stats || {};
    const ownCall = d.own_call || (state.status && state.status.station) || "";
    lastOwnCall = ownCall;

    // (a) Status & Statistik
    const portChips = (d.ports || []).map((p) => el("span", { class: "mr-port-chip" },
      p.kind ? el("span", { class: "kind", text: portKind(p.kind) }) : null,
      el("span", { class: "mono", text: p.name || "" }),
      badge(p.hello ? "ok" : "neutral", p.hello ? t("mroute.port.hello_on") : t("mroute.port.hello_off"))));
    const statItems = [
      ["hello_tx", t("mroute.stat.hello_tx")],
      ["hello_rx", t("mroute.stat.hello_rx")],
      ["neighbors", t("mroute.stat.neighbors")],
      ["routes", t("mroute.stat.routes")],
      ["ignored", t("mroute.stat.ignored")],
      ["mirror_ignored", t("mroute.stat.mirror_ignored")],
    ].map(([k, lbl]) => el("div", { class: "mr-stat-box" },
      el("div", { class: "stat-label", text: lbl }),
      el("div", { class: "stat-value", text: String(stats[k] ?? 0) })));

    const statusCard = cardWithActions(t("mroute.status.title"), "mesh",
      el("span", { class: "mr-actions" },
        btn(t("mroute.kick"), () => doKick(), "btn btn-small", "refresh"),
        btn(t("mroute.refresh"), () => doRefresh(), "btn btn-small", "refresh")),
      el("div", { class: "mr-meta" },
        badge(d.enabled ? "ok" : "neutral", d.enabled ? t("mroute.status.on") : t("mroute.status.off")),
        el("span", { class: "muted", text: `${t("mroute.own_call")}: ` }),
        el("span", { class: "call", text: ownCall || "–" })),
      !d.enabled ? el("p", { class: "hint", text: t("mroute.disabled.hint") }) : null,
      portChips.length
        ? el("div", { class: "mr-ports" }, portChips)
        : el("p", { class: "muted", text: t("mroute.ports.empty") }),
      el("div", { class: "mr-stats" }, statItems));

    // (b) Nachbarn
    const nbRows = (d.neighbors || []).map((n) => {
      const nbBadge = n.bidir
        ? badge("ok", t("mroute.nb.bidir"))
        : (n.heard_only ? badge("neutral", t("mroute.nb.heard_only")) : badge("warn", t("mroute.nb.unidir")));
      const theirQ = typeof n.their_quality === "number" && n.their_quality >= 0 ? `${n.their_quality}/9` : "–";
      return el("tr", {},
        el("td", { class: "call", text: n.call || "" }),
        el("td", {}, n.medium ? el("span", { class: "kind", text: portKind(n.medium) }) : null, " ",
          el("span", { class: "mono muted", text: n.port || "" })),
        el("td", {}, nbBadge),
        el("td", {}, mrQualityBar(n.rx_quality)),
        el("td", { class: "num mono muted", text: theirQ }),
        el("td", { class: "num muted", text: mrAge(n.age), title: `${Math.round(Number(n.age) || 0)} s` }));
    });
    const nbCard = card(t("mroute.neighbors.title"), "users",
      table([t("mroute.col.call"), t("mroute.col.medium"), t("mroute.col.state"), t("mroute.col.rx_qual"),
             [t("mroute.col.their_qual"), "num"], [t("mroute.col.age"), "num"]],
        nbRows, t("mroute.neighbors.empty")));

    // (c) Routen gruppiert nach Ziel (beste zuerst, Alternativen eingerueckt)
    const grouped = new Map();
    for (const r of (d.routes || [])) {
      const dest = r.dest || "";
      if (!grouped.has(dest)) grouped.set(dest, []);
      grouped.get(dest).push(r);
    }
    const routeRows = [];
    for (const [, list] of grouped.entries()) {
      const ordered = [...list].sort((a, b) => Number(!!a.alt) - Number(!!b.alt));
      for (const r of ordered) {
        const cls = [r.alt ? "mr-route-alt" : "", r.blocked ? "mr-route-blocked" : ""].filter(Boolean).join(" ") || null;
        const pathStr = [ownCall, ...(Array.isArray(r.path) ? r.path : [])].filter(Boolean).join(" > ");
        const stateBadge = r.blocked
          ? badge("err", t("mroute.route.blocked"))
          : (r.alt ? badge("neutral", t("mroute.route.alt")) : badge("ok", t("mroute.route.best")));
        routeRows.push(el("tr", { class: cls },
          el("td", { class: "call", text: r.alt ? `↳ ${r.dest || ""}` : (r.dest || "") }),
          el("td", { class: "mono", text: pathStr }),
          el("td", { class: "num", text: String(r.hops ?? "") }),
          el("td", {}, r.medium ? el("span", { class: "kind", text: portKind(r.medium) }) : null),
          el("td", { class: "mono muted", text: r.source || "" }),
          el("td", {}, mrQualityBar(r.quality)),
          el("td", { class: "num muted",
            text: typeof r.confirmed_age === "number" ? mrAge(r.confirmed_age) : "–",
            title: typeof r.confirmed_age === "number" ? `${Math.round(Number(r.confirmed_age) || 0)} s` : null }),
          el("td", { class: "num muted", text: mrDuration(r.expires_in) }),
          el("td", {}, stateBadge)));
      }
    }
    const routesCard = card(t("mroute.routes.title"), "list",
      table([t("mroute.col.dest"), t("mroute.col.path"), [t("mroute.col.hops"), "num"], t("mroute.col.medium"),
             t("mroute.col.source"), t("mroute.col.quality"), [t("mroute.col.confirmed"), "num"],
             [t("mroute.col.ttl"), "num"], t("mroute.col.state")],
        routeRows, t("mroute.routes.empty")));

    // (d) Topologie
    const topoCard = card(t("mroute.topo.title"), "mesh", mrTopology(d));

    // (e) Ausgefallene Verbindungen
    const downRows = (d.down_links || []).map((dl) => el("tr", {},
      el("td", { class: "mono", text: `${dl.a || ""} -> ${dl.b || ""}` }),
      el("td", { class: "num muted", text: mrDuration(dl.expires_in) })));
    const downCard = card(t("mroute.down.title"), "block",
      table([t("mroute.col.link"), [t("mroute.col.ttl"), "num"]], downRows, t("mroute.down.empty")));

    // (e2) DSR-Statistik (nur wenn dsr_*-Zaehler vorhanden)
    const dsrEntries = Object.entries(stats)
      .filter(([k, v]) => k.startsWith("dsr_") && typeof v === "number")
      .sort(([a], [b]) => a.localeCompare(b));
    const dsrCard = dsrEntries.length
      ? card(t("mroute.dsr_stats.title"), "list",
          el("div", { class: "mr-stats" }, dsrEntries.map(([k, v]) => el("div", { class: "mr-stat-box" },
            el("div", { class: "stat-label", text: state.t[`mroute.stat.${k}`] ?? k.slice(4) }),
            el("div", { class: "stat-value", text: String(v) })))))
      : null;

    // (f) Manuelle Routensuche, laufende Suchen und Nachrichtenwarteschlange
    const findHint = findResult && findResult.text
      ? el("p", {
          class: findResult.kind ? `mr-find-hint mr-find-hint-${findResult.kind}` : "mr-find-hint",
          role: "status",
          text: findResult.text,
        })
      : null;
    const findCard = card(t("mroute.find.title"), "search",
      el("form", {
        class: "mr-find-form",
        onsubmit: (ev) => { ev.preventDefault(); submitFind(); },
      },
      findInput,
      el("button", { class: "btn btn-primary", type: "submit", disabled: findBusy },
        icon("search"), el("span", { text: t("mroute.find.submit") }))),
      findHint);

    const searches = Array.isArray(d.searches) ? d.searches : [];
    const searchRows = searches.map((s) => {
      const st = s.state || s.status || "";
      const stBadge = st === "searching"
        ? badge("warn", t("mroute.search.state.searching"))
        : (st === "found"
          ? badge("ok", t("mroute.search.state.found"))
          : (st === "failed" ? badge("err", t("mroute.search.state.failed")) : badge("neutral", st || "–")));
      const stepStr = typeof s.step === "number" && typeof s.steps === "number" && s.steps > 0
        ? `${s.step + 1}/${s.steps}`
        : "–";
      const ttlStr = s.ttl !== null && s.ttl !== undefined ? String(s.ttl) : "–";
      const ageStr = s.age !== null && s.age !== undefined ? mrAge(s.age) : "–";
      const ageTitle = s.age !== null && s.age !== undefined ? `${Math.round(Number(s.age) || 0)} s` : null;
      const nextStr = st === "searching" && typeof s.next_in === "number" ? mrDuration(s.next_in) : "–";
      return el("tr", {},
        el("td", { class: "call", text: s.target || s.dest || "–" }),
        el("td", {}, stBadge),
        el("td", { class: "num mono", text: stepStr }),
        el("td", { class: "num mono", text: ttlStr }),
        el("td", { class: "num muted", text: ageStr, title: ageTitle }),
        el("td", { class: "num muted", text: nextStr }),
        el("td", { class: "mono", text: mrFormatRoute(ownCall, s.route) }));
    });
    const searchesCard = card(t("mroute.searches.title"), "search",
      table([t("mroute.col.dest"), t("mroute.col.state"), [t("mroute.col.step"), "num"],
             [t("mroute.col.search_ttl"), "num"], [t("mroute.col.age"), "num"],
             [t("mroute.col.next_in"), "num"], t("mroute.col.route")],
        searchRows, t("mroute.searches.empty")));

    const queueRows = (d.queue || []).map((q) => el("tr", {},
      el("td", { class: "call", text: q.dest || q.to || "–" }),
      el("td", { class: "mono muted", text: q.state || q.status || "" })));
    const queueCard = card(t("mroute.queue.title"), "clock",
      table([t("mroute.col.dest"), t("mroute.col.state")], queueRows, t("mroute.queue.empty")));

    const keepFocus = document.activeElement === findInput;
    const selStart = keepFocus ? findInput.selectionStart : null;
    const selEnd = keepFocus ? findInput.selectionEnd : null;

    main.replaceChildren(
      statusCard,
      dsrCard,
      nbCard,
      routesCard,
      topoCard,
      downCard,
      findCard,
      el("div", { class: "split" }, searchesCard, queueCard),
    );
    if (keepFocus) {
      findInput.focus();
      try { findInput.setSelectionRange(selStart, selEnd); } catch (_) { /* nicht unterstuetzt */ }
    }
    const hasSearching = searches.some((s) => (s.state || s.status) === "searching");
    scheduleRefresh(hasSearching ? 3000 : 10000);
  }

  const page2 = {
    onEvent: debounce((kind) => { if (kind === "activity") load(); }, 5000),
    destroy: () => { page.destroyed = true; if (timer) { clearTimeout(timer); timer = null; } },
  };
  load();
  return page2;
}

// -- Monitor & Logs ------------------------------------------------------------------
export function monitorPage(main, dock) {
  // Live-Monitor steht im Dock (jede Seite) bzw. im Fenster /monitor;
  // diese Seite bleibt fuer die Logdatei.
  const page = { destroyed: false, query: "" };
  const search = el("input", { type: "search", placeholder: t("mon.search"), "aria-label": t("mon.search"), class: "input-small" });
  const logBox = el("pre", { class: "log-tail", hidden: true });
  const logInfo = el("p", { class: "muted mono" });
  search.addEventListener("input", debounce(() => { page.query = search.value.trim().toLowerCase(); renderLog(); }, 200));
  main.replaceChildren(
    card(t("mon.live"), "monitor",
      el("p", { class: "muted", text: t("mon.dock.hint") }),
      el("div", { class: "segmented" },
        btn(t("dock.expand"), () => dock && dock.expand(), "btn", "chevron-up"),
        btn(t("dock.undock"), () => dock && dock.undock(), "btn", "external"),
        el("a", { class: "btn", href: "/monitor", target: "_blank", rel: "noopener" }, icon("monitor"),
          el("span", { text: t("mon.tab") })),
        btn(t("mon.clear.gnos"), async () => { await post("/api/monitor/clear", {}, t("cmd.done")); if (dock) dock.reload(); },
          "btn", "trash"))),
    cardWithActions(t("mon.log"), "file", el("div", { class: "segmented wrap-row" }, search,
      btn(t("mon.log.load"), () => loadLog(), "btn btn-small", "refresh")), logInfo, logBox));

  let logLines = [];
  async function loadLog() {
    const res = await api("/api/log?lines=400");
    if (!res.ok || page.destroyed) return;
    logLines = res.data.lines || [];
    logInfo.textContent = res.data.error ? `${res.data.path}: ${res.data.error}` : res.data.path;
    logBox.hidden = false;
    renderLog();
  }
  function renderLog() {
    if (logBox.hidden) return;
    logBox.textContent = logLines.filter((l) => !page.query || l.toLowerCase().includes(page.query)).join("\n");
    logBox.scrollTop = logBox.scrollHeight;
  }
  page.destroy = () => { page.destroyed = true; };
  loadLog();
  return page;
}

// -- Mail-Monitor & Mail-Review (nur mit [ui]-Schaltern) ----------------------------
function mmDateTime(ts) {
  if (!ts) return "";
  const d = new Date(ts * 1000);
  const pad = (n) => String(n).padStart(2, "0");
  return `${pad(d.getDate())}.${pad(d.getMonth() + 1)}. ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

export function mailMonitorPage(main) {
  const page = { destroyed: false, query: "" };
  const search = el("input", { type: "search", placeholder: t("mm.search"), "aria-label": t("mm.search"), class: "input-small" });
  const listBox = el("div", { class: "mm-log" });
  let items = [];
  let firstLoad = true;

  main.replaceChildren(
    cardWithActions(t("mm.title"), "monitor", search,
      el("p", { class: "hint", text: t("mm.hint") }),
      listBox));

  function render(stickToBottom) {
    const atBottom = stickToBottom && (firstLoad || (listBox.scrollHeight - listBox.clientHeight - listBox.scrollTop) < 32);
    const prevTop = listBox.scrollTop;
    const q = page.query;
    const shown = q ? items.filter((e) => (e.text || "").toLowerCase().includes(q) || (e.tag || "").toLowerCase().includes(q)) : items;
    if (!shown.length) {
      listBox.replaceChildren(el("p", { class: "empty", text: t("mm.empty") }));
      return;
    }
    listBox.replaceChildren(...shown.map((e) => {
      const tag = e.tag || "sys";
      const cls = (tag === "err" || tag === "warn") ? "mm-row mm-err" : tag === "ok" ? "mm-row mm-ok" : "mm-row";
      return el("div", { class: cls },
        el("span", { class: "mm-ts mono muted", text: mmDateTime(e.ts) }),
        " ",
        el("span", { class: "mm-text", text: e.text || "" }));
    }));
    if (atBottom) {
      listBox.scrollTop = listBox.scrollHeight;
    } else {
      listBox.scrollTop = prevTop;
    }
    firstLoad = false;
  }

  async function load() {
    const res = await api("/api/mailmonitor");
    if (!res.ok || page.destroyed) return;
    items = res.data.entries || [];
    render(true);
  }

  search.addEventListener("input", debounce(() => {
    page.query = search.value.trim().toLowerCase();
    render(false);
  }, 150));

  const reload = debounce(load, 150);
  page.onEvent = (kind, data) => {
    if (kind === "window" && data && data.kind === "mail_monitor") reload();
  };
  page.destroy = () => { page.destroyed = true; };
  load();
  return page;
}

export function mailReviewPage(main) {
  const page = { destroyed: false, query: "" };
  const search = el("input", { type: "search", placeholder: t("mr.search"), "aria-label": t("mr.search"), class: "input-small" });
  const listBox = el("div", { class: "mr-list" });
  let mails = [];
  const open = new Set();          // aufgeklappte Mails bleiben beim Neuladen offen

  main.replaceChildren(
    cardWithActions(t("mr.title"), "list", search,
      el("p", { class: "hint", text: t("mr.hint") }),
      listBox));

  function matches(m, q) {
    return String(m.id || "").toLowerCase().includes(q)
      || (m.from || "").toLowerCase().includes(q)
      || (m.to || "").toLowerCase().includes(q)
      || (m.subject || "").toLowerCase().includes(q)
      || (m.status || "").toLowerCase().includes(q)
      || (m.origin || "").toLowerCase().includes(q)
      || (m.kind || "").toLowerCase().includes(q)
      || (m.body || "").toLowerCase().includes(q);
  }

  function render() {
    const q = page.query;
    const shown = q ? mails.filter((m) => matches(m, q)) : mails;
    if (!shown.length) {
      listBox.replaceChildren(el("p", { class: "empty", text: t("mr.empty") }));
      return;
    }
    listBox.replaceChildren(...shown.map((m) => {
      const rowCls = m.state === "failed" ? "mr-item mr-failed" : "mr-item";
      const key = `${m.kind || "mail"}:${m.id}`;
      // Quittung vom Ziel (Mesh-Routing): gruen = zugestellt, gelb = Quittung steht aus/fehlt
      const rcpt = { delivered: "badge-ok", handed: "badge-warn", resend: "badge-warn",
                     unconfirmed: "badge-warn" }[m.receipt] || "badge-neutral";
      const badges = [el("span", { class: `badge ${rcpt}`, text: m.status || "" })];
      if (m.origin === "meshcom") {
        badges.push(" ", el("span", { class: "badge badge-neutral", text: t("mr.origin.meshcom") }));
      }
      if (m.kind === "internet") {
        badges.push(" ", el("span", { class: "badge badge-neutral", text: t("mr.kind.internet") }));
      }
      return el("details", { class: rowCls, open: open.has(key),
                             ontoggle: (ev) => { if (ev.target.open) open.add(key); else open.delete(key); } },
        el("summary", { class: "mr-head" },
          el("span", { class: "mono muted", text: `#${m.id}` }),
          " ",
          el("span", { class: "mono muted", text: dateTime(m.created) }),
          " ",
          el("span", { class: "call", text: `${m.from} -> ${m.to}` }),
          " ",
          ...badges,
          " ",
          el("span", { class: "mr-subj", text: m.subject || "-" })),
        el("pre", { class: "mr-body", text: m.body || t("mr.nobody") }));
    }));
  }

  async function load() {
    const res = await api("/api/mailreview");
    if (!res.ok || page.destroyed) return;
    mails = res.data.mails || [];
    render();
  }

  search.addEventListener("input", debounce(() => {
    page.query = search.value.trim().toLowerCase();
    render();
  }, 150));

  const reload = debounce(load, 150);
  page.onEvent = (kind, data) => {
    if (kind === "mail" || (kind === "window" && data && data.kind === "mail_monitor")) reload();
  };
  page.destroy = () => { page.destroyed = true; };
  load();
  return page;
}

// -- Einstellungen ------------------------------------------------------------------
const SESSION_OPTIONS = [
  [120, "set.session.2h"],
  [240, "set.session.4h"],
  [480, "set.session.8h"],
  [720, "set.session.12h"],
  [1440, "set.session.24h"],
  [10080, "set.session.7d"],
];

export function settingsPage(main, hooks) {
  const page = { destroyed: false, sections: [], sessionMinutes: 120 };
  const saveParticipants = new Map();
  let saving = false;
  let themeDefaultDraft = null;
  let themeDefaultInitial = null;
  const saveStatus = el("div", { class: "settings-save-status", role: "status", "aria-live": "polite" });
  const saveButton = el("button", { class: "btn btn-primary settings-save-button", type: "button",
    text: t("set.save_all"), disabled: true, onclick: saveAllSettings });
  const saveBar = el("div", { class: "settings-savebar" },
    el("div", { class: "settings-savebar-copy" },
      el("strong", { text: t("set.save_title") }),
      el("span", { class: "muted", text: t("set.save_hint") })),
    saveStatus, saveButton);
  const themeBox = el("div", { class: "stack" });
  const pwBox = el("div");
  const sessionBox = el("div", { class: "stack" });
  const cfgBox = el("div", { class: "stack" });
  const filter = el("input", { type: "search", class: "input-small", placeholder: t("set.filter"), "aria-label": t("set.filter") });
  const pathLine = el("p", { class: "muted mono" });
  filter.addEventListener("input", debounce(() => renderConfig(), 200));
  // Konfiguration (gnos.ini) auf Wunsch des Betreibers (04.12.2026) ausgeblendet;
  // die Funktion bleibt (/api/config, /api/config/set), SHOW_CONFIG = true zeigt sie wieder.
  const SHOW_CONFIG = false;
  // MeshCom-Knoten (Erreichbarkeit & EXTUDP-Setup) neben der Sitzungskarte
  let meshState = null;         // GET /api/meshcom/node
  let meshInitial = null;
  let probeState = null;        // letztes Pruefergebnis (check oder save)
  let extudpWarning = false;    // aus der Save-Antwort (extudp_warning)
  let configuredIp = "";        // im Konfigurieren-Feld geaenderte Ziel-IP erhalten
  const meshForm = el("div", { class: "stack" });
  const probeBox = el("div", { class: "stack" });
  const configureBox = el("div");
  const enabledInput = el("input", { type: "checkbox", "aria-label": t("set.mesh.enabled") });
  const callInput = el("input", { type: "text", placeholder: "DL4QB-4", autocomplete: "off",
    spellcheck: "false", "aria-label": t("set.mesh.node_call") });
  const ipInput = el("input", { type: "text", placeholder: "192.168.1.51", autocomplete: "off",
    spellcheck: "false", "aria-label": t("set.mesh.node_ip") });
  const portInput = el("input", { type: "number", min: "1", max: "65535", step: "1",
    placeholder: "1799", value: "1799", class: "input-small", "aria-label": t("set.mesh.port") });
  const pwInput = el("input", { type: "password", autocomplete: "off", "aria-label": t("set.mesh.password") });
  const checkBtn = btn(t("set.mesh.check"), checkMesh, "btn", "search");
  for (const input of [enabledInput, callInput, ipInput, portInput]) {
    input.addEventListener("input", updateSaveButton);
    input.addEventListener("change", updateSaveButton);
  }
  meshForm.replaceChildren(
    el("label", { class: "mesh-toggle" }, enabledInput, el("span", { text: t("set.mesh.enabled") })),
    field(t("set.mesh.node_call"), callInput),
    field(t("set.mesh.node_ip"), ipInput),
    field(t("set.mesh.port"), portInput, t("set.mesh.port.hint")),
    field(t("set.mesh.password"), pwInput, t("set.mesh.password.hint")),
    el("div", { class: "segmented" }, checkBtn),
    probeBox,
    configureBox);
  const meshBox = card(t("set.mesh.title"), "mesh", meshForm);
  const setupBox = el("div", { class: "stack" });
  const mediaBox = el("div", { class: "stack" });
  const sevenPlusBox = el("div", { class: "stack" });
  const ukwBox = el("div", { class: "stack" });
  const ukwCard = card(t("set.ukw.title"), "radio", ukwBox);
  const meshRouteBox = el("div", { class: "stack" });
  let setupState = "loading";
  const aprsBox = aprsSettingsSection(registerSaveParticipant, { ...hooks, onChange: updateSaveButton });
  const backupBox = el("div", { class: "stack" });
  main.replaceChildren(
    ...[
      saveBar,
      card(t("setup.title"), "settings", setupBox),
      el("div", { class: "split" }, card(t("set.appearance"), "sun", themeBox), card(t("set.password"), "key", pwBox)),
      el("div", { class: "split" }, card(t("set.session.title"), "clock", sessionBox), meshBox),
      ukwCard,
      card(t("set.meshroute.title"), "mesh", meshRouteBox),
      aprsBox,
      el("div", { class: "split" }, card(t("set.media.title"), "image", mediaBox), card(t("set.7plus.title"), "file", sevenPlusBox)),
      card(t("set.backup.title"), "download", backupBox),
      ...(SHOW_CONFIG ? [cardWithActions(t("set.config"), "settings", filter, pathLine,
        el("p", { class: "msg msg-info", text: t("set.restart") }), cfgBox)] : []),
      quitCard(),
    ].filter(Boolean));
  renderStationSetup(setupBox, { registerSave: registerSaveParticipant,
    onChange: updateSaveButton,
    onStateChange: (nextState) => { setupState = nextState; updateSaveButton(); },
    onSaved: () => { hooks.refresh(); load(); } });

  function registerSaveParticipant(participant) {
    saveParticipants.set(participant.id, participant);
    updateSaveButton();
  }

  function updateSaveButton() {
    const changed = [...saveParticipants.values()].some((p) => p.dirty());
    saveButton.disabled = saving || page.destroyed || setupState === "loading" || !changed;
  }

  async function saveAllSettings() {
    if (saving || page.destroyed) return;
    saving = true;
    const controls = [...main.querySelectorAll("input,select,textarea,button")];
    const disabled = new Map(controls.map((input) => [input, input.disabled]));
    const values = () => controls.filter((input) => input.matches("input,select,textarea"))
      .map((input) => [input.value, input.checked]);
    const snapshot = JSON.stringify(values());
    controls.forEach((input) => { input.disabled = true; });
    try {
      await saveSettingsBatch(snapshot, values);
    } finally {
      saving = false;
      disabled.forEach((value, input) => { input.disabled = value; });
      updateSaveButton();
    }
  }

  async function saveSettingsBatch(snapshot, values) {
    const changed = [...saveParticipants.values()].filter((p) => p.dirty());
    if (!changed.length) {
      saveStatus.replaceChildren(el("span", { class: "msg msg-info", text: t("set.save_none") }));
      updateSaveButton();
      return;
    }
    saveButton.disabled = true;
    saveStatus.replaceChildren(el("span", { class: "muted", text: t("set.save_checking") }));
    const errors = [];
    const confirmations = [];
    for (const p of changed) {
      try {
        const result = await p.validate();
        if (result && result.confirmation) confirmations.push(...(Array.isArray(result.confirmation) ? result.confirmation : [result.confirmation]));
        if (!result || !result.ok) {
          (result && result.errors || [t("cmd.error")]).forEach((message) => errors.push(`${p.label || p.id}: ${message}`));
        }
      } catch (err) {
        errors.push(`${p.label || p.id}: ${String(err && err.message || err)}`);
      }
    }
    if (errors.length) {
      saveStatus.replaceChildren(el("div", { class: "msg msg-warn", role: "alert" },
        el("strong", { text: t("set.save_invalid") }),
        el("ul", {}, ...errors.map((message) => el("li", { text: message })))));
      saveButton.disabled = false;
      return;
    }
    if (confirmations.length) {
      const accepted = await new Promise((resolve) => {
        const dlg = document.getElementById("form-dialog");
        dlg.addEventListener("close", () => resolve(false), { once: true });
        confirmDialog(confirmations.join("\n\n"), t("set.save_continue"), () => resolve(true));
      });
      if (!accepted) {
        saveStatus.replaceChildren(el("span", { class: "msg msg-info", text: t("set.save_cancelled") }));
        saveButton.disabled = false;
        return;
      }
    }

    if (page.destroyed || snapshot !== JSON.stringify(values())) {
      saveStatus.replaceChildren(el("span", { class: "msg msg-warn", text: t("set.save_changed") }));
      return;
    }
    // Station-Setup zuletzt speichern, weil diese Aenderungen einen Neustart
    // ausloesen koennen. Zuvor werden live aenderbare Werte persistiert.
    const ordered = [...changed].sort((a, b) => Number(a.id === "station-setup") - Number(b.id === "station-setup"));
    const saved = [];
    for (const p of ordered) {
      try {
        const result = await p.save();
        if (!result || result.ok === false) {
          const reasons = result && result.errors || [t("cmd.error")];
          saveStatus.replaceChildren(el("div", { class: "msg msg-warn", role: "alert" },
            el("strong", { text: t("set.save_failed") }),
            el("p", { text: `${p.label || p.id}: ${reasons.join("; ")}` }),
            saved.length ? el("p", { text: t("set.save_partial", { groups: saved.join(", ") }) }) : null));
          saveButton.disabled = false;
          return;
        }
        saved.push(p.label || p.id);
        if (result.restart_required) {
          saveStatus.replaceChildren(el("div", { class: "msg msg-info" },
            el("strong", { text: t("set.save_done") }),
            el("p", { text: result.restarting === false ? t("setup.restart.manual") : t("setup.restart.needed") })));
          if (result.restarting !== true) saveButton.disabled = false;
          return;
        }
      } catch (err) {
        saveStatus.replaceChildren(el("div", { class: "msg msg-warn", role: "alert" },
          el("strong", { text: t("set.save_failed") }),
          el("p", { text: `${p.label || p.id}: ${String(err && err.message || err)}` }),
          saved.length ? el("p", { text: t("set.save_partial", { groups: saved.join(", ") }) }) : null));
        saveButton.disabled = false;
        return;
      }
    }
    saveStatus.replaceChildren(el("span", { class: "msg msg-ok", text: t("set.save_done") }));
    updateSaveButton();
  }

  function renderTheme() {
    const cur = window.gnosTheme ? window.gnosTheme.choice() : "auto";
    const def = (page.sections.find((s) => s.name === "web") || { keys: [] }).keys.find((k) => k.key === "theme");
    if (themeDefaultInitial === null) themeDefaultInitial = String((def && def.value) || "auto");
    if (themeDefaultDraft === null) themeDefaultDraft = themeDefaultInitial;
    const sel = el("select", { "aria-label": t("set.theme.default") }, ["auto", "light", "dark"].map((v) =>
      el("option", { value: v, text: t(`theme.${v}`), selected: themeDefaultDraft === v ? true : null })));
    const ui = window.gnosTheme && window.gnosTheme.ui ? window.gnosTheme.ui() || "classic" : "classic";
    const compactOn = window.gnosTheme && window.gnosTheme.compact ? window.gnosTheme.compact() : false;
    const langs = state.languages && state.languages.length ? state.languages : [{ code: "de", name: "Deutsch" }];
    const soundOn = isSoundEnabled();
    const themeForm = el("form", { class: "theme-default", onsubmit: (ev) => ev.preventDefault() },
      el("label", { class: "muted", for: sel.id = "theme-default", text: t("set.theme.default") }), sel);
    sel.addEventListener("change", () => { themeDefaultDraft = sel.value; updateSaveButton(); });
    const langSel = el("select", { id: "lang-select", "aria-label": t("set.lang.label"),
      onchange: () => {
        if (langSel.value === state.lang) return;
        saveLang(langSel.value);
        location.reload();
      } }, langs.map((l) => el("option", { value: l.code, text: l.name, selected: l.code === state.lang ? true : null })));
    themeBox.replaceChildren(
      el("div", { class: "theme-default" },
        el("label", { class: "muted", for: "lang-select", text: t("set.lang") }), langSel),
      el("p", { class: "muted", text: t("ui.settings") }),
      el("div", { class: "segmented" }, ["classic", "hud"].map((v) => el("button", {
        class: "btn btn-small", type: "button", "aria-pressed": String(ui === v),
        onclick: () => { hooks.setUi(v); renderTheme(); } }, el("span", { text: t(`ui.${v}`) })))),
      el("p", { class: "muted", text: ui === "hud" ? t("ui.hud.dark") : t("set.theme.browser") }),
      el("div", { class: "segmented" }, ["light", "dark", "auto"].map((v) => el("button", {
        class: "btn btn-small", type: "button", "aria-pressed": String(cur === v),
        onclick: () => { hooks.setTheme(v); renderTheme(); } }, icon(v === "light" ? "sun" : v === "dark" ? "moon" : "screen"),
        el("span", { text: t(`theme.${v}`) })))),
      el("p", { class: "muted", text: t("set.compact.label") }),
      el("div", { class: "segmented" }, ["normal", "small"].map((v) => el("button", {
        class: "btn btn-small", type: "button", "aria-pressed": String(compactOn === (v === "small")),
        onclick: () => {
          if (window.gnosTheme && window.gnosTheme.setCompact) window.gnosTheme.setCompact(v === "small");
          renderTheme();
        } }, el("span", { text: t(`set.compact.${v}`) })))),
      el("p", { class: "muted", text: t("set.compact.hint") }),
      themeForm,
      el("p", { class: "muted", text: t("set.sound.label") }),
      el("div", { class: "segmented" },
        ...["on", "off"].map((v) => el("button", {
          class: "btn btn-small", type: "button", "aria-pressed": String(soundOn === (v === "on")),
          onclick: () => { setSoundEnabled(v === "on"); renderTheme(); },
        }, el("span", { text: v === "on" ? t("set.sound.on") : t("set.sound.off") }))),
        el("button", {
          class: "btn btn-small", type: "button", id: "sound-test",
          onclick: () => playTestSound(),
        }, el("span", { text: t("set.sound.test") }))));
    registerSaveParticipant({
      id: "theme-default", label: t("set.appearance"),
      dirty: () => themeDefaultDraft !== themeDefaultInitial,
      validate: async () => ({ ok: ["auto", "light", "dark"].includes(themeDefaultDraft) }),
      save: async () => {
        const r = await api("/api/config/set", { section: "web", key: "theme", value: themeDefaultDraft });
        if (r.ok && r.data.ok) { themeDefaultInitial = themeDefaultDraft; hooks.refresh(); return { ok: true }; }
        return { ok: false, errors: (r.data && r.data.lines || []).map((x) => Array.isArray(x) ? x[0] : x.text || x) };
      },
    });
  }

  function renderPassword() {
    const cur = el("input", { type: "password", autocomplete: "current-password", required: true });
    const neu = el("input", { type: "password", autocomplete: "new-password", required: true, minlength: "8" });
    const rep = el("input", { type: "password", autocomplete: "new-password", required: true, minlength: "8" });
    const out = el("div", { class: "form-out" });
    pwBox.replaceChildren(el("form", { class: "stack", onsubmit: async (ev) => {
      ev.preventDefault();
      if (neu.value.length < 8) { out.replaceChildren(outputLines([{ text: t("forcepw.short"), tag: "warn" }])); neu.focus(); return; }
      if (countSpecialChars(neu.value) < 2) { out.replaceChildren(outputLines([{ text: t("forcepw.special"), tag: "warn" }])); neu.focus(); return; }
      if (neu.value !== rep.value) { out.replaceChildren(outputLines([{ text: t("forcepw.mismatch"), tag: "warn" }])); rep.focus(); return; }
      const r = await api("/api/web/password", { current: cur.value, new: neu.value, repeat: rep.value });
      cur.value = neu.value = rep.value = "";
      if (r.data.ok) { toast(t("set.password.done"), "ok"); hooks.loggedOut(); }
      else out.replaceChildren(outputLines(r.data.lines || []));
    } }, field(t("set.password.current"), cur,
      state.status && state.status.default_password ? t("set.password.default") : null), field(t("set.password.new"), neu, t("set.password.hint")),
      field(t("set.password.repeat"), rep), out,
      el("div", { class: "dialog-actions" }, el("button", { class: "btn btn-primary", type: "submit", text: t("set.password.go") }))));
  }

  function renderConfig() {
    const q = filter.value.trim().toLowerCase();
    cfgBox.replaceChildren(...page.sections.map((s) => {
      const keys = s.keys.filter((k) => !q || s.name.includes(q) || k.key.includes(q) || (k.value || "").toLowerCase().includes(q));
      if (!keys.length) return null;
      return el("details", { class: "cfg-section", open: q ? true : null },
        el("summary", {}, el("span", { class: "mono", text: `[${s.name}]` }), el("span", { class: "muted", text: String(keys.length) })),
        el("div", { class: "cfg-rows" }, keys.map((k) => cfgRow(s.name, k))));
    }).filter(Boolean));
  }

  function cfgRow(section, k) {
    if (k.secret) {
      return el("div", { class: "cfg-row" }, el("span", { class: "mono cfg-key", text: k.key }),
        el("span", { class: "muted", text: k.set ? t("set.secret.set") : t("set.secret.empty") }));
    }
    const input = el("input", { type: "text", class: "mono", value: k.value, "aria-label": `${section}.${k.key}`, spellcheck: "false" });
    const save = el("button", { class: "btn btn-small", type: "submit", text: t("common.save"), disabled: true });
    input.addEventListener("input", () => { save.disabled = input.value === k.value; });
    return el("form", { class: "cfg-row", onsubmit: async (ev) => {
      ev.preventDefault();
      const r = await post("/api/config/set", { section, key: k.key, value: input.value }, t("cmd.done"));
      if (r.data.ok) { k.value = input.value; save.disabled = true; }
    } }, el("label", { class: "mono cfg-key", for: input.id = `cfg-${section}-${k.key}`.replace(/[^a-z0-9_-]/gi, "_"), text: k.key }), input, save);
  }

  function renderSession() {
    const cur = SESSION_OPTIONS.some(([v]) => v === page.sessionMinutes) ? page.sessionMinutes : 120;
    let initial = String(cur);
    const sel = el("select", { "aria-label": t("set.session.label") },
      SESSION_OPTIONS.map(([v, key]) => el("option", { value: String(v), text: t(key), selected: cur === v ? true : null })));
    const out = el("div", { class: "form-out" });
    sel.addEventListener("change", updateSaveButton);
    sessionBox.replaceChildren(el("div", { class: "stack" },
      el("p", { class: "muted", text: t("set.session.hint") }),
      field(t("set.session.label"), sel),
      out));
    registerSaveParticipant({
      id: "session", label: t("set.session.title"),
      dirty: () => sel.value !== initial,
      validate: async () => ({ ok: sel.validity.valid }),
      save: async () => {
        const r = await api("/api/config/set", { section: "web", key: "session_minutes", value: sel.value });
        if (r.ok && r.data.ok) {
          page.sessionMinutes = Number(sel.value);
          initial = sel.value;
          out.replaceChildren(el("p", { class: "msg msg-ok", text: t("set.session.saved") }));
          return { ok: true };
        }
        const lines = r.data.lines && r.data.lines.length ? r.data.lines : [{ text: t("cmd.error"), tag: "warn" }];
        out.replaceChildren(outputLines(lines));
        return { ok: false, errors: lines.map((x) => Array.isArray(x) ? x[0] : x.text || x) };
      },
    });
  }

  // -- MeshCom-Knoten ---------------------------------------------------------
  function extudpLines(p) {
    if (p.auth_error === "badpw") return [el("p", { class: "msg msg-warn", text: t("set.mesh.extudp.badpw") })];
    if (p.auth_error === "throttled") return [el("p", { class: "msg msg-warn", text: t("set.mesh.extudp.throttled") })];
    if (p.needs_password) return [el("p", { class: "msg msg-warn", text: t("set.mesh.extudp.pw") })];
    if (p.extudp_enabled === true) {
      const bits = [t("set.mesh.extudp.on")];
      if (p.extudp_ip) bits.push(t("set.mesh.extudp.ip", { ip: p.extudp_ip }));
      return [el("p", { class: "msg msg-ok", text: bits.join(" · ") })];
    }
    if (p.extudp_enabled === false) return [el("p", { class: "msg msg-warn", text: t("set.mesh.extudp.off") })];
    return [el("p", { class: "msg msg-info", text: t("set.mesh.extudp.unknown") })];
  }

  function renderProbe() {
    const items = [];
    if (probeState) {
      const p = probeState;
      if (p.http_ok) {
        const bits = [t("set.mesh.http.ok")];
        if (p.firmware) bits.push(t("set.mesh.http.firmware", { fw: p.firmware }));
        if (p.detected_call) bits.push(t("set.mesh.http.call", { call: p.detected_call }));
        items.push(el("p", { class: "msg msg-ok", text: bits.join(" · ") }));
      } else {
        items.push(el("p", { class: "msg msg-warn", text: t("set.mesh.http.fail") }));
      }
      const udp = p.udp || {};
      const port = udp.port || (meshState && meshState.port) || 1799;
      if (udp.udp_route_ok) {
        items.push(el("p", { class: "msg msg-ok", text: t("set.mesh.udp.ok", { port }) }));
        if (udp.rx_count) items.push(el("p", { class: "msg msg-info", text: t("set.mesh.udp.rx", { n: udp.rx_count }) }));
      } else {
        items.push(el("p", { class: "msg msg-warn", text: t("set.mesh.udp.note", { port }) }));
      }
      items.push(...extudpLines(p));
      const gnosIp = p.gnos_ip || (meshState && meshState.gnos_ip) || "";
      if (extudpWarning || (p.extudp_match === false && meshState && meshState.enabled)) {
        items.push(el("div", { class: "msg msg-warn", role: "alert", text: t("set.mesh.warn", { gnos_ip: gnosIp }) }));
      }
    } else {
      items.push(el("p", { class: "muted", text: t("set.mesh.probe.hint") }));
    }
    probeBox.replaceChildren(...items);
  }

  function renderConfigure() {
    const httpOk = !!(probeState && probeState.http_ok);
    const gnosIp = (probeState && probeState.gnos_ip) || (meshState && meshState.gnos_ip) || "";
    const extudpInput = el("input", { type: "text", autocomplete: "off", spellcheck: "false",
      "aria-label": t("set.mesh.configure.extudp_ip"), value: configuredIp || gnosIp });
    extudpInput.addEventListener("input", () => { configuredIp = extudpInput.value; });
    const rebootInput = el("input", { type: "checkbox", "aria-label": t("set.mesh.configure.reboot") });
    rebootInput.checked = true;
    const out = el("div", { class: "form-out" });
    const goBtn = btn(t("set.mesh.configure.go"), () => configureNode(extudpInput, rebootInput, out, goBtn), "btn btn-primary");
    configureBox.replaceChildren(el("details", { class: "mesh-configure", open: httpOk ? true : null },
      el("summary", { text: t("set.mesh.configure.title") }),
      el("div", { class: "stack" },
        field(t("set.mesh.configure.extudp_ip"), extudpInput),
        el("label", { class: "mesh-reboot" }, rebootInput, el("span", { text: t("set.mesh.configure.reboot") })),
        el("div", { class: "dialog-actions" }, goBtn),
        out)));
  }

  async function checkMesh() {
    const ip = ipInput.value.trim();
    if (!ip) { ipInput.focus(); toast(t("set.mesh.ip.required"), "warn"); return; }
    checkBtn.disabled = true;
    const r = await api("/api/meshcom/node/check", {
      node_ip: ip,
      node_call: callInput.value.trim().toUpperCase(),
      password: pwInput.value,
    });
    checkBtn.disabled = false;
    if (!r.ok || r.data.ok === false) {
      toast((r.data && r.data.error) || t("cmd.error"), "warn");
      return;
    }
    probeState = r.data;
    extudpWarning = false;
    renderProbe();
    renderConfigure();
  }

  async function saveMesh() {
    const portVal = Number(portInput.value || 1799);
    const r = await api("/api/meshcom/node", {
      enabled: enabledInput.checked,
      node_call: callInput.value.trim().toUpperCase(),
      node_ip: ipInput.value.trim(),
      port: portVal,
      password: pwInput.value,
    });
    if (!r.ok || r.data.ok === false) {
      return { ok: false, errors: [(r.data && r.data.error) || t("cmd.error")] };
    }
    meshState = r.data.node || null;
    probeState = r.data.probe || probeState;
    extudpWarning = !!(r.data && r.data.extudp_warning);
    if (meshState) {
      enabledInput.checked = !!meshState.enabled;
      callInput.value = meshState.node_call || "";
      ipInput.value = meshState.node_ip || "";
      portInput.value = String(meshState.port || 1799);
    }
    meshInitial = {
      enabled: enabledInput.checked,
      node_call: callInput.value.trim().toUpperCase(),
      node_ip: ipInput.value.trim(),
      port: String(Number(portInput.value || 1799)),
    };
    renderProbe();
    renderConfigure();
    hooks.refresh();
    return { ok: true };
  }

  async function configureNode(extudpInput, rebootInput, out, goBtn) {
    const ip = ipInput.value.trim();
    if (!ip) { ipInput.focus(); toast(t("set.mesh.ip.required"), "warn"); return; }
    goBtn.disabled = true;
    const r = await api("/api/meshcom/node/configure", {
      node_ip: ip,
      extudp_ip: extudpInput.value.trim(),
      password: pwInput.value,
      reboot: rebootInput.checked,
    });
    goBtn.disabled = false;
    if (!r.ok || r.data.ok === false) {
      const d = r.data || {};
      if (d.needs_password) out.replaceChildren(el("p", { class: "msg msg-warn", text: t("set.mesh.configure.needpw") }));
      else if (d.throttled) out.replaceChildren(el("p", { class: "msg msg-warn", text: t("set.mesh.extudp.throttled") }));
      else out.replaceChildren(el("p", { class: "msg msg-warn", text: d.error || t("cmd.error") }));
      return;
    }
    const bits = [t("set.mesh.configure.done")];
    if (r.data.rebooted) bits.push(t("set.mesh.configure.rebooted"));
    out.replaceChildren(el("p", { class: "msg msg-ok", text: bits.join(" · ") }));
    hooks.refresh();
  }

  async function loadMesh() {
    const res = await api("/api/meshcom/node");
    if (!res.ok || page.destroyed) return;
    meshState = res.data;
    enabledInput.checked = !!meshState.enabled;
    callInput.value = meshState.node_call || "";
    ipInput.value = meshState.node_ip || "";
    portInput.value = String(meshState.port || 1799);
    meshInitial = {
      enabled: enabledInput.checked,
      node_call: callInput.value.trim().toUpperCase(),
      node_ip: ipInput.value.trim(),
      port: String(Number(portInput.value || 1799)),
    };
    registerSaveParticipant({
      id: "meshcom", label: t("set.mesh.title"),
      dirty: () => !meshInitial || enabledInput.checked !== meshInitial.enabled
        || callInput.value.trim().toUpperCase() !== meshInitial.node_call
        || ipInput.value.trim() !== meshInitial.node_ip
        || String(portInput.value || "").trim() !== meshInitial.port,
      validate: async () => {
        const r = await api("/api/meshcom/node/validate", {
          enabled: enabledInput.checked,
          node_call: callInput.value.trim().toUpperCase(),
          node_ip: ipInput.value.trim(),
          port: portInput.value.trim(),
        });
        return r.ok && r.data.ok ? { ok: true } : { ok: false,
          errors: [(r.data && r.data.error) || t("cmd.error")] };
      },
      save: saveMesh,
    });
    renderProbe();
    renderConfigure();
  }

  async function load() {
    const [res, sessRes, ukwRes] = await Promise.all([api("/api/config"), api("/api/session"), api("/api/ukw")]);
    if (!res.ok || page.destroyed) return;
    page.sections = res.data.sections;
    page.sessionMinutes = (sessRes.ok && Number(sessRes.data.session_minutes)) || 120;
    pathLine.textContent = res.data.path;
    renderTheme();
    renderSession();
    renderMedia();
    render7Plus();
    renderConfig();
    page.ukwState = ukwRes.ok ? ukwRes.data : { available: false };
    renderUkw();
    renderMeshRoute();
    loadMesh();
  }
  function renderUkw() {
    const info = page.ukwState || { available: false };
    ukwCard.hidden = !info.available;
    if (!info.available) return;
    const toggle = el("input", { type: "checkbox", checked: !!info.enabled,
      "aria-label": t("set.ukw.enabled") });
    const status = el("p", { class: "muted", text: t("set.ukw.hint") });
    const summary = [];
    for (const [name, channel] of Object.entries(info.channels || {})) {
      const waiting = (channel.waiting_stations || []).join(", ") || "-";
      const clients = (channel.clients || []).map((client) =>
        `${client.call} ${client.supported ? "GNOS" : "Altclient"} · ${client.pending} offen · ${client.pace_ms} ms`);
      summary.push(`${name}: ${waiting}${clients.length ? ` · ${clients.join(", ")}` : ""}`);
    }
    if (summary.length) status.textContent += ` ${t("set.ukw.waiting")}: ${summary.join("; ")}`;
    toggle.addEventListener("change", async () => {
      toggle.disabled = true;
      const r = await api("/api/ukw/set", { enabled: toggle.checked });
      if (r.ok && r.data.ok) {
        page.ukwState.enabled = toggle.checked;
        toast(t(toggle.checked ? "set.ukw.on" : "set.ukw.off"), "ok");
      } else {
        toggle.checked = !toggle.checked;
        toast(t("cmd.error"), "warn");
      }
      toggle.disabled = false;
    });
    ukwBox.replaceChildren(el("label", { class: "mesh-toggle" }, toggle,
      el("span", { text: t("set.ukw.enabled") })), status);
  }
  function renderMedia() {
    const imgSec = page.sections.find((s) => s.name === "images");
    const retKey = imgSec && imgSec.keys.find((k) => k.key === "retention_days");
    const cur = (retKey && Number(retKey.value)) || 7;
    let initial = String(cur);
    const inp = el("input", { type: "number", min: "1", max: "365", step: "1", value: String(cur),
      "aria-label": t("set.media.retention") });
    const out = el("div", { class: "form-out" });
    inp.addEventListener("input", updateSaveButton);
    mediaBox.replaceChildren(el("div", { class: "stack" },
      el("p", { class: "muted", text: t("set.media.hint") }),
      field(t("set.media.retention"), inp),
      out));
    registerSaveParticipant({
      id: "media", label: t("set.media.title"),
      dirty: () => inp.value !== initial,
      validate: async () => ({ ok: inp.value !== "" && Number.isInteger(Number(inp.value)) && Number(inp.value) >= 1 && Number(inp.value) <= 365,
        errors: [t("set.media.invalid")] }),
      save: async () => {
        const r = await api("/api/config/set", { section: "images", key: "retention_days", value: inp.value });
        if (r.ok && r.data.ok) {
          if (retKey) retKey.value = inp.value;
          initial = inp.value;
          out.replaceChildren(el("p", { class: "msg msg-ok", text: t("set.media.saved") }));
          return { ok: true };
        }
        const lines = (r.data && r.data.lines) || [{ text: t("cmd.error"), tag: "warn" }];
        out.replaceChildren(outputLines(lines));
        return { ok: false, errors: lines.map((x) => Array.isArray(x) ? x[0] : x.text || x) };
      },
    });
  }
  function render7Plus() {
    const bbsSec = page.sections.find((s) => s.name === "bbs");
    const spKey = bbsSec && bbsSec.keys.find((k) => k.key === "sevenplus_max_kb");
    const cur = (spKey && Number(spKey.value)) || 500;
    let initial = String(cur);
    const inp = el("input", { type: "number", min: "30", max: "10240", step: "1", value: String(cur),
      "aria-label": t("set.7plus.max_kb") });
    const out = el("div", { class: "form-out" });
    inp.addEventListener("input", updateSaveButton);
    sevenPlusBox.replaceChildren(el("div", { class: "stack" },
      el("p", { class: "muted", text: t("set.7plus.hint") }),
      field(t("set.7plus.max_kb"), inp),
      out));
    registerSaveParticipant({
      id: "sevenplus", label: t("set.7plus.title"),
      dirty: () => inp.value !== initial,
      validate: async () => ({ ok: inp.value !== "" && Number.isInteger(Number(inp.value)) && Number(inp.value) >= 30 && Number(inp.value) <= 10240,
        errors: [t("set.7plus.invalid")] }),
      save: async () => {
        const r = await api("/api/config/set", { section: "bbs", key: "sevenplus_max_kb", value: inp.value });
        if (r.ok && r.data.ok) {
          if (spKey) spKey.value = inp.value;
          initial = inp.value;
          out.replaceChildren(el("p", { class: "msg msg-ok", text: t("set.7plus.saved") }));
          return { ok: true };
        }
        const lines = (r.data && r.data.lines) || [{ text: t("cmd.error"), tag: "warn" }];
        out.replaceChildren(outputLines(lines));
        return { ok: false, errors: lines.map((x) => Array.isArray(x) ? x[0] : x.text || x) };
      },
    });
  }
  function renderMeshRoute() {
    const sec = page.sections.find((s) => s.name === "mesh_route");
    const key = sec && sec.keys.find((k) => k.key === "hamnet_port_split");
    let initial = !!(key && ["yes", "true", "1", "on"].includes(String(key.value).toLowerCase()));
    const chk = el("input", { type: "checkbox", checked: initial,
      "aria-label": t("set.meshroute.split") });
    const relayKey = sec && sec.keys.find((k) => k.key === "chat_relay");
    let initialRelay = !!(relayKey && ["yes", "true", "1", "on"].includes(String(relayKey.value).toLowerCase()));
    const relayChk = el("input", { type: "checkbox", checked: initialRelay,
      "aria-label": t("set.meshroute.relay") });
    const out = el("div", { class: "form-out" });
    chk.addEventListener("change", updateSaveButton);
    relayChk.addEventListener("change", updateSaveButton);
    meshRouteBox.replaceChildren(el("div", { class: "stack" },
      el("label", { class: "mesh-toggle" }, chk, el("span", { text: t("set.meshroute.split") })),
      el("p", { class: "muted", text: t("set.meshroute.hint") }),
      el("label", { class: "mesh-toggle" }, relayChk, el("span", { text: t("set.meshroute.relay") })),
      el("p", { class: "muted", text: t("set.meshroute.relay.hint") }),
      el("p", { class: "msg msg-info", text: t("set.meshroute.warning") }),
      out));
    registerSaveParticipant({
      id: "meshroute", label: t("set.meshroute.title"),
      dirty: () => chk.checked !== initial || relayChk.checked !== initialRelay,
      validate: async () => ({ ok: true, errors: [] }),
      save: async () => {
        const changes = [];
        if (chk.checked !== initial) {
          changes.push({ k: "hamnet_port_split", val: chk.checked ? "yes" : "no",
            apply: (v) => { if (key) key.value = v; initial = chk.checked; } });
        }
        if (relayChk.checked !== initialRelay) {
          changes.push({ k: "chat_relay", val: relayChk.checked ? "yes" : "no",
            apply: (v) => { if (relayKey) relayKey.value = v; initialRelay = relayChk.checked; } });
        }
        for (const item of changes) {
          const r = await api("/api/config/set", { section: "mesh_route", key: item.k, value: item.val });
          if (r.ok && r.data.ok) {
            item.apply(item.val);
          } else {
            const lines = (r.data && r.data.lines) || [{ text: t("cmd.error"), tag: "warn" }];
            out.replaceChildren(outputLines(lines));
            return { ok: false, errors: lines.map((x) => Array.isArray(x) ? x[0] : x.text || x) };
          }
        }
        out.replaceChildren(el("p", { class: "msg msg-ok", text: t("set.meshroute.saved") }));
        return { ok: true };
      },
    });
  }
  renderPassword();
  renderSession();
  renderProbe();
  renderConfigure();
  const backupPanel = renderBackupPanel(backupBox, { mode: "full" });
  page.destroy = () => {
    page.destroyed = true;
    if (backupPanel && backupPanel.destroy) backupPanel.destroy();
  };
  load();
  return page;
}

// -- S&F Admin ---------------------------------------------------------------
function sfRxDateTime(ts) {
  if (!ts) return "-";
  const d = new Date(ts * 1000);
  const pad = (n) => String(n).padStart(2, "0");
  return `${pad(d.getDate())}.${pad(d.getMonth() + 1)}. ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function sfAdminPage(main) {
  const page = { destroyed: false };
  const body = el("div", { class: "stack" });
  const rxState = { scope: "last", query: "", items: [] };
  const rxCount = el("span", { class: "sf-rx-count mono muted" });
  const rxBox = el("div", { class: "sf-rx-wrap" });
  const rxSearch = el("input", {
    type: "search",
    class: "input-small",
    placeholder: t("sf.rx.search"),
    "aria-label": t("sf.rx.search"),
  });
  const rxLastBtn = btn(t("sf.rx.scope.last"), () => setScope("last"), "btn btn-small btn-primary");
  const rxAllBtn = btn(t("sf.rx.scope.all"), () => setScope("all"), "btn btn-small");
  rxLastBtn.setAttribute("aria-pressed", "true");
  rxAllBtn.setAttribute("aria-pressed", "false");

  function updateScopeButtons() {
    const isLast = rxState.scope === "last";
    rxLastBtn.className = isLast ? "btn btn-small btn-primary" : "btn btn-small";
    rxAllBtn.className = !isLast ? "btn btn-small btn-primary" : "btn btn-small";
    rxLastBtn.setAttribute("aria-pressed", isLast ? "true" : "false");
    rxAllBtn.setAttribute("aria-pressed", !isLast ? "true" : "false");
  }

  function renderInbox() {
    const q = rxState.query;
    const all = rxState.items;
    const shown = q
      ? all.filter((it) =>
          (it.title || "").toLowerCase().includes(q)
          || (it.rubric || "").toLowerCase().includes(q)
          || (it.sender || "").toLowerCase().includes(q)
          || (it.partner || "").toLowerCase().includes(q)
          || (it.recipient || "").toLowerCase().includes(q))
      : all;
    rxCount.textContent = q && shown.length !== all.length
      ? t("sf.rx.count.filtered", { shown: shown.length, total: all.length })
      : t("sf.rx.count", { n: shown.length });
    if (!shown.length) {
      rxBox.replaceChildren(el("p", { class: "empty", text: t("sf.rx.empty") }));
      return;
    }
    const rows = shown.map((it) => {
      const isPriv = it.kind === "private";
      const isTransit = it.kind === "transit";
      const rowCls = (isPriv || isTransit)
        ? (isTransit ? "sf-rx-priv sf-rx-transit" : "sf-rx-priv")
        : "";
      let rubricCell;
      if (isPriv || isTransit) {
        const badgeCls = isTransit
          ? "badge sf-rx-badge sf-rx-badge-transit"
          : "badge sf-rx-badge sf-rx-badge-priv";
        const badgeText = t(isTransit ? "sf.rx.kind.transit" : "sf.rx.kind.private");
        rubricCell = el("td", {},
          el("span", { class: badgeCls, text: badgeText }),
          it.recipient ? " " : null,
          it.recipient ? el("span", { class: "mono sf-rx-recip", text: `→ ${it.recipient}` }) : null);
      } else {
        rubricCell = el("td", { class: "mono", text: it.rubric || "-" });
      }
      return el("tr", { class: rowCls },
        el("td", { class: "mono muted sf-rx-time", text: sfRxDateTime(it.ts) }),
        rubricCell,
        el("td", { class: "sf-rx-title", text: it.title || "-" }),
        el("td", { class: "mono sf-rx-small", text: it.sender || "-" }),
        el("td", { class: "mono sf-rx-small", text: it.partner || "-" }));
    });
    rxBox.replaceChildren(
      el("table", { class: "table sf-rx-table" },
        el("thead", {}, el("tr", {},
          el("th", { text: t("sf.rx.col.time") }),
          el("th", { text: t("sf.rx.col.rubric") }),
          el("th", { text: t("sf.rx.col.title") }),
          el("th", { text: t("sf.rx.col.sender") }),
          el("th", { text: t("sf.rx.col.partner") }))),
        el("tbody", {}, rows)));
  }

  async function loadInbox() {
    const res = await api(`/api/sf/inbox?scope=${encodeURIComponent(rxState.scope)}`);
    if (!res.ok || page.destroyed) return;
    rxState.items = res.data.items || [];
    renderInbox();
  }

  function setScope(next) {
    if (rxState.scope === next) return;
    rxState.scope = next;
    updateScopeButtons();
    loadInbox();
  }

  rxSearch.addEventListener("input", debounce(() => {
    rxState.query = rxSearch.value.trim().toLowerCase();
    renderInbox();
  }, 150));

  const inboxCard = el("section", { class: "card stack" },
    el("div", { class: "card-head" },
      el("h2", { text: t("sf.rx.title") }),
      el("div", { class: "sf-rx-controls" },
        el("div", { class: "segmented" }, rxLastBtn, rxAllBtn),
        rxSearch,
        rxCount)),
    rxBox,
    el("div", { class: "sf-rx-legend muted" },
      el("span", { class: "sf-rx-legend-item" },
        el("span", { class: "sf-rx-swatch sf-rx-swatch-priv" }),
        el("span", { text: t("sf.rx.legend.private") })),
      el("span", { class: "sf-rx-legend-item" },
        el("span", { class: "sf-rx-swatch sf-rx-swatch-transit" }),
        el("span", { text: t("sf.rx.legend.transit") })),
      el("span", { class: "sf-rx-legend-item" },
        el("span", { class: "sf-rx-swatch" }),
        el("span", { text: t("sf.rx.legend.bulletin") }))));

  const kickAll = btn(t("sf.kick.all"), async () => {
    const r = await api("/api/sf/kick", {});
    toast(r.ok && r.data.ok ? t("sf.kick.started") : t("cmd.error"), r.ok && r.data.ok ? "ok" : "warn");
    setTimeout(load, 1500);
  }, "btn btn-primary", "refresh");
  const refreshBtn = btn(t("common.refresh"), () => load(), "btn", "refresh");
  main.replaceChildren(
    el("div", { class: "page-head" }, el("h1", { text: t("sf.title") }), el("div", { class: "segmented" }, refreshBtn, kickAll)),
    body);

  function render(d) {
    const today = d.today || { in: 0, out: 0, errors: 0 };
    const tel = d.telnet || {};
    const kpis = el("div", { class: "hud-kpis" },
      el("section", { class: "card hud-kpi" }, el("div", { class: "stat-label", text: t("sf.today.in") }), el("p", { class: "stat-value", text: String(today.in || 0) })),
      el("section", { class: "card hud-kpi" }, el("div", { class: "stat-label", text: t("sf.today.out") }), el("p", { class: "stat-value", text: String(today.out || 0) })),
      el("section", { class: "card hud-kpi" }, el("div", { class: "stat-label", text: t("sf.today.err") }), el("p", { class: "stat-value", text: String(today.errors || 0) })),
      el("section", { class: "card hud-kpi" }, el("div", { class: "stat-label", text: t("sf.telnet") }),
        el("p", { class: "stat-value", text: tel.listening ? `:${tel.port}` : t("state.off") }),
        el("p", { class: "stat-sub", text: tel.listening ? t("sf.telnet.clients", { n: tel.clients || 0 }) : "" })));

    // Partner + Intervall + Kick
    const schedOpts = [
      ["5", "5 min"], ["15", "15 min"], ["30", "30 min"],
      ["60", "60 min"], ["120", "120 min"], ["00:00", "00:00 (24h)"],
    ];
    const partnerRows = (d.partners || []).map((p) => {
      const sel = el("select", { class: "mono" }, schedOpts.map(([v, lbl]) =>
        el("option", { value: v, text: lbl, selected: p.schedule === v ? true : null })));
      if (!schedOpts.some(([v]) => v === p.schedule) && p.schedule) {
        sel.append(el("option", { value: p.schedule, text: p.schedule, selected: true }));
      }
      sel.addEventListener("change", async () => {
        const r = await api("/api/sf/schedule", { partner: p.call, schedule: sel.value });
        toast(r.ok && r.data.ok ? t("sf.sched.saved") : t("cmd.error"), r.ok && r.data.ok ? "ok" : "warn");
        load();
      });
      return el("tr", {},
        el("td", { class: "mono", text: p.call }),
        el("td", { class: "mono", text: p.path }),
        el("td", {}, sel),
        el("td", { class: "mono", text: p.next_run ? dateTime(p.next_run) : "-" }),
        el("td", {}, btn(t("sf.kick"), async () => {
          const r = await api("/api/sf/kick", { partner: p.call });
          toast(r.ok && r.data.ok ? t("sf.kick.started") : t("cmd.error"), r.ok && r.data.ok ? "ok" : "warn");
          setTimeout(load, 1500);
        }, "btn btn-small btn-primary")));
    });
    const partnersCard = el("section", { class: "card" },
      el("div", { class: "card-head" }, el("h2", { text: t("sf.partners") })),
      partnerRows.length
        ? el("table", { class: "table" },
            el("thead", {}, el("tr", {},
              el("th", { text: t("sf.partner") }), el("th", { text: t("sf.path") }),
              el("th", { text: t("sf.schedule") }), el("th", { text: t("sf.next") }), el("th", { text: "" }))),
            el("tbody", {}, partnerRows))
        : el("p", { class: "muted", text: t("sf.partners.none") }));

    // Tagesstatistik (14 Tage)
    const dayRows = (d.days || []).map((day) => el("tr", {},
      el("td", { class: "mono", text: day.date }),
      el("td", { class: "mono", text: String(day.in || 0) }),
      el("td", { class: "mono", text: String(day.out || 0) }),
      el("td", { class: day.errors ? "mono badge-warn" : "mono", text: String(day.errors || 0) })));
    const statsCard = el("section", { class: "card" },
      el("div", { class: "card-head" }, el("h2", { text: t("sf.stats.title") })),
      el("table", { class: "table" },
        el("thead", {}, el("tr", {},
          el("th", { text: t("sf.date") }), el("th", { text: t("sf.in") }),
          el("th", { text: t("sf.out") }), el("th", { text: t("sf.err") }))),
        el("tbody", {}, dayRows)));

    // bbs_users.ini Verwaltung
    const openUserDialog = (action, preCall = "") => {
      const callIn = el("input", { type: "text", required: true, value: preCall, class: "mono", disabled: action === "passwd" ? true : null });
      const roleSel = el("select", {}, [el("option", { value: "forward", text: "forward" }), el("option", { value: "user", text: "user" })]);
      const pwIn = el("input", { type: "password", required: true, minlength: "8" });
      const fields = [field(t("sf.user.call"), callIn)];
      if (action === "add") fields.push(field(t("sf.user.role"), roleSel));
      fields.push(field(t("set.password.new"), pwIn));
      formDialog(t(action === "add" ? "sf.user.add" : "sf.user.passwd"), fields, t("bbs.save"), async () => {
        const res = await api("/api/sf/user", { action, call: callIn.value, role: roleSel.value, password: pwIn.value });
        if (res.ok && res.data.ok) load();
        return { ok: res.ok && res.data.ok, data: { ok: res.ok && res.data.ok, lines: [{ text: res.data.message || res.data.error || t("cmd.done"), tag: res.data.ok ? "ok" : "warn" }] } };
      });
    };
    const userRows = (d.users || []).map((u) => el("tr", {},
      el("td", { class: "mono", text: u.call }),
      el("td", { class: "mono", text: u.role }),
      el("td", { class: "segmented" },
        btn(t("sf.user.passwd"), () => openUserDialog("passwd", u.call), "btn btn-small"),
        btn(t("mail.delete"), async () => {
          const r = await api("/api/sf/user", { action: "del", call: u.call });
          toast(r.data.message || t("cmd.done"), r.data.ok ? "ok" : "warn");
          load();
        }, "btn btn-small btn-danger"))));
    const usersCard = el("section", { class: "card" },
      el("div", { class: "card-head" },
        el("h2", { text: t("sf.users.title") }),
        btn(t("sf.user.add"), () => openUserDialog("add"), "btn btn-small btn-primary")),
      userRows.length
        ? el("table", { class: "table" },
            el("thead", {}, el("tr", {}, el("th", { text: t("sf.user.call") }), el("th", { text: t("sf.user.role") }), el("th", { text: "" }))),
            el("tbody", {}, userRows))
        : el("p", { class: "muted", text: t("sf.users.none") }));

    // bbs_fwd.ini Texteditor
    const iniTa = el("textarea", { class: "mono", rows: "12" });
    iniTa.value = d.ini || "";
    const saveIni = async (andKick) => {
      const r = await api("/api/sf/ini", { content: iniTa.value });
      if (!r.ok || !r.data.ok) {
        toast((r.data && r.data.error) || t("cmd.error"), "warn");
        return;
      }
      toast(t("sf.ini.saved"), "ok");
      if (andKick) await api("/api/sf/kick", {});
      load();
    };
    const iniCard = el("section", { class: "card" },
      el("div", { class: "card-head" },
        el("h2", { text: "bbs_fwd.ini" }),
        el("div", { class: "segmented" },
          btn(t("bbs.save"), () => saveIni(false), "btn btn-small btn-primary"),
          btn(t("sf.ini.savekick"), () => saveIni(true), "btn btn-small"))),
      iniTa);

    // Letzte 100 Zeilen S&F-Protokoll
    const logLines = (d.log || []).slice(-100).reverse().map((e) => {
      const cls = e.kind === "error" ? "msg msg-warn" : (e.kind === "ok" ? "msg msg-ok" : "msg");
      return el("div", { class: cls },
        el("span", { class: "mono muted", text: `${dateTime(e.ts)} [${e.partner || "-"}] ` }),
        el("span", { class: "mono", text: e.text || "" }));
    });
    const logCard = el("section", { class: "card" },
      el("div", { class: "card-head" }, el("h2", { text: t("sf.log.title") })),
      logLines.length ? el("div", { class: "log-box" }, logLines) : el("p", { class: "muted", text: t("sf.log.empty") }));

    body.replaceChildren(kpis, partnersCard, el("div", { class: "split" }, statsCard, usersCard), iniCard, inboxCard, logCard);
  }

  async function load() {
    const [res] = await Promise.all([api("/api/sf"), loadInbox()]);
    if (!res.ok || page.destroyed) return;
    render(res.data);
  }
  page.destroy = () => { page.destroyed = true; };
  load();
  return page;
}

function formatUkwTime(ts) {
  if (!ts) return "-";
  const d = typeof ts === "number" ? new Date(ts * 1000) : new Date(ts);
  if (Number.isNaN(d.getTime())) return String(ts);
  return d.toLocaleString(dateLocale(), {
    day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
  });
}

export function ukwAdminPage(main) {
  const page = { destroyed: false };
  const body = el("div", { class: "stack" });
  main.replaceChildren(body);
  let timer = null;
  let busy = false;

  function render(d) {
    if (!d || !d.available) {
      body.replaceChildren(card(t("nav.ukwadmin"), "radio",
        el("p", { class: "muted", text: t("ukw.admin.unavailable") })));
      return;
    }
    const toggle = el("input", { type: "checkbox", checked: !!d.enabled,
      "aria-label": t("set.ukw.enabled") });
    toggle.addEventListener("change", async () => {
      toggle.disabled = true;
      const r = await api("/api/ukw/set", { enabled: toggle.checked });
      if (r.ok && r.data.ok) {
        toast(t(toggle.checked ? "set.ukw.on" : "set.ukw.off"), "ok");
        load();
      } else {
        toggle.checked = !toggle.checked;
        toast(t("cmd.error"), "warn");
      }
      toggle.disabled = false;
    });
    const topCard = cardWithActions(
      t("ukw.admin.title"),
      "radio",
      el("div", { class: "segmented" },
        badge(d.enabled ? "ok" : "muted", t(d.enabled ? "ukw.admin.state.on" : "ukw.admin.state.off")),
        btn(t("common.refresh"), () => load(), "btn btn-small")),
      el("label", { class: "mesh-toggle" }, toggle, el("span", { text: t("set.ukw.enabled") })),
      el("p", { class: "muted", text: t("ukw.admin.hint") }),
    );

    const chanCards = [];
    for (const [name, ch] of Object.entries(d.channels || {})) {
      const waiting = (ch.waiting_stations || []).join(", ") || "-";
      const clientRows = (ch.clients || []).map((c) => {
        const ulPace = c.pace_ms || 0;
        const dlPace = c.dl_pace_ms || 0;
        const throttled = ulPace > 0 || dlPace > 0;
        const active = c.pending > 0 || c.sendq > 0;
        const paceCls = throttled ? "warn" : "ok";
        const stateText = throttled
          ? t("ukw.admin.status.throttled")
          : (active ? t("ukw.admin.status.active") : t("ukw.admin.status.idle"));
        return el("tr", {},
          el("td", { class: "mono", text: c.call || "-" }),
          el("td", {}, c.supported ? badge("ok", "GNOS") : badge("muted", t("ukw.admin.legacy"))),
          el("td", {}, badge(throttled ? "warn" : (active ? "ok" : "muted"), stateText)),
          el("td", { class: "num" }, badge(paceCls, `${ulPace} / ${dlPace} ms`)),
          el("td", { class: "num mono", text: throttled || c.lease_s > 0 ? `${c.lease_s} s` : "-" }),
          el("td", { class: "num mono", text: `${c.pending} / ${c.sendq}` }),
          el("td", { class: "num mono", text: `${c.received} / ${c.sent || 0} B` }),
          el("td", { class: "num mono", text: String(c.maxframe || "-") }),
          el("td", { class: "num mono muted", text: c.seq ? String(c.seq) : "-" }),
        );
      });
      const schedRows = Object.entries(ch.stations || {}).map(([st, info]) => el("tr", {},
        el("td", { class: "mono", text: st }),
        el("td", { class: "num mono", text: String(Math.round(info.frames || 0)) }),
        el("td", { class: "num mono", text: `${Number(info.airtime || 0).toFixed(1)} s` }),
        el("td", { class: "num mono", text: String(Math.round(info.acked || 0)) }),
        el("td", { class: "num mono", text: String(Math.round(info.retries || 0)) }),
      ));
      chanCards.push(card(
        `${t("ukw.admin.channel")} ${name} (${ch.baud || 0} Bd)`,
        "antenna",
        el("p", { class: "muted", text: `${t("set.ukw.waiting")}: ${waiting}` }),
        table(
          [[t("ukw.admin.col.station"), null, t("ukw.admin.exp.station")],
           [t("ukw.admin.col.type"), null, t("ukw.admin.exp.type")],
           [t("ukw.admin.col.status"), null, t("ukw.admin.exp.status")],
           [t("ukw.admin.col.pace"), "num", t("ukw.admin.exp.pace")],
           [t("ukw.admin.col.lease"), "num", t("ukw.admin.exp.lease")],
           [t("ukw.admin.col.pending"), "num", t("ukw.admin.exp.pending")],
           [t("ukw.admin.col.rx60"), "num", t("ukw.admin.exp.rx60")],
           [t("ukw.admin.col.maxframe"), "num", t("ukw.admin.exp.maxframe")],
           ["Seq", "num", t("ukw.admin.exp.seq")]],
          clientRows,
          t("ukw.admin.clients.empty"),
          "ukw-table",
        ),
        schedRows.length
          ? el("div", { class: "stack" },
              el("h3", { text: t("ukw.admin.sched.title") }),
              table(
                [[t("ukw.admin.col.station"), null, t("ukw.admin.exp.station")],
                 [t("ukw.admin.col.frames"), "num", t("ukw.admin.exp.frames")],
                 [t("ukw.admin.col.airtime"), "num", t("ukw.admin.exp.airtime")],
                 ["ACKs", "num", t("ukw.admin.exp.acks")],
                 ["Retries", "num", t("ukw.admin.exp.retries")]],
                schedRows,
                t("common.empty"),
                "ukw-table",
              ))
          : null,
      ));
    }

    const histRows = (d.history || []).map((h) => el("tr", {},
      el("td", { class: "mono muted", text: formatUkwTime(h.ts) }),
      el("td", { class: "mono", text: h.peer || "-" }),
      el("td", {}, badge(h.dir === "dl" ? "neutral" : "ok", h.dir === "dl" ? "DL" : "UL")),
      el("td", { class: "num" }, badge(h.new_pace_ms > 0 ? "warn" : "ok", `${h.old_pace_ms} → ${h.new_pace_ms} ms`)),
      el("td", { class: "num mono", text: `${h.lease_s} s` }),
      el("td", { class: "num mono", text: String(h.demand_count) }),
      el("td", { class: "num mono", text: String(h.remote_pending) }),
      el("td", { class: "num mono", text: `${h.own_rate} B` }),
      el("td", { class: "num mono", text: `${Math.round(h.target_rate)} B` }),
      el("td", { class: "num mono", text: `${h.total_rate} B` }),
    ));
    const histCard = card(
      t("ukw.admin.history.title"),
      "clock",
      table(
        [[t("sf.rx.col.time"), null, t("ukw.admin.exp.time")],
         [t("ukw.admin.col.station"), null, t("ukw.admin.exp.station")],
         [t("ukw.admin.col.dir"), null, t("ukw.admin.exp.dir")],
         [t("ukw.admin.col.change"), "num", t("ukw.admin.exp.change")],
         [t("ukw.admin.col.lease"), "num", t("ukw.admin.exp.lease")],
         [t("ukw.admin.col.demand"), "num", t("ukw.admin.exp.demand")],
         [t("ukw.admin.col.remote_q"), "num", t("ukw.admin.exp.remote_q")],
         [t("ukw.admin.col.rate_own"), "num", t("ukw.admin.exp.rate_own")],
         [t("ukw.admin.col.rate_target"), "num", t("ukw.admin.exp.rate_target")],
         [t("ukw.admin.col.rate_total"), "num", t("ukw.admin.exp.rate_total")]],
        histRows,
        t("ukw.admin.history.empty"),
        "ukw-table",
      ),
    );
    const legendItems = [
      [`${t("ukw.admin.col.type")} / ${t("ukw.admin.col.status")}`, t("ukw.admin.exp.type_status")],
      [t("ukw.admin.col.pace"), t("ukw.admin.exp.pace")],
      [t("ukw.admin.col.lease"), t("ukw.admin.exp.lease")],
      [t("ukw.admin.col.pending"), t("ukw.admin.exp.pending")],
      [t("ukw.admin.col.rx60"), t("ukw.admin.exp.rx60")],
      [t("ukw.admin.col.maxframe"), t("ukw.admin.exp.maxframe")],
      ["Seq", t("ukw.admin.exp.seq")],
      [`${t("ukw.admin.col.frames")} / ${t("ukw.admin.col.airtime")}`, t("ukw.admin.exp.sched")],
      ["ACKs / Retries", t("ukw.admin.exp.ackret")],
      [`${t("ukw.admin.col.demand")} / ${t("ukw.admin.col.remote_q")}`, t("ukw.admin.exp.demand_pair")],
      [`${t("ukw.admin.col.rate_own")} / ${t("ukw.admin.col.rate_target")} / ${t("ukw.admin.col.rate_total")}`, t("ukw.admin.exp.rates_triplet")],
    ];
    const legendCard = card(
      t("ukw.admin.legend.title"),
      "list",
      el("dl", { class: "ukw-legend" }, legendItems.map(([term, desc]) =>
        el("div", { class: "ukw-legend-item" }, el("dt", { text: term }), el("dd", { text: desc })))),
    );
    body.replaceChildren(topCard, ...chanCards, histCard, legendCard);
  }

  async function load() {
    if (busy || page.destroyed) return;
    busy = true;
    try {
      const r = await api("/api/ukw");
      if (!r.ok || page.destroyed) return;
      render(r.data);
    } finally {
      busy = false;
    }
  }

  timer = setInterval(load, 2000);
  page.destroy = () => {
    page.destroyed = true;
    if (timer) clearInterval(timer);
    timer = null;
  };
  load();
  return page;
}
