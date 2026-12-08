"""Gather a raw bundle from a firstmate home, strictly read-only.

Every source is read with a timeout and reported in sources[] as ok or with its error;
a failed source becomes an explicit unknown, never a guess. Writes go only to this repo's cache/.
"""
import concurrent.futures as cf
import datetime as dt
import glob
import json
import os
import re
import subprocess
import threading
import time

from . import close, model, portfolio

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.path.join(REPO, "cache")
SKIP_DIRS = {".git", "node_modules", ".venv", "__pycache__", ".gradle", "build", "dist", "target", ".lavish"}


class Sources:
    def __init__(self):
        self.rows = []
        self.lock = threading.Lock()

    def run(self, name, fn, default=None):
        try:
            v = fn()
            with self.lock:
                self.rows.append(dict(name=name, ok=True, error=None))
            return v
        except Exception as e:  # each source fails alone
            with self.lock:
                self.rows.append(dict(name=name, ok=False, error=("%s: %s" % (type(e).__name__, e))[:300]))
            return default


def read(p, default=""):
    try:
        with open(p, errors="replace") as fh:
            return fh.read()
    except OSError:
        return default


def read_tail(p, nbytes):
    with open(p, "rb") as fh:
        fh.seek(0, 2)
        size = fh.tell()
        fh.seek(max(0, size - nbytes))
        data = fh.read().decode("utf-8", "replace")
    return data.split("\n", 1)[1] if size > nbytes and "\n" in data else data


def mtime(p):
    try:
        return int(os.stat(p).st_mtime)
    except OSError:
        return None


def kv_line(s):
    out = {}
    for tok in re.split(r"[\t ]+", s.strip()):
        if "=" in tok:
            k, v = tok.split("=", 1)
            out[k] = v
    return out


def meta_file(p):
    d = {}
    for line in read(p).splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            d[k] = v
    return d


