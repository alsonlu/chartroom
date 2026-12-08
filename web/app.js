// Chartroom renderer: polls /api/state (schema chartroom.v1) and redraws, keeping the selected tab, project, task and station.
(function () {
"use strict";

// ---------- helpers ----------
function h(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === "class") e.className = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else e.setAttribute(k, v === true ? "" : v);
  }
  for (const c of kids.flat(Infinity)) { if (c == null || c === false) continue; e.append(c.nodeType ? c : document.createTextNode(String(c))); }
  return e;
}
const NS = "http://www.w3.org/2000/svg";
function s(tag, attrs, ...kids) {
  const e = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null) continue;
    if (k.startsWith("on")) e.addEventListener(k.slice(2), v); else e.setAttribute(k, v);
  }
  for (const c of kids.flat(Infinity)) { if (c == null || c === false) continue; e.append(c.nodeType ? c : document.createTextNode(String(c))); }
  return e;
}
const $ = (id) => document.getElementById(id);
const iso = (x) => (x ? Math.floor(Date.parse(x) / 1000) : null);
const trunc = (x, n) => (x || "").length > n ? x.slice(0, n - 1) + "…" : (x || "");
function age(sec) {
  if (sec == null || isNaN(sec)) return "-";
  sec = Math.max(0, Math.round(sec));
  if (sec < 60) return sec + "s";
  if (sec < 3600) return Math.floor(sec / 60) + "m";
  if (sec < 86400) return Math.floor(sec / 3600) + "h " + Math.floor((sec % 3600) / 60) + "m";
  return Math.floor(sec / 86400) + "d " + Math.floor((sec % 86400) / 3600) + "h";
}
const tm = (e, sec) => (e == null ? "-" : new Date(e * 1000).toLocaleTimeString([], sec ? { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false } : { hour: "2-digit", minute: "2-digit", hour12: false }));
function when(e, sec) {
  if (e == null) return "-";
  const d = new Date(e * 1000), t = new Date(NOW * 1000);
  return d.toDateString() === t.toDateString() ? tm(e, sec) : d.toLocaleDateString([], { month: "short", day: "numeric" }) + " " + tm(e);
}
const EVLABEL = { exact: "recorded", token: "derived", bound: "last write", day: "date only", none: "not recorded" };
const EVTITLE = {
  exact: "A record carries this exact time",
  token: "Time derived from an implementation token or a harness transcript, not a firstmate contract",
  bound: "Only a file modification time; it dates the latest write, not each event",
  day: "The backlog records the day only",
  none: "No record carries this time",
};
function ev(kind, title) { return kind ? h("span", { class: "ev ev--" + kind, title: (EVTITLE[kind] || "") + (title ? " · source: " + title : "") }, EVLABEL[kind] || kind) : null; }
const WHO = { worker: "var(--who-worker)", pipeline: "var(--who-pipeline)", firstmate: "var(--who-firstmate)", captain: "var(--who-captain)", watcher: "var(--navy-300)", "Stop hook": "var(--navy-300)" };
const link = (url, text) => h("a", { href: url, target: "_blank", rel: "noopener" }, text || url);
const NONE_TITLE = "Not in a portfolio project";
const pfTitle = (x) => x.portfolio_title || NONE_TITLE;
function matchChip(x) {
  const m = x.match || {};
  const txt = m.tie ? "tie: " + m.tie.join(" / ") : (m.evidence || []).length ? m.evidence.join(" · ") : "no portfolio match";
  return h("span", { class: "pf-ev" + (m.project ? "" : " pf-ev--none"), title: "Why this sits in " + pfTitle(x) + (m.tie ? "; tied evidence: " + m.evidence.join(", ") : "") + (m.origin ? "; repo origin " + m.origin : "") }, txt);
}
function asOfChip(st) {
  const txt = st.as_of ? "as-of " + st.as_of + (st.age_days != null ? " · " + st.age_days + "d old" : "") + (st.stale ? " · stale" : "") : "as-of unknown";
  return h("span", { class: "pf-asof" + (st.stale ? " pf-asof--stale" : ""), title: st.as_of ? "From the " + st.as_of_from + "; stale past 14 days, the store's own rule" : "No as-of stamp in the store" }, txt);
}
const srcText = (src) => /^https?:\/\//.test(src || "") ? link(src, trunc(src, 70)) : trunc(src, 90);

// ---------- state ----------
let D = null, NOW = 0, LINES = [], STATION = {}, PROJ = [];
let taskById = {}, lastOk = 0, lastErr = null;
const UI = { view: "now", proj: null, sub: "overview", task: {}, open: new Set() };
(function fromHash() {
  const [v, sub, task] = (location.hash || "").replace("#", "").split("/");
  if (v) UI.view = v;
  if (sub) UI.sub = sub;
  if (task && v) UI.task[v] = decodeURIComponent(task);
})();
document.addEventListener("toggle", (e) => {
  const k = e.target && e.target.dataset && e.target.dataset.k;
  if (k) { if (e.target.open) UI.open.add(k); else UI.open.delete(k); }
}, true);
function details(k, attrs, ...kids) {
  return h("details", Object.assign({ "data-k": k, open: UI.open.has(k) }, attrs || {}), ...kids);
}
function writeHash() {
  let hsh = "#" + UI.view;
  if (UI.view.startsWith("p-")) hsh += "/" + UI.sub + (UI.sub === "tasks" && UI.task[UI.view] ? "/" + encodeURIComponent(UI.task[UI.view]) : "");
  if (history.replaceState) history.replaceState(null, "", hsh);
}

