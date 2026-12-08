# Second brain — root context

as-of: 2026-10-11
budget: 60 lines, at most 10 active projects resident here

This file is the only part of the workspace loaded on every session. Keep it
inside the budget. If anything below is more than two weeks past its `as-of:`
stamp, treat it as suspect and say so out loud rather than planning against it.

## Active portfolio

At most 10. One line each: `slug — goal (as-of: YYYY-MM-DD, src: ...)`.
Detail lives in `projects/<slug>/CLAUDE.md` and is read only when needed.

- _none yet — run `sb-project` to open one, or add a line by hand._

## Where each kind of fact lives

One fact, one home — the same fact in two stores rots at two rates. **What is
currently true about my work** lives here; agent behaviour and preferences in
firstmate `data/captain.md`, fleet gotchas in `data/learnings.md`, a repo's own
code facts in that repo's `AGENTS.md`, task-scoped findings in that task's item.
Full table: second-brain `docs/design.md` §9.

## This workspace

```
inbox/      captures nothing confidently claimed — refusing to route is on purpose
projects/   active work with an end state; each has its own CLAUDE.md
areas/      standing responsibilities, no end state
resources/  reference material
archives/   retired items from the other three
```

## Provenance

Every fact carries `src:` and `as-of:`. `src: captain` is legitimate on my word
alone and must never be demoted for lack of evidence. Agent inference is
labelled as inference and is never promoted to fact by a later pass.
