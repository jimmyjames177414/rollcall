# Architecture

The implementation plan, and the document five parallel implementation agents worked from.
Written after [NOVELTY.md](../NOVELTY.md) and [PRODUCT-THESIS.md](../PRODUCT-THESIS.md).

## Thesis

Every surveyed tool reads exactly one source: billing files, or session files, or hook
events, or git. rollcall reads three and **joins** them — the OS process table, provider
session metadata, and `git worktree list` — to answer *who owns this work, and are they
still alive?*

## MVP scope (v0.1)

DISCOVER → MAP → VISUALISE → WARN. Nothing else.

**In:** process discovery; Claude and Codex adapters; repo/worktree/branch/dirty/ahead/behind;
ownership correlation with a stated basis; liveness that survives PID reuse; the five
ownership states; per-field provenance; CLI table + `--json`; local web UI; same-file
collision; stale base; multi-repo; search; thin attributed usage; categorical health.

**Out, deliberately:** topology view, timeline, cleanup execution, control/orchestration,
semantic collision, PR/CI, numeric health scores, burn forecasting, cloud anything.

## Non-goals

1. Not an orchestrator. It never launches, dispatches, resumes or kills anything.
2. Not a usage dashboard. Two incumbents do that far better and the README names them.
3. Not a worktree manager. It observes worktrees it did not create — that is the point.
4. Never writes to a user repository. Read-only is enforced by tests, not by intent.

## Language and runtime

**Python 3.10+.** `psutil` is the only required dependency and is the strongest
cross-platform process story available (Windows, macOS, Linux, WSL from one API). The web
UI is an **optional extra** (`pip install rollcall[web]`) so the CLI and the whole test
suite stay dependency-light. The frontend has **no build step**: one HTML file, vanilla JS,
no npm, no bundler — because a Python package that needs `node` to render is a package most
people will not run.

## Layers

```
                    ┌──────────────────────────────────────────┐
   OS process table │  discovery/   processes + provider        │  agent 1
   provider metadata│               session adapters            │
                    ├──────────────────────────────────────────┤
   git              │  gitscan/     repos, worktrees, state,    │  agent 2
                    │               OWNERSHIP CORRELATION       │
                    ├──────────────────────────────────────────┤
   provider usage   │  usage/       attributed to the graph     │  agent 3
                    ├──────────────────────────────────────────┤
        pure        │  risk/        rules over the Snapshot     │  agent 4
                    ├──────────────────────────────────────────┤
        pure        │  render/ web/ search/ serde/              │  agent 5
                    └──────────────────────────────────────────┘
                                     ▲
                          snapshot.collect() -> Snapshot
```

`snapshot.collect()` is the only orchestrator. Each layer is wrapped so a failure becomes a
`CollectionNote` and the other four still produce output — a partial answer beats a
traceback when someone is trying to find out what is running.

## Entity graph

`AgentProcess` · `Session` · `Repository` · `Worktree` · `WorkingState` · `Ownership` ·
`UsageMetric` · `Risk` · `ActivityEvent` · `ProviderCapabilities` · `CollectionNote` ·
`Snapshot`. All frozen dataclasses in `model.py`, no behaviour beyond serialisation, no I/O.

**The one design change from the brief.** A single worktree-state enum containing ACTIVE,
IDLE, ORPHANED, DIRTY, MERGED, STALE, CONFLICTED cannot be correct: those are not mutually
exclusive. A worktree can be actively owned *and* dirty *and* stale. Ownership state and
working state are separate; risks are computed from the combination.

## Provenance model

Every value is an `Observed[T]`: value, provenance, source, timestamp, note.

| Label | Meaning |
|---|---|
| `PROVIDER_REPORTED` | The provider said so — `claude agents --json` returning a pid |
| `OBSERVED` | Read from the OS or git directly |
| `DERIVED` | Computed by a rule with no free parameters |
| `ESTIMATED` | Computed using an assumption that could be wrong; requires a stated note and renders with a `~` |
| `UNAVAILABLE` | Not exposed. A real answer, shown as one, never zero and never omitted |

`Observed.__post_init__` rejects a non-None value with `UNAVAILABLE` and a None value
without it, so "we don't know" cannot be silently rendered as `0`.

## Ownership model

A claim, never a fact. Bases, strongest first, with the confidence table in `model.py`:

| Basis | Confidence | Meaning |
|---|---:|---|
| `PROVIDER_REPORTED_CWD` | 0.95 | The provider named this directory for this session |
| `PROCESS_CWD` | 0.85 | A live process's own cwd is inside the worktree |
| `PROCESS_CWD_ANCESTOR` | 0.45 | cwd is an ancestor — the agent may never have touched it |
| `PATH_CONVENTION` | 0.25 | The path *looks* like `.claude/worktrees/<name>` — and survives the process that made it, which is precisely the case it must not be mistaken for |
| `NONE` | 0.0 | |

