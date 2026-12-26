// Seite Postfach (Eingang, Gesendet, Warteschlange, Gesperrt) und
// Dialog "Mail schreiben".  Abgeschickt wird ueber denselben Weg wie "m".

import { state, t, el, icon, badge, dateTime, shortDate, api, toast, toastLines, debounce, field, go, outputLines, linkifyText } from "./core.js";

const FOLDERS = [
  ["inbox", "mail.inbox"],
  ["sent", "mail.sent"],
  ["queue", "mail.queue"],
  ["blocked", "mail.blocked"],
];

function stateBadge(m) {
  if (m.direction === "in") return m.unread ? badge("warn", t("mail.st.unread")) : badge("neutral", t("mail.st.read"));
  if (m.state === "sent") {
    if (m.receipt === "delivered") return badge("ok", "\u2713 " + t("mail.st.confirmed"));
    if (m.receipt === "handed" || m.receipt === "resend" || m.receipt === "unconfirmed") {
      return badge("warn", t(m.receipt === "unconfirmed" ? "mail.st.unconfirmed" : "mail.st.handed"));
    }
    return badge("ok", t("mail.st.sent"));
  }
  if (m.state === "failed") return badge("err", t("mail.st.failed"));
  if (m.state === "deferred") return badge("warn", t("mail.st.deferred"));
  return badge("neutral", t("mail.st.queued"));
}

