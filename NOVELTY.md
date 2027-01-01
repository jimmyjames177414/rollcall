# NOVELTY.md: rollcall (working title: "AgentScope")

Novelty gate completed 2026-09-03, **before any code was written**, and re-run after implementation. Every star count, date and
quotation below was fetched from the GitHub API, the vendor's own documentation, or observed
directly on the author's machine on that date. This project was renamed and substantially
narrowed as a result.

---

## 1. Problem being solved

A developer runs several coding agents at once: a few Claude Code sessions, a Codex session, some
background sessions, each in its own git worktree. Within a day the machine holds more parallel work
than the developer can hold in their head:

- which session owns which worktree
- whether the process that owned it is still alive
- which worktrees still contain uncommitted changes nobody is working on
- which agents are touching the same file
- how much of the week's quota this is all burning

The failure this project targets is specific and vendor-documented: **work that no live agent owns.**

## 2. Closest existing products

Fetched from the GitHub API on 2026-09-03. This is not a survey of adjacent ideas; each row is
something a user could install instead of this project.

| Project | Stars | Last push | What it does | Needs you to launch through it? |
|---|---:|---|---|---|
| **Claude Code Agent View** (built in) | - | shipping | `claude agents`, one screen for every Claude session: name, activity, age, state, optional PR link | no |
| [Maciek-roboblog/Claude-Code-Usage-Monitor](https://github.com/Maciek-roboblog/Claude-Code-Usage-Monitor) | 8,673 | 2026-07-05 | Real-time usage, burn rate, predicted cutoff | no |
| [agentscope-ai/agentscope](https://github.com/agentscope-ai/agentscope) | 30,569 | 2026-09-03 | Alibaba DAMO multi-agent framework. **Owns the name.** | n/a |
| [phuryn/claude-usage](https://github.com/phuryn/claude-usage) | 2,196 | 2026-07-10 | Local token/cost/session dashboard + VS Code sidebar | no |
| [Javis603/token-monitor](https://github.com/Javis603/token-monitor) | 1,920 | 2026-09-03 | Usage + limits across 33+ tools incl. Claude Code, Codex, Cursor, OpenCode | no |
| [kunchenguid/treehouse](https://github.com/kunchenguid/treehouse) | 1,597 | 2026-09-02 | Worktree pool manager, "automatic detection of in-use worktrees" | yes, pool under `~/.treehouse/` |
| [disler/claude-code-hooks-multi-agent-observability](https://github.com/disler/claude-code-hooks-multi-agent-observability) | 1,529 | 2026-02-08 | Real-time agent monitoring via hook events | yes, you install hooks |
| [simple10/agents-observe](https://github.com/simple10/agents-observe) | 666 | 2026-09-02 | Real-time session/multi-agent observability, replay, token stats | no |
| [nekocode/agent-worktree](https://github.com/nekocode/agent-worktree) | 276 | 2026-08-25 | Create worktree → run agent → merge → clean up | **yes** |
| [jazzyalex/agent-sessions](https://github.com/jazzyalex/agent-sessions) | 841 | 2026-09-02 | **The closest cross-provider tool.** Browse/search/resume sessions across Codex, Claude Code, Cursor, Gemini, Copilot CLI, OpenCode and more, with live per-session quota burn against 5h/weekly windows. **macOS only; no process table; no git.** | no |
| [PixelPaw-Labs/codex-trace](https://github.com/PixelPaw-Labs/codex-trace) | 96 | 2026-09-02 | Codex session log viewer and live tail | no |
| [dlupiak/claude-session-dashboard](https://github.com/dlupiak/claude-session-dashboard) | 66 | 2026-09-03 | Parses `~/.claude` JSONL: which agents ran, in what order, context per step | no |
| [clash-sh/clash](https://github.com/clash-sh/clash) | 63 | 2026-07-17 | Detects merge conflicts between all worktree pairs during development | yes, guard writes via hooks |
| [BloopAI/vibe-kanban](https://github.com/BloopAI/vibe-kanban) | 28,000 | 2026-04-24 | The largest project in this space. Kanban board → workspaces → 10+ agents (Claude Code, Codex, Gemini, Copilot, Amp, Cursor, OpenCode, Droid, Qwen). Has *"orphan and expired workspace cleanup"*, for workspaces **it created**. | yes, plan on a board, launch workspaces |
| [Latencius/agentgrid](https://github.com/Latencius/agentgrid) | 1 | 2026-04-01 | Unified dashboard for Claude Code / Gemini / Codex; assign tasks, track cost | yes, orchestrator |
| VS Code Agent Sessions | - | shipping | All agents appear in one Agent Sessions view; delegate and compare | yes |

## 3. Feature comparison

| Capability | Agent View | Usage monitors | Session dashboards | Worktree managers | clash | this |
|---|:--:|:--:|:--:|:--:|:--:|:--:|
| List live agent sessions | ✅ Claude only | ❌ | partial (from files) | ❌ | ❌ | ✅ |
| Cross-provider | ❌ | ✅ | ❌ | ❌ | ❌ | ✅ |
| Token / quota / burn | ❌ | ✅ **best in class** | partial | ❌ | ❌ | thin, attributed |
| Worktree list | ❌ | ❌ | ❌ | ✅ own pool | ✅ | ✅ **any worktree** |
| Dirty / ahead / behind | ❌ | ❌ | ❌ | partial | ✅ | ✅ |
| **Process→session→worktree ownership** | ❌ | ❌ | ❌ | own pool only | ❌ | ✅ |
| **Owner-liveness (is the owner dead?)** | ❌ | ❌ | ❌ | ❌ | ❌ | ✅ |
| Cross-worktree conflict prediction | ❌ | ❌ | ❌ | ❌ | ✅ **better** | same-file only |
| Per-field provenance labels | ❌ | ❌ | ❌ | ❌ | ❌ | ✅ |
| Works with no hooks / no wrapper / offline | ✅ | ✅ | ✅ | ❌ | ❌ | ✅ |

## 4. Exact overlap: what is NOT novel here

Stated plainly, because most of the original concept is already shipped:

1. **Listing Claude sessions is a built-in feature.** `claude agents --json` returns `sessionId`,
   `cwd`, `kind`, `startedAt`, `name`, `state`, and `pid` for interactive sessions. Verified by
   running it. Agent View shipped 2026-05-11. Any "see all your Claude sessions" pitch is
   reimplementing a vendor feature.
2. **Usage, quota, burn rate and cost are thoroughly commoditised.** 8,673★ + 2,196★ + 1,920★, one
   of which already covers 33+ tools. This project will not win here and should not try.
3. Session transcript analysis is crowded: 1,529★ / 666★ / 66★.
4. Worktree management is crowded: treehouse 1,597★, agent-worktree 276★, and Claude Code has
   its own `--worktree` flag.
5. **Cross-worktree conflict detection exists and is better than what is planned here.** clash
   simulates a merge between *every pair* of worktrees. Same-file overlap, which is what this
   project does, is the weaker signal.
6. **Process-tree inspection is not an invention.** `ps -o ppid=`, `psutil`, and published guides for
   finding orphaned Claude processes all predate this.

## 5. Exact differentiation

One idea, stated narrowly enough to be falsifiable:

> **Every tool surveyed reads exactly one source. None of them performs the join.**

- Usage monitors read billing/JSONL files. They have no model of a worktree.
- Session dashboards read session files. They do not look at the OS process table or at git.
- Worktree managers know only the worktrees they created, under **their own root**.
- clash reads git worktrees but has no concept of *which agent* holds one.
- Agent View knows Claude sessions but shows no worktree path, no branch, no dirty state, no
  other provider.

Joining the OS process table ⟷ provider session metadata ⟷ `git worktree list` yields one state
that no single-source tool can compute:

> **A worktree with uncommitted changes whose owning process is no longer alive.**

This is not a hypothesised problem. Anthropic documents it, and the current remedy is manual:

> "Deleting a session in agent view removes the worktree Claude created for it, but some deletes
> keep the worktree or leave its directory on disk, so leftover directories can accumulate.
> Directories git no longer recognizes don't appear in `git worktree list`, so **remove those by
> hand**."
> Source: [Claude Code docs, Agent View](https://code.claude.com/docs/en/agent-view)

rollcall covers the ones git still lists. A directory git no longer recognizes stays a manual job.

The closest competitor's own documentation confirms the gap. `agent-sessions` covers more
providers than rollcall will and does per-session burn attribution better. It is macOS-only, it
does not read the OS process table, and it has no git functionality at all: no repositories,
branches, worktrees or uncommitted changes. Its setup guidance tells the user to *"Set the terminal
window title to the repo name"* so sessions can be told apart. That is the correlation rollcall
computes, performed by hand.

Supporting differentiators, in descending strength:

2. **Per-field provenance.** Every value carries how it was obtained (`PROVIDER_REPORTED`,
   `DERIVED`, `ESTIMATED`, `UNAVAILABLE`) with its source. No surveyed tool distinguishes a number
   the vendor reported from one it inferred from a price table. This is a small idea that is
   unusually load-bearing in a domain where four providers expose four different things.
3. **Ownership as a claim with a stated basis, never as a fact.** Ownership is asserted only with a
   recorded basis (`PROVIDER_REPORTED_CWD`, `PROCESS_CWD`, `PROCESS_CWD_ANCESTOR`,
   `PATH_CONVENTION`) and a confidence. `UNKNOWN` is a first-class answer.
4. **Observes work it did not create.** Every worktree tool found requires the worktree to have been
   created through it. This one reads worktrees regardless of origin.

Two things this deliberately does not claim:

- Not the first to detect an orphaned process, an orphaned worktree, or a merge conflict.
- Not better than the incumbents at usage tracking. The README will link to them by name.

### The problem got bigger while this was being built

Worktree isolation stopped being a power-user trick in August 2026: GitHub Copilot CLI shipped an
experimental `/worktree` command in its 3 August release train, Meta's Muse Code announcement on 5
August described parallel subagents, and Claude Code documents a `--worktree` flag with its own docs
page. Ordinary users are now being handed worktrees by their tools.

The same analysis notes what follows from that, independently of this project:

> "Git provides both a lock (`git worktree lock` with a reason string) and a prune path
> (`git worktree prune`, plus the `gc.worktreePruneExpire` configuration) — those exist because
> worktree metadata accumulates."
>
> "stale checkouts and their metadata will accumulate indefinitely" without automated pruning wired
> into cleanup processes.
> Source: [digitalapplied.com, *Worktree Isolation Became Table Stakes for Agent CLIs*](https://www.digitalapplied.com/blog/agent-cli-worktree-isolation-parallel-coding-agents)

Three independent sources now describe the same accumulation: Anthropic's docs, that analysis, and
the 28,000-star orchestrator that ships an `orphan and expired workspace cleanup` flag. All three
address worktrees the tool itself created. None of them looks at the process table.

## 6. Features competitors do better

Written down so the README cannot quietly imply otherwise:

| They do it better | Who | Why |
|---|---|---|
| Usage, cost, burn, prediction | Claude-Code-Usage-Monitor, token-monitor | Years of provider-specific work; 33+ tools |
| Conflict prediction | clash | Simulates pairwise merges; same-file overlap is strictly weaker |
| Claude session UX | Agent View (built in) | Vendor-internal state, and it can dispatch |
| Transcript replay | agents-observe | Full replay of multi-agent sessions |
| Worktree lifecycle | treehouse, agent-worktree | Create/merge/clean is out of scope here by design |
| Cross-provider session browsing and resume | agent-sessions | 12+ providers, full-text transcript search, resume command |
| Per-session burn attribution | agent-sessions | Live 5h/weekly windows, per-model pricing |

## 7. What could be uniquely combined

Live process table + provider session metadata + git worktree state, in one read-only snapshot,
with provenance on every field, for work the tool did not create, across providers, offline, with no
hooks and no configuration.

## 8. Claims we MUST NOT make

| Forbidden | Why false | Source |
|---|---|---|
| "See all your Claude sessions in one place" | That is Agent View, built into Claude Code since 2026-05-11 | code.claude.com/docs/en/agent-view |
| "First multi-agent observability tool" | 1,529★ / 666★ / 66★ predate this | GitHub API, 2026-09-03 |
| "Best usage and quota tracking" | 8,673★ and 1,920★ incumbents; one covers 33+ tools | GitHub API, 2026-09-03 |
| "First to detect worktree conflicts" | clash does pairwise merge simulation | clash-sh/clash |
| "First to find orphaned agent processes" | Published guides and `claude daemon status` predate this | claude-trace guides |
| "AgentScope" | 30,569★ Alibaba DAMO project owns the name and agentscope.io | GitHub API, 2026-09-03 |
| "The only cross-provider agent session tool" | `agent-sessions` covers more providers than we do | jazzyalex/agent-sessions, 841★ |
| "The first tool to clean up orphaned worktrees" | vibe-kanban ships orphan/expired workspace cleanup, and rollcall deletes nothing at all | BloopAI/vibe-kanban, 28,000★ |
| "Nobody else supports many agents" | vibe-kanban switches between 10+ coding agents | BloopAI/vibe-kanban |
| "First to attribute usage per session" | `agent-sessions` does live per-session burn against 5h and weekly windows | jazzyalex/agent-sessions |
| "Semantic collision detection" | Not implemented in v0.1. Not to be claimed until it is | - |
| "Orchestrates your agents" | It does not launch, dispatch or control anything | - |

Banned words: "first ever", "only", "unique", "revolutionary", "complete visibility".

## 9. Defensible positioning

**"Your agents know what they are doing. Nothing knows what they are *all* doing."**

Not a dashboard for one provider's sessions, not a usage tracker, not a worktree manager. A
read-only correlator that answers one question the single-source tools structurally cannot:
*who owns this work, and are they still alive?*

## 10. Recommendation: **RESHAPE, then GO**

The concept as proposed (three layers, discovery + usage + intelligence) is **largely already
built**, and the two layers with the most surface area are the two where incumbents are strongest.
Building all of it would produce a worse version of four existing tools.

Reshape:

- **CUT from v0.1:** topology/map view, timeline, cleanup execution, control actions, semantic
  collision detection, PR/CI integration, any attempt to compete on usage dashboards.
- **DEMOTE:** usage becomes a thin layer whose only job is *attribution to the graph*, "this
  worktree cost $X", which incumbents cannot do because they have no worktree model. The README
  links to them by name for everything else.
- **PROMOTE to flagship:** the ownership join and its derived states, with `UNCLAIMED` (dirty
  worktree, no live owner) as the headline finding.

## 11. Final check, after implementation

Re-run 2026-09-03 against the shipped build. Nothing changed the recommendation:

- The name is still free: PyPI `/simple/rollcall/` 404, npm 404, `github.com/jimmyjames177414/rollcall` 404.
- No competitor's star count moved materially, and no new entrant performs the join.
- One project was missed in round one and is now the largest in the table: **vibe-kanban, 28,000
  stars**. It reinforces rather than weakens the position. It is a kanban orchestrator whose
  cleanup covers the workspaces it created, and it does not read the process table.
- Did we accidentally build something generic? No, but the *usage* layer would have been, which is
  why it was cut to attribution-only and the README names four better tools by star count.

## 12. Recommended name

**`rollcall`**: a roll call establishes who is present and, more usefully, who is absent.

Checked 2026-09-03: PyPI `/simple/rollcall/` → 404 (free), `/simple/roll-call/` → 404,
npm `rollcall` → 404 (free), `github.com/jimmyjames177414/rollcall` → 404 (free). The most-starred
same-name GitHub repo is `withtally/rollcall` (77★, DAO governance), a different domain with no
package-registry conflict.

"AgentScope" is not available in any meaningful sense, and it was rejected on that basis.
