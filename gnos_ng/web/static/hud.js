// Lagezentrum (HUD): Wahl der Oberflaeche und neue Uebersicht aus /api/stats.
// Regel: Daten von aussen nur als Text einsetzen (textContent), nie als HTML.
// Keine erfundenen Werte: nur eingerichtete Wege, Kanalverlauf nur mit Daten.

import { state, t, el, icon, api, hhmm, portKind } from "./core.js";

const SVGNS = "http://www.w3.org/2000/svg";
const ALARM_TEXT = { green: "hud.alarm.green", yellow: "hud.alarm.yellow", red: "hud.alarm.red" };

function svg(tag, attrs, ...children) {
  const node = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined) continue;
    if (k === "text") node.textContent = v; else node.setAttribute(k, v);
  }
  for (const c of children.flat()) if (c) node.append(c);
  return node;
}

// -- Wahl der Oberflaeche ---------------------------------------------------
export function uiChoice() {
  return window.gnosTheme && window.gnosTheme.ui ? window.gnosTheme.ui() : "";
}

export function setUi(value) {
  if (window.gnosTheme && window.gnosTheme.setUi) window.gnosTheme.setUi(value);
}

// Fragt einmal je Browser; liefert die Wahl (Abbrechen = klassisch).
export function askUi(force = false) {
  return new Promise((resolve) => {
    const current = uiChoice();
    if (current && !force) { resolve(current); return; }
    const dlg = document.getElementById("ui-dialog");
    if (!dlg || !dlg.showModal) { setUi(current || "classic"); resolve(uiChoice()); return; }
    const pick = (v) => { setUi(v); dlg.close(); resolve(v); };
    const choice = (v, cls) => el("button", { class: "ui-choice", type: "button",
      "aria-pressed": String(current === v), onclick: () => pick(v) },
      el("span", { class: `ui-preview ${cls}`, "aria-hidden": "true" }),
      el("strong", { text: t(`ui.${v}`) }),
      el("span", { class: "muted", text: t(`ui.${v}.hint`) }));
    dlg.replaceChildren(
      el("h2", { id: "ui-title", text: t("ui.title") }),
      el("p", { class: "muted", text: t("ui.hint") }),
      el("div", { class: "ui-choices" }, choice("classic", "ui-preview-classic"), choice("hud", "ui-preview-hud")));
    dlg.addEventListener("cancel", (ev) => { ev.preventDefault(); pick(current || "classic"); }, { once: true });
    dlg.showModal();
  });
}

// -- Bausteine --------------------------------------------------------------
function alarmCard(alarm) {
  const level = (alarm && alarm.level) || "green";
  const reasons = (alarm && alarm.reasons) || [];
  return el("section", { class: "card hud-alarm", "aria-live": "polite" },
    el("div", { class: `hud-lamp hud-lamp-${level}`, role: "img", "aria-label": t(ALARM_TEXT[level]) },
      el("span", { text: t(`hud.lamp.${level}`) })),
    el("div", {},
      el("p", { class: "hud-alarm-title", text: t(ALARM_TEXT[level]) }),
      reasons.length
        ? el("ul", { class: "hud-reasons" }, reasons.map((r) =>
            el("li", { class: `hud-reason-${r.level}`, text: r.text })))
        : el("p", { class: "muted", text: t("hud.alarm.none") })));
}

function ring(way, label, pct, sub) {
  const r = 48, c = 2 * Math.PI * r, v = Math.max(0, Math.min(100, pct || 0));
  return el("div", { class: `hud-ring way-${way}` },
    svg("svg", { viewBox: "0 0 120 120", role: "img", "aria-label": t("hud.ring.aria", { way: label, n: v }) },
      svg("circle", { class: "ring-track", cx: 60, cy: 60, r, fill: "none", "stroke-width": 8 }),
      svg("circle", { class: "ring-value", cx: 60, cy: 60, r, fill: "none", stroke: "currentColor",
        "stroke-width": 8, "stroke-linecap": "round", "stroke-dasharray": `${(c * v) / 100} ${c}`,
        transform: "rotate(-90 60 60)" }),
      svg("text", { class: "ring-text", x: 60, y: 66, "text-anchor": "middle", text: `${v}%` })),
    el("span", { class: "ring-label", text: label }),
    el("span", { class: "hud-ring-sub", text: sub }));
}

