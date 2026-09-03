# rollcall — project report

Working title was **AgentScope**. It was renamed during the mandatory novelty gate and the
product was cut down substantially before any code was written. Everything below was
verified by running it, not taken from an implementation agent's report.

---

## One-sentence pitch

A read-only roll call of the AI coding agents already running on your machine, mapping every
live process to the session, repository, worktree and branch it is working in — and naming
the work nobody is working on.

## Problem

Running four or more coding agents across worktrees produces more parallel state than a
developer can hold in their head. The specific failure targeted is **a worktree with
uncommitted changes whose owning process has exited.**

This is not a hypothesis. Three independent sources describe it:

- Anthropic's own Agent View docs: *"leftover directories can accumulate. Directories git no
  longer recognizes don't appear in `git worktree list`, so **remove those by hand**."*
- A third-party analysis of the August 2026 shift, when Copilot CLI shipped `/worktree`, Meta
  announced parallel subagents and Claude Code's `--worktree` became settled surface:
  *"stale checkouts and their metadata will accumulate indefinitely"* without automated pruning.
- The 28,000-star orchestrator in this space ships an `orphan and expired workspace cleanup`
  flag — for workspaces **it created**.

All three remedies are scoped to worktrees the tool itself made. None looks at the process table.

## Product thesis

Every comparable tool reads **one** source. rollcall reads three — the OS process table,
provider session metadata, and `git worktree list` — and joins them. The join answers a
question the single-source tools structurally cannot: *who owns this work, and are they still
alive?*

Below about four concurrent agents this is not worth installing, and the README says so.

## Competitive landscape

Star counts from the GitHub API, 2026-09-03, re-checked after implementation.

| Project | Stars | Reads | Needs you to launch through it? |
|---|---:|---|:--:|
| BloopAI/vibe-kanban | 28,000 | its own workspaces | **yes** |
| Maciek-roboblog/Claude-Code-Usage-Monitor | 8,673 | billing files | no |
| phuryn/claude-usage | 2,196 | billing files | no |
| Javis603/token-monitor | 1,920 | 33+ tools' usage | no |
| kunchenguid/treehouse | 1,597 | its own worktree pool | **yes** |
| disler/…multi-agent-observability | 1,529 | hook events | **yes** |
| jazzyalex/agent-sessions | 841 | session files, 12+ providers | no |
| simple10/agents-observe | 666 | session files | no |
| nekocode/agent-worktree | 276 | worktrees it creates | **yes** |
| clash-sh/clash | 63 | git worktree pairs | **yes** |
| Claude Code Agent View | built in | Claude sessions | no |

## Exact differentiation

**The join, and the `UNCLAIMED` state that falls out of it.** Usage monitors have no model of
a worktree. Session dashboards never look at the process table or git. Worktree managers know
only the worktrees they created. `clash` reads worktrees but has no concept of *which agent*
holds one. Agent View knows Claude sessions but shows no worktree, branch or dirty state.

The closest cross-provider tool, `agent-sessions` (841★), covers more providers than rollcall
and does per-session burn attribution better. It is **macOS-only, does not read the process
table, and has no git functionality at all** — its setup guidance tells users to *set the
terminal window title to the repo name* so they can tell repos apart. That is the correlation
rollcall computes.

Supporting, in descending strength: per-field provenance; ownership as a claim with a recorded
basis; observing work the tool did not create.

**Not claimed:** first to detect an orphaned process, an orphaned worktree or a merge conflict;
better than the incumbents at usage; any semantic collision detection.

## Architecture

```
snapshot.collect() -> Snapshot          (the only orchestrator)
  discovery/   processes + provider session adapters      psutil, per-provider
  gitscan/     repos, worktrees, working state, OWNERSHIP  git, --no-optional-locks
  usage/       attributed to the graph                     thin by design
  risk/        pure function of a Snapshot                 no clock, no I/O
  render/ web/ search/ serde/                              pure consumers
```

Python 3.10+, one required dependency (`psutil`). Web UI is an optional extra with **no build
step** — one HTML file and plain JS, because a Python package needing `node` to render is one
most people will not run. Each layer is wrapped so a failure becomes a `CollectionNote` and the
other four still produce output.

