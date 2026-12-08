"""Pure derivation: a raw bundle from collect.gather() in, one chartroom.v1 object out.

Nothing here touches the filesystem or runs a command, so tests drive it with fixture bundles.
"""
import datetime as dt
import os
import re

from . import SCHEMA, close, portfolio
from .lines import LINES, LOOP_STEPS, REVIEW_LABEL, REVIEW_NEXT, STATION, line_stations

MODE_LINE = {"no-mistakes": "nm", "direct-PR": "dp", "local-only": "lo"}
REVIEW_STAGES = {"nm-validating", "nm-gate", "nm-prready", "dp-pr"}
MERGE_STAGES = {"nm-mergecall", "dp-mergecall", "lo-ready", "lo-landcall"}
# scout is still writing report.md in these
DRAFTING_STAGES = {"sc-dispatched", "sc-investigating"}
DONE_STAGES = {"sc-reported", "nm-merged", "dp-merged", "lo-landed"}
WATCH_POLL = 15

# ---------- small parsers ----------

STATUS_RE = re.compile(r"^([a-z][a-z-]*)((?:\s*\[[^\]]*\])*)\s*:\s?(.*)$", re.S)


def parse_status(line):
    """`state [at=N] [key=K]: text` or `state: [key=K] text` -> parts."""
    raw = line.rstrip("\n")
    m = STATUS_RE.match(raw.strip())
    if not m:
        return dict(state=None, at=None, key=None, text=raw.strip(), raw=raw)
    tags = dict(re.findall(r"\[(\w+)=([^\]]*)\]", m.group(2)))
    text, key = m.group(3), tags.get("key")
    km = re.match(r"\[key=([^\]]+)\]\s*", text)
    if km:
        key = key or km.group(1)
        text = text[km.end():]
    at = tags.get("at", "")
    return dict(state=m.group(1), at=int(at) if at.isdigit() else None, key=key, text=text.strip(), raw=raw)


SUMMARY_MAX = 160
BOILERPLATE = re.compile(r"^(Resolution\b|Decision digest|Captain decision:|Captain hold|Origin:|local main$)", re.I)
LEAD_RE = re.compile(r"^(?:done\s*(?:\[[^\]]*\]\s*)*:\s*|ready in branch\s+\S+\s*(?:\([^)]*\))?\s*[.:;,-]?\s*|PR\s+https?://\S+\s*(?:[-\u2014:]\s*)?|report at\s+\S+\s*(?:[-\u2014:]\s*)?)", re.I)


REVIEW_MENTION = re.compile(r"report\.md|\breport\b|lavish", re.I)


REVIEW_HANDOFF = ("done", "needs-decision", "captain-held", "blocked", "failed", "paused")


def pane_working(current):
    """A live pane reading of working beats a stale hook idle: the worker can resume from a background poll with no prompt submit."""
    return current.get("state") == "working" and current.get("source") == "pane"


def scout_revising(parsed, reported, busy, steers=()):
    """A reported scout is revising on feedback when its newest line is working, or it is busy and the newest line is not a hand-back or input (steer, incl. Lavish feedback relays) arrived after that hand-back."""
    if not reported or not parsed:
        return False
    last = parsed[-1]
    if last["state"] == "working":
        return True
    if not busy:
        return False
    if last["state"] not in REVIEW_HANDOFF:
        return True
    return bool(last["at"]) and any((iso_epoch(m.get("at")) or 0) > last["at"] for m in steers)


def scout_reported(parsed, has_report):
    """A scout has reported once it writes done, or (with a report.md) declares findings for review: a needs-decision naming its report or a Lavish review, or a captain-held line."""
    if any(x["state"] == "done" for x in parsed):
        return True
    return has_report and any(x["state"] == "captain-held" or (x["state"] == "needs-decision" and REVIEW_MENTION.search(x["text"])) for x in parsed)


def summarize_text(text):
    """First sentence of a done line or note, internal prefixes stripped, ~160 chars; None when nothing is left."""
    s = " ".join((text or "").split())
    prev = None
    while s and s != prev:
        prev = s
        s = LEAD_RE.sub("", s, count=1).strip()
    if not s:
        return None
    s = re.split(r"(?<=[.!?])\s+(?=[A-Z])", s, maxsplit=1)[0].rstrip()
    if len(s) > SUMMARY_MAX:
        cut = s[:SUMMARY_MAX + 1]
        s = (cut.rsplit(" ", 1)[0] if " " in cut else cut[:SUMMARY_MAX]).rstrip(" ,;:-\u2014") + "\u2026"
    return s or None


def task_summary(events, record):
    """What a finished task produced: its last done status line in the ledger, else the backlog note or body."""
    for e in reversed(events):
        if e.get("event") == "task.status" and e.get("state") == "done":
            out = summarize_text(e.get("text"))
            if out:
                return out
            break
    skip = False
    for line in [record.get("local_note")] + list(record.get("body_lines") or []):
        line = (line or "").strip()
        if skip:
            skip = False
            continue
        skip = line.lower() == "captain decision:"  # the captain's answer follows, not the task's result
        if line and not BOILERPLATE.match(line):
            out = summarize_text(line)
            if out:
                return out
    return None


def norm_text(s):
    s = (s or "").strip()
    return re.sub(r"^\[key=[^\]]+\]\s*", "", s)


