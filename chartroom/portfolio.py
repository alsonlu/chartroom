"""Second-brain portfolio: parse the store's text and assign firstmate work to its projects. No I/O.

A missing field stays None (shown as unknown), never guessed.
"""
import datetime as dt
import re

STALE_DAYS = 14  # the store's own rule
CLAIM_FIELDS = ("jira", "repos", "keywords", "slack", "people")

PORTFOLIO_RE = re.compile(r"^-\s+([A-Za-z0-9][A-Za-z0-9._-]*)\s+[—–-]+\s+(.*?)\s*$")
LOG_RE = re.compile(r"^-\s+(\d{4}-\d{2}-\d{2})\s+([A-Za-z][\w-]*):\s*(.*)$")
FIELD_RE = re.compile(r"^([a-z][a-z-]*):\s*(.*?)\s*$")


def _prov(text):
    """Split a trailing `(src: ..., as-of: YYYY-MM-DD)` off text -> (text, src, as_of)."""
    i = text.rfind("(src:")
    if i < 0:
        return text.strip(), None, None
    m = re.match(r"\(src:\s*(.*?)(?:,\s*as-of:\s*(\d{4}-\d{2}-\d{2}))?\)\s*$", text[i:])
    if not m:
        return text.strip(), None, None
    return text[:i].strip(), m.group(1).strip() or None, m.group(2)


def section(text, title):
    """Body of a `## title` (or `# title`) section, up to the next heading or `---`; None when absent."""
    out, inside = [], False
    for line in (text or "").splitlines():
        if re.match(r"^#{1,6}\s", line):
            if inside:
                break
            inside = line.lstrip("#").strip().lower() == title.lower()
            continue
        if inside:
            if line.strip() == "---":
                break
            out.append(line)
    if not inside and not out:
        return None
    body = "\n".join(out).strip()
    return body or None


def parse_root(text):
    """Root CLAUDE.md -> as-of stamp and the Active portfolio list."""
    as_of = next((m.group(1) for m in re.finditer(r"^as-of:\s*(\S+)", text or "", re.M)), None)
    items = []
    for line in (section(text, "Active portfolio") or "").splitlines():
        m = PORTFOLIO_RE.match(line.strip())
        if not m:
            continue
        goal, src, line_as_of = _prov(m.group(2))
        if src is None:  # `(as-of: X, src: Y)` order, as the root template writes it
            pm = re.search(r"\(\s*as-of:\s*(\d{4}-\d{2}-\d{2})\s*(?:,\s*src:\s*([^)]*))?\)\s*$", m.group(2))
            if pm:
                goal, line_as_of, src = m.group(2)[:pm.start()].strip(), pm.group(1), (pm.group(2) or "").strip() or None
        items.append(dict(slug=m.group(1), goal=goal or None, as_of=line_as_of, src=src))
    return dict(as_of=as_of, portfolio=items)


def _list(v):
    return [x.strip() for x in (v or "").split(",") if x.strip()]


def parse_header(text):
    """projects/<slug>/CLAUDE.md -> header fields, claim patterns, goal, end state, notes."""
    if text is None:
        return None
    head, claims, where = {}, {}, "head"
    for line in text.splitlines():
        if re.match(r"^#{1,6}\s", line):
            where = "claims" if line.lstrip("#").strip().lower() == "claim patterns" else "body"
            continue
        m = FIELD_RE.match(line)
        if not m:
            continue
        if where == "head" and m.group(1) in ("project", "slug", "status", "as-of", "src"):
            head[m.group(1)] = m.group(2) or None
        elif where == "claims" and m.group(1) in CLAIM_FIELDS:
            claims[m.group(1)] = _list(m.group(2))
    return dict(project=head.get("project"), slug=head.get("slug"), status=head.get("status"), as_of=head.get("as-of"),
                src=head.get("src"), claims={k: claims.get(k) for k in CLAIM_FIELDS},
                goal=section(text, "Goal"), end_state=section(text, "End state"), notes=section(text, "Notes"))


def parse_log(text):
    """projects/<slug>/log.md -> dated entries in file order, each with its indented provenance lines."""
    out = []
    for line in (text or "").splitlines():
        m = LOG_RE.match(line)
        if m:
            body, src, as_of = _prov(m.group(3))
            out.append(dict(date=m.group(1), kind=m.group(2), text=body, src=src, as_of=as_of, prov=[]))
        elif out and line[:1] in (" ", "\t") and line.strip():
            s = line.strip()
            if s.startswith("↳"):
                out[-1]["prov"].append(s[1:].strip())
            else:
                out[-1]["text"] = (out[-1]["text"] + " " + s).strip()
        elif not line.strip() and out:
            continue
    return out