function wayLabel(w) {
  return (w && state.t[`hud.way.${w.key}`]) || (w && w.label) || "";
}

function ringsCard(st) {
  const ways = st.ways || [];
  return el("section", { class: "card" },
    el("div", { class: "card-head" }, el("h2", {}, icon("antenna"), t("hud.rings"))),
    ways.length
      ? el("div", { class: "hud-rings" }, ways.map((w) => ring(w.key, wayLabel(w), st.rings[w.key],
          t("hud.ring.sub", { n: st.totals[w.key] || 0, share: st.share[w.key] || 0 }))))
      : el("p", { class: "empty", text: t("hud.ways.none") }),
    el("p", { class: "hud-foot", text: t("hud.rings.hint") }));
}

function kpiCards(s, st) {
  const m24 = st.mail24 || { in: 0, out: 0, rx: 0 };
  const kpi = (iconName, label, value, sub, link) => el("section", { class: "card hud-kpi" },
    el("div", { class: "stat-label" }, icon(iconName), el("span", { text: label })),
    el("p", { class: "stat-value", text: String(value) }),
    el("p", { class: "stat-sub", text: sub }),
    link ? el("a", { class: "card-link", href: link[0], text: link[1] }) : null);
  const conn = (s.ports || []).flatMap((p) => p.connected);
  return el("div", { class: "hud-kpis" },
    kpi("inbox", t("ov.mail"), s.mail.unread, t("ov.mail.unread"), ["#mail", t("ov.mail.read")]),
    kpi("clock", t("ov.queue"), s.mail.pending,
      s.mail.pending && s.mail.next_attempt > Date.now() / 1000
        ? t("ov.queue.next", { time: hhmm(s.mail.next_attempt) }) : t("ov.queue.empty")),
    kpi("mail", t("hud.mail24"), m24.in + m24.out + m24.rx,
      t("hud.mail24.sub", { in: m24.in, out: m24.out, rx: m24.rx })),
    s.profile !== "meshcom"
      ? kpi("antenna", t("ov.ports"), conn.length, conn.length ? conn.join(", ") : t("hud.links.none"),
            ["#radiochat", t("ov.ports.open")])
      : null);
}

function barsCard(st) {
  const keys = (st.ways || []).map((w) => w.key).concat("mail");
  const labels = Object.fromEntries((st.ways || []).map((w) => [w.key, wayLabel(w)]));
  labels.mail = t("hud.way.mail");
  const hours = st.hours || [];
  const W = 720, H = 116, top = 8, bottom = 20, left = 34;
  const max = Math.max(1, ...hours.map((h) => keys.reduce((n, k) => n + (h[k] || 0), 0)));
  const bw = (W - left) / Math.max(1, hours.length);
  const bars = hours.map((h, i) => {
    let y = H - bottom;
    const x = left + i * bw + 1;
    const parts = keys.map((k) => {
      const v = h[k] || 0;
      if (!v) return null;
      const bh = ((H - top - bottom) * v) / max;
      y -= bh;
      return svg("rect", { class: `way-${k}`, x, y, width: Math.max(1, bw - 2), height: bh, fill: "currentColor",
        rx: 1 }, svg("title", { text: `${hhmm(h.start)} · ${labels[k]}: ${v}` }));
    });
    const tick = i % 3 === 0 ? svg("text", { class: "bar-axis", x: x + bw / 2, y: H - 6, "text-anchor": "middle",
      text: hhmm(h.start).slice(0, 2) }) : null;
    return svg("g", {}, ...parts, tick);
  });
  const grid = [0.5, 1].map((f) => {
    const y = H - bottom - (H - top - bottom) * f;
    return svg("g", {}, svg("line", { class: "bar-grid", x1: left, x2: W, y1: y, y2: y }),
      svg("text", { class: "bar-axis", x: left - 4, y: y + 4, "text-anchor": "end", text: String(Math.round(max * f)) }));
  });
  const empty = !hours.some((h) => keys.some((k) => h[k]));
  return el("section", { class: "card hud-bars" },
    el("div", { class: "card-head" }, el("h2", {}, icon("list"), t("hud.bars"))),
    empty ? el("p", { class: "empty", text: t("hud.bars.empty") })
          : svg("svg", { viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: "none", role: "img",
                         "aria-label": t("hud.bars") }, ...grid, ...bars),
    el("ul", { class: "hud-legend" }, keys.map((k) =>
      el("li", { class: `way-${k}` }, el("span", { text: `${labels[k]} ${(st.totals || {})[k] || 0}` })))));
}