export function mailPage(main) {
  const page = { folder: "inbox", mails: [], current: Number(state.param) || null, destroyed: false };
  let listRequest = 0;
  let detailRequest = 0;
  const tabs = el("div", { class: "tabs", role: "tablist", "aria-label": t("nav.mail") });
  const list = el("div", { class: "mail-list", role: "list" });
  const reader = el("section", { class: "card mail-reader", "aria-live": "polite" });
  const toolbar = el("div", { class: "page-actions" },
    el("button", { class: "btn", type: "button", onclick: () => queueAction("check") }, icon("refresh"), t("mail.check")),
    el("button", { class: "btn", type: "button", onclick: () => mailbookDialog() }, t("mail.addressbook")),
    el("button", { class: "btn btn-primary", type: "button", onclick: () => composeDialog({}) }, icon("plus"), t("mail.new")));
  const listCard = el("section", { class: "card mail-list-card" }, list);
  main.replaceChildren(el("div", { class: "tabbar" }, tabs, toolbar), el("div", { class: "mail-split" }, listCard, reader));

  async function load() {
    const request = ++listRequest;
    const folder = page.folder;
    const current = page.current;
    const res = await api(`/api/mail?folder=${folder}`);
    if (!res.ok || page.destroyed || request !== listRequest || folder !== page.folder) return;
    page.mails = res.data.mails;
    renderTabs(res.data.counts);
    renderList();
    if (page.current && !page.mails.some((m) => m.id === page.current) && page.folder === "inbox" && state.param) {
      // Direktaufruf #mail/<id>: Ordner suchen
      const item = await api(`/api/mail/item?id=${page.current}`);
      if (page.destroyed || request !== listRequest || current !== page.current || folder !== page.folder) return;
      if (item.ok) { page.folder = folderOf(item.data); return load(); }
    }
    if (page.current && page.mails.some((m) => m.id === page.current)) openMail(page.current, false);
    else renderEmptyReader();
  }

  function folderOf(m) {
    if (m.direction === "in") return "inbox";
    if (m.state === "sent") return "sent";
    if (m.state === "failed") return "blocked";
    return "queue";
  }

  function renderTabs(counts) {
    tabs.replaceChildren(...FOLDERS.map(([key, label]) => el("button", {
      class: "tab", type: "button", role: "tab", "aria-selected": String(page.folder === key),
      onclick: () => { page.folder = key; page.current = null; history.replaceState(null, "", "#mail"); load(); },
    }, el("span", { text: t(label) }), counts && counts[key] ? el("span", { class: "count", text: String(counts[key]) }) : null)));
  }

  function renderList() {
    if (!page.mails.length) {
      list.replaceChildren(el("p", { class: "empty", text: t("mail.empty") }));
      return;
    }
    if (page.folder === "queue") {
      list.replaceChildren(el("div", { class: "list-actions" },
        el("button", { class: "btn btn-small", type: "button", onclick: () => queueAction("kick_all") }, t("mail.kick_all"))));
    } else {
      list.replaceChildren(el("div", { class: "list-actions" },
        el("button", { class: "btn btn-small btn-danger", type: "button", onclick: () => confirmDeleteAll() },
          icon("trash"), t("mail.delete_all"))));
    }
    for (const m of page.mails) {
      const partner = m.direction === "in" ? m.from : m.to;
      list.append(el("button", {
        class: `mail-row${m.unread ? " unread" : ""}`, type: "button", role: "listitem",
        "aria-current": m.id === page.current ? "true" : null,
        onclick: () => openMail(m.id, true),
      }, el("span", { class: "mail-row-top" },
          el("span", { class: "call", text: (m.direction === "in" ? "" : "→ ") + partner }),
          el("time", { text: shortDate(m.created) })),
        el("span", { class: "mail-row-subject", text: m.subject || t("mail.nosubject") }),
        page.folder === "queue" || page.folder === "blocked" || page.folder === "sent" ? el("span", { class: "mail-row-meta" }, stateBadge(m),
          m.last_error ? el("span", { class: "muted", text: m.last_error }) : null) : null));
    }
  }

  function renderEmptyReader() {
    reader.replaceChildren(el("p", { class: "empty", text: t("mail.choose") }));
  }

  async function openMail(id, mark) {
    const request = ++detailRequest;
    const folder = page.folder;
    const stale = () => page.destroyed || request !== detailRequest || id !== page.current || folder !== page.folder;
    page.current = id;
    history.replaceState(null, "", `#mail/${id}`);
    for (const row of list.querySelectorAll(".mail-row")) row.removeAttribute("aria-current");
    const idx = page.mails.findIndex((m) => m.id === id);
    if (idx >= 0) list.querySelectorAll(".mail-row")[idx].setAttribute("aria-current", "true");
    const res = await api(`/api/mail/item?id=${id}`);
    if (!res.ok || stale()) return;
    const m = res.data;
    if (mark && m.unread) {
      await api("/api/mail/read", { id });
      if (stale()) return;
      m.unread = false;
      const pos = page.mails.findIndex((mail) => mail.id === id);
      if (pos >= 0) {
        page.mails[pos].unread = false;
        list.querySelectorAll(".mail-row")[pos]?.classList.remove("unread");
      }
    }
    renderReader(m);
    if (mark && window.matchMedia("(max-width: 900px)").matches) reader.scrollIntoView({ block: "start" });
  }

  function renderReader(m) {
    const actions = el("div", { class: "segmented" });
    if (m.direction === "in") {
      actions.append(el("button", { class: "btn btn-small btn-primary", type: "button", onclick: async () => {
        const r = await api(`/api/mail/reply?id=${m.id}`);
        if (!r.ok) return;
        if (r.data.kind === "internet") {
          state.internetPrefill = { to: r.data.to || "", subject: r.data.subject || "" };
          go("internet");
        } else {
          composeDialog(r.data);
        }
      } }, icon("reply"), t("mail.reply")));
    }
    actions.append(el("button", { class: "btn btn-small", type: "button", onclick: async () => {
      const r = await api(`/api/mail/forward?id=${m.id}`);
      if (!r.ok) return;
      composeDialog({ ...r.data, forward: true });
    } }, icon("forward"), t("mail.forward")));
    if (m.direction === "out" && (m.state === "queued" || m.state === "deferred")) {
      actions.append(
        el("button", { class: "btn btn-small", type: "button", onclick: () => queueAction("kick", m.id) }, icon("refresh"), t("mail.kick")),
        el("button", { class: "btn btn-small btn-danger", type: "button", onclick: () => confirmBlock(m) }, icon("block"), t("mail.block")));
    } else {
      actions.append(el("button", { class: "btn btn-small btn-danger", type: "button", onclick: () => confirmDelete(m) },
        icon("trash"), t("mail.delete")));
    }
    const facts = [
      [t("mail.from"), m.from, true], [t("mail.to"), m.to, true], [t("mail.date"), dateTime(m.created)],
    ];
    if (m.via) facts.push([t("mail.via"), m.via, true]);
    const route = [];
    route.push([t("mail.state"), stateBadge(m)]);
    if (m.direction === "out") {
      route.push([t("mail.attempts"), String(m.attempts)]);
      if (m.last_attempt) route.push([t("mail.last_attempt"), dateTime(m.last_attempt)]);
      if ((m.state === "queued" || m.state === "deferred") && m.next_attempt) route.push([t("mail.next_attempt"), dateTime(m.next_attempt)]);
      if (m.mesh_notices) route.push([t("mail.mesh_notices"), t("mail.mesh_notices.v", { n: m.mesh_notices, last: dateTime(m.mesh_last) })]);
      if (m.last_error) route.push([t("mail.last_error"), m.last_error]);
    } else if (m.read_at) {
      route.push([t("mail.read_at"), dateTime(m.read_at)]);
    }
    if (m.path) route.push([t("mail.path"), m.path, true]);
    const dl = (rows) => el("dl", { class: "facts" }, rows.map(([k, v, mono]) => [
      el("dt", { text: k }), el("dd", { class: mono ? "mono" : null }, v instanceof Node ? v : String(v))]));
    reader.replaceChildren(
      el("div", { class: "card-head" }, el("h2", { text: m.subject || t("mail.nosubject") }), actions),
      dl(facts),
      el("pre", { class: "mail-body" }, linkifyText(m.body)),
      m.attachment ? el("p", {}, el("a", {
        href: `/api/mail/attachment?id=${m.id}`, download: m.attachment.name,
        text: `${t("mail.attachment")}: ${m.attachment.name} (${m.attachment.size} B)`,
      })) : null,
      el("details", { class: "route", open: m.direction === "out" && m.state !== "sent" ? true : null },
        el("summary", { text: t("mail.route") }), dl(route)));
  }

  function confirmDelete(m) {
    confirmDialog(t("mail.delete.q", { id: m.id }), t("mail.delete"), async () => {
      const r = await api("/api/mail/delete", { id: m.id });
      if (r.ok) { toast(t("mail.deleted"), "ok"); page.current = null; history.replaceState(null, "", "#mail"); load(); }
      else toastLines(r.data.lines, t("cmd.error"));
    });
  }

  function confirmDeleteAll() {
    const labelKey = FOLDERS.find(([k]) => k === page.folder)[1];
    confirmDialog(t("mail.delete_all.q", { n: page.mails.length, folder: t(labelKey) }), t("mail.delete_all"), async () => {
      const r = await api("/api/mail/delete_all", { folder: page.folder });
      if (r.ok) {
        toast(t("mail.deleted_all", { n: r.data.deleted ?? 0 }), "ok");
        page.current = null;
        history.replaceState(null, "", "#mail");
        load();
      } else {
        toastLines(r.data.lines, t("cmd.error"));
      }
    });
  }

  function confirmBlock(m) {
    confirmDialog(t("mail.block.q", { id: m.id, to: m.to }), t("mail.block"), () => queueAction("block", m.id));
  }

  async function queueAction(action, id) {
    const r = await api("/api/mail/queue", { action, id: id || 0 });
    toastLines(r.data.lines, t("cmd.done"));
    load();
  }

  page.onEvent = debounce((kind) => { if (kind === "mail") load(); }, 300);
  page.destroy = () => { page.destroyed = true; };
  load();
  return page;
}