// ---------- shared pieces ----------
function trackSvg(t, big) {
  const list = t.track;
  const idx = list.findIndex((x) => x.at === "now");
  const W = big ? 640 : 230, H = big ? 46 : 22, pad = big ? 30 : 8;
  const xs = (i) => pad + (i * (W - 2 * pad)) / Math.max(1, list.length - 1);
  const y = big ? 14 : 11;
  const svg = s("svg", { class: "trk", viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Lifecycle track: at " + t.stage_name });
  svg.append(s("line", { x1: xs(0), x2: xs(Math.max(idx, 0)), y1: y, y2: y, stroke: "var(--ink-700)", "stroke-width": big ? 4 : 3, "stroke-linecap": "round" }));
  svg.append(s("line", { x1: xs(Math.max(idx, 0)), x2: xs(list.length - 1), y1: y, y2: y, stroke: "var(--paper-300)", "stroke-width": big ? 4 : 3, "stroke-dasharray": "4 4", "stroke-linecap": "round" }));
  list.forEach((st, i) => {
    const done = st.at === "passed", now = st.at === "now";
    const g = s("g", {}, s("title", {}, st.name + (now ? " - now; next: " + t.next : done ? " - passed" : " - ahead")));
    if (now) {
      g.append(s("circle", { class: "lp-pulse", cx: xs(i), cy: y, r: big ? 12 : 8, fill: WHO[t.who] }));
      g.append(s("circle", { cx: xs(i), cy: y, r: big ? 8 : 6, fill: WHO[t.who], stroke: "var(--ink-900)", "stroke-width": 2 }));
    } else {
      g.append(s("circle", { cx: xs(i), cy: y, r: big ? 5.5 : 4, fill: done ? "var(--ink-700)" : "var(--white)", stroke: done ? "var(--ink-900)" : "var(--ink-300)", "stroke-width": 1.5 }));
    }
    if (big) g.append(s("text", { x: xs(i), y: H - 2, "text-anchor": "middle", "font-size": 10, "font-weight": now ? 800 : 500, fill: now ? "var(--ink-900)" : done ? "var(--ink-700)" : "var(--ink-300)" }, st.name));
    svg.append(g);
  });
  return svg;
}
function lineOf(stage) { const st = STATION[stage]; return st ? LINES.find((L) => L.id === st.line) : null; }
function says(t) {
  const d = t.declared;
  if (!d) return "nothing reported yet";
  return d.state + ": " + trunc(d.text, 90) + (d.age != null ? " (" + age(d.age) + " ago)" : "");
}
function seen(t) {
  const x = t.derived || {}, out = [];
  if (x.busy) out.push(x.busy + (x.busy_since ? " " + age(NOW - x.busy_since) : ""));
  else out.push("busy state unknown");
  if (x.last_tool) out.push("last tool call " + age(NOW - x.last_tool) + " ago");
  if (x.last_file_change) out.push("last file change in its copy " + age(NOW - x.last_file_change) + " ago");
  if (x.open_call) out.push(x.open_call.tool + " call open " + age(x.open_call.age));
  if (x.review_poll_open != null) out.push(x.review_poll_open ? "review poll open " + age(x.review_poll) : "no review poll running");
  if (x.claude_status) out.push("Claude says " + x.claude_status);
  if (x.subagents_running) out.push(x.subagents_running + " subagents running");
  return out.join(" · ");
}
function oneChip(r, named) {
  const label = r.state === "revision-ready" && r.round ? "revision " + (r.round + 1) + " ready - waiting on the captain" : r.label;
  return h("span", { class: "rv rv--" + r.who, title: r.page + " - Lavish session " + r.status + (r.round ? ", review round " + r.round + " per the worker's keyed status lines" : "") + (r.pending ? ", " + r.pending + " comment(s) queued in the panel, not sent" : "") },
    (named ? r.page.replace(/\.html$/, "") + ": " : "Review: ") + label + (r.pending ? " · " + r.pending + " queued, not sent" : ""));
}
function reviewChip(t) {
  const rv = (t.reviews || [])[0];
  if (!rv) return null;
  const rest = t.reviews.length - 1;
  return h("span", { style: "display:inline-flex;flex-wrap:wrap;gap:4px;align-items:center" }, oneChip(rv, rest > 0), rest > 0 ? h("span", { class: "at-stage" }, "+" + rest + " more page" + (rest > 1 ? "s" : "")) : null);
}
function sessionLinks(t) {
  const live = (t.reviews || []).filter((r) => r.url && r.status !== "ended");
  if (!live.length) return null;
  return h("div", { class: "cc-row lv-links" }, h("b", {}, "Lavish"),
    h("span", { style: "display:flex;flex-direction:column;gap:2px" }, live.map((r) => h("span", {},
      link(r.url, r.page), " ", h("span", { class: "cr-meta" }, r.status + (r.pending ? " · " + r.pending + " queued" : "")), " ",
      h("span", { class: "pf-ev", title: "Why this session belongs to " + t.id }, r.evidence)))));
}
function subBadge(t) {
  const n = (t.subagents || []).length, live = (t.subagents || []).filter((x) => !x.finished).length;
  return n ? h("span", { class: "sa-badge", title: "Subagents launched by this worker" }, n + " subagents" + (live ? ", " + live + " live" : " ✓")) : null;
}

// ---------- now ----------
function loopRow() {
  const L = D.loop, lr = $("loop-row");
  if (!L.healthy) lr.classList.add("lr--bad");
  const step = L.steps.findIndex((x) => x.id === L.phase);
  const W = 520, H = 40, pad = 26, xs = (i) => pad + (i * (W - 2 * pad)) / (L.steps.length - 1);
  const svg = s("svg", { class: "lp-steps", viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Firstmate loop: at " + L.phase_name });
  svg.append(s("line", { x1: xs(0), x2: xs(L.steps.length - 1), y1: 12, y2: 12, stroke: "var(--paper-300)", "stroke-width": 3 }));
  L.steps.forEach((st, i) => {
    const now = i === step;
    const g = s("g", {}, s("title", {}, st.name + " (" + st.who + ") - " + st.next));
    if (now) g.append(s("circle", { class: "lp-pulse", cx: xs(i), cy: 12, r: 10, fill: L.healthy ? "var(--sea-500)" : "var(--rust-500)" }));
    g.append(s("circle", { cx: xs(i), cy: 12, r: now ? 7 : 4.5, fill: now ? (L.healthy ? "var(--sea-500)" : "var(--rust-500)") : "var(--white)", stroke: "var(--ink-900)", "stroke-width": now ? 2 : 1.2 }));
    g.append(s("text", { x: xs(i), y: 36, "text-anchor": "middle", "font-size": 10, "font-weight": now ? 800 : 500, fill: now ? "var(--ink-900)" : "var(--ink-500)" }, st.name));
    svg.append(g);
  });
  const what = !L.healthy ? "watcher down or stale - " + (L.phase_evidence[0] || "") : L.phase === "watch" ? "watching, no tokens spent" : L.phase_evidence[0];
  lr.append(
    h("span", { class: "lr__k" }, "Firstmate loop"),
    h("span", { class: "lr__v", title: L.phase_evidence.join("\n") }, h("i", { class: "lr__dot" }), " " + L.phase_name + ": " + what),
    svg,
    h("span", {}, "beat " + age(L.beacon_age_s) + " ago"),
    h("span", {}, "queue " + L.queue.pending),
    h("span", {}, "next heartbeat " + tm(L.heartbeat.next)),
    h("span", {}, L.wakes_this_session + " wakes since " + tm(L.firstmate_session_start)),
    h("span", {}, "last acted " + (L.last_acted ? tm(L.last_acted) : "-")),
    h("a", { href: "explainer.html", target: "_blank", rel: "noopener" }, "how this loop works ↗"));
}
const KIND_BADGE = {
  review: ["fm-badge--warn", "Review + decision"], decision: ["fm-badge--warn", "Decision"], deferred: ["fm-badge--neutral", "Deferred - waits for the word"],
  blocker: ["fm-badge--danger", "Worker failed"], pr: ["fm-badge--info", "Merge call"], credential: ["fm-badge--danger", "Login needed"],
};
function ccCard(c) {
  const t = taskById[c.task];
  const [cls, label] = KIND_BADGE[c.kind] || ["fm-badge--neutral", c.kind];
  const more = details("cc-" + c.id, { class: "cc-more" }, h("summary", {}, "Where it stands and what happens next"),
    h("div", { class: "cc-row" }, h("b", {}, "Stage"), (c.stage ? (lineOf(c.stage) || {}).kind + " line, " : "") + c.stage_name + (t ? " - " + t.next : "")),
    h("div", { class: "cc-row" }, h("b", {}, "Then"), c.then));
  return h("article", { class: "fm-card fm-card--poster cc-card", id: "cc-" + c.task },
    h("div", { class: "cc-card__top" }, h("span", { class: "fm-badge " + cls }, label),
      h("span", { class: "cr-meta" }, c.task + " · repo " + (c.project || "?") + " · waiting " + age(c.since ? NOW - c.since : null)), ev(c.since_evidence)),
    h("h3", { class: "cc-card__title" }, c.title),
    h("div", { class: "cc-row" }, h("b", {}, "Project"), h("span", {}, pfTitle(c), " ", matchChip(c))),
    c.question ? h("p", { class: "cc-card__q" }, trunc(c.question, 420)) : null,
    c.link ? h("div", { class: "cc-row" }, h("b", {}, "Open"), link(c.link)) : null,
    t && t.reviews && t.reviews.length ? h("div", { class: "cc-row" }, h("b", {}, "Review"), reviewChip(t)) : null,
    t ? sessionLinks(t) : null,
    more);
}
function captainsCall() {
  const grid = $("cc-grid");
  const main = h("div", { style: "display:flex;flex-direction:column;gap:14px;min-width:0" });
  if (!D.captains_call.length) main.append(h("div", { class: "at-empty" }, "Nothing is waiting on the captain."));
  for (const P of PROJ) {
    const mine = D.captains_call.filter((c) => P.calls.includes(c.id));
    if (!mine.length) continue;
    main.append(h("div", { class: "pf-group" }, h("a", { href: "#" + P.key, onclick: (e) => { e.preventDefault(); showSub(P.key, "overview"); } }, P.title), h("span", {}, mine.length + " waiting")));
    for (const c of mine) main.append(ccCard(c));
  }
  const side = h("div", { class: "cc-side" });
  const merges = D.tasks.filter((t) => ["nm-mergecall", "dp-mergecall", "lo-ready", "lo-landcall", "nm-prready", "dp-pr"].includes(t.stage));
  const blocked = D.tasks.filter((t) => ["blocked", "failed"].includes((t.current || {}).state));
  const outsideBad = (D.outside || []).filter((a) => a.state === "blocked" || a.state === "failed");
  side.append(h("div", { class: "fm-card cc-mini" },
    h("div", { class: "cc-mini__t" }, "Also checked"),
    h("div", { class: "cc-clear" },
      h("span", { class: "cc-chip" + (merges.length ? " cc-chip--warn" : "") }, merges.length ? merges.length + " ready to merge or land" : "No PR or branch waiting for a merge call"),
      h("span", { class: "cc-chip" + (blocked.length ? " cc-chip--warn" : "") }, blocked.length ? blocked.length + " blocked or failed (firstmate first)" : "No blocked or failed worker"),
      outsideBad.length ? h("a", { class: "cc-chip cc-chip--warn", href: "#outside", onclick: (e) => { e.preventDefault(); showView("outside"); } }, outsideBad.length + " blocked or failed Claude sessions outside firstmate") : null)));
  if ((D.aged_calls || []).length) {
    side.append(h("div", { class: "fm-card cc-mini" },
      details("aged", { class: "cc-aged" },
        h("summary", {}, D.aged_calls.length + " older calls, parked as " + [...new Set(D.aged_calls.map((r) => r.bucket))].join("/") + " (up to " + Math.max(...D.aged_calls.map((r) => r.age_days || 0)) + " days)"),
        h("ul", {}, D.aged_calls.map((r) => h("li", {}, h("b", {}, r.id), " - " + (r.title || "") + " (" + pfTitle(r) + ")"))),
        h("div", { class: "cc-mini__s" }, "Holds that are aged, dated or blocked stay out of the live call, as in Bearings."))));
  }
  const n = D.server && D.server.notify;
  side.append(h("div", { class: "fm-card cc-mini fm-card--warm" },
    h("div", { class: "cc-mini__t" }, "Desktop notifications " + (n ? "on" : "off")),
    h("div", { class: "cc-mini__s" }, n ? "Only a new entry in this section pings the desktop, once." : "Start the server without --no-notify to get a ping for each new entry here."),
    D.captains_call[0] ? h("code", { style: "font-size:var(--fs-2xs)" }, "Firstmate - captain's call: " + D.captains_call[0].kind + ": " + trunc(D.captains_call[0].title, 60)) : null));
  grid.append(main, side);
}
function nowNext() {
  const g = $("nn-grid");
  const kinds = {};
  for (const t of D.tasks) kinds[t.kind] = (kinds[t.kind] || 0) + 1;
  const working = D.tasks.filter((t) => (t.current || {}).state === "working").length;
  const reviews = D.tasks.filter((t) => (t.reviews || []).length);
  g.append(
    h("div", { class: "fm-card nn-cell" },
      h("div", { class: "nn-k" }, "Workers out"),
      h("div", { class: "nn-v" }, (Object.entries(kinds).map(([k, n]) => n + " " + k + (n > 1 ? "s" : "")).join(", ") || "none") + " · " + working + " working, " + D.captains_call.length + " waiting on the captain"),
      h("div", { class: "nn-s" }, D.tasks.map((t) => t.id).join(" · "))),
    h("div", { class: "fm-card nn-cell" },
      h("div", { class: "nn-k" }, "Review loops"),
      reviews.length ? reviews.map((t) => h("div", { class: "nn-s", style: "display:flex;flex-direction:column;gap:4px;margin-bottom:6px" }, h("b", { class: "mono", style: "color:var(--text-strong)" }, t.id), t.reviews.map((r) => oneChip(r, true)))) : h("div", { class: "nn-s" }, "No review page open")),
    h("div", { class: "fm-card nn-cell" },
      h("div", { class: "nn-k" }, "What happens next"),
      h("ul", { class: "nn-next" },
        PROJ.flatMap((P) => D.tasks.filter((t) => P.live.includes(t.id)).map((t) => h("li", {}, h("b", {}, t.id), " · " + pfTitle(t) + ": " + t.next + " (" + t.who + ")"))),
        D.queued.length ? h("li", {}, h("b", {}, "Queue"), ": " + D.queued.length + " queued, " + D.queued.filter((q) => q.held).length + " held for the captain") : null,
        h("li", {}, h("b", {}, "Watcher"), ": keeps absorbing declared waits; heartbeat review at " + tm(D.loop.heartbeat.next)))));
  const subs = D.tasks.reduce((a, t) => a + t.subagents.length, 0), subsLive = D.tasks.reduce((a, t) => a + t.subagents.filter((x) => !x.finished).length, 0);
  const cells = [
    [D.captains_call.length, "waiting on captain", true], [D.tasks.length, "under way"], [D.queued.length, "queued"], [D.landed.length, "landed recently"],
    [D.windows.filter((w) => w.name.startsWith("fm-")).length, "worker windows"], [subsLive + " / " + subs, "subagents now / total"], [age(D.loop.beacon_age_s), "since watcher beat"],
  ];
  for (const [n, l, call] of cells) $("stats").append(h("div", { class: "st" + (call ? " st--call" : "") }, h("span", { class: "st__num" }, String(n)), h("span", { class: "st__label" }, l)));
}
function attnCard(t, prefix) {
  const st = STATION[t.stage];
  return h("article", { class: "fm-card at-card", id: prefix + t.id, tabindex: 0, onclick: () => focusTask(t.id), onkeydown: (e) => { if (e.key === "Enter") focusTask(t.id); } },
    h("div", { class: "at-card__top" }, h("span", { class: "at-id" }, t.id), subBadge(t)),
    h("div", { class: "at-title" }, (t.backlog && t.backlog.title) || t.id),
    trackSvg(t, false),
    h("div", { class: "at-pf" }, h("b", {}, pfTitle(t)), matchChip(t)),
    h("div", { class: "at-stage" }, "repo " + t.project + " · " + (lineOf(t.stage) || {}).kind + " · " + st.name),
    t.review_state ? reviewChip(t) : null,
    h("div", { class: "at-next" }, "Next: " + t.next),
    h("div", { class: "dh" }, h("b", {}, "Says"), h("span", {}, says(t)), h("b", {}, "Seen"), h("span", {}, seen(t)), t.drift ? [h("b", {}, "Check"), h("span", { class: "warn" }, t.drift)] : null));
}
function attention() {
  const box = $("at-grid");
  const COLSA = [["needs", "Needs the captain"], ["working", "Working"], ["review", "In review · checks"], ["merge", "Ready to merge"], ["done", "Done"]];
  const quiet = [];
  for (const P of PROJ) {
    const tasks = D.tasks.filter((t) => P.live.includes(t.id)), landed = D.landed.filter((r) => P.landed.includes(r.id));
    if (!tasks.length && !landed.length) { quiet.push(P); continue; }
    const grid = h("div", { class: "at-grid" });
    const cols = Object.fromEntries(COLSA.map(([k]) => [k, tasks.filter((t) => t.column === k)]));
    for (const [k, label] of COLSA) {
      const col = h("div", { class: "at-col at-col--" + k });
      const n = cols[k].length + (k === "done" ? landed.length : 0);
      col.append(h("div", { class: "at-col__h" }, h("span", {}, label), h("span", {}, String(n))));
      if (!cols[k].length && !(k === "done" && landed.length)) col.append(h("div", { class: "at-empty" }, k === "review" ? "No PR or pipeline run open" : k === "merge" ? "Nothing waiting for a merge" : "None"));
      for (const t of cols[k]) col.append(attnCard(t, "at-"));
      if (k === "done" && landed.length) col.append(details("landed-now-" + P.key, { class: "at-more" }, h("summary", {}, landed.length + " landed or reported recently"), h("ul", { style: "margin:4px 0 0;padding-left:16px" }, landed.map((r) => h("li", {}, h("span", { class: "mono" }, r.id), " " + (r.when || ""))))));
      grid.append(col);
    }
    grid.style.gridTemplateColumns = COLSA.map(([k]) => (cols[k].length ? "minmax(0,2.4fr)" : "minmax(0,1fr)")).join(" ");
    const q = D.queued.filter((x) => P.queued.includes(x.id));
    box.append(h("div", { class: "at-lane" + (P.kind === "unassigned" ? " at-lane--none" : "") },
      h("div", { class: "at-lane__h" }, h("a", { href: "#" + P.key, onclick: (e) => { e.preventDefault(); showSub(P.key, "overview"); } }, P.title),
        P.store ? asOfChip(P.store) : null, h("span", { class: "cr-meta" }, tasks.length + " live · " + q.length + " queued · " + landed.length + " landed recently")),
      grid,
      q.length ? h("div", { class: "at-queued" }, h("b", {}, "Queued next: "), q.map((x, i) => [i ? " · " : "", h("span", { class: "mono" }, x.id), x.held ? " (held for the captain)" : ""])) : null));
  }
  if (quiet.length) box.append(h("div", { class: "at-queued" }, h("b", {}, "No firstmate work moving: "), quiet.map((P, i) => [i ? " · " : "", h("a", { href: "#" + P.key, onclick: (e) => { e.preventDefault(); showSub(P.key, "overview"); } }, P.title)])));
}
function portfolioNow() {
  const g = $("pf-grid");
  const chip = (n, label, warn) => h("span", { class: "pf-n" + (n ? (warn ? " pf-n--warn" : "") : " pf-n--zero") }, n + " " + label);
  for (const P of PROJ) {
    const st = P.store, last = st && st.recent[0];
    g.append(h("article", { class: "fm-card pf-card" + (P.kind === "unassigned" ? " pf-card--none" : "") + (st && st.stale ? " pf-card--stale" : ""), tabindex: 0,
      onclick: () => showSub(P.key, "overview"), onkeydown: (e) => { if (e.key === "Enter") showSub(P.key, "overview"); } },
      h("div", { class: "pf-card__top" }, h("span", { class: "pf-card__t" }, P.title), st ? asOfChip(st) : h("span", { class: "pf-ev pf-ev--none" }, "firstmate work only")),
      h("div", { class: "pf-card__g" }, st ? trunc(st.goal || "goal unknown", 150) : P.repos.length ? "Matched no portfolio project. Repos: " + P.repos.map((r) => r.name).join(", ") : "Every task matched a portfolio project."),
      h("div", { class: "pf-counts" }, chip(P.calls.length, "waiting on the captain", true), chip(P.aged.length, "parked calls", true), chip(P.live.length, "live"), chip(P.queued.length, "queued"), chip(P.landed.length, "landed recently")),
      st ? h("div", { class: "pf-card__l" }, last ? [h("b", {}, last.date + " " + last.kind), " " + trunc(last.text, 130)] : st.log_read ? "No log entries yet" : "log.md not read: unknown") : null));
  }
}

// ---------- outside ----------
function outside() {
  const ob = $("outside"), list = D.outside || [];
  const flagged = list.filter((a) => a.state === "blocked" || a.state === "failed");
  ob.append(h("div", { class: "at-col__h", style: "border:none;padding:0 0 6px" }, h("span", {}, "Claude sessions this fleet does not manage"), h("span", {}, list.length + (flagged.length ? " · " + flagged.length + " blocked or failed" : ""))));
  if (D.outside_error) ob.append(h("div", { class: "at-empty" }, "unknown - claude agents --json unavailable: " + D.outside_error));
  else if (!list.length) ob.append(h("div", { class: "at-empty" }, "None"));
  else ob.append(h("table", { class: "cr-table" },
    h("colgroup", {}, h("col", { style: "width:34%" }), h("col", { style: "width:30%" }), h("col", { style: "width:12%" }), h("col", { style: "width:12%" }), h("col", { style: "width:12%" })),
    h("thead", {}, h("tr", {}, ["Session", "Where", "Kind", "State", "Started"].map((x) => h("th", {}, x)))),
    h("tbody", {}, list.map((a) => h("tr", {},
      h("td", {}, h("b", {}, a.name || a.id)), h("td", { class: "mono" }, (a.cwd || "").replace(/^\/Users\/[^/]+\/Documents\/workspace\//, "")),
      h("td", {}, a.kind), h("td", {}, h("span", { class: "rv " + (a.state === "blocked" || a.state === "failed" ? "rv--firstmate" : "rv--worker") }, a.state || a.status || "-")),
      h("td", {}, when(a.started) + " (" + age(NOW - a.started) + ")"))))));
  const tb = $("win-table");
  tb.append(h("colgroup", {}, h("col", { style: "width:20%" }), h("col", { style: "width:26%" }), h("col", { style: "width:14%" }), h("col", { style: "width:40%" })));
  tb.append(h("thead", {}, h("tr", {}, ["Where", "What", "Process", "Detail"].map((x) => h("th", {}, x)))));
  const body = h("tbody");
  for (const m of D.machine || []) body.append(h("tr", {}, h("td", { class: "mono" }, m.where), h("td", {}, m.what), h("td", {}, "pid " + (m.pid || "-") + (m.alive ? "" : " · not running")), h("td", { class: "mono" }, m.detail || "-")));
  for (const w of D.stray_windows || []) {
    const inside = (w.procs || []).filter((p) => !/^(bash|zsh|sh)$/.test(p.what)).map((p) => p.what + " (" + p.etime + ")").join(" · ") || "-";
    body.append(h("tr", {}, h("td", { class: "mono" }, "tmux " + w.target), h("td", {}, "window with no task"), h("td", {}, w.cmd || "-"), h("td", { class: "mono" }, inside)));
  }
  tb.append(body);
}

// ---------- tasks ----------
function taskTimeline(t) {
  const out = t.timeline.slice();
  const act = t.activity;
  out.push({ t: NOW, who: "now", text: "Now: " + t.stage_name + " on the " + ((lineOf(t.stage) || {}).kind || "").toLowerCase() + " line - next: " + t.next.toLowerCase() + (act ? " · " + act.tool_calls + " tool calls so far" + (act.last && act.last.length ? ", last " + age(NOW - iso(act.last[act.last.length - 1].ts)) + " ago" : "") : "") });
  out.sort((a, b) => (b.t || 0) - (a.t || 0));
  return out;
}
function ganttSvg(t) {
  const subs = (t.subagents || []).slice();
  if (!subs.length) return h("div", { class: "uw-sub" }, "No subagents launched" + (t.harness === "claude" ? " in its Claude session." : " (subagents are read for Claude workers only)."));
  const parentStart = {};
  for (const x of subs) if ((x.depth || 1) === 1) parentStart[x.id] = iso(x.first);
  const rows = [];
  for (const top of subs.filter((x) => (x.depth || 1) === 1).sort((a, b) => iso(a.first) - iso(b.first))) {
    rows.push(top);
    for (const k of subs.filter((x) => x.parent === top.id)) rows.push(k);
  }
  for (const x of subs) if (!rows.includes(x)) rows.push(x);
  const starts = rows.map((r) => (r.fork && parentStart[r.parent] ? parentStart[r.parent] : iso(r.first) || NOW));
  const ends = rows.map((r) => (r.finished ? iso(r.last) || NOW : NOW));
  const t0 = Math.min(...starts), t1 = Math.max(...ends, t0 + 60);
  const W = 520, LBL = 210, rowH = 19, H = rows.length * rowH + 26;
  const x = (tt) => LBL + ((tt - t0) / (t1 - t0)) * (W - LBL - 10);
  const svg = s("svg", { class: "gantt", viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Subagent timeline" });
  rows.forEach((r, i) => {
    const y = 6 + i * rowH, nested = (r.depth || 1) > 1;
    svg.append(s("text", { x: 2, y: y + 11, "font-size": 9.5, fill: nested ? "var(--ink-500)" : "var(--ink-900)" }, trunc((nested ? "  └ " : "") + (r.description || r.type), 34), s("title", {}, r.type + ": " + r.description + (r.shape ? " (" + r.shape + ")" : ""))));
    const xs = x(starts[i]), xe = x(ends[i]);
    svg.append(s("rect", { class: r.finished ? "" : "tl-live", x: xs, y: y + 2, width: Math.max(3, xe - xs), height: 12, rx: 3, fill: nested ? "var(--ocean-200)" : r.finished ? "var(--sea-200)" : "var(--sea-500)", stroke: "var(--ink-700)", "stroke-width": 0.8 }, s("title", {}, (r.fork ? "fork, start inherited from parent" : when(starts[i], true)) + " → " + (r.finished ? when(ends[i], true) : "running"))));
  });
  svg.append(s("text", { x: LBL, y: H - 4, "font-size": 9, fill: "var(--ink-300)" }, when(t0, true)));
  svg.append(s("text", { x: W - 10, y: H - 4, "text-anchor": "end", "font-size": 9, fill: "var(--ink-300)" }, when(t1, true) + " (" + age(t1 - t0) + ")"));
  return svg;
}
function mdBlock(k, x) {
  return [h("div", { class: "md" }, window.renderMarkdown(x.head)),
    x.rest ? details(k, { class: "more" }, h("summary", {}, "Show the rest of this section"), h("div", { class: "md" }, window.renderMarkdown(x.rest))) : null];
}
function findingsBlock(t) {
  const f = t.findings, oq = t.open_questions || {}, linked = oq.linked || [];
  if (!t.report_ready && !linked.length) return null;
  return details("find-" + t.id, { class: "uw-find" },
    h("summary", {}, h("span", { class: "fm-sign fm-sign--eyebrow" }, "Findings" + (f ? " · " + f.heading : ""))),
    h("div", { class: "uw-find__grid" },
      !t.report_ready ? null : h("div", {},
        h("div", { class: "uw-find__h" }, t.report_page ? link(t.report_page, "Open the full report") : null),
        f ? mdBlock("fd-" + t.id, f) : h("div", { class: "uw-sub" }, "The report has no lead section to show.")),
      h("div", {},
        h("div", { class: "uw-find__h" }, h("span", { class: "fm-sign fm-sign--eyebrow" }, "Open questions")),
        linked.map((q) => h("div", { class: "q" },
          h("div", { class: "q__t" }, q.own ? "This task's hold" : q.title + " (" + q.id + ")"),
          h("div", { class: "md" }, window.renderMarkdown(q.text)), q.link ? link(q.link) : null)),
        oq.report ? h("div", { class: "q" }, h("div", { class: "q__t" }, "From the report · " + oq.report.heading), mdBlock("oq-" + t.id, oq.report)) : null,
        !linked.length && !oq.report ? h("div", { class: "uw-sub" }, "None recorded.") : null)));
}
const closeNonce = {};
async function requestClose(t) {
  const title = (t.backlog || {}).title || t.id;
  const msg = "Ask firstmate to close " + t.id + " (" + title + ")?\n\nThis only sends a note to firstmate; it closes the task with its usual checks and tells you if something blocks it."
    + (t.kind === "scout" ? "\n\nFor a research task this counts as your word that it is done." : "");
  if (!window.confirm(msg)) return;
  closeNonce[t.id] = closeNonce[t.id] || Array.from(crypto.getRandomValues(new Uint8Array(8)), (b) => b.toString(16).padStart(2, "0")).join("");
  try {
    const r = await fetch("/api/close", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ task: t.id, nonce: closeNonce[t.id] }) });
    const body = await r.json().catch(() => ({}));
    if (!r.ok && r.status !== 202) throw new Error(body.error || "HTTP " + r.status);
    delete closeNonce[t.id];
    if (r.status === 202) window.alert("Saved, but firstmate has not been woken yet. Click Close again to retry.");
  } catch (e) {
    window.alert("Close request failed: " + (e.message || e));
  }
  poll();
}
function closeBlock(t) {
  const c = t.close_request;
  if (c && c.state === "pending") return h("div", { class: "uw-close uw-close--pending" }, h("span", { class: "fm-badge fm-badge--warn" }, "Close requested"), " waiting for firstmate to handle it (" + when(iso(c.at)) + ")");
  const reply = c && (c.reply
    ? h("div", { class: "uw-close__reply" }, h("b", {}, "Firstmate replied: "), trunc(c.reply.body, 400))
    : h("div", { class: "uw-close__reply" }, "Firstmate handled the last close request (" + when(iso(c.at)) + ") but the task is still open."));
  return t.can_close ? h("div", { class: "uw-close" }, reply, h("button", { type: "button", class: "fm-btn fm-btn--ghost", onclick: () => requestClose(t) }, "Close")) : reply || null;
}
function buildTaskCard(t) {
  const b = t.backlog || {}, st = STATION[t.stage];
  return h("article", { class: "fm-card uw-card", id: "uw-" + t.id, "data-task": t.id },
    h("div", { class: "uw-head" },
      h("div", { class: "uw-head__top" },
        h("span", { class: "uw-id" }, t.id),
        h("span", { class: "fm-badge " + (t.who === "captain" ? "fm-badge--warn" : t.wait === "firstmate" ? "fm-badge--danger" : (t.current || {}).state === "working" ? "fm-badge--online" : "fm-badge--neutral") }, st.name),
        h("span", { class: "cr-meta" }, [t.kind + (t.mode ? " " + t.mode : ""), "repo " + t.project, (t.harness || "") + (t.effort ? " " + t.effort : ""), t.window, t.yolo === "on" ? "yolo on" : null].filter(Boolean).join(" · "))),
      h("h3", { class: "uw-title" }, b.title || t.id),
      h("div", { class: "at-pf" }, h("b", {}, pfTitle(t)), matchChip(t)),
      h("div", { class: "uw-next" }, h("span", { class: "dot", style: "background:" + WHO[t.who] + ";vertical-align:-1px" }), " Next: " + t.next + " - " + t.who + " acts"),
      t.pr ? h("div", { class: "uw-next" }, "PR: ", link(t.pr)) : null,
      t.review_state ? h("div", {}, reviewChip(t)) : null,
      sessionLinks(t),
      closeBlock(t)),
    findingsBlock(t),
    h("div", { class: "uw-track" }, trackSvg(t, true)),
    t.stood_down ? null : h("div", { class: "uw-meta" },
      h("div", { class: "dh" }, h("b", {}, "Says"), h("span", {}, says(t), t.declared ? ev(t.declared.evidence) : null)),
      h("div", { class: "dh" }, h("b", {}, "Seen"), h("span", {}, "current state " + ((t.current || {}).state || "unknown") + " from " + ((t.current || {}).source || "-") + " · " + seen(t)), t.drift ? [h("b", {}, "Check"), h("span", { class: "warn" }, t.drift)] : null)),
    h("div", { class: "uw-body" },
      h("div", { class: "uw-col" },
        h("div", { class: "mini-h" }, "What it did"),
        h("ul", { class: "tl" }, taskTimeline(t).map((e) => h("li", {},
          h("span", { class: "tl__t" }, e.show || (e.t != null ? when(e.t) : "?")),
          h("span", { class: "tl__dot tl__dot--" + e.who }),
          h("span", { class: "tl__b" }, e.text, e.quote ? h("q", {}, e.quote) : null, ev(e.evidence, e.source)))))),
      h("div", { class: "uw-col" },
        h("div", { class: "mini-h" }, "Window and processes"),
        h("ul", { class: "pt" }, t.window_info ? [h("li", {}, "tmux " + t.window_info.target + " (pane pid " + t.window_info.pane_pid + ")"), t.processes.map((pr) => h("li", { class: /lavish|caffeinate|claude/.test(pr.what) ? "" : "faint", style: "padding-left:" + (pr.depth + 1) * 12 + "px" }, "└ " + pr.what + "  ·  up " + pr.etime))] : h("li", {}, t.stood_down ? "worker stood down; its window and worktree are gone" : t.window ? "window " + t.window + " not found" : "no window recorded")),
        h("div", { class: "mini-h" }, "Subagents (" + t.subagents.length + ", " + t.subagents.filter((x) => !x.finished).length + " running)"),
        ganttSvg(t),
        t.activity ? h("div", { class: "uw-sub", style: "margin-top:8px" }, "Tool calls: " + Object.entries(t.activity.by_tool).sort((a, b) => b[1] - a[1]).map(([k, v]) => k + " " + v).join(" · ")) : null,
        t.claude && t.claude.session ? h("div", { class: "uw-sub", style: "margin-top:4px" }, "Claude session " + t.claude.session.slice(0, 8) + " (" + (t.claude.source || "?") + ")") : null)));
}
function selectTask(view, id) {
  const v = $("view-" + view);
  if (!v) return;
  const ids = [...v.querySelectorAll(".uw-card")].map((c) => c.dataset.task);
  if (!ids.includes(id)) id = ids[0];
  UI.task[view] = id;
  v.querySelectorAll(".uw-card").forEach((c) => { c.hidden = c.dataset.task !== id; });
  v.querySelectorAll(".tk-pick .fm-btn").forEach((b) => b.setAttribute("aria-pressed", b.dataset.task === id ? "true" : "false"));
  writeHash();
}
function focusTask(id) {
  const t = taskById[id], P = PROJ.find((p) => p.live.includes(id));
  if (!t || !P) return;
  showSub(P.key, "tasks");
  selectTask(P.key, id);
}

// ---------- project views ----------
function windowsTable(tasks) {
  return h("table", { class: "cr-table" },
    h("colgroup", {}, h("col", { style: "width:24%" }), h("col", { style: "width:14%" }), h("col", { style: "width:18%" }), h("col", { style: "width:28%" }), h("col", { style: "width:16%" })),
    h("thead", {}, h("tr", {}, ["tmux window", "Task", "Agent", "Running inside", "Subagents"].map((x) => h("th", {}, x)))),
    h("tbody", {}, tasks.map((t) => {
      const inside = t.window_info ? t.processes.filter((p) => !/^(bash|zsh|sh)$|claude/.test(p.what)).map((p) => p.what + " (" + p.etime + ")").join(" · ") || "-" : "window not found";
      const d = t.derived || {};
      return h("tr", {}, h("td", { class: "mono" }, t.window || "-"), h("td", {}, h("a", { href: "#", onclick: (e) => { e.preventDefault(); focusTask(t.id); } }, t.id)),
        h("td", {}, (t.harness || "?") + " · " + (d.busy === "busy" ? "busy" : d.busy ? "idle since " + when(d.busy_since) : "unknown") + (d.claude_status ? " · Claude says " + d.claude_status : "")),
        h("td", { class: "mono" }, inside), h("td", {}, t.subagents.length + " total, " + t.subagents.filter((x) => !x.finished).length + " running"));
    })));
}
const SUBS = [["overview", "Overview"], ["tasks", "Tasks"], ["windows", "Workers & windows"]];
function storePanel(P) {
  const st = P.store;
  if (!st) {
    return h("div", { class: "fm-card pf-store pf-store--none" },
      h("p", {}, "Firstmate work whose repo, Jira keys and title matched no project in the second-brain portfolio, or matched two equally. Grouped by firstmate repo; each item shows what it matched."),
      D.store && !D.store.read ? h("p", { class: "warn" }, "The second-brain store was not read (" + (D.store.error || "unknown") + "), so all firstmate work is listed here.") : null);
  }
  const claim = (k) => (st.claims[k] == null ? "unknown" : st.claims[k].join(", ") || "none");
  return h("div", { class: "fm-card pf-store" + (st.stale ? " pf-store--stale" : "") },
    h("div", { class: "pf-store__top" }, h("span", { class: "fm-sign fm-sign--eyebrow" }, "Second brain · projects/" + st.slug), asOfChip(st),
      h("span", { class: "pf-ev" }, "status " + (st.status || "unknown")), h("span", { class: "cr-meta" }, "src: " + (st.src || "unknown"))),
    st.stale ? h("div", { class: "pf-stalemsg" }, "This as-of is " + st.age_days + " days old, past the store's 14-day rule. Treat the status below as suspect until the project is synced.") : null,
    !st.header_read ? h("div", { class: "pf-stalemsg" }, "projects/" + st.slug + "/CLAUDE.md was not found: its header and claim patterns are unknown, so no firstmate work can match it.") : null,
    h("dl", { class: "kv pf-kv" }, h("dt", {}, "Goal"), h("dd", {}, st.goal || "unknown"), h("dt", {}, "End state"), h("dd", {}, st.end_state || "unknown")),
    details("log-" + P.key, { class: "cc-aged pf-logbox" }, h("summary", {}, "Latest in the log" + (st.log_read ? " (" + st.recent.length + " of " + st.log_count + ", newest first)" : "")),
      !st.log_read ? h("div", { class: "at-empty" }, "log.md not read: unknown")
        : !st.recent.length ? h("div", { class: "at-empty" }, "No log entries yet")
        : h("ul", { class: "pf-log" }, st.recent.map((e) => h("li", {}, h("span", { class: "pf-log__d" }, e.date), h("span", { class: "pf-kind pf-kind--" + e.kind }, e.kind),
          h("span", { class: "pf-log__t" }, trunc(e.text, 360), e.src ? h("span", { class: "pf-log__s" }, " src: ", srcText(e.src)) : null))))),
    details("claims-" + P.key, { class: "cc-aged" }, h("summary", {}, "Claim patterns that match firstmate work here"),
      h("dl", { class: "kv", style: "margin-top:6px" }, h("dt", {}, "repos"), h("dd", { class: "mono" }, claim("repos")), h("dt", {}, "jira"), h("dd", { class: "mono" }, claim("jira")),
        h("dt", {}, "keywords"), h("dd", { class: "mono" }, claim("keywords")))));
}
function pendingBlock(P) {
  const items = P.pending || [];
  if (!items.length) return null;
  const row = (c) => {
    const q = c.question || "";
    return h("li", {}, h("span", { class: "t" }, c.title || c.id), h("span", { class: "r" }, "waiting " + age(c.since ? NOW - c.since : null) + (c.parked ? " · parked" : "")),
      q ? (q.length > 160 ? details("pw-" + c.id, { class: "sum pw-q" }, h("summary", {}, trunc(q, 160)), h("div", {}, q)) : h("span", { class: "sum" }, q)) : null,
      c.link ? h("span", { class: "s" }, link(c.link)) : null);
  };
  return h("div", { class: "pf-pending", style: "display:flex;flex-direction:column;gap:12px;min-width:0" },
    h("div", { class: "pf-work-h" }, h("span", { class: "fm-sign fm-sign--eyebrow" }, "Pending Work")),
    h("div", { class: "fm-card" }, h("ul", { class: "pj-list" }, items.map(row))));
}
function completedBlock(P, keep) {
  const landed = D.landed.filter((r) => P.landed.includes(r.id) && keep(r));
  const row = (r) => h("li", {}, h("span", { class: "t" }, r.title || r.id), h("span", { class: "r" }, r.verb + " " + (r.when || "")),
    r.summary ? h("span", { class: "sum" }, r.summary) : null,
    h("span", { class: "s" }, r.pr_url ? link(r.pr_url) : r.report_path ? "report: " + r.report_path : null));
  return h("div", { style: "display:flex;flex-direction:column;gap:12px;min-width:0" },
    h("div", { class: "mini-h" }, "Completed Tasks (" + landed.length + ")"),
    landed.length ? h("div", { class: "fm-card" }, h("ul", { class: "pj-list" }, landed.map(row))) : h("div", { class: "at-empty" }, "No completed tasks"));
}
function projectViews() {
  const slot = $("projects-slot");
  for (const P of PROJ) {
    const sg = P.key;
    const live = D.tasks.filter((t) => P.live.includes(t.id));
    const blocks = P.kind === "unassigned"
      ? P.repos.map((r) => h("section", { class: "pf-repo" }, h("div", { class: "pf-group" }, h("span", { class: "mono" }, r.name), h("span", {}, "Delivery: " + r.mode_text)), completedBlock(P, (x) => x.project === r.name)))
      : [completedBlock(P, () => true)];
    const overview = h("div", { class: "sub", "data-sub": "overview" },
      storePanel(P),
      pendingBlock(P),
      P.kind === "portfolio" ? h("div", { class: "pf-work-h" }, h("span", { class: "fm-sign fm-sign--eyebrow" }, "Firstmate work on this project")) : null,
      P.kind === "unassigned" && !P.repos.length ? h("div", { class: "at-empty" }, "Every firstmate task matched a portfolio project.") : null,
      blocks);
    const tasksSub = h("div", { class: "sub", "data-sub": "tasks", hidden: true },
      h("div", { class: "fm-sign fm-sign--muted", style: "flex-wrap:wrap;white-space:normal;gap:6px" }, "evidence tags:", ev("exact"), ev("token"), ev("bound"), ev("day"), ev("none")),
      live.length ? [h("div", { class: "tk-pick" }, live.map((t) => h("button", { type: "button", class: "fm-btn fm-btn--ghost", "data-task": t.id, "aria-pressed": "false", onclick: () => selectTask(sg, t.id) }, t.id + " · " + t.stage_name))), live.map(buildTaskCard)]
        : h("div", { class: "at-empty" }, "No live task on this project. Finished work is listed in Overview."));
    const winSub = h("div", { class: "sub", "data-sub": "windows", hidden: true },
      live.some((t) => !t.stood_down) ? h("div", { class: "fm-card cr-tablewrap" }, windowsTable(live.filter((t) => !t.stood_down))) : h("div", { class: "at-empty" }, "No worker window open for this project"));
    slot.append(h("div", { class: "view", "data-view": sg, id: "view-" + sg, hidden: true },
      h("div", { class: "pj-head" }, h("h2", {}, P.title), P.kind === "portfolio" ? h("span", { class: "pj-mode mono" }, P.name) : h("span", { class: "pj-mode" }, "firstmate work outside the second-brain portfolio, by repo")),
      h("div", { class: "pj-sub" }, SUBS.map(([k, label]) => h("button", { type: "button", class: "fm-btn fm-btn--ghost", "data-sub": k, "aria-pressed": "false", onclick: () => showSub(P.key, k) }, label + (k === "tasks" && live.length ? " (" + live.length + ")" : "")))),
      overview, tasksSub, winSub));
  }
}

// ---------- build & decide ----------
function buildDecide() {
  const st = $("src-table");
  st.append(h("colgroup", {}, h("col", { style: "width:40%" }), h("col", { style: "width:10%" }), h("col", { style: "width:50%" })));
  st.append(h("thead", {}, h("tr", {}, ["Source", "", "Error"].map((x) => h("th", {}, x)))));
  st.append(h("tbody", {}, (D.sources || []).map((r) => h("tr", {}, h("td", { class: "mono" }, r.name), h("td", {}, h("span", { class: r.ok ? "src-ok" : "src-bad" }, r.ok ? "ok" : "failed")), h("td", { class: "mono" }, r.error || "-")))));
  storeSection();
  const svg = $("arch-svg");
  const box = (x, y, w, hh, title, sub, fill) => {
    svg.append(s("rect", { x, y, width: w, height: hh, rx: 10, fill, stroke: "var(--ink-900)", "stroke-width": 2 }));
    svg.append(s("text", { x: x + 12, y: y + 20, "font-size": 13, "font-weight": 800, fill: "var(--ink-900)" }, title));
    (sub || []).forEach((l, i) => svg.append(s("text", { x: x + 12, y: y + 38 + i * 15, "font-size": 10.5, fill: "var(--ink-700)", style: "font-family:var(--font-mono)" }, l)));
  };
  svg.append(s("defs", {}, s("marker", { id: "ah", viewBox: "0 0 10 10", refX: 9, refY: 5, markerWidth: 7, markerHeight: 7, orient: "auto-start-reverse" }, s("path", { d: "M 0 0 L 10 5 L 0 10 z", fill: "var(--ink-700)" }))));
  box(10, 14, 300, 272, "Read-only sources", ["fm-fleet-snapshot.sh --json", "fm-inbox.sh ready (loop health)", "state/fleet-ledger.jsonl", ".watch-*.log, .wake-queue, .lock", "state/<id>.busy-state, inbox, status", "tmux list-windows + ps tree", "~/.claude/projects/<copy>/subagents", "worker + firstmate transcripts (metadata)", "lavish-axi session list (reviews)", "claude agents --json --all", "data/projects.md", "projects/<repo> origin (git config)", "second-brain store (portfolio)"], "var(--paper-000)");
  box(420, 74, 300, 152, "Collector", ["chartroom collect --json", "schema chartroom.v1", "stage + next step per task", "loop phase + health", "timeline with evidence tags"], "var(--gold-100)");
  box(830, 40, 320, 92, "This web page", ["chartroom serve, 127.0.0.1 only", "polls /api/state every 5 s", "tabs: Now, one per portfolio project, Outside"], "var(--sea-050)");
  box(830, 176, 320, 80, "Desktop notifications", ["diff the captain's-call ids", "osascript once per new entry"], "var(--rust-050)");
  const arrow = (x1, y1, x2, y2) => svg.append(s("path", { d: `M ${x1} ${y1} C ${(x1 + x2) / 2} ${y1}, ${(x1 + x2) / 2} ${y2}, ${x2} ${y2}`, fill: "none", stroke: "var(--ink-700)", "stroke-width": 2, "marker-end": "url(#ah)" }));
  arrow(310, 150, 418, 150); arrow(720, 135, 828, 86); arrow(720, 170, 828, 216);
  [
    "Never takes the session lock; runs beside a live firstmate",
    "Never drains, claims, or acknowledges wakes (fm-wake-drain is never called)",
    "Never arms or attaches a watcher, never sends to a worker",
    "Points the snapshot's cache at its own cache/ (FM_SNAPSHOT_CACHE_DIR)",
    "Lives outside the firstmate repo, so self-updates keep fast-forwarding",
    "Writes only its own cache/ and var/ (notification dedup), plus one note to firstmate's inbox (fm-inbox.sh note) when you confirm Close on a task card",
    "Reads harness transcripts for metadata only: tool names, timestamps, agent ids",
    "Reads the second-brain store only for its root CLAUDE.md and each portfolio project's CLAUDE.md and log.md; never writes, commits or creates anything there",
    "A source that fails is shown as unknown, never guessed",
  ].forEach((x) => $("ro-list").append(h("li", {}, x)));
  const led = D.ledger || {};
  [
    ["Phase 0 - built. ", "This sidecar collector, web page and notifier, reading the home with zero firstmate change."],
    ["Phase 1 - " + (led.enabled ? "on. " : "not on yet. "), led.enabled ? "config/fleet-ledger exists; " + led.events + " ledger events read. New workers stamp [at=] on status lines, so their timeline entries read 'recorded'. Lines swept in when the ledger was turned on carry its capture time, so they stay 'not recorded'." : "Create config/fleet-ledger in the home to get dispatch, status, PR, merge and cleanup times."],
    ["Phase 2 - later, only if gaps remain. ", "Worker SubagentStart/SubagentStop hooks, a watcher phase file, a drain/ack log line, and mode/yolo on the dispatch event - proposed upstream, not carried as local patches."],
  ].forEach(([a, b]) => $("phases").append(h("li", {}, h("b", {}, a), b)));
  [
    ["Which renderer?", "Web page only", "“i dont need a tmux view. this view should just be in the web view”"],
    ["Where does it live?", "Sidecar folder outside firstmate", "selected on the mockup page"],
    ["Timeline source?", "Update firstmate, then turn the ledger on", "selected on the mockup page"],
    ["How to see subagents?", "Read session metadata now, hooks later", "selected on the mockup page"],
    ["Desktop notifications?", "Yes, for captain's-call entries only", "selected on the mockup page"],
    ["What frames the board?", "Second-brain portfolio projects, not firstmate repos", "“the board view should be based on project, not repo ... second brain is how i am really thinking about things”"],
  ].forEach(([q, ans, how]) => $("dq-grid").append(h("div", { class: "fm-card dq", style: "background:var(--sea-050);border-color:var(--sea-200)" },
    h("h4", {}, q + " ", h("span", { class: "rv rv--worker" }, "answered")), h("p", { style: "color:var(--text-strong);font-weight:700" }, ans), h("p", {}, "The captain, 2026-10-11: " + how + "."))));
  $("ev-lede").append(led.enabled ? "The fleet ledger is on, so dispatches, new status lines, PR-ready, merges and cleanups carry recorded times. The rows below say what still cannot be seen." : "The fleet ledger is off in this home, so several timeline entries show last write or not recorded.");
  const rows = [
    ["Dispatch time", "ledger task.dispatched, else spawn_gen in meta", led.enabled ? "exact" : "token", "Tasks dispatched before the ledger was on have only the token", "-"],
    ["Each worker report", "[at=] on the status line, else ledger task.status", led.enabled ? "exact" : "none", "Lines written before the ledger existed have no time; the file time dates only the last line", "-"],
    ["Busy / idle turns", "state/<id>.busy-state", "exact", "Only the latest event survives", "The ledger deliberately omits turn state"],
    ["Pipeline step", "fm-crew-state run-step detail", "none", "Names the step only at a gate or in CI", "One additive step field in crew-state (upstream)"],
    ["PR ready, merged, cleaned up", "ledger task.pr_ready / merged / cleaned_up", led.enabled ? "exact" : "none", "-", "-"],
    ["Delivery mode after cleanup", "meta mode= (deleted at cleanup)", "none", "Finished work cannot be placed on its line; the dispatch event omits mode and yolo", "mode, yolo, branch on task.dispatched (upstream)"],
    ["Captain holds", "backlog Captain hold set: <UTC>", "exact", "-", "-"],
    ["Steers from firstmate", "state/<id>.inbox/*.msg at=", "exact", "-", "-"],
    ["Subagents in a Claude worker", "~/.claude/projects/<copy>/<session>/subagents/*.meta.json", "token", "Undocumented layout; Claude only", "SubagentStart / SubagentStop hooks (Phase 2)"],
    ["Background shells in a worker", "process tree under the tmux pane", "exact", "Live only; no history", "-"],
    ["Firstmate's drains, acks, spawns", "firstmate's own Claude transcript (tool calls)", "token", "No durable record of presentation or acknowledgement", "One appended line per drain and ack (Phase 2)"],
    ["Watcher phase inside a cycle", ".last-watcher-beat (top of loop only)", "bound", "Cannot tell checks from the signal linger from sleep", "A state/.watcher-phase file (Phase 2)"],
    ["Review-loop state", "lavish-axi session list + the worker's poll process + keyed round lines", "token", "Firstmate hears nothing until the worker's next status line", "-"],
    ["Claude sessions outside firstmate", "claude agents --json --all", "exact", "Claude sessions only", "-"],
  ];
  const tb = $("ev-table");
  tb.append(h("colgroup", {}, h("col", { style: "width:15%" }), h("col", { style: "width:25%" }), h("col", { style: "width:10%" }), h("col", { style: "width:27%" }), h("col", { style: "width:23%" })));
  tb.append(h("thead", {}, h("tr", {}, ["What", "Source", "Time", "Gap", "Cheapest capture"].map((x) => h("th", {}, x)))));
  tb.append(h("tbody", {}, rows.map((r) => h("tr", {}, h("td", {}, h("b", {}, r[0])), h("td", { class: "mono" }, r[1]), h("td", {}, ev(r[2])), h("td", {}, r[3]), h("td", {}, r[4])))));
}

function storeSection() {
  const S = D.store || {};
  $("store-lede").append(S.read
    ? "Read from " + S.path + " (root context as-of " + (S.as_of || "unknown") + "). Only the root CLAUDE.md and each portfolio project's CLAUDE.md and log.md are read; areas/, resources/, archives/ and inbox/ are not. "
    : "Not read: " + (S.error || "no store configured") + ". The board keeps working and lists every task under " + NONE_TITLE + ". Pass --store to read another path. ",
    "Each firstmate task goes to at most one project: its repo's origin in repos: beats a jira: key in its title, body or branch, which beats keywords: in its title. A tie or no match goes to " + NONE_TITLE + ".");
  const tb = $("store-table");
  tb.append(h("colgroup", {}, h("col", { style: "width:26%" }), h("col", { style: "width:16%" }), h("col", { style: "width:16%" }), h("col", { style: "width:18%" }), h("col", { style: "width:24%" })));
  tb.append(h("thead", {}, h("tr", {}, ["Portfolio project", "CLAUDE.md", "log.md", "as-of", "Firstmate work"].map((x) => h("th", {}, x)))));
  const ok = (b, label) => h("span", { class: b ? "src-ok" : "src-bad" }, b ? label || "read" : "not found");
  tb.append(h("tbody", {}, S.read ? PROJ.filter((P) => P.store).map((P) => h("tr", {}, h("td", { class: "mono" }, P.name), h("td", {}, ok(P.store.header_read)),
    h("td", {}, ok(P.store.log_read, P.store.log_count + " entries")), h("td", {}, asOfChip(P.store)),
    h("td", {}, P.live.length + " live, " + P.queued.length + " queued, " + P.landed.length + " landed, " + (P.calls.length + P.aged.length) + " calls"))) : h("tr", {}, h("td", { colspan: 5 }, "unknown - store not read"))));
}

// ---------- views and tabs ----------
let VIEWS = [];
function showView(v, keepScroll) {
  if (!VIEWS.some(([id]) => id === v)) v = "now";
  UI.view = v;
  for (const [id] of VIEWS) {
    const el = $("view-" + id);
    if (el) el.hidden = id !== v;
    const tab = $("tab-" + id);
    if (tab) tab.setAttribute("aria-selected", id === v ? "true" : "false");
  }
  if (!keepScroll) window.scrollTo({ top: 0 });
  writeHash();
}
function showSub(view, sub, keepScroll) {
  if (UI.view !== view) keepScroll = false;
  showView(view, keepScroll);
  const v = $("view-" + view);
  if (!v) return;
  if (!SUBS.some(([k]) => k === sub)) sub = "overview";
  UI.sub = sub;
  v.querySelectorAll(".sub").forEach((x) => { x.hidden = x.dataset.sub !== sub; });
  v.querySelectorAll(".pj-sub .fm-btn").forEach((b) => b.setAttribute("aria-pressed", b.dataset.sub === sub ? "true" : "false"));
  if (sub === "tasks") selectTask(view, UI.task[view]);
  writeHash();
}
function tabs() {
  VIEWS = [["now", "Now"], ...PROJ.map((P) => [P.key, P.kind === "portfolio" ? P.name : NONE_TITLE]), ["outside", "Outside firstmate"], ["build", "Build & decide"]];
  const bar = $("cr-tabs");
  bar.replaceChildren();
  const outsideBad = (D.outside || []).filter((a) => a.state === "blocked" || a.state === "failed").length;
  const srcBad = (D.sources || []).filter((r) => !r.ok).length;
  for (const [id, label] of VIEWS) {
    let n = null, grey = false;
    if (id === "now") n = D.captains_call.length;
    else if (id === "outside") n = outsideBad;
    else if (id === "build") n = srcBad;
    const P = PROJ.find((p) => p.key === id);
    if (P) { n = P.calls.length || P.live.length; grey = !P.calls.length; }
    if (id === (PROJ[0] || {}).key || id === "outside" || (P && P.kind === "unassigned")) bar.append(h("span", { class: "cr-tab__sep", "aria-hidden": "true" }));
    const quiet = P && !n;
    const stale = P && P.store && P.store.stale;
    bar.append(h("button", { type: "button", role: "tab", class: "cr-tab" + (quiet ? " cr-tab--quiet" : ""), id: "tab-" + id, "aria-selected": id === UI.view ? "true" : "false",
      title: id === "build" && n ? n + " source(s) failed" : P ? P.title + ": " + (grey && n ? n + " live task(s)" : n ? n + " waiting on the captain" : "nothing live") + (stale ? "; second-brain status is stale" : "") : null,
      onclick: () => (P ? showSub(id, "overview") : showView(id)) },
      label, stale ? h("span", { class: "cr-tab__stale" }, "stale") : null, n ? h("span", { class: "cr-tab__n" + (grey || id === "build" ? " cr-tab__n--grey" : "") }, String(n)) : null));
  }
}
function banner() {
  const bad = (D.sources || []).filter((r) => !r.ok);
  if (!bad.length && !lastErr) return;
  $("banner-slot").append(h("div", { class: "lb-banner" + (lastErr ? " lb-banner--bad" : "") },
    lastErr ? h("b", {}, "Last refresh failed (" + lastErr + "); showing data from " + tm(NOW, true) + ".") : null,
    bad.length ? [h("b", {}, bad.length + " source" + (bad.length > 1 ? "s" : "") + " unavailable: "), bad.map((r) => r.name).join(", "), " - shown as unknown. ",
      h("a", { href: "#build", onclick: (e) => { e.preventDefault(); showView("build"); } }, "details")] : null));
}

// ---------- render ----------
function derive() {
  NOW = D.now; LINES = D.lines; STATION = {};
  for (const L of LINES) { for (const st of L.stations) STATION[st.id] = Object.assign({ line: L.id }, st); if (L.gate) STATION[L.gate.id] = Object.assign({ line: L.id }, L.gate); }
  taskById = Object.fromEntries(D.tasks.map((t) => [t.id, t]));
  PROJ = D.projects;
}
function render() {
  const y = window.scrollY;
  derive();
  const main = $("web-view");
  main.replaceChildren($("skeleton").content.cloneNode(true));
  banner(); loopRow(); portfolioNow(); captainsCall(); attention(); nowNext(); outside(); projectViews(); buildDecide(); tabs();
  for (const P of PROJ) { if (UI.task[P.key] == null && P.live.length) UI.task[P.key] = P.live[0]; }
  const P = PROJ.find((p) => p.key === UI.view);
  for (const Q of PROJ) { if (Q.key !== UI.view) selectTask(Q.key, UI.task[Q.key]); }
  if (P) showSub(P.key, UI.sub, true); else showView(UI.view, true);
  $("foot").textContent = "Collected " + new Date(NOW * 1000).toLocaleString() + " from " + D.home + ", read-only except Close requests. Schema " + D.schema + ".";
  window.scrollTo(0, y);
}
function navMeta() {
  const stale = lastErr || (Date.now() / 1000 - NOW > 30);
  const el = $("nav-meta");
  el.replaceChildren(D ? "collected " + tm(NOW, true) + " · read-only except Close · refreshes every 5s" : "waiting for the first collect…");
  if (stale && D) el.append(h("span", { class: "lb-stale" }, " · stale"));
}
function busyUser() {
  const sel = window.getSelection && window.getSelection();
  return !!((sel && !sel.isCollapsed) || document.querySelector("button:active, a:active"));
}
async function poll() {
  try {
    const r = await fetch("/api/state", { cache: "no-store" });
    const body = await r.json();
    if (!r.ok) throw new Error(body.error || "HTTP " + r.status);
    lastErr = null; lastOk = Date.now() / 1000;
    if (!busyUser()) { D = body; render(); }
  } catch (e) {
    lastErr = String(e.message || e);
    if (D) render();
    else $("web-view").replaceChildren(h("div", { class: "lb-banner lb-banner--bad" }, "Could not collect from the firstmate home: " + lastErr));
  }
  navMeta();
}
poll();
setInterval(poll, 5000);
})();