**One design change from the brief.** A single worktree-state enum containing ACTIVE, IDLE,
ORPHANED, DIRTY, MERGED, STALE, CONFLICTED cannot be correct — those are not mutually
exclusive. Ownership state and working state are separate types; risks are computed from the
combination.

## Supported providers, stated honestly

| Provider | Sessions | Process | Live state | Model | Context | Tokens | Cost | Quota |
|---|:--:|:--:|:--:|:--:|:--:|:--:|:--:|:--:|
| Claude Code | ✅ | ✅ | ✅ | ✅ | ❌ | ✅ | ❌ | ❌ |
| Codex | ✅ | ✅ | ❌ | ✅ | ❌ | ✅ | ❌ | ✅ |
| Gemini CLI | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| Copilot CLI | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| OpenCode | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |

Those three stubs are declared absences, not oversights: their live-session semantics were not
verified, and shipping an adapter that guesses would fabricate a capability. A test asserts no
adapter claims every capability, and a parametrised test pins each flag to the layer that
actually satisfies it — proven to fail in **both** directions.

Claude background sessions expose no pid, so their owner cannot be liveness-checked. Codex has
no command listing live sessions, so its state is `UNKNOWN` rather than guessed.

## Supported operating systems

Linux, macOS, Windows, WSL. CI runs the suite on all three OSes × Python 3.10 and 3.13.

**WSL is a first-class caveat.** Windows-side processes are not in `/proc`, so an agent started
in Windows Terminal is invisible to a WSL rollcall and vice versa. Reporting "0 agents" without
saying why would be this tool's worst failure mode, so it is detected and reported as a
limitation note on every run.

## Implemented v0.1

Discover → map → visualise → warn. Process discovery; Claude and Codex adapters; repos,
worktrees, branches, dirty/ahead/behind; the ownership join with a recorded basis; PID-reuse-safe
liveness; five ownership states; per-field provenance; eight risk rules; categorical health; CLI
table, `risks`, `sessions`, `worktrees`, `providers`, `search`, `--json`, `--demo`; local web UI.

## Demo

`docs/demo.png` is a real run on a real machine. Every row is genuine: real pids, real branches,
real dirty counts, and one agent that was actually killed to create the orphan. Repository names
come from a neutral scratch tree; nothing is staged and nothing is synthetic.

The bundled `--demo` snapshot is synthetic and says so in a banner in both the CLI and the web
UI, and it advertises **only** capabilities the shipped adapters actually have.

## Risk engine

`evaluate(snapshot) -> list[Risk]` is pure: no clock, no filesystem, no network. Time-relative
rules measure against `Snapshot.created_at`. Two tests enforce this structurally — one greps for
clock calls, the other walks the AST and asserts the package imports nothing outside `datetime`,
`typing` and `collections.abc`.

| Kind | Severity | Threshold |
|---|---|---|
| `SHARED_WORKTREE` | CRITICAL | ≥2 claimants, strong basis, **both confirmed alive** |
| `DIRTY_UNCLAIMED` | HIGH | the flagship |
| `FILE_COLLISION` | HIGH / MEDIUM | same repo-relative path in two live worktrees |
| `STALE_BASE` | MEDIUM | ≥20 commits behind base |
| `PRUNABLE_WORKTREE` | MEDIUM | git reports prunable, or directory gone |
| `ABANDONED_BRANCH` | INFO | no owner, clean, no commit ≥14 days |
| `HIGH_CONTEXT` | MEDIUM | ≥85%, provider-reported only |
| `QUOTA_PRESSURE` | MEDIUM | ≥80%, provider-reported only |

Every risk carries `evidence` — pids, session ids, paths, counts, filenames. A warning the user
cannot audit is worse than no warning. Health is **categorical**; a numeric score was cut
because the inputs do not support that precision.

`FILE_COLLISION` is same-file overlap only. The docs say so and name `clash` as doing pairwise
merge simulation better.

## Metric provenance

`PROVIDER_REPORTED` / `OBSERVED` / `DERIVED` / `ESTIMATED` / `UNAVAILABLE`, on every value.
`Observed.__post_init__` rejects a non-None value labelled UNAVAILABLE and a None value that is
not, so "we don't know" cannot render as `0`. ESTIMATED renders with a `~` and must carry a
stated assumption — the constructor requires the note argument.