export function confirmDialog(question, okText, onOk) {
  const dlg = document.getElementById("form-dialog");
  dlg.replaceChildren(el("form", { class: "stack", method: "dialog", onsubmit: (ev) => { ev.preventDefault(); dlg.close(); onOk(); } },
    el("h2", { text: t("common.confirm") }), el("p", { text: question }),
    el("div", { class: "dialog-actions" },
      el("button", { class: "btn", type: "button", onclick: () => dlg.close(), text: t("common.cancel") }),
      el("button", { class: "btn btn-danger", type: "submit", text: okText }))));
  dlg.showModal();
}

// Mail schreiben; prefill: {to, subject, body, reply_to, forward, attachment}
export function composeDialog(prefill) {
  const dlg = document.getElementById("form-dialog");
  const s = state.status || {};
  const to = el("input", { type: "text", class: "mono", autocomplete: "off", spellcheck: "false", required: true,
                           value: prefill.to || "", placeholder: "DL4QB" });
  const chooser = el("select", { "aria-label": t("mail.choose.recipient"), onchange: () => {
    const calls = chooser.value;
    if (calls) to.value = calls;
    chooser.value = "";
  } }, el("option", { value: "", text: t("mail.choose.recipient") }));
  chooser.hidden = Boolean(prefill.reply_to);
  api("/api/mail/addressbook").then((res) => {
    if (!res.ok) return;
    for (const item of (res.data.contacts || [])) chooser.append(el("option", {
      value: item.call, text: `${item.name} — ${item.call}` }));
    for (const item of (res.data.lists || [])) chooser.append(el("option", {
      value: item.calls.join(", "), text: `${item.name} (${item.calls.length})` }));
  });
  const subject = el("input", { type: "text", autocomplete: "off", value: prefill.subject || "" });
  const body = el("textarea", { rows: "10" });
  body.value = prefill.body || "";
  let keptAttachment = prefill.attachment
    ? { name: prefill.attachment.name, size: prefill.attachment.size || 0, data: prefill.attachment.data }
    : null;
  const attachmentLabel = el("span", { class: "muted" });
  const file = el("input", { type: "file", onchange: () => {
    if (file.files[0]) keptAttachment = null;
    file.setCustomValidity(file.files[0] && file.files[0].size > 20000 ? t("mail.attachment.limit") : "");
    file.reportValidity();
    drawAttachment();
  } });
  const removeFile = el("button", { type: "button", class: "btn btn-small", text: t("mail.remove"),
    onclick: () => { file.value = ""; keptAttachment = null; file.setCustomValidity(""); drawAttachment(); } });
  function drawAttachment() {
    const selected = file.files[0];
    attachmentLabel.textContent = selected
      ? `${selected.name} (${selected.size} B)`
      : keptAttachment ? `${keptAttachment.name} (${keptAttachment.size} B)` : "";
  }
  drawAttachment();
  const out = el("div", { class: "form-out" });
  const submit = el("button", { class: "btn btn-primary", type: "submit" }, icon("send"), el("span", { text: t("mail.send") }));
  const hint = s.meshcom && s.meshcom.enabled ? t("mail.hint.mesh") : "";
  const form = el("form", { class: "stack compose", onsubmit: async (ev) => {
    ev.preventDefault();
    if (!form.reportValidity()) return;
    submit.disabled = true;
    try {
      let attachment = null;
      const selected = file.files[0];
      if (selected) {
        if (selected.size > 20000) throw new Error(t("mail.attachment.limit"));
        const bytes = new Uint8Array(await selected.arrayBuffer());
        let binary = "";
        for (const byte of bytes) binary += String.fromCharCode(byte);
        attachment = { name: selected.name, data: btoa(binary) };
      } else if (keptAttachment) {
        attachment = { name: keptAttachment.name, data: keptAttachment.data };
      }
      const recipients = to.value.split(/[,;\s]+/).map((call) => call.trim()).filter(Boolean);
      const res = await api("/api/mail/send", { recipients, subject: subject.value, body: body.value,
                                                reply_to: prefill.reply_to || null, attachment });
      if (res.data.ok) {
        dlg.close();
        toastLines(res.data.lines, t("mail.saved"));
        if (state.page && state.page.onEvent) state.page.onEvent("mail", {});
      } else {
        out.replaceChildren(outputLines(res.data.lines && res.data.lines.length ? res.data.lines
          : [{ text: t("cmd.error"), tag: "warn" }]));
      }
    } catch (err) {
      out.replaceChildren(el("p", { text: err.message || t("cmd.error") }));
    } finally {
      submit.disabled = false;
    }
  } }, el("h2", { text: t(prefill.forward ? "mail.forward.title"
    : prefill.reply_to ? "mail.reply.title" : "mail.new.title") }),
    field(t("mail.to"), el("div", { class: "stack" }, chooser, to), t("mail.to.hint")),
    field(t("mail.subject"), subject), field(t("mail.body"), body, hint),
    field(t("mail.attachment"), el("div", {}, file, removeFile, attachmentLabel), t("mail.attachment.limit")), out,
    el("div", { class: "dialog-actions" },
      el("button", { class: "btn", type: "button", onclick: () => dlg.close(), text: t("common.cancel") }), submit));
  dlg.replaceChildren(form);
  dlg.showModal();
  (prefill.to ? (prefill.subject ? body : subject) : to).focus();
}