def age_days(as_of, now):
    try:
        d = dt.date.fromisoformat(as_of or "")
    except ValueError:
        return None
    return (dt.date.fromtimestamp(now) - d).days


def projects(store, now, recent=5):
    """Portfolio projects in the captain's order, each with its store status and newest log entries by date."""
    if not store:
        return []
    root = parse_root(store.get("root"))
    files = store.get("projects") or {}
    out = []
    for item in root["portfolio"]:
        f = files.get(item["slug"]) or {}
        hdr = parse_header(f.get("claude"))
        log = parse_log(f.get("log")) if f.get("log") is not None else None
        as_of = (hdr or {}).get("as_of") or item["as_of"]
        age = age_days(as_of, now)
        out.append(dict(
            slug=item["slug"], title=(hdr or {}).get("project") or item["slug"], goal=(hdr or {}).get("goal") or item["goal"],
            end_state=(hdr or {}).get("end_state"), status=(hdr or {}).get("status"), as_of=as_of,
            as_of_from="project header" if (hdr or {}).get("as_of") else "portfolio line" if item["as_of"] else None,
            src=(hdr or {}).get("src") or item["src"], age_days=age, stale=age is not None and age > STALE_DAYS,
            claims=(hdr or {}).get("claims") or {k: None for k in CLAIM_FIELDS},
            header_read=hdr is not None, log_read=log is not None, log_count=len(log or []),
            recent=[e for _, e in sorted(enumerate(log or []), key=lambda x: (x[1]["date"], x[0]), reverse=True)][:recent]))
    return out


# ---------- assignment ----------

def origin_repo(url):
    """`git@github.com:o/r.git` or `https://github.com/o/r` -> `o/r`; None for no or unparsable origin."""
    m = re.search(r"[:/]([^/:\s]+)/([^/\s]+?)(?:\.git)?/?$", (url or "").strip())
    return ("%s/%s" % (m.group(1), m.group(2))).lower() if m else None


def match_one(item, claims, origin):
    """Score one item against one project's claims: (jira keys, keywords, repo hit) plus evidence."""
    ev, repo_hit, keys, kws = [], 0, [], []
    hay = " ".join(x for x in (item.get("title"), item.get("body"), item.get("branch")) if x)
    for j in claims.get("jira") or []:
        pat = re.escape(j) + (r"(?![\d])" if re.search(r"-\d+$", j) else r"-\d+")
        for k in re.findall(r"(?<![A-Za-z0-9])" + pat, hay, re.I):
            if k.upper() not in keys:
                keys.append(k.upper())
    ev += ["jira " + k for k in keys]
    title = (item.get("title") or "").lower()
    for kw in claims.get("keywords") or []:
        if re.search(r"(?<![a-z0-9])" + re.escape(kw.lower()), title):
            kws.append(kw)
    ev += ["keyword " + k for k in kws]
    if origin and origin in {r.lower() for r in claims.get("repos") or []}:
        repo_hit = 1
        ev.append("repo " + origin)
    return (len(keys), len(kws), repo_hit), ev


def assign(item, pf, origins, explicit=None):
    """Explicit portfolio, else the first of jira, keyword, repo that any project claims; None on a tie there or no match."""
    origin = origin_repo((origins or {}).get(item.get("repo")))
    if explicit and any(p["slug"] == explicit for p in pf):
        return dict(project=explicit, evidence=["explicit data/%s/portfolio" % item["id"]], tie=None, origin=origin)
    scored = []
    for p in pf:
        score, ev = match_one(item, p["claims"], origin)
        if any(score):
            scored.append((score, p["slug"], ev))
    if not scored:
        return dict(project=None, evidence=[], tie=None, origin=origin)
    level = next(i for i in range(3) if any(s[i] for s, _, _ in scored))
    best = max(s[level] for s, _, _ in scored)
    top = [(slug, ev) for s, slug, ev in scored if s[level] == best]
    if len(top) > 1:
        return dict(project=None, evidence=[e for _, ev in top for e in ev], tie=[slug for slug, _ in top], origin=origin)
    return dict(project=top[0][0], evidence=top[0][1], tie=None, origin=origin)