Ownership follows the same rule: a claim with a basis (0.95 provider-reported cwd → 0.25 path
convention), never a bare fact. Path convention is evidence about a worktree's **origin**, never
about a live owner — it outlives the process that created it.

## Security / privacy

Read-only, enforced four ways rather than promised: source grep for write subcommands; every call
site routed through one helper; a **runtime allowlist** that rejects a dynamically-built write
command the grep cannot see; and an observed-effect test that a real scan leaves the index
byte-identical. Every git call carries `--no-optional-locks`, because rollcall reads working
directories that live agents are using.

Command lines and remote URLs pass through `redact.py` before reaching a Snapshot. Session
*titles* are read; session *bodies* are not. The web UI binds `127.0.0.1`, has CSP
`default-src 'none'`, builds DOM with `textContent`, vendors all assets, and makes no outbound
request. `SECURITY.md` lists exhaustively what is read.

## Known limitations

- WSL and Windows cannot see each other's processes.
- Claude background sessions have no pid; their liveness is unverifiable.
- Codex live session state is unavailable; correlation-dependent fields are `ESTIMATED`.
- No Claude quota figure is readable on disk. `~/.claude/statusline-state.json` contains
  rate-limit percentages but is written by a **user's own** statusline script, not by Claude
  Code — reading it would fabricate a number on every other machine, so it is deliberately not read.
- `FILE_COLLISION` is textual overlap, not merge simulation.
- Reading another process's cwd can be denied on macOS.

## Deliberately deferred

Topology/map view, activity timeline, cleanup execution, control actions, semantic collision
detection, PR/CI integration, burn-rate forecasting, numeric health scores, telemetry.
`PRODUCT-THESIS.md` records why each was cut.

## Testing

Deterministic throughout. Git behaviour is tested against **real repositories built by real git**
in `tmp_path` — a tool whose job is reading git state cannot be tested against mocks. Provider
adapters run against captured synthetic fixtures. Tests touching the real machine are marked
`live` and excluded from CI.

Agent 2 verified its own tests were not decorative by mutating the implementation five ways —
naive `startswith` containment, path convention counted as a live owner, strongest-basis filter
removed, liveness ignoring `create_time`, `--no-optional-locks` dropped — and confirmed each was
caught. Agent 1 proved its capability-matrix test fails in both directions.

## Dogfood results

Run against the machine that built it, with real agents running.

**Correctly found, on real data:** live Claude processes with correct pids, cwds, branches and
dirty counts; a worktree whose owning process had been killed, reported `UNCLAIMED` with its two
uncommitted files; two live agents in one worktree reported `SHARED`/CRITICAL; three interactive
sessions genuinely sharing one repository root reported `SHARED`/CRITICAL; and eight worktrees
across unrelated repositories holding uncommitted changes with no live owner — information the
machine's owner did not have.

**Eight defects the dogfood, integration and fresh-install checks found that no single agent could see:**

1. Three agents in one repository root raised a **false CRITICAL** on every nested worktree,
   from a 0.45-confidence ancestor claim. Ancestor evidence now yields `UNKNOWN`.
2. Two Claude background sessions counted as live owners, producing a second false CRITICAL.
   Verified dead: daemon `not running`, `control.sock: unreachable`, roster **13.6 days stale**,
   no process backing either id. `SHARED` now requires two confirmed-alive claimants.
3. `--root` was not exclusive: `config.scan_process_cwds` was declared but never read, so a
   three-directory request scanned thirteen repositories.
4. The capability matrix printed Claude tokens ❌ while the same run emitted real Claude token
   metrics — the tool contradicted itself on screen.
5. `AgentProcess.to_json()` returned `cmdline` as a tuple, so schema validation failed from an
   installed wheel while passing in a source checkout. Found only by installing the wheel into a
   clean venv.
6. A **third** false CRITICAL: the correlator populated `Ownership.competing` on `UNKNOWN`
   records, violating the model's own stated contract that a non-empty `competing` implies
   `SHARED`. The risk rule was reading the contract correctly; the producer was breaking it.
7. When a worktree was held by two bare processes the provider never reported, the risk rule
   filtered claimants on session id alone — so the recorded owner vanished from the count and
   from `Risk.subjects`, and the most severe warning the tool can produce named one of the two
   colliding agents instead of both.