def iso_epoch(s):
    if not s:
        return None
    try:
        return int(dt.datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


def etime_secs(e):
    if not e:
        return None
    d, _, rest = e.rpartition("-")
    try:
        parts = [int(x) for x in rest.split(":")]
    except ValueError:
        return None
    while len(parts) < 3:
        parts.insert(0, 0)
    return (int(d) if d else 0) * 86400 + parts[0] * 3600 + parts[1] * 60 + parts[2]


def lstart_epoch(s):
    try:
        return int(dt.datetime.strptime(" ".join(s.split()[:5]), "%a %b %d %H:%M:%S %Y").timestamp())
    except (ValueError, AttributeError):
        return None


def gen_epoch(g):
    m = re.match(r"[sg](\d+)\.", g or "")
    return int(m.group(1)) if m else None


# ---------- research reports ----------

HEAD_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
LEAD_HEAD = re.compile(r"^(?:\d+[.)]?\s*)?(tl;?dr|verdict|bottom line|summary|headline|executive summary|where people stand|findings?\b|what you need)", re.I)
SKIP_HEAD = re.compile(r"^(?:\d+[.)]?\s*)?(what i did|method|sources|revision round)", re.I)
QUESTION_HEAD = re.compile(r"^(?:\d+[.)]?\s*)?(open questions?|decisions? (?:waiting|needed|for)|questions? for the captain)", re.I)
ITEM_RE = re.compile(r"^(?:[-*+]|\d+[.)])\s")
FINDINGS_HEAD_CHARS = 700


def report_sections(text):
    """[(level, title, body)] for each markdown heading outside code fences; body runs to the next heading of the same or a higher level."""
    lines, heads, fence = (text or "").splitlines(), [], False
    for i, line in enumerate(lines):
        if line.lstrip().startswith(("```", "~~~")):
            fence = not fence
        m = None if fence else HEAD_RE.match(line)
        if m:
            heads.append((i, len(m.group(1)), m.group(2).strip()))
    out = []
    for n, (i, lvl, title) in enumerate(heads):
        end = next((j for j, l2, _t in heads[n + 1:] if l2 <= lvl), len(lines))
        out.append((lvl, title, "\n".join(lines[i + 1:end]).strip("\n")))
    return out


def split_head(text, limit=FINDINGS_HEAD_CHARS):
    """Cut text at a paragraph or list-item boundary after about `limit` chars -> (head, rest); rest is "" when it all fits."""
    lines, fence, n = text.splitlines(), False, 0
    for i, line in enumerate(lines):
        if line.lstrip().startswith(("```", "~~~")):
            fence = not fence
        if i and n >= limit and not fence and (not line.strip() or ITEM_RE.match(line)):
            return "\n".join(lines[:i]).rstrip(), "\n".join(lines[i:]).strip("\n")
        n += len(line) + 1
    return text.strip(), ""


def report_findings(text):
    """The lead section of a scout report: the first level-2 section named like a verdict or summary, else the first that is not method."""
    secs = [s for s in report_sections(text) if s[0] == 2]
    pick = next((s for s in secs if LEAD_HEAD.match(s[1])), None) or next((s for s in secs if not SKIP_HEAD.match(s[1]) and s[2].strip()), None)
    if not pick or not pick[2].strip():
        return None
    head, rest = split_head(pick[2])
    return dict(heading=pick[1], head=head, rest=rest)


def report_questions(text):
    sec = next((s for s in report_sections(text) if QUESTION_HEAD.match(s[1]) and s[2].strip()), None)
    if not sec:
        return None
    head, rest = split_head(sec[2])
    return dict(heading=sec[1], head=head, rest=rest)


ORIGIN_RE = re.compile(r"^captain hold origin:\s*(\S+)\s*$", re.I)
ORIGIN_TASK_RE = re.compile(r"^(?:captain hold )?origin:\s*(\S+)\s*$", re.I)


def linked_questions(tid, backlog):
    """The captain holds tied to a research task: its own hold, then every open captain hold whose body names it as origin."""
    out = []
    for r in backlog:
        if r.get("state") == "done" or r.get("hold_kind") != "captain" or not r.get("hold_reason"):
            continue
        own = r["id"] == tid
        origins = [m.group(1) for m in (ORIGIN_RE.match(l.strip()) for l in r.get("body_lines") or []) if m]
        if own or tid in origins:
            out.append(dict(id=r["id"], title=r.get("title") or r["id"], text=r["hold_reason"], since=r.get("hold_set"), own=own, link=lavish_url(r["hold_reason"])))
    out.sort(key=lambda q: not q["own"])
    return out


# ---------- processes ----------

class Procs:
    def __init__(self, rows):
        self.by_pid = {p["pid"]: p for p in rows or []}
        self.kids = {}
        for p in self.by_pid.values():
            self.kids.setdefault(p["ppid"], []).append(p)

    def alive(self, pid):
        return bool(pid) and pid in self.by_pid

    def identity_ok(self, pid, identity):
        p = self.by_pid.get(pid)
        return bool(p and identity) and p["lstart"].split() == identity.split()[:5]

    def tree(self, pid, depth=0, acc=None):
        acc = [] if acc is None else acc
        for k in sorted(self.kids.get(pid, []), key=lambda x: x["pid"]):
            c = k["cmd"]
            if c.startswith("/bin/bash -c source") or c.startswith("/bin/zsh -c source"):
                self.tree(k["pid"], depth, acc)
                continue
            acc.append(dict(pid=k["pid"], depth=depth, etime=k["etime"], what=short_cmd(c)))
            self.tree(k["pid"], depth + 1, acc)
        return acc

    def poll_for(self, path):
        for p in self.by_pid.values():
            c = p["cmd"]
            if "lavish-axi" in c and " poll " in c and path in c and not c.startswith("/bin/"):
                return p
        return None

    def find(self, needle):
        return [p for p in self.by_pid.values() if needle in p["cmd"]]


def short_cmd(c):
    c = c.strip()
    parts = c.split()
    if not parts:
        return "?"
    if "lavish-axi poll" in c:
        rest = c.split("poll", 1)[1].split()
        return "lavish-axi poll " + (os.path.basename(rest[0]) if rest else "")
    head = parts[0].split("/")[-1]
    if head in ("claude", "claude.exe"):
        return "claude (agent)"
    for s in ("fm-watch.sh", "fm-watch-arm.sh", "fm-supervision-host.sh"):
        if s in c:
            return s
    if head.lower().startswith("python"):
        return "python " + next((os.path.basename(a) for a in parts[1:] if a.endswith(".py")), "(inline)")
    if head in ("curl", "node", "git", "jq", "sleep", "caffeinate", "bash", "zsh", "sh"):
        return head
    return head + (" " + " ".join(parts[1:3]) if len(parts) > 1 else "")


# ---------- reviews (report section 8.4) ----------

def review_round(parsed_lines):
    last = None
    for p in parsed_lines:
        m = re.search(r"-r(\d+)$", p.get("key") or "")
        if m and p["state"] in ("working", "paused"):
            last = (p["state"], int(m.group(1)))
    return last


def review_state(status, pending, poll_alive, busy, rnd, primary):
    """Return (state, who) for one Lavish review page."""
    if status == "ended":
        return "ended", "worker"
    if pending:
        return "drafting", "captain"
    if rnd and primary and rnd[0] == "working" and busy:
        return "revising", "worker"
    if poll_alive and rnd and primary and rnd[0] == "paused":
        return "revision-ready", "captain"
    if poll_alive:
        return "waiting", "captain"
    if busy:
        return "revising", "worker"
    return "stalled", "firstmate"


REVIEW_ORDER = ["drafting", "revising", "stalled", "revision-ready", "waiting", "ended"]


def mentioned_in(s, sources):
    """Name the first task text that cites this session by URL or file path, else None."""
    f, url = s.get("file", ""), s.get("url") or ""
    rel = f[f.index("/.lavish/") + 1:] if "/.lavish/" in f else None
    for label, text in sources:
        if not text:
            continue
        if url and re.search(re.escape(url) + r"(?![0-9a-f])", text):
            return "%s names its session URL" % label
        if f and f in text or rel and rel in text:
            return "%s names %s" % (label, rel if rel and rel in text else f)
    return None


def reviews_for(task_id, worktree, spawned, busy, parsed_lines, lavish, procs, home, sources=()):
    hits, why = [], {}
    for s in lavish or []:
        f = s.get("file", "")
        in_data = f.startswith(f"{home}/data/{task_id}/")
        in_wt = worktree and f.startswith(worktree.rstrip("/") + "/")
        written_since_dispatch = not spawned or (s.get("mtime") or 0) >= spawned
        if in_data or (in_wt and written_since_dispatch):
            hits.append(s)
            why[id(s)] = "file under data/%s/" % task_id if in_data else "file in this task's worktree"
        else:
            m = mentioned_in(s, sources)
            if m:
                hits.append(s)
                why[id(s)] = m
    if not hits:
        return []
    rnd = review_round(parsed_lines)
    newest = max(hits, key=lambda s: s.get("mtime") or 0)
    out = []
    for s in hits:
        poll = procs.poll_for(s["file"])
        state, who = review_state(s.get("status"), s.get("pending") or 0, bool(poll), busy, rnd, s is newest)
        out.append(dict(url=s.get("url"), file=s["file"], page=os.path.basename(s["file"]), status=s.get("status"),
                        pending=s.get("pending") or 0, evidence=why[id(s)], state=state, who=who, label=REVIEW_LABEL[state],
                        round=rnd[1] if rnd else None, poll_pid=poll["pid"] if poll else None,
                        poll_age=etime_secs(poll["etime"]) if poll else None, artifact_mtime=s.get("mtime")))
    out.sort(key=lambda r: REVIEW_ORDER.index(r["state"]))
    return out


# ---------- stage placement (report section 6) ----------

def line_for(kind, mode, registry_mode):
    if kind == "scout":
        return "sc"
    return MODE_LINE.get(mode or "") or MODE_LINE.get(registry_mode or "") or "nm"


def place(t):
    """Fixed mapping from current state and records to a station. Returns stage, wait, review."""
    cur = t.get("current") or {}
    st, src, det = cur.get("state"), cur.get("source"), (cur.get("detail") or "")
    L = t["line"]
    rv = (t.get("reviews") or [None])[0]
    open_ = bool(t.get("open_decisions"))
    led = t.get("ledger") or {}
    registered = bool(led.get("pr_ready") or t.get("pr_poll"))

    # When live state is unknown/absent, fall back to the newest status line state
    if st in (None, "", "unknown"):
        status_lines = t.get("status_lines") or []
        if status_lines:
            # Parse status lines to find the most recent state
            for line in reversed(status_lines):
                parsed = parse_status(line)
                if parsed.get("state"):
                    st = parsed["state"]
                    break

    def P(stage, wait=None, review=None):
        return dict(stage=stage, wait=wait, review=review)

    if t.get("stood_down"):
        return P("sc-reported", "captain")
    if L == "sc" and t.get("revising") and st not in ("done", "blocked", "failed"):
        return P("sc-investigating", None, "revising")
    if rv and rv["state"] != "ended" and st != "done":
        wait = rv["who"] if rv["who"] in ("captain", "firstmate") else None
        return P("sc-review" if L == "sc" else L + "-building", wait, rv["state"])
    if not t.get("status_lines") and not (t.get("busy") or {}).get("event") and st in (None, "", "unknown", "working"):
        return P(L + "-dispatched")
    if L == "sc":
        if st == "done":
            return P("sc-reported")
        if t.get("review_ready") and st not in ("blocked", "failed"):
            return P("sc-review", "captain")
        if st in ("parked", "paused") and open_:
            return P("sc-review" if t.get("report") else "sc-investigating", "captain")
        if st in ("blocked", "failed"):
            return P("sc-investigating", "firstmate")
        if st in ("parked", "paused") and t.get("report"):
            return P("sc-report")
        return P("sc-investigating")
    if led.get("merged") or (src == "run-step" and st == "done" and re.search(r"(?<!not )\bmerged\b", det, re.I)):
        return P({"nm": "nm-merged", "dp": "dp-merged", "lo": "lo-landed"}[L])
    if src == "run-step":
        if st == "parked":
            return P("nm-gate", "firstmate")
        if st == "working":
            return P("nm-validating")
        if st == "done":
            return P("nm-mergecall" if registered else "nm-prready")
        if st in ("blocked", "failed"):
            return P("nm-validating", "firstmate")
    if st == "done":
        if L == "lo":
            return P("lo-landcall" if t.get("hold_captain") else "lo-ready")
        if L == "dp":
            return P("dp-mergecall" if registered else "dp-pr")
        return P("nm-building", "firstmate")
    if st in ("blocked", "failed"):
        return P(L + "-building", "firstmate")
    if open_:
        return P(L + "-building", "captain" if t.get("hold_captain") else "firstmate")
    return P(L + "-building")


def who_next(t, p):
    s = STATION[p["stage"]]
    if t.get("stood_down"):
        return "captain", "Captain reads the findings and answers the open questions, then says it is done; firstmate closes the task"
    if p.get("review") == "revising":
        return "worker", REVIEW_NEXT["revising"]
    if p.get("review"):
        rv = t["reviews"][0]
        return rv["who"], REVIEW_NEXT[p["review"]]
    key = ((t.get("open_decisions") or [{}])[0] or {}).get("key")
    if p.get("wait") == "captain" and s["who"] != "captain":
        return "captain", "Captain answers the open call" + (f" ({key})" if key else "")
    if p.get("wait") == "firstmate" and s["who"] != "firstmate":
        st = (t.get("current") or {}).get("state")
        if st == "failed":
            return "firstmate", "Firstmate reads what failed and decides whether to relaunch or ask the captain"
        if st == "blocked":
            return "firstmate", "Firstmate helps with the blocker, then the worker resumes"
        if p["stage"] == "nm-building":
            return "firstmate", "Firstmate starts validation on the handed-off branch"
        return "firstmate", "Firstmate answers the open decision" + (f" ({key})" if key else "") + ", escalating only if it is the captain's"
    if s["who"] == "captain" and t.get("yolo") == "on":
        return "firstmate", "Yolo is on: firstmate " + ("lands" if t["line"] == "lo" else "merges") + " it itself"
    return s["who"], s["next"]


def attention_column(p, who):
    if p.get("wait") == "captain" or (p.get("review") and who == "captain"):
        return "needs"
    if p["stage"] in REVIEW_STAGES:
        return "review"
    if p["stage"] in MERGE_STAGES:
        return "merge"
    if p["stage"] in DONE_STAGES:
        return "done"
    return "working"


def track(stage):
    """Stations of the task's line with passed / now / ahead."""
    cur = STATION[stage]
    lst = line_stations(cur["line"])
    idx = next(i for i, s in enumerate(lst) if s["id"] == stage)
    return [dict(id=s["id"], name=s["name"], who=s["who"], at="passed" if i < idx else "now" if i == idx else "ahead")
            for i, s in enumerate(lst)]


# ---------- declared vs derived ----------

def declared_derived(t, now):
    lines = t.get("parsed") or []
    last = lines[-1] if lines else None
    declared = None
    if last:
        t_last = last["at"] or t.get("status_mtime")
        declared = dict(state=last["state"], key=last["key"], text=last["text"], at=t_last,
                        age=(now - t_last) if t_last else None, evidence="exact" if last["at"] else "bound")
    act = t.get("activity") or {}
    last_tool = iso_epoch((act.get("last") or [{}])[-1].get("ts")) if act.get("last") else None
    busy = t.get("busy") or {}
    open_call = None
    if act.get("open_call") and busy.get("state") == "busy":
        o = now - (iso_epoch(act["open_call"].get("ts")) or now)
        if o > 45:
            open_call = dict(tool=act["open_call"].get("tool"), age=o)
    rv = (t.get("reviews") or [None])[0]
    derived = dict(
        busy=busy.get("state"), busy_since=busy.get("ts"), busy_event=busy.get("event"),
        last_tool=last_tool, last_tool_name=((act.get("last") or [{}])[-1] or {}).get("tool") if act.get("last") else None,
        last_file_change=t.get("worktree_write"), open_call=open_call,
        review_poll=(rv or {}).get("poll_age") if rv else None, review_poll_open=bool(rv and rv.get("poll_pid")) if rv else None,
        claude_status=(t.get("claude") or {}).get("status"),
        subagents_running=sum(1 for x in t.get("subagents") or [] if not x.get("finished")),
    )
    drift = None
    quiet = (now - last_tool) if last_tool else None
    if declared and declared["state"] == "working" and busy.get("state") != "busy" and quiet is not None and quiet > 1200:
        drift = "says working but idle for %dm" % (quiet // 60)
    if rv and rv["state"] == "stalled":
        drift = "got review feedback but went idle"
    cs = derived["claude_status"]
    if busy.get("state") == "idle" and cs == "busy" and not (rv and rv.get("poll_pid")):
        drift = drift or "firstmate's hook reads idle but Claude reports busy"
    return declared, derived, drift


# ---------- timeline ----------

def mark_backfill(ledger):
    """Flag status captures that share one second with 2+ others across the ledger: lines swept in when it was
    turned on, so their ts is capture time, not emission time."""
    by_ts = {}
    for e in ledger:
        if e.get("event") == "task.status":
            by_ts[e.get("ts")] = by_ts.get(e.get("ts"), 0) + 1
    return [dict(e, backfill=e.get("event") == "task.status" and by_ts.get(e.get("ts"), 0) >= 3) for e in ledger]


def ledger_status_index(events):
    idx = {}
    for e in events:
        if e.get("event") == "task.status":
            idx.setdefault((e.get("state"), norm_text(e.get("text"))), []).append(dict(ts=e.get("ts"), backfill=e.get("backfill", False)))
    return idx


def timeline(t, events, deliveries, now):
    out = []
    b = t.get("backlog") or {}

    def add(at, who, text, evidence, source, quote=None, order=None, show=None):
        out.append(dict(t=at, who=who, text=text, quote=quote, evidence=evidence, source=source, order=order, show=show))

    if b.get("since"):
        add(iso_epoch(b["since"] + "T12:00:00+00:00"), "firstmate", "Filed in the backlog", "day", "backlog", show=b["since"])
    disp = next((e for e in events if e.get("event") == "task.dispatched"), None)
    desc = "Dispatched as a %s (%s%s)%s" % (t.get("kind"), t.get("harness") or "?", (", effort " + t["effort"]) if t.get("effort") else "",
                                            (" in window " + t["window"]) if t.get("window") else "")
    if disp:
        add(disp.get("ts"), "firstmate", desc, "exact", "ledger task.dispatched")
    elif t.get("spawned"):
        add(t["spawned"], "firstmate", desc, "token", "meta spawn_gen")
    subs = t.get("subagents") or []
    if subs:
        top = [x for x in subs if (x.get("depth") or 1) == 1]
        nested = [x for x in subs if (x.get("depth") or 1) > 1]
        starts = [iso_epoch(x.get("first")) for x in top if iso_epoch(x.get("first"))]
        running = sum(1 for x in subs if not x.get("finished"))
        types = sorted({x.get("type") or "?" for x in top})
        add(min(starts) if starts else None, "worker",
            "Launched %d %s subagent%s%s; %s" % (len(top), "/".join(types), "" if len(top) == 1 else "s",
                                                 (", which launched %d more" % len(nested)) if nested else "",
                                                 "%d still running" % running if running else "all finished"),
            "token", "Claude session subagents/*.meta.json")
    if b.get("hold_set"):
        add(iso_epoch(b["hold_set"]), "firstmate", "Held for the captain's call", "exact", "backlog hold")
    for m in t.get("steers") or []:
        q = (m.get("text") or "")
        add(iso_epoch(m.get("at")), "firstmate", "Firstmate steered: ", "exact", "inbox " + m.get("file", ""),
            quote=q[:160] + ("…" if len(q) > 160 else ""))
    lidx = ledger_status_index(events)
    parsed = t.get("parsed") or []
    for i, p in enumerate(parsed):
        last = i == len(parsed) - 1
        hit = (lidx.get((p["state"], norm_text(p["text"]))) or [None])[0]
        if p["at"]:
            at, evd, src = p["at"], "exact", "status [at=]"
        elif hit and not hit["backfill"]:
            at, evd, src = hit["ts"], "exact", "ledger task.status"
        elif last:
            at, evd, src = t.get("status_mtime"), "bound", "status file time"
        elif hit:
            at, evd, src = None, "none", "ledger captured it late, at enable time"
        else:
            at, evd, src = None, "none", "status log"
        q = p["text"]
        add(at, "worker", "Reported %s%s: " % (p["state"] or "?", (" (" + p["key"] + ")") if p["key"] else ""), evd, src,
            quote=q[:170] + ("…" if len(q) > 170 else ""), order=i)
    for e in events:
        ev = e.get("event")
        if ev == "task.pr_ready":
            add(e.get("ts"), "firstmate", "PR recorded ready: " + (e.get("pr") or ""), "exact", "ledger task.pr_ready")
        elif ev == "task.merged":
            add(e.get("ts"), "firstmate", "Landed on local main" if e.get("via") == "local" else "Merged " + (e.get("pr") or ""), "exact", "ledger task.merged")
        elif ev == "task.cleaned_up":
            add(e.get("ts"), "firstmate", "Cleaned up", "exact", "ledger task.cleaned_up")
    busy = t.get("busy") or {}
    if busy.get("ts") and busy.get("state") == "idle":
        add(busy["ts"], "worker", "Turn ended; worker idle since", "exact", "busy-state")
    win = t.get("window")
    dels = [d for d in deliveries if d.get("t") and win and win in (d.get("reason") or "")]
    if dels:
        add(dels[0]["t"], "watch", "Watcher re-surfaced this task %d time%s, last at %s" % (
            len(dels), "" if len(dels) == 1 else "s", dt.datetime.fromtimestamp(dels[-1]["t"]).strftime("%b %d %H:%M")), "exact", "watch-deliveries")
    for rv in t.get("reviews") or []:
        if rv.get("artifact_mtime"):
            add(rv["artifact_mtime"], "worker", "Review page %s last written" % rv["page"], "bound", "page file time")
    known = sorted([e for e in out if e["t"] is not None], key=lambda e: e["t"])
    # status lines with no time go just before the next status line that has one
    for u in [e for e in out if e["t"] is None]:
        idx = next((i for i, k in enumerate(known) if k["order"] is not None and k["order"] > u["order"]), len(known))
        known.insert(idx, u)
    return known


def decision_since(parsed, events):
    """When each open decision key was raised: [at=] stamp, else a live ledger capture; backfilled captures don't count."""
    lidx = ledger_status_index(events)
    out = {}
    for p in parsed:
        if p["state"] != "needs-decision":
            continue
        key = p["key"]
        hit = (lidx.get((p["state"], norm_text(p["text"]))) or [None])[0]
        if p["at"]:
            out[key] = (p["at"], "exact")
        elif hit and not hit["backfill"]:
            out[key] = (hit["ts"], "exact")
    return out


# ---------- firstmate's loop (report section 4.2) ----------

def triage_bucket(msg):
    if msg.startswith("absorbed heartbeat"):
        return "heartbeat"
    if msg.startswith("absorbed stale (paused"):
        return "paused recheck"
    if msg.startswith("absorbed"):
        return msg.split("(")[0].replace("absorbed ", "").strip() or "other"
    return "other"


def loop_view(raw, procs, now, fm_session_start):
    lf = raw.get("loop") or {}
    lock_pid = lf.get("lock_pid") or 0
    owner = lf.get("watch_owner") or {}
    wpid = int(owner.get("pid") or 0)
    w_alive = procs.alive(wpid)
    w_ident = procs.identity_ok(wpid, owner.get("pid_identity", ""))
    beat = lf.get("beat_mtime")
    beat_age = (now - beat) if beat else None
    fresh_limit = max(300, WATCH_POLL + 60)
    rows = lf.get("queue_rows") or []
    marker = lf.get("watcher_down") or ""
    autoarm = lf.get("autoarm") or {}
    streak = int(lf.get("heartbeat_streak") or 0) if str(lf.get("heartbeat_streak") or "0").isdigit() else 0
    interval = min(600 * 2 ** min(streak, 12), 7200)
    hb_last = lf.get("heartbeat_mtime")
    ready = raw.get("ready") or {}
    ev = []
    if not w_alive:
        phase = "rearm"
        ev.append("no live watcher pid %s; the turn end must re-arm it" % (wpid or "-"))
    elif rows and re.match(r"^(pending|announced):handling", marker):
        phase = "handle"
        ev.append("%d queued row(s) presented; acknowledgement owed (marker %s)" % (len(rows), marker.split(":")[0]))
    elif rows:
        phase = "rewake"
        ev.append("%d wake row(s) queued for firstmate" % len(rows))
    else:
        phase = "watch"
        ev.append("watcher pid %d alive%s" % (wpid, ", identity matches its lock" if w_ident else ", identity NOT confirmed"))
        ev.append("wake queue empty" + (", marker " + marker.split(":")[0] if marker else ""))
    if beat_age is not None:
        ev.append("beacon %ds old (fresh below %ds)" % (beat_age, fresh_limit))
    if autoarm.get("outcome"):
        ev.append("Stop-hook auto-arm: " + autoarm["outcome"])
    absorbed = {}
    for t, msg in lf.get("triage") or []:
        if t >= now - 3600:
            k = triage_bucket(msg)
            absorbed[k] = absorbed.get(k, 0) + 1
    events = []
    for c in lf.get("cycles") or []:
        events.append(dict(t=c.get("end"), kind="cycle-exit", detail="watcher %s exited: %s" % (c.get("watcher"), c.get("reason")), evidence="exact"))
    for d in lf.get("deliveries") or []:
        if d.get("t"):
            events.append(dict(t=d["t"], kind="delivery", detail="woke firstmate: " + (d.get("reason") or "")[:160], evidence="exact"))
    for t, msg in lf.get("triage") or []:
        if msg.startswith("absorbed heartbeat"):
            events.append(dict(t=t, kind="heartbeat", detail="heartbeat absorbed", evidence="exact"))
    acts = (raw.get("firstmate") or {}).get("actions") or []
    for a in acts:
        if a.get("scripts"):
            events.append(dict(t=iso_epoch(a.get("ts")), kind="firstmate", detail="ran " + ", ".join(a["scripts"]), evidence="token"))
    events = sorted([e for e in events if e["t"]], key=lambda e: e["t"])[-40:]
    deliveries_session = [d for d in lf.get("deliveries") or [] if d.get("t") and d["t"] >= (fm_session_start or 0)]
    last_act = iso_epoch(acts[-1].get("ts")) if acts else None
    healthy = w_alive and beat_age is not None and beat_age < fresh_limit
    return dict(
        phase=phase, phase_name=next(s["name"] for s in LOOP_STEPS if s["id"] == phase), healthy=healthy,
        phase_evidence=ev, steps=LOOP_STEPS,
        lock=dict(pid=lock_pid, alive=procs.alive(lock_pid), since=lstart_epoch((procs.by_pid.get(lock_pid) or {}).get("lstart")),
                  ready=ready.get("lock")),
        watcher=dict(pid=wpid, alive=w_alive, identity_ok=w_ident, started=lstart_epoch(owner.get("pid_identity")),
                     arm_pid=(procs.by_pid.get(wpid) or {}).get("ppid"), consumer=ready.get("wake_consumer")),
        supervision_host=lf.get("supervision_host") or [],
        beacon_age_s=beat_age, beacon_fresh_limit_s=fresh_limit,
        queue=dict(pending=len(rows), seq=lf.get("queue_seq"), marker=marker),
        heartbeat=dict(streak=streak, interval_s=interval, last=hb_last, next=(hb_last + interval) if hb_last else None),
        autoarm=autoarm, absorbed_last_hour=absorbed, wakes_this_session=len(deliveries_session),
        firstmate_session_start=fm_session_start, last_acted=last_act, events=events,
        posture=(ready.get("posture") or {}).get("state"),
    )


# ---------- captain's call ----------

LAVISH_URL = re.compile(r"(https?://127\.0\.0\.1:\d+/session/[0-9a-f]+)")


def lavish_url(text):
    m = LAVISH_URL.search(text or "")
    return m.group(1) if m else None


def completion_of(r):
    comp = r.get("completion") or {}
    if comp.get("verb"):
        return comp
    m = re.search(r"\(([a-z][a-z ]*?)\b(?: by [^()]*?)?\s*(\d{4}-\d\d-\d\d)?\)\s*$", r.get("raw") or "")
    if not m:
        return comp
    verb = "closed" if m.group(1).startswith("closed") else m.group(1)
    return dict(verb=verb, date=m.group(2))


def captains_call(tasks, backlog, now):
    """Only what waits on the captain: calls oldest first, then failures, then finished work awaiting a merge call."""
    calls, fails, prs = [], [], []
    live_ids = {t["id"] for t in tasks}
    covered = set()
    by_id = {t["id"]: t for t in tasks}
    for t in tasks:
        for d in t.get("open_decisions") or []:
            key = d.get("key") or t["id"]
            summary = d.get("summary") or ""
            rv = next((r for r in t.get("reviews") or [] if r["state"] != "ended"), None)
            link = lavish_url(summary) or (rv or {}).get("url")
            since, sev = (t.get("decision_since") or {}).get(key, (None, None))
            if since is None and (t.get("backlog") or {}).get("hold_set"):
                since, sev = iso_epoch(t["backlog"]["hold_set"]), "exact"
            if since is None:
                since, sev = t.get("status_mtime"), "bound"
            calls.append(dict(id="decision:%s:%s" % (t["id"], key), kind="review" if (rv or lavish_url(summary)) else "decision",
                              task=t["id"], project=t["project"], title=(t.get("backlog") or {}).get("title") or t["id"],
                              question=summary, since=since, since_evidence=sev, link=link, stage=t["stage"],
                              stage_name=STATION[t["stage"]]["name"], review=rv,
                              then="The answer returns through the worker's open review poll; the worker revises or finishes; firstmate relays and cleans up" if rv
                              else "Firstmate relays the answer to the worker, which resumes"))
            covered.add(t["id"])
    for r in backlog:
        if r.get("hold_kind") != "captain" or r.get("hold_bucket") != "live" or r.get("state") == "done" or r.get("id") in covered:
            continue
        rid = r["id"]
        t = by_id.get(rid)
        queued = r.get("state") == "queued" and rid not in live_ids
        calls.append(dict(id="hold:%s:%s" % (rid, r.get("hold_set") or ""), kind="deferred" if queued else "decision", task=rid,
                          project=r.get("repo") or (t or {}).get("project"), title=r.get("title") or rid,
                          question=r.get("hold_reason") or "", since=iso_epoch(r.get("hold_set")), since_evidence="exact" if r.get("hold_set") else "day",
                          link=lavish_url(r.get("hold_reason")),
                          stage=t["stage"] if t else None, stage_name=STATION[t["stage"]]["name"] if t else "Queued, held",
                          review=None, then="On the word, firstmate dispatches it" if queued else "Firstmate records the answer and releases the hold"))
    for t in tasks:
        if (t.get("current") or {}).get("state") == "failed":
            fails.append(dict(id="failed:%s" % t["id"], kind="blocker", task=t["id"], project=t["project"],
                              title=(t.get("backlog") or {}).get("title") or t["id"],
                              question=((t.get("declared") or {}).get("text") or "worker reported failed"),
                              since=(t.get("declared") or {}).get("at"), since_evidence=(t.get("declared") or {}).get("evidence"),
                              link=None, stage=t["stage"], stage_name=STATION[t["stage"]]["name"], review=None,
                              then="Firstmate reports what failed and asks how to proceed"))
        elif t["stage"] in MERGE_STAGES and t["who"] == "captain" and (t.get("backlog") or {}).get("hold_bucket") in (None, "live"):
            pr = t.get("pr")
            prs.append(dict(id="pr:%s:%s" % (t["id"], t["stage"]), kind="pr", task=t["id"], project=t["project"],
                            title=(t.get("backlog") or {}).get("title") or t["id"],
                            question=("Merge %s?" % pr) if pr else ("Land branch %s on local main?" % (t.get("branch") or "?") if t["line"] == "lo" else "Approve the merge?"),
                            since=(t.get("declared") or {}).get("at"), since_evidence=(t.get("declared") or {}).get("evidence"),
                            link=pr, stage=t["stage"], stage_name=STATION[t["stage"]]["name"], review=None,
                            then="Firstmate " + ("lands it with a fast-forward" if t["line"] == "lo" else "merges it") + ", then cleans up"))
    for group in (calls, prs):
        group.sort(key=lambda c: c["since"] or now, reverse=True)
    merged = []
    for p in prs:
        c = next((c for c in calls if c["task"] == p["task"]), None)
        if not c:
            merged.append(p)
            continue
        c["link"] = p["link"] or c["link"]
        c["question"] = c["question"] or p["question"]
        c["since"] = min([x for x in (c["since"], p["since"]) if x is not None], default=None)
    return calls + fails + merged


# ---------- assembling ----------

def mode_text(reg):
    if reg == "no-mistakes-prod-only":
        return "no-mistakes for product-facing work, direct-PR for internal tooling"
    if reg == "local-only":
        return "local-only: no remote; work lands on local main"
    if reg:
        return reg
    return "not in the project registry; shared changes go through no-mistakes"


def build(raw):
    now = int(raw.get("now") or 0)
    home = raw.get("home") or ""
    snap = raw.get("snapshot") or {}
    registry = raw.get("projects") or {}
    procs = Procs(raw.get("ps"))
    ledger = mark_backfill(raw.get("ledger") or [])
    lavish = raw.get("lavish") or []
    tfiles = raw.get("task_files") or {}
    backlog = [r for r in ((snap.get("backlog") or {}).get("records") or []) if r.get("id")]
    deliveries = (raw.get("loop") or {}).get("deliveries") or []
    windows = []
    for w in raw.get("windows") or []:
        windows.append(dict(w, procs=procs.tree(w.get("pane_pid"))))
    win_by_target = {w["target"]: w for w in windows}

    reports = raw.get("reports") or {}
    close_reqs = close.requests_by_task(raw.get("close_receipts"))
    snap_ids = {st["id"] for st in snap.get("tasks") or []}
    # a research task stays on the board until the captain closes it, though its worker, window and meta are gone
    stood_down = [dict(id=r["id"], kind="scout", backlog=r) for r in backlog
                  if r.get("kind") == "scout" and r.get("state") != "done" and r["id"] not in snap_ids and r["id"] in reports]
    tasks = []
    for st in (snap.get("tasks") or []) + stood_down:
        tid = st["id"]
        f = tfiles.get(tid) or {}
        meta = f.get("meta") or {}
        project = os.path.basename(st.get("project") or meta.get("project") or "") or ((st.get("backlog") or {}).get("repo")) or "other"
        parsed = [parse_status(l) for l in f.get("status_lines") or [] if l.strip()]
        busy = f.get("busy") or {}
        spawned = gen_epoch(meta.get("spawn_gen"))
        events = [e for e in ledger if e.get("task") == tid]
        merged = next((e for e in events if e.get("event") == "task.merged"), None)
        worktree = (st.get("paths") or {}).get("worktree", {}).get("path") or meta.get("worktree") or ""
        t = dict(
            id=tid, kind=st.get("kind") or meta.get("kind"), mode=st.get("mode") or meta.get("mode") or None,
            yolo=st.get("yolo") or meta.get("yolo") or None, harness=st.get("harness") or meta.get("harness"),
            backend=st.get("backend"), project=project, window=meta.get("window"), effort=meta.get("effort"),
            branch=meta.get("branch"), worktree=worktree, spawned=spawned, current=st.get("current_state") or {},
            open_decisions=(st.get("hints") or {}).get("open_decisions") or [],
            report=((st.get("paths") or {}).get("report") or {}).get("present", False) or tid in reports,
            stood_down=tid in {x["id"] for x in stood_down},
            status_lines=f.get("status_lines") or [], parsed=parsed, status_mtime=f.get("status_mtime"),
            busy=busy, steers=f.get("steers") or [], subagents=f.get("subagents") or [], activity=f.get("activity"),
            claude=f.get("claude") or {}, worktree_write=f.get("worktree_write"), backlog=st.get("backlog") or {},
            pr=meta.get("pr") or next((e.get("pr") for e in events if e.get("event") == "task.pr_ready"), None),
            pr_poll=bool(f.get("pr_poll")), hold_captain=(st.get("backlog") or {}).get("hold_kind") == "captain",
            ledger=dict(pr_ready=any(e.get("event") == "task.pr_ready" for e in events), merged=(merged or {}).get("via")),
        )
        t["line"] = line_for(t["kind"], t["mode"], registry.get(project))
        bl = t["backlog"]
        t["close_request"] = close_reqs.get(tid)
        t["can_close"] = bool(bl.get("state")) and bl.get("state") != "done"
        t["findings"], t["report_page"], t["report_ready"] = None, None, False
        t["open_questions"] = dict(linked=linked_questions(tid, backlog), report=None) if t["kind"] == "scout" and tid in reports else None
        t["reviews"] = reviews_for(tid, worktree, spawned, busy.get("state") == "busy", parsed, lavish, procs, home,
                                 [("status log", "\n".join(f.get("status_lines") or [])),
                                  ("backlog hold reason", (st.get("backlog") or {}).get("hold_reason")),
                                  ("report", reports.get(tid))])
        t["review_ready"] = t["kind"] == "scout" and scout_reported(parsed, t["report"])
        t["revising"] = t["kind"] == "scout" and scout_revising(parsed, t["review_ready"], busy.get("state") == "busy" or pane_working(t["current"]), t["steers"])
        if t["revising"]:
            for rv in t["reviews"]:
                if rv["state"] in ("waiting", "revision-ready"):
                    rv.update(state="revising", who="worker", label=REVIEW_LABEL["revising"])
        p = place(t)
        who, nxt = who_next(t, p)
        t.update(stage=p["stage"], stage_name=STATION[p["stage"]]["name"], wait=p["wait"], review_state=p["review"], who=who, next=nxt)
        t["column"] = attention_column(p, who)
        if t["kind"] == "scout" and tid in reports and (p["stage"] not in DRAFTING_STAGES or t["review_ready"]):
            t["findings"], t["report_page"], t["report_ready"] = report_findings(reports[tid]), "report.html?id=" + tid, True
            t["open_questions"]["report"] = report_questions(reports[tid])
        t["track"] = track(p["stage"])
        t["declared"], t["derived"], t["drift"] = declared_derived(t, now)
        t["timeline"] = timeline(t, events, deliveries, now)
        t["decision_since"] = decision_since(parsed, events)
        w = win_by_target.get(t["window"])
        t["window_info"] = dict(target=w["target"], pane_pid=w["pane_pid"], cmd=w.get("cmd")) if w else None
        t["processes"] = w["procs"] if w else []
        t.pop("parsed", None)
        tasks.append(t)
    live_ids = {t["id"] for t in tasks}

    queued, landed = [], []
    for r in backlog:
        if r["id"] in live_ids:
            continue
        repo = r.get("repo") or "other"
        if r.get("state") == "queued" and r.get("kind") in ("ship", "scout"):
            L = line_for(r.get("kind"), None, registry.get(repo))
            queued.append(dict(id=r["id"], title=r.get("title"), kind=r.get("kind"), project=repo, since=r.get("since"),
                               stage=L + "-queued", held=r.get("hold_kind") == "captain", hold_bucket=r.get("hold_bucket"),
                               predicted=r.get("kind") == "ship", blocked_by=r.get("unresolved_blocker_ids") or []))
        elif r.get("state") == "done":
            L = line_for(r.get("kind"), None, registry.get(repo))
            note = None
            if r.get("kind") == "ship" and r.get("pr_url") and L == "nm":
                L, note = "dp", "Delivery mode is not recorded after cleanup; placed on direct-PR from the PR link alone"
            elif r.get("kind") not in ("ship", "scout"):
                L = "sc" if r.get("report_path") else L
            comp = completion_of(r)
            landed.append(dict(id=r["id"], title=r.get("title"), kind=r.get("kind"), project=repo, stage=L + "-cleaned",
                               when=comp.get("date") or r.get("done") or r.get("merged"), verb=comp.get("verb") or "done",
                               pr_url=r.get("pr_url"), report_path=r.get("report_path"), note=note,
                               summary=(raw.get("summaries") or {}).get(r["id"]) or task_summary([e for e in ledger if e.get("task") == r["id"]], r)))

    calls = captains_call(tasks, backlog, now)
    aged = [dict(id=r["id"], title=r.get("title"), project=r.get("repo"), bucket=r.get("hold_bucket"), age_days=r.get("hold_age_days"),
                 reason=r.get("hold_reason")) for r in backlog
            if r.get("hold_kind") == "captain" and r.get("hold_bucket") not in (None, "live") and r.get("state") != "done"]

    fm = raw.get("firstmate") or {}
    loop = loop_view(raw, procs, now, fm.get("session_start"))

    fleet_sids = {(t.get("claude") or {}).get("session") for t in tasks} - {None}
    lock_pid = loop["lock"]["pid"]
    outside = [dict(a, started=int((a.get("startedAt") or 0) / 1000)) for a in raw.get("agents") or []
               if a.get("sessionId") not in fleet_sids and a.get("pid") != lock_pid and a.get("sessionId") != fm.get("session_id")
               and "bg-spare" not in (procs.by_pid.get(a.get("pid")) or {}).get("cmd", "")]
    order = {"blocked": 0, "failed": 1}
    outside.sort(key=lambda a: (order.get(a.get("state"), 2), -(a.get("started") or 0)))

    machine = []
    if lock_pid:
        machine.append(dict(where="terminal", what="firstmate itself", pid=lock_pid, alive=loop["lock"]["alive"],
                            detail="holds the session lock" + (" · Claude session " + fm["session_id"][:8] if fm.get("session_id") else "")))
    if loop["watcher"]["pid"]:
        machine.append(dict(where="background", what="watcher (fm-watch.sh)", pid=loop["watcher"]["pid"], alive=loop["watcher"]["alive"],
                            detail="arm pid %s" % (loop["watcher"]["arm_pid"] or "-")))
    for h in loop["supervision_host"]:
        machine.append(dict(where="background", what="supervision " + h.get("role", "?"), pid=h.get("pid"), alive=procs.alive(h.get("pid")), detail=h.get("cmd", "")))
    for p in procs.by_pid.values():
        c = p["cmd"]
        if "lavish-axi" in c and " server" in c:
            machine.append(dict(where="background", what="Lavish review server", pid=p["pid"], alive=True, detail="up " + p["etime"]))
        elif "no-mistakes daemon run" in c:
            machine.append(dict(where="background", what="no-mistakes daemon (shared; never touched from here)", pid=p["pid"], alive=True, detail="up " + p["etime"]))
    task_windows = {t["window"] for t in tasks}
    stray = [dict(target=w["target"], cmd=w.get("cmd"), procs=w["procs"], activity=w.get("activity")) for w in windows if w["target"] not in task_windows]

    pf = portfolio.projects(raw.get("store"), now)
    origins = raw.get("origins") or {}
    rows = {r["id"]: r for r in backlog}
    explicit = raw.get("portfolios") or {}

    def item(tid, repo, branch=None):
        r = rows.get(tid) or {}
        return dict(id=tid, repo=repo, title=r.get("title"), body=" ".join(r.get("body_lines") or []) or r.get("body_excerpt"), branch=branch)

    titles_by_slug = {p["slug"] for p in pf}
    match = {}
    for r in backlog:
        match[r["id"]] = portfolio.assign(item(r["id"], r.get("repo") or "other"), pf, origins, explicit.get(r["id"]))
    for t in tasks:
        match[t["id"]] = portfolio.assign(item(t["id"], t["project"], t.get("branch")), pf, origins, explicit.get(t["id"]))
    for r in backlog:  # one hop: a decision follows its origin task's project over its own repo/jira/keyword match
        if explicit.get(r["id"]):
            continue
        oid = next((m.group(1) for m in (ORIGIN_TASK_RE.match(l.strip()) for l in r.get("body_lines") or []) if m), None)
        om = match.get(oid) if oid and oid != r["id"] else None
        if not om and oid and oid != r["id"] and explicit.get(oid) in titles_by_slug:  # closed origin task: only its data/<id>/portfolio remains
            om = dict(project=explicit[oid], evidence=[])
        if om and om["project"]:
            match[r["id"]] = dict(project=om["project"], evidence=["origin %s -> %s" % (oid, "data/%s/portfolio" % oid if explicit.get(oid) else om["evidence"][0])],
                                  tie=None, origin=match[r["id"]]["origin"])
    nomatch = dict(project=None, evidence=[], tie=None, origin=None)
    for group in (tasks, queued, landed, aged, calls):
        for x in group:
            m = match.get(x.get("task") or x["id"]) or nomatch
            x["portfolio"], x["match"] = m["project"], m
    titles = {p["slug"]: p["title"] for p in pf}
    for group in (tasks, queued, landed, aged, calls):
        for x in group:
            x["portfolio_title"] = titles.get(x["portfolio"])

    def pending(pcalls, pa):
        out = []
        for c in pcalls:
            out.append(dict(id=c["id"], title=c["title"], question=c["question"], since=c["since"], link=c["link"], parked=False))
        out += [dict(id=r["id"], title=r["title"], question=r["reason"] or "", since=now - r["age_days"] * 86400 if r["age_days"] is not None else None,
                     link=lavish_url(r["reason"]), parked=True) for r in pa]
        return out

    def frame(key, kind, slug, store):
        mine = lambda xs: [x for x in xs if x["portfolio"] == slug]  # noqa: E731
        live, pcalls, q, d, pa = mine(tasks), mine(calls), mine(queued), mine(landed), mine(aged)
        repos = sorted({x["project"] for x in live + pcalls + q + d + pa if x.get("project")})
        return dict(key=key, kind=kind, name=slug or "none", title=(store or {}).get("title") or "Not in a portfolio project", store=store,
                    repos=[dict(name=r, mode=registry.get(r), mode_text=mode_text(registry.get(r)), origin=portfolio.origin_repo(origins.get(r)))
                           for r in repos],
                    live=[x["id"] for x in live], calls=[x["id"] for x in pcalls], queued=[x["id"] for x in q], landed=[x["id"] for x in d],
                    aged=[x["id"] for x in pa], pending=pending(pcalls, pa))

    projects = [frame("p-pf-" + p["slug"], "portfolio", p["slug"], p) for p in pf]
    projects.append(frame("p-none", "unassigned", None, None))
    store = raw.get("store")
    store_src = next((r for r in raw.get("sources") or [] if r["name"].startswith("second-brain store")), None)
    store_info = dict(path=raw.get("store_path"), read=bool(store), error=(store_src or {}).get("error"),
                      as_of=portfolio.parse_root(store.get("root"))["as_of"] if store else None,
                      projects=[dict(slug=p["slug"], header=p["header_read"], log=p["log_read"], entries=p["log_count"]) for p in pf])

    return dict(
        schema=SCHEMA, generated=dt.datetime.fromtimestamp(now, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), now=now, home=home,
        sources=raw.get("sources") or [], ledger=dict(enabled=bool(raw.get("ledger_enabled")), present=raw.get("ledger") is not None, events=len(ledger)),
        captains_call=calls, aged_calls=aged, loop=loop, lines=LINES,
        tasks=tasks, queued=queued, landed=landed, windows=windows, stray_windows=stray,
        outside=outside, outside_error=raw.get("agents_error"), machine=machine, projects=projects, store=store_info,
    )