States: `ACTIVE`, `IDLE`, `UNCLAIMED`, `SHARED`, `UNKNOWN`.

**Liveness is PID-reuse safe.** A pid is not an identity. Liveness requires pid *and*
`create_time` to match. An orphan check that trusts a stale pid reports dead agents as
alive, which is worse than not checking.

## Risk engine

Pure function of a `Snapshot`. Every `Risk` carries `evidence` so the UI never shows a
warning the user cannot audit.

| Kind | Severity |
|---|---|
| `SHARED_WORKTREE` — two live sessions in one worktree | CRITICAL |
| `DIRTY_UNCLAIMED` — uncommitted work, no live owner | HIGH |
| `FILE_COLLISION` — same file modified in two live worktrees | HIGH / MEDIUM |
| `STALE_BASE` — active worktree far behind base | MEDIUM |
| `PRUNABLE_WORKTREE` — git lost the directory | MEDIUM |
| `ABANDONED_BRANCH` — no owner, no recent activity | INFO |
| `HIGH_CONTEXT` / `QUOTA_PRESSURE` | MEDIUM, only where provider-reported |

Health is **categorical** (`OK` / `ATTENTION` / `AT_RISK` / `UNKNOWN`). A 72/100 implies a
precision the inputs do not support.

## Zero-config discovery

No flags, no config file, no hooks, no wrapper. Roots come from, in order:

1. the current directory, if it is a repository;
2. the working directory of every discovered process and session — an agent is by
   definition *somewhere*;
3. provider history (e.g. directory names under `~/.claude/projects`, which encode the
   paths Claude has worked in). Candidates only: each is validated on disk before use.

## Safety

- **Every git call uses `--no-optional-locks`.** rollcall reads working directories that
  live agents are actively using; contending for `index.lock` would make it harmful rather
  than merely useless. This is the single most important line in the codebase.
- Read-only: no `git` subcommand that writes, ever. Enforced by a test that greps the source.
- `redact.py` strips credential shapes from command lines and remote URLs before anything
  reaches a `Snapshot` — a snapshot can be written to disk, served over HTTP and pasted
  into a bug report.
- The server binds `127.0.0.1`, makes no outbound request, and has no account or telemetry.
- Subprocesses have a wall-clock budget; exceeding it is a `CollectionNote`, never a hang.

## Cross-platform

| | Linux | macOS | Windows | WSL |
|---|---|---|---|---|
| Process discovery | ✅ | ✅ | ✅ | ✅ (Linux side only) |
| cwd of another process | ✅ | ⚠️ may need permission | ✅ | ✅ |
| TTY | ✅ | ✅ | ❌ `UNAVAILABLE` | ✅ |

**WSL is a first-class fact, not a footnote.** Windows-side processes are not in `/proc`, so
an agent running in Windows Terminal is invisible from a WSL rollcall and vice versa.
Reporting "0 agents" without saying why would be this tool's worst failure mode, so WSL is
detected and emitted as a `CollectionNote`.

## Testing

Deterministic fixtures for everything. `tests/conftest.py` provides a builder per model type
so a contract change breaks one file, not five. Git fixtures are **real repositories built
by real git** in `tmp_path` — a tool whose job is reading git state cannot be tested against
mocks. Provider adapters are tested against captured fixture output, never a live CLI.
Tests that touch the real machine are marked `live` and excluded from CI.

## Packaging and release

`hatchling`; `rollcall` console script; `[web]` and `[dev]` extras; Apache-2.0. CI runs
ruff, `mypy --strict`, and pytest on Linux/macOS/Windows × Python 3.10–3.13.

## v0.1 acceptance criteria

1. `uvx rollcall` on a machine with no agents running prints a valid empty roll call and
   exits 0 — it does not crash and does not invent activity.
2. On a machine with live agents it lists them with correct pid, cwd, branch and dirty state.
3. A worktree whose owning process has exited is reported `UNCLAIMED`, and dirty +
   unclaimed raises a `DIRTY_UNCLAIMED` risk.
4. A killed-and-pid-reused owner is *not* reported alive.
5. Every rendered value is provenance-labelled; nothing a provider does not expose appears
   as `0`.
6. No git write command exists in the source, proven by a test.
7. `--demo` is visibly labelled as synthetic in both CLI and web UI.
8. `ruff`, `mypy --strict` and the full suite pass on Linux, macOS and Windows.