8. The unattributed cost bucket reported `~0.0` for a record whose model could not be priced,
   because a zero-token guard skipped the model before it could be recorded as unpriced. A zero
   is a value, so the layer's own "never emit a number you cannot support" test did not see it.

**Kill criterion cleared, independently of the test suite.** `PRODUCT-THESIS.md` named
interference with a live agent as the failure that would end the project. A full scan across
worktrees a live agent was using left both index files byte-identical in mtime and size, left
`git status` unchanged, and left no lock files.

**Performance**, measured on WSL over DrvFs — the slow case for git: full collect **2.56 s**, of
which **1.18 s is the `claude agents --json` CLI itself**.

## Recommended v0.2

1. PR and CI state via `gh` when present — the one thing Agent View shows that rollcall does not.
2. Fill in one real Gemini or Copilot adapter, to prove the plugin interface on a provider not
   designed against.
3. `--watch` mode.
4. A second real provider adapter — Gemini or Copilot — to prove the interface against a
   provider it was not designed around.

Not before those: the map view, the timeline, or anything that writes.

## Launch strategy

Lead with the orphan count, not with the dashboard. The demo is one command producing one
sentence the developer did not know. Submit to `hesreallyhim/awesome-claude-code` (53,451★,
which has a resource-submission issue template) and post where parallel-agent workflows are
already discussed. Do **not** frame it against usage monitors; the README already defers to them
by name, and that deference is the credibility.

## Recommended GitHub topics

`claude-code` · `codex` · `ai-agents` · `git-worktree` · `developer-tools` · `observability` ·
`cli` · `local-first` · `python` · `agent-orchestration`

## Ten communities where this could legitimately fit

1. `hesreallyhim/awesome-claude-code` — 53,451★, accepts resource submissions
2. r/ClaudeAI — ~747,000 members
3. r/ClaudeCode
4. r/AI_Agents
5. `anthropics/claude-code` discussions — the orphan behaviour is documented there
6. `openai/codex` discussions — issue #24197 asks for local session visibility
7. `jazzyalex/agent-sessions` — adjacent, non-competing, cross-platform gap
8. `clash-sh/clash` — complementary: it predicts conflicts, this finds owners
9. `kunchenguid/treehouse` — worktree pool manager; observing pools it did not create
10. `andyrewlee/awesome-agent-orchestrators` — with the caveat that this is not an orchestrator

## Five launch headlines

1. "Which of your AI agents owns this worktree? And is it still alive?"
2. "I found 8 worktrees on my machine with uncommitted changes and no agent working on them"
3. "Anthropic's docs say to remove leftover worktrees by hand. This finds them."
4. "Your agents each know what they're doing. Nothing knows what they're all doing."
5. "A roll call for AI coding agents — and the work nobody answered for"

## Flagship screenshot

`docs/demo.png`: the terminal table, with `SHARED` at the top, `UNCLAIMED` beneath it, and the
closing line *"1 worktree holds uncommitted changes and no live process owns it."* Every value
in it is real.

## Overall evaluation

| Dimension | Score | Why |
|---|:--:|---|
| Usefulness | 8/10 | Solves a vendor-documented problem with a manual remedy today; useless below ~4 agents, and says so |
| Novelty | 7/10 | The join is genuinely unoccupied; every component is commodity |
| Polish | 8/10 | Two UIs, six docs, honest capability matrix, no build step |
| Reliability | 8/10 | 680 tests, real git fixtures, mutation-checked, read-only proven four ways |
| Adoption potential | 6/10 | Crowded space, a 28,000★ neighbour, and the audience is narrow by design |
| Differentiation | 8/10 | One sentence nobody else can print |
| Remaining technical risk | Medium | Provider formats are undocumented and will drift; three adapters are stubs; ownership heuristics will meet setups this machine did not have |

**The honest summary:** the novelty gate did the heavy lifting. It killed the name, cut six
features, and reduced a three-layer product to one defensible sentence. What survived is small,
verifiable, and does one thing nothing else does. The largest risk is not competition — it is
that provider session formats are undocumented implementation details that can change without
notice, which is why every adapter declares what it verified and when.