function channelsCard(st) {
  const chans = (st.channels || []).filter((c) =>
    (c.dcd || []).some((d) => d === "free" || d === "busy") || (c.snr && c.snr.length));
  if (!chans.length) return null;
  return el("section", { class: "card" },
    el("div", { class: "card-head" }, el("h2", {}, icon("antenna"), t("hud.channels"))),
    el("div", { class: "hud-channels" }, chans.map((c) => {
      const snr = c.snr && c.snr.length ? c.snr[c.snr.length - 1].db : null;
      return el("div", { class: "hud-channel" },
        el("span", { class: "mono" }, `${c.port}`, c.kind ? el("span", { class: "muted", text: ` ${portKind(c.kind)}` }) : null),
        el("div", { class: "hud-strip", role: "img", "aria-label": t("hud.channel.aria", { port: c.port }) },
          c.dcd.map((d, i) => el("span", { class: `hud-cell${d ? ` hud-cell-${d}` : ""}`,
            title: `${hhmm(c.start + i * 60)} ${d ? t(`hud.dcd.${d}`) : t("hud.dcd.none")}` }))),
        el("span", { class: "hud-snr", text: snr === null ? "" : `SN ${snr} dB` }));
    })),
    el("p", { class: "hud-foot", text: t("hud.channels.hint") }));
}

function dailySub(row) {
  const ex = row.extra || {};
  if (row.key === "broadcasts") return t("hud.daily.sub.broadcasts", { rx: ex.rx || 0, tx: ex.tx || 0 });
  if (row.key === "heard") return t("hud.daily.sub.heard", { new: ex.new || 0 });
  if (row.key === "connections") return t("hud.daily.sub.connections", { box: ex.box || 0, convers: ex.convers || 0 });
  if (row.key === "bbs") return t("hud.daily.sub.bbs", { local: ex.local || 0, sync: ex.sync || 0, sf: ex.sf || 0 });
  if (row.key === "mail") return t("hud.daily.sub.mail", { in: ex.in || 0, out: ex.out || 0, rx: ex.rx || 0 });
  if (row.key === "hamnet") return t("hud.daily.sub.hamnet", { online: ex.online || 0 });
  return "";
}

export function dailyCard(st) {
  const daily = st && st.daily;
  const rows = (daily && daily.rows) || [];
  const days = (daily && daily.days) || [];
  if (!daily) return null;
  const body = rows.length
    ? el("div", { class: "daily-list" }, rows.map((row) => {
        const today = row.today || 0;
        const yest = row.yesterday || 0;
        const diff = today - yest;
        const arrow = diff > 0 ? "▲" : diff < 0 ? "▼" : "=";
        const cmpCls = diff > 0 ? "daily-up" : diff < 0 ? "daily-down" : "daily-same";
        const series = Array.isArray(row.series) ? row.series : [];
        const max = Math.max(1, ...series);
        const sub = dailySub(row);
        const bars = series.map((v, i) => {
          const pct = v > 0 ? Math.max(14, Math.round((v / max) * 100)) : 6;
          const isToday = i === series.length - 1;
          const cls = `daily-bar${v > 0 ? " has-val" : ""}${isToday ? " is-today" : ""}`;
          const bar = el("span", { class: cls, title: `${days[i] || ""}: ${v}` });
          bar.style.height = `${pct}%`;
          return bar;
        });
        return el("div", { class: "daily-row" },
          el("div", { class: "daily-name" },
            el("span", { class: "daily-label", text: t(`hud.daily.row.${row.key}`) }),
            sub ? el("span", { class: "daily-sub", text: sub }) : null),
          el("div", { class: "daily-val" },
            el("span", { class: "daily-num", text: String(today) }),
            el("span", { class: `daily-cmp ${cmpCls}`,
              text: `${arrow} ${t("hud.daily.yesterday", { n: yest })}` })),
          el("div", { class: "daily-bars", "aria-hidden": "true" }, bars));
      }))
    : el("p", { class: "empty", text: t("hud.daily.empty") });
  return el("section", { class: "card daily-card", id: "daily-card" },
    el("div", { class: "card-head" }, el("h2", {}, icon("list"), t("hud.daily.title"))),
    body,
    el("p", { class: "hud-foot", text: t("hud.daily.hint") }));
}

