# Chartroom

Chartroom is a local web board for a [firstmate](https://github.com/kunchenguid/firstmate) home.
It shows where each firstmate task stands in its loop: its stage on the delivery line, who acts next, what it did, the subagents and windows it runs, and what needs the captain.
It also shows where firstmate's own supervision loop is.
When a [second-brain](https://github.com/alsonlu/second-brain) store is present, the board groups the work by the store's portfolio projects and shows each project's status.

Chartroom reads the firstmate home and never changes it, with one exception: the Close request described below.
It lives outside the firstmate repo, so `/updatefirstmate` keeps fast-forwarding.

## Run it

Chartroom needs Python 3.9 or later (standard library only) and the tools it reads: `tmux`, `claude`, `lavish-axi`, and `ps`.
Desktop notifications use `osascript`, so they work on macOS only.

```sh
bin/chartroom serve
```

Open http://127.0.0.1:4391/.

Chartroom reads the firstmate home at `$FM_HOME`, else at `~/Documents/workspace/firstmate`.
It reads the second-brain store at `$CHARTROOM_STORE`, else at `~/Documents/workspace/second-brain`, which is where the second-brain installer creates it.
To point Chartroom at another home and another store, run this:

```sh
bin/chartroom --home ~/firstmate --store ~/notes/second-brain serve
```

Pass `--fm-root` too if the home's `bin/` lives in another firstmate checkout.

A missing store, an empty store directory, and a fresh store with an empty portfolio all give a working board.
The board then lists all work under "Not in a portfolio project", and **Build & decide** says that it found no store.

Other commands:

```sh
bin/chartroom serve --port 4400 --no-notify
bin/chartroom collect --json         # one chartroom.v1 object on stdout
bin/chartroom collect --raw          # the raw gathered bundle, for a test fixture
bin/chartroom check                  # the post-update check, below
```

The server binds 127.0.0.1 only and collects at most every 4 s (`--ttl`).
The page refreshes every 5 s and keeps the tab, project, task, and station you had open.

### Start it at login on macOS

A launchd agent can start the board at login.
Save this as `~/Library/LaunchAgents/local.chartroom.plist`, with your own paths in place of `/path/to/...`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>local.chartroom</string>
  <key>ProgramArguments</key>
  <array>
    <string>/path/to/chartroom/bin/chartroom</string>
    <string>--home</string><string>/path/to/firstmate</string>
    <string>serve</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardErrorPath</key><string>/tmp/chartroom.log</string>
</dict>
</plist>
```

The `PATH` entry must include the directories that hold `tmux`, `claude`, and `lavish-axi`, because launchd starts the agent with a minimal `PATH`.
Load it with `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.chartroom.plist`.
Stop it with `launchctl bootout gui/$(id -u)/local.chartroom`.

## Views

**Now** has one card per portfolio project, the captain's call grouped by project, firstmate's loop row, a lane per project of what is moving, and what is next.
After **Now** come one tab per second-brain portfolio project, then **Not in a portfolio project**, **Outside firstmate**, and **Build & decide** (sources, the store, build, decisions, and the evidence map).
A project tab leads with the store's status (goal, end state, status, as-of with a stale flag past 14 days, the newest log entries), then the project's completed tasks in **Overview**, its live work in **Tasks** (stage track, next step, timeline with evidence tags, processes, subagents) and **Workers & windows**.
A research (scout) task whose backlog row is still open stays in **Tasks** after its worker is gone, at Reported and waiting on the captain, until the captain closes it. Its card shows the lead section of `data/<id>/report.md` (with an expand and a link to the full report) and its open questions: its own hold, any captain hold whose body says `Captain hold origin: <id>`, and the report's own "Open questions" section.
A portfolio project with no firstmate work still gets its tab.

Each firstmate task (live or backlog) goes to at most one portfolio project, and shows the evidence it matched on:
a `jira:` key in its title, body or branch beats `keywords:` in its title, which beats its repo's `origin` (`owner/repo`) in the project's `repos:`. The project's own claims come first; the repo is only the fallback.
A task can name its project instead: the first line of `data/<id>/portfolio` in the home is a portfolio slug, and it wins over all of that (evidence `explicit data/<id>/portfolio`). A slug not in the portfolio is ignored.
A tie or no match puts it under "Not in a portfolio project", grouped by firstmate repo.

## Post-update check

Run `bin/chartroom check` after every firstmate or Lavish update.
It takes the same `--home`, `--fm-root`, and `--store` options as `serve`.
It prints one `PASS`, `FAIL`, or `SKIP` line per check with a short reason, then a summary.
It exits 0 only if nothing failed.
It reads the home and the store and never changes them, never starts, stops, or restarts the server, and writes only temp files.

By default it runs these checks:

- **Live collection.** Every source reads, and a failure is listed by name and error. Each live task has a stage, a stage name, and who acts. If `lavish-axi` lists open sessions under the home, at least one task carries a review link. Each Captain's Call entry has an id, a title, and a project. Landed and queued work parse. The check also tests the raw formats that Chartroom parses: the `lavish-axi` header columns and rows, `fm-inbox.sh receipts --all-pending` exiting 0, and `fm-crew-state.sh <live task>` returning a `state:` line.
- **Second-brain store.** The store reads, with its portfolio project count. A missing store is a `SKIP`, because the board works without one. Any other read error is a `FAIL`.
- **Test suites.** Chartroom's own unittest suite, and `tests/fm-control-relaunch.test.sh` from the firstmate root. The firstmate test can take minutes (`--timeout`, default 900 s). `--quick` skips it, and the check skips it when `pi` is not on `PATH`.

Two more checks run only when you ask for them:

- `--second-brain-tests DIR` runs each `test-*.sh` in `DIR`, such as `scripts/tests` in a second-brain clone.
- `--fork-config FILE` checks that the local commits and markers of your firstmate fork survived an update. `FILE` is a JSON array kept outside this repo, of items like `{"type": "commit", "ref": "main", "subject": "..."}` and `{"type": "marker", "file": "bin/...", "text": "..."}`.

## Desktop notifications

`serve` sends a macOS notification (`osascript`) once for each new captain's-call entry, and nothing else.
It checks every 15 s even with no page open.
Seen entry ids are kept in `var/notified.json`; the first run records the current set without notifying, and an entry that closes and reopens notifies again.
`--no-notify` turns it off.

## Close a task

Each card of an open backlog task (live work, or research waiting on the captain) has a **Close** button; closed tasks have none. After a confirmation in the page it POSTs `/api/close`, and the server runs `<fm-root>/bin/fm-inbox.sh note --request-id <id> --json -` with `FM_HOME` set to the served home. The note reads `Close task <id> ("<title>") - requested from Chartroom.`; firstmate does the close itself, with its usual checks, or says what blocks it. Clicking changes nothing else. On a research task it counts as the captain saying it is done.
The request id is `chartroom-close-<task>-<nonce>` with a nonce the page keeps until the send succeeds, so a double click or retry replays the same note. The route refuses a request unless Host and Origin are this server (127.0.0.1 or localhost on its port) and the body is `application/json`, which keeps other local pages from posting to it.
The card shows **Close requested** from the inbox's own receipts (`fm-inbox.sh receipts --all-pending`, which also lists the 20 newest handled notes) until firstmate handles the note, and then shows firstmate's published reply if there is one. Because it is derived on every collect, it survives the 5 s refresh and a server restart.

## What it reads

Everything below is a read, and the Close note above is the only write to the home: it never takes the session lock, drains or acknowledges wakes, arms a watcher, or sends to a worker.

- `bin/fm-fleet-snapshot.sh --json`, with `FM_SNAPSHOT_CACHE_DIR` pointed at this repo's `cache/` and `FM_CREW_STATE_NO_FORGE=1`
- `bin/fm-inbox.sh ready` and `bin/fm-inbox.sh receipts --all-pending`
- `data/<id>/report.md` for each open research task (the server also serves it at `/report/<id>`, rendered by `report.html`)
- `state/`: `.lock`, `.watch.lock` owner, `.last-watcher-beat`, `.last-heartbeat`, `.heartbeat-streak`, `.wake-queue`, `.watcher-down`, `.claude-autoarm-epoch`, `.supervision-host`, the `.watch-*.log` files, `<id>.meta`, `<id>.status`, `<id>.busy-state`, `<id>.inbox/`, and `fleet-ledger.jsonl` when present
- `data/projects.md` for each project's delivery mode
- `tmux list-windows -a` and the `ps` tree under each pane
- `claude agents --json --all`, falling back to `~/.claude/sessions/<pid>.json` when the listing omits a live session
- Claude transcripts and `subagents/*.meta.json` under `~/.claude/projects/`, for tool names, ids and timestamps only, never message text
- bare `lavish-axi` for review sessions
- `git -C <home>/projects/<repo> config --get remote.origin.url` for each firstmate repo, to match it against the portfolio (local-only clones have none)
- in the second-brain store: the root `CLAUDE.md` (its as-of and Active portfolio list) and, for each portfolio project, `projects/<slug>/CLAUDE.md` (header, claim patterns, Goal, End state) and `projects/<slug>/log.md`; never `areas/`, `resources/`, `archives/` or `inbox/`, and nothing in the store is ever written or committed

It writes only `cache/` and `var/` here, both gitignored.
A source that fails is listed on Build & decide and shown as unknown, never guessed.

## Layout

- `chartroom/collect.py` gathers the raw bundle (all I/O, each source isolated with a timeout)
- `chartroom/model.py` derives everything from it with no I/O: stage, who acts, next step, review state, attention column, timeline, firstmate's loop phase, captain's call
- `chartroom/portfolio.py` parses the store's text and assigns each task to a portfolio project, also with no I/O
- `chartroom/lines.py` holds the stage definitions of each line and of firstmate's own loop
- `chartroom/server.py`, `chartroom/notify.py`, `web/`

## Tests

```sh
python3 -m unittest discover -s tests
```

`tests/test_check.py` covers the post-update check with fixtures (a failing source, missing review links, a drifted `lavish-axi` format, a missing local commit, and the default check without `--fork-config`).
`tests/fixtures/fleet.json` is a raw bundle covering every line and stage, the review states, ledger timing, and the loop phases.
`tests/fixtures/store/` is a small second-brain store for header and log parsing, staleness, and each matching tier including ties.
`tests/fixtures/starter-store/` is the root page of a fresh second-brain store, with an empty portfolio. `tests/test_portfolio.py` serves `/api/state` against it, against an empty store directory, and against a missing store.
`tests/test_publishable.py` fails if a tracked file carries a home-directory path, an employer or internal name from its list, or the owner's name outside `LICENSE`.