def sh(args, timeout, env=None, cwd=None):
    r = subprocess.run(args, capture_output=True, text=True, timeout=timeout, env=env, cwd=cwd, stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        raise RuntimeError("exit %d: %s" % (r.returncode, (r.stderr or r.stdout).strip()[:200]))
    return r.stdout


def claude_slug(path):
    return re.sub(r"[^A-Za-z0-9]", "-", path)


# ---------- incremental transcript reading (metadata only: tool names, ids, timestamps) ----------

_TRANSCRIPTS = {}
_TLOCK = threading.Lock()


def transcript_tools(path):
    """Return (first_ts, [(ts, tool, id, scripts)], result_ids), reading only bytes appended since last call."""
    with _TLOCK:
        st = _TRANSCRIPTS.get(path)
        size = os.path.getsize(path)
        if not st or size < st["off"]:
            st = dict(off=0, first=None, tools=[], results=set())
        if size > st["off"]:
            with open(path, "rb") as fh:
                fh.seek(st["off"])
                chunk = fh.read(size - st["off"])
            end = chunk.rfind(b"\n") + 1
            for raw in chunk[:end].splitlines():
                line = raw.decode("utf-8", "replace")
                if st["first"] is None and '"timestamp"' in line:
                    try:
                        st["first"] = json.loads(line).get("timestamp")
                    except ValueError:
                        pass
                if '"tool_use"' not in line and '"tool_result"' not in line:
                    continue
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                content = (d.get("message") or {}).get("content")
                if not isinstance(content, list):
                    continue
                for c in content:
                    if not isinstance(c, dict):
                        continue
                    if c.get("type") == "tool_result":
                        st["results"].add(c.get("tool_use_id"))
                    elif c.get("type") == "tool_use" and d.get("type") == "assistant":
                        cmd = (c.get("input") or {}).get("command", "") if isinstance(c.get("input"), dict) else ""
                        scripts = ["".join(x) for x in re.findall(r"bin/(fm-[a-z0-9-]+)\.sh( --ack-through| add| hold| answer| ready|)", cmd or "")][:3]
                        st["tools"].append((d.get("timestamp"), c.get("name"), c.get("id"), scripts))
            st["off"] += end
            _TRANSCRIPTS[path] = st
        return st["first"], st["tools"], st["results"]


def activity(path):
    first, tools, results = transcript_tools(path)
    counts = {}
    for _, n, _i, _s in tools:
        counts[n] = counts.get(n, 0) + 1
    open_call = next((dict(ts=t, tool=n) for t, n, i, _s in reversed(tools) if i not in results), None)
    return dict(session=os.path.basename(path)[:-6], first=first, tool_calls=len(tools), by_tool=counts,
                last=[dict(ts=t, tool=n) for t, n, _i, _s in tools[-5:]], last_write=mtime(path), open_call=open_call)


def last_timestamp(path):
    try:
        line = read_tail(path, 65536).strip().splitlines()[-1]
        return json.loads(line).get("timestamp")
    except (OSError, IndexError, ValueError):
        return None


def first_timestamp(path):
    try:
        with open(path, errors="replace") as fh:
            return json.loads(fh.readline()).get("timestamp")
    except (OSError, ValueError):
        return None


def session_files(worktree, spawned, sid):
    base = os.path.expanduser("~/.claude/projects/" + claude_slug(worktree))
    if sid and os.path.exists(f"{base}/{sid}.jsonl"):
        return base, [f"{base}/{sid}.jsonl"]
    files = sorted(glob.glob(f"{base}/*.jsonl"), key=lambda p: mtime(p) or 0)
    return base, [f for f in files if (mtime(f) or 0) >= (spawned or 0)][-1:]


def subagents(base, session_path):
    sid = os.path.basename(session_path)[:-6]
    parent_txt = None
    out = []
    for m in sorted(glob.glob(f"{base}/{sid}/subagents/*.meta.json")):
        try:
            md = json.loads(read(m) or "{}")
        except ValueError:
            continue
        aid = os.path.basename(m)[6:-10]
        j = m[:-10] + ".jsonl"
        if md.get("parentAgentId"):
            ptxt = read(f"{base}/{sid}/subagents/agent-{md['parentAgentId']}.jsonl")
        else:
            parent_txt = parent_txt if parent_txt is not None else read(session_path)
            ptxt = parent_txt
        tu = md.get("toolUseId") or ""
        finished = (f"<task-id>{aid}</task-id>" in ptxt and "<status>completed</status>" in ptxt) or bool(tu and f'"tool_use_id":"{tu}"' in ptxt)
        out.append(dict(id=aid, session=sid, type=md.get("agentType"), description=md.get("description"), parent=md.get("parentAgentId"),
                        depth=md.get("spawnDepth"), shape=md.get("requestShape"), fork=bool(md.get("isFork")),
                        first=first_timestamp(j), last=last_timestamp(j), last_write=mtime(j), finished=finished))
    return out


_NEWEST = {}


def newest_write(root, budget=1.5, maxdepth=4, ttl=30):
    if not root or not os.path.isdir(root):
        return None
    hit = _NEWEST.get(root)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    best, t0 = 0, time.time()
    base = root.rstrip("/").count("/")
    for d, dirs, files in os.walk(root):
        if time.time() - t0 > budget:
            break
        dirs[:] = [x for x in dirs if x not in SKIP_DIRS]
        if d.count("/") - base >= maxdepth:
            dirs[:] = []
        for f in files:
            try:
                best = max(best, os.lstat(os.path.join(d, f)).st_mtime)
            except OSError:
                pass
    v = int(best) if best else None
    _NEWEST[root] = (time.time(), v)
    return v


# ---------- sources ----------

def fleet_snapshot(fm_root, home):
    os.makedirs(CACHE, exist_ok=True)
    env = dict(os.environ, FM_HOME=home, FM_SNAPSHOT_CACHE_DIR=os.path.join(CACHE, "snapshot-cache"), FM_CREW_STATE_NO_FORGE="1")
    return json.loads(sh([os.path.join(fm_root, "bin", "fm-fleet-snapshot.sh"), "--json"], 30, env=env))


def inbox_ready(fm_root, home):
    return json.loads(sh([os.path.join(fm_root, "bin", "fm-inbox.sh"), "ready"], 15, env=dict(os.environ, FM_HOME=home)))


def ps_table():
    rows = []
    for line in sh(["ps", "-ax", "-o", "pid=,ppid=,lstart=,etime=,command="], 10).splitlines():
        m = re.match(r"\s*(\d+)\s+(\d+)\s+(\w+\s+\w+\s+\d+\s+[\d:]+\s+\d+)\s+(\S+)\s+(.*)", line)
        if m:
            rows.append(dict(pid=int(m.group(1)), ppid=int(m.group(2)), lstart=m.group(3), etime=m.group(4), cmd=m.group(5)))
    return rows


def tmux_windows():
    out = sh(["tmux", "list-windows", "-a", "-F", "#{session_name}\t#{window_index}\t#{window_name}\t#{pane_pid}\t#{pane_current_command}\t#{window_activity}"], 10)
    rows = []
    for line in out.splitlines():
        p = line.split("\t")
        if len(p) == 6:
            rows.append(dict(target=f"{p[0]}:{p[2]}", index=int(p[1]), name=p[2], pane_pid=int(p[3]), cmd=p[4], activity=int(p[5] or 0)))
    return rows


def claude_agents():
    return json.loads(sh(["claude", "agents", "--json", "--all"], 20))


LAVISH_ROW = re.compile(r'\s+(/\S+\.html),(\w+),"(http[^"]+)",(\d+)(?:,(\S+))?\s*$')


def lavish_sessions():
    out = sh(["lavish-axi"], 15)
    rows = []
    for line in out.splitlines():
        m = LAVISH_ROW.match(line)
        if m:
            rows.append(dict(file=m.group(1), status=m.group(2), url=m.group(3), pending=int(m.group(4)), listener=m.group(5), mtime=mtime(m.group(1))))
    return rows


def ledger(state):
    p = os.path.join(state, "fleet-ledger.jsonl")
    if not os.path.exists(p):
        return None
    out = []
    for line in read(p).splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def projects_registry(home):
    reg = {}
    for line in read(os.path.join(home, "data", "projects.md")).splitlines():
        m = re.match(r"- (\S+) \[([^\]]+)\]", line)
        if m:
            reg[m.group(1)] = m.group(2)
    return reg


def repo_origins(home, names):
    """firstmate repo -> origin URL of <home>/projects/<repo>, read with git config; None for local-only clones."""
    out = {}
    for n in sorted(names):
        d = os.path.join(home, "projects", n)
        if not os.path.isdir(d):
            out[n] = None
            continue
        r = subprocess.run(["git", "-C", d, "config", "--get", "remote.origin.url"], capture_output=True, text=True, timeout=5, stdin=subprocess.DEVNULL)
        out[n] = r.stdout.strip() or None
    return out


def store_files(store):
    """Root CLAUDE.md and each portfolio project's CLAUDE.md and log.md, as text; nothing else in the store is read."""
    root = os.path.join(store, "CLAUDE.md")
    if not os.path.isfile(root):
        raise FileNotFoundError("no second-brain store at %s (no CLAUDE.md)" % store)
    text = read(root)
    projects = {}
    for item in portfolio.parse_root(text)["portfolio"]:
        slug = item["slug"]
        d = os.path.join(store, "projects", slug)
        projects[slug] = dict(claude=read(d + "/CLAUDE.md", None), log=read(d + "/log.md", None))
    return dict(path=store, root=text, projects=projects)


def loop_files(state):
    lf = {}
    lf["lock_pid"] = int(read(f"{state}/.lock").strip() or 0) if read(f"{state}/.lock").strip().isdigit() else 0
    owner_dir = os.path.realpath(f"{state}/.watch.lock")
    lf["watch_owner"] = dict(pid=read(f"{owner_dir}/pid").strip(), pid_identity=read(f"{owner_dir}/pid-identity").strip())
    for k, f in (("beat_mtime", ".last-watcher-beat"), ("heartbeat_mtime", ".last-heartbeat"), ("check_mtime", ".last-check")):
        lf[k] = mtime(f"{state}/{f}")
    lf["heartbeat_streak"] = read(f"{state}/.heartbeat-streak").strip()
    lf["queue_rows"] = [line for line in read(f"{state}/.wake-queue").splitlines() if line.strip()]
    lf["queue_seq"] = read(f"{state}/.wake-queue.seq").strip()
    lf["watcher_down"] = read(f"{state}/.watcher-down").strip()
    aa = read(f"{state}/.claude-autoarm-epoch").splitlines()
    lf["autoarm"] = kv_line(aa[0]) if aa else {}
    hosts = []
    for line in read(f"{state}/.supervision-host").splitlines():
        p = line.split("\t")
        if len(p) >= 3 and p[1].isdigit():
            hosts.append(dict(role=p[0], pid=int(p[1]), cmd=" ".join(os.path.basename(x) for x in p[2].split()[5:])))
    lf["supervision_host"] = hosts
    cycles = []
    if os.path.exists(f"{state}/.watch-cycle-exits.log"):
        for line in read_tail(f"{state}/.watch-cycle-exits.log", 131072).splitlines():
            d = kv_line(line.split("\tlock_before")[0])
            try:
                cycles.append(dict(start=int(d["started_at"]), end=int(d["ended_at"]), reason=d.get("reason"), watcher=int(d.get("watcher_pid", 0))))
            except (KeyError, ValueError):
                pass
    lf["cycles"] = cycles[-200:]
    end_by_watcher = {c["watcher"]: c["end"] for c in cycles}
    dels = []
    if os.path.exists(f"{state}/.watch-deliveries.log"):
        for line in read_tail(f"{state}/.watch-deliveries.log", 131072).splitlines():
            p = line.split("\t")
            if len(p) >= 3 and p[0].strip().isdigit():
                dels.append(dict(watcher=int(p[0]), t=end_by_watcher.get(int(p[0])), reason=p[2][:300]))
    lf["deliveries"] = dels[-200:]
    triage = []
    if os.path.exists(f"{state}/.watch-triage.log"):
        for line in read_tail(f"{state}/.watch-triage.log", 524288).splitlines():
            m = re.match(r"\[([^\]]+)\] (.*)", line)
            if m:
                try:
                    triage.append([int(dt.datetime.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S%z").timestamp()), m.group(2)[:200]])
                except ValueError:
                    pass
    cutoff = time.time() - 6 * 3600
    lf["triage"] = [x for x in triage if x[0] >= cutoff]
    return lf


def claude_session(pid, agents_by_pid):
    """Session record for a Claude pid: the supported listing first, else Claude's per-process record."""
    if not pid:
        return None
    a = agents_by_pid.get(pid)
    if a:
        return dict(a, source="claude agents --json")
    try:
        rec = json.loads(read(os.path.expanduser(f"~/.claude/sessions/{pid}.json")) or "null")
    except ValueError:
        rec = None
    # the listing sometimes omits a live session; this record is undocumented, so it is only the fallback
    return dict(rec, source="~/.claude/sessions/<pid>.json") if rec and rec.get("pid") == pid else None


def firstmate_actions(home, agents_by_pid, lock_pid):
    a = claude_session(lock_pid, agents_by_pid)
    base = os.path.expanduser("~/.claude/projects/" + claude_slug(home))
    sid = a.get("sessionId") if a else None
    start = int(a["startedAt"] / 1000) if a and a.get("startedAt") else None
    path = f"{base}/{sid}.jsonl" if sid else None
    if not path or not os.path.exists(path):
        return dict(session_id=sid, session_start=start, actions=[])
    _first, tools, _r = transcript_tools(path)
    return dict(session_id=sid, session_start=start,
                actions=[dict(ts=t, tool=n, scripts=s) for t, n, _i, s in tools[-300:]])


def task_files(state, home, tid, snap_task, agents_by_pid, windows, procs):
    meta = meta_file(f"{state}/{tid}.meta")
    busy = kv_line(read(f"{state}/{tid}.busy-state"))
    if busy.get("ts", "").isdigit():
        busy["ts"] = int(busy["ts"])
    steers = []
    for m in sorted(glob.glob(f"{state}/{tid}.inbox/handled/*.msg")) + sorted(glob.glob(f"{state}/{tid}.inbox/*.msg")):
        body = read(m)
        at = re.search(r"^at=(\S+)", body, re.M)
        steers.append(dict(file=os.path.basename(m), at=at.group(1) if at else None, handled="/handled/" in m,
                           text=body.split("--\n", 1)[-1].strip()[:400]))
    w = next((x for x in windows or [] if x["target"] == meta.get("window")), None)
    cpid = None
    if w:
        cpid = next((p["pid"] for p in procs.tree(w["pane_pid"]) if p["what"] == "claude (agent)"), None)
    agent = claude_session(cpid, agents_by_pid)
    sid = agent.get("sessionId") if agent else None
    worktree = ((snap_task.get("paths") or {}).get("worktree") or {}).get("path") or meta.get("worktree") or ""
    spawned = model.gen_epoch(meta.get("spawn_gen"))
    subs, act = [], None
    if worktree and (snap_task.get("harness") or meta.get("harness")) == "claude":
        base, files = session_files(worktree, spawned, sid)
        if files:
            act = activity(files[-1])
            subs = subagents(base, files[-1])
    return dict(
        meta=meta, busy=busy, status_lines=read(f"{state}/{tid}.status").splitlines(), status_mtime=mtime(f"{state}/{tid}.status"),
        steers=steers, subagents=subs, activity=act, worktree_write=newest_write(worktree),
        pr_poll=os.path.exists(f"{state}/{tid}.pr-poll") or os.path.exists(f"{state}/{tid}.check.sh"),
        claude=dict(pid=cpid, session=sid or (act or {}).get("session"), name=(agent or {}).get("name"), status=(agent or {}).get("status"),
                    source=agent["source"] if agent else ("newest transcript after dispatch" if act else None)),
    )


def gather(home, fm_root=None, store=None):
    fm_root = fm_root or home
    state = os.path.join(home, "state")
    src = Sources()
    now = int(time.time())
    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        f_snap = ex.submit(src.run, "fm-fleet-snapshot.sh --json", lambda: fleet_snapshot(fm_root, home), {})
        f_ready = ex.submit(src.run, "fm-inbox.sh ready", lambda: inbox_ready(fm_root, home), None)
        f_close = ex.submit(src.run, "fm-inbox.sh receipts (Close requests)", lambda: close.receipts(fm_root, home), None)
        f_ps = ex.submit(src.run, "ps -ax", ps_table, [])
        f_tmux = ex.submit(src.run, "tmux list-windows -a", tmux_windows, [])
        f_agents = ex.submit(src.run, "claude agents --json --all", claude_agents, None)
        f_lavish = ex.submit(src.run, "lavish-axi (session list)", lavish_sessions, [])
        f_loop = ex.submit(src.run, "watcher logs, wake queue, lock, beacon", lambda: loop_files(state), {})
        f_ledger = ex.submit(src.run, "state/fleet-ledger.jsonl", lambda: ledger(state), None)
        f_reg = ex.submit(src.run, "data/projects.md", lambda: projects_registry(home), {})
        f_store = ex.submit(src.run, "second-brain store (read-only)", lambda: store_files(store), None) if store else None
        snap, ps, windows, agents = f_snap.result(), f_ps.result(), f_tmux.result(), f_agents.result()
        ready, lavish, loop, led, reg = f_ready.result(), f_lavish.result(), f_loop.result(), f_ledger.result(), f_reg.result()
        sb = f_store.result() if f_store else None
        close_receipts = f_close.result()
    agents_error = None if agents is not None else next((r["error"] for r in src.rows if r["name"].startswith("claude agents")), "unavailable")
    procs = model.Procs(ps)
    by_pid = {a["pid"]: a for a in agents or [] if a.get("pid")}
    tf = {}
    for t in (snap or {}).get("tasks") or []:
        tf[t["id"]] = src.run("task files: " + t["id"], lambda t=t: task_files(state, home, t["id"], t, by_pid, windows, procs), {})
    names = set(reg or {}) | {os.path.basename(t.get("project") or "") for t in (snap or {}).get("tasks") or []} \
        | {r.get("repo") for r in ((snap or {}).get("backlog") or {}).get("records") or []}
    origins = src.run("projects/<repo> origin URLs (git config)", lambda: repo_origins(home, names - {"", None}), {})
    fm = src.run("firstmate transcript (tool-call metadata)", lambda: firstmate_actions(home, by_pid, (loop or {}).get("lock_pid")), {})
    summaries = src.run("data/<id>/summary.md", lambda: task_summaries(home), {})
    pfs = src.run("data/<id>/portfolio", lambda: task_portfolios(home), {})
    reports = src.run("data/<id>/report.md (open research tasks)", lambda: scout_reports(home, ((snap or {}).get("backlog") or {}).get("records") or []), {})
    src.rows.sort(key=lambda r: r["name"])
    return dict(
        now=now, home=home, sources=src.rows,
        snapshot=dict(generated=(snap or {}).get("generated"), tasks=(snap or {}).get("tasks") or [], backlog=(snap or {}).get("backlog") or {},
                      scout_reports=(snap or {}).get("scout_reports") or []),
        projects=reg, ledger=led, ledger_enabled=os.path.exists(os.path.join(home, "config", "fleet-ledger")),
        ready=ready, loop=loop, ps=ps, windows=windows, agents=agents or [], agents_error=agents_error,
        lavish=lavish, task_files=tf, firstmate=fm, origins=origins, summaries=summaries, portfolios=pfs, reports=reports, close_receipts=close_receipts, store=sb, store_path=store,
    )


def task_summaries(home):
    """task id -> first non-empty line of <home>/data/<id>/summary.md."""
    out = {}
    for f in glob.glob(os.path.join(home, "data", "*", "summary.md")):
        line = next((l.strip() for l in read(f).splitlines() if l.strip()), "")
        if line:
            out[os.path.basename(os.path.dirname(f))] = line
    return out


def scout_reports(home, records):
    """task id -> text of <home>/data/<id>/report.md for each open research task that has one."""
    out = {}
    for r in records:
        if r.get("kind") == "scout" and r.get("state") != "done" and r.get("id"):
            text = read(os.path.join(home, "data", r["id"], "report.md"), None)
            if text:
                out[r["id"]] = text[:400000]
    return out


def task_portfolios(home):
    """task id -> second-brain project slug named on the first line of <home>/data/<id>/portfolio."""
    out = {}
    for f in glob.glob(os.path.join(home, "data", "*", "portfolio")):
        line = next((l.strip() for l in read(f).splitlines() if l.strip()), "")
        if line:
            out[os.path.basename(os.path.dirname(f))] = line.split()[0]
    return out


def collect(home, fm_root=None, store=None):
    return model.build(gather(home, fm_root, store))