async function mailbookDialog() {
  const dlg = document.getElementById("form-dialog");
  const res = await api("/api/mail/addressbook");
  if (!res.ok) { toast(t("cmd.error"), "err"); return; }
  const data = { contacts: res.data.contacts || [], lists: res.data.lists || [] };
  const contactName = el("input", { type: "text", maxlength: "60" });
  const contactCall = el("input", { type: "text", maxlength: "16", class: "mono" });
  const listName = el("input", { type: "text", maxlength: "60" });
  const listCalls = el("textarea", { rows: "2", placeholder: "DL4QB, DF4QB-1" });
  const contacts = el("div", { class: "stack" });
  const lists = el("div", { class: "stack" });
  function draw() {
    contacts.replaceChildren(...data.contacts.map((item, index) => el("div", { class: "list-row" },
      el("span", { text: `${item.name} — ${item.call}` }),
      el("button", { class: "btn btn-small btn-danger", type: "button", text: t("mail.remove"), onclick: () => {
        data.contacts.splice(index, 1); draw();
      } }))));
    lists.replaceChildren(...data.lists.map((item, index) => el("div", { class: "list-row" },
      el("input", {
        type: "text", class: "input-small", value: item.name || "",
        maxlength: "60", "aria-label": t("mail.list.name"),
        oninput: (ev) => { item.name = ev.target.value; },
      }),
      el("input", {
        type: "text", class: "mono", value: (item.calls || []).join(", "),
        placeholder: "DL4QB, DF4QB-1", "aria-label": t("mail.list.calls"),
        oninput: (ev) => {
          item.calls = ev.target.value.split(/[,;\s]+/)
            .map((call) => call.trim().toUpperCase()).filter(Boolean);
        },
      }),
      el("button", { class: "btn btn-small btn-danger", type: "button", text: t("mail.remove"), onclick: () => {
        data.lists.splice(index, 1); draw();
      } }))));
  }
  const form = el("form", { class: "stack", onsubmit: async (ev) => {
    ev.preventDefault();
    const saved = await api("/api/mail/addressbook", data);
    if (saved.ok) { dlg.close(); toast(t("mail.addressbook.saved"), "ok"); }
    else toastLines(saved.data.lines, t("cmd.error"));
  } }, el("h2", { text: t("mail.addressbook") }),
    el("h3", { text: t("mail.contacts") }), contacts,
    el("div", { class: "grid-2" }, field(t("mail.contact.name"), contactName), field(t("mail.to"), contactCall)),
    el("button", { class: "btn btn-small", type: "button", text: t("mail.contact.add"), onclick: () => {
      if (contactName.value.trim() && contactCall.value.trim()) {
        data.contacts.push({ name: contactName.value.trim(), call: contactCall.value.trim().toUpperCase() });
        contactName.value = ""; contactCall.value = ""; draw();
      }
    } }),
    el("h3", { text: t("mail.lists") }), lists,
    field(t("mail.list.name"), listName), field(t("mail.list.calls"), listCalls),
    el("button", { class: "btn btn-small", type: "button", text: t("mail.list.add"), onclick: () => {
      const calls = listCalls.value.split(/[,;\s]+/).map((call) => call.trim().toUpperCase()).filter(Boolean);
      if (listName.value.trim() && calls.length) {
        data.lists.push({ name: listName.value.trim(), calls });
        listName.value = ""; listCalls.value = ""; draw();
      }
    } }),
    el("div", { class: "dialog-actions" },
      el("button", { class: "btn", type: "button", text: t("common.cancel"), onclick: () => dlg.close() }),
      el("button", { class: "btn btn-primary", type: "submit", text: t("common.save") })));
  draw(); dlg.replaceChildren(form); dlg.showModal();
}