function sfCard(sf) {
  if (!sf) return null;
  const days = (sf.days || []).slice().reverse();
  const max = Math.max(1, ...days.map((d) => (d.in || 0) + (d.out || 0) + (d.errors || 0)));
  const W = 320, H = 72, top = 6, bottom = 2, bw = W / Math.max(1, days.length);
  const bars = days.map((d, i) => {
    const x = i * bw + 3;
    const w = Math.max(4, (bw - 8) / 2);
    const hIn = ((H - top - bottom) * (d.in || 0)) / max;
    const hOut = ((H - top - bottom) * (d.out || 0)) / max;
    return svg("g", {},
      hIn ? svg("rect", { class: "way-vhf", x, y: H - bottom - hIn, width: w, height: hIn, fill: "currentColor", rx: 1 },
        svg("title", { text: `${d.date} In: ${d.in}` })) : null,
      hOut ? svg("rect", { class: "way-mail", x: x + w + 1, y: H - bottom - hOut, width: w, height: hOut, fill: "currentColor", rx: 1 },
        svg("title", { text: `${d.date} Out: ${d.out}` })) : null);
  });
  const dot = sf.errors > 0 ? "red" : (sf.in + sf.out > 0 ? "green" : "yellow");
  return el("section", { class: "card hud-sf" },
    el("div", { class: "card-head" },
      el("h2", {}, el("span", { class: `dot dot-${dot}` }), el("span", { text: t("hud.sf.title") })),
      el("a", { class: "card-link", href: "#sfadmin", text: t("hud.sf.open") })),
    el("p", { class: "stat-sub", text: t("hud.sf.summary", { in: sf.in || 0, out: sf.out || 0, err: sf.errors || 0 }) }),
    svg("svg", { viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: "none", role: "img", "aria-label": t("hud.sf.title") }, ...bars),
    // Datum als HTML-Zeile: SVG-Text wuerde mit der Kartenbreite verzerrt
    el("div", { class: "hud-sf-axis mono" }, days.map((d) => el("span", { text: String(d.date || "").slice(5) }))));
}

// -- Seite --------------------------------------------------------------------
// blocks: Bausteine der klassischen Uebersicht (Ports, MHeard, Ereignisse)
export function hudPage(main, blocks) {
  let stats = null;
  const render = () => {
    const s = blocks.status();
    if (!s) return;
    if (!stats) { main.replaceChildren(el("p", { class: "muted", text: t("common.loading") })); return; }
    const out = [
      blocks.hamnetBanner ? blocks.hamnetBanner(s) : null,
      el("div", { class: "hud-top" }, alarmCard(stats.alarm), ringsCard(stats)),
      kpiCards(s, stats),
      barsCard(stats),
      sfCard(stats.sf),
      dailyCard(stats),
      channelsCard(stats),
    ];
    if (s.profile !== "meshcom") {
      out.push(blocks.ports(s));
      out.push(el("div", { class: "split" }, blocks.mheard(s), blocks.recent()));
    } else {
      out.push(blocks.recent());
    }
    if (stats.load_problem) out.push(el("p", { class: "hud-foot", text: t("hud.load.problem") }));
    main.replaceChildren(el("div", { class: "hud" }, ...out.filter(Boolean)));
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
      if (kind === "stats" && data) { stats = data; render(); }
      else if (kind === "activity") {
        const card = document.getElementById("recent-card");
        if (card) card.replaceWith(blocks.recent());
      }
    },
  };
}
