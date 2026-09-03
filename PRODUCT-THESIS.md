# PRODUCT-THESIS.md — rollcall

Written after [NOVELTY.md](NOVELTY.md), before any architecture. Its job is to delete features.

---

## Who is this for?

**Not** a developer running one agent. That person opens a terminal and looks at it. Every feature
below is worthless to them and they are not the audience.

The audience is a developer who has crossed the threshold where **parallel agent work exceeds
working memory**. Concretely, from observing a real machine on 2026-09-03: three live `claude`
processes, two background sessions with no PID, one Codex app-server, two `.claude/worktrees/`
entries in one repo, across 22 project directories.

| Agents in flight | What actually hurts | Does this tool help? |
|---|---|---|
| **1** | Nothing. You are looking at it. | **No.** Do not install it. |
| **2–3** | "Which terminal was the auth one?" | Barely. `claude agents` covers it. |
| **4–8** | Which worktree belongs to what; dirty trees you forgot; two agents in one file | **Yes. This is the product.** |
| **10+** | All of the above, plus quota exhaustion mid-flight and worktrees outliving their agents | Yes, and the orphan count becomes the headline number |

The honest statement of applicability — which belongs in the README, not buried here — is that
**below about four concurrent agents this tool is not worth installing.**

## The five highest-value workflows

Ranked by (frequency × cost when it goes wrong × how badly existing tools cover it).

1. **"Is there work sitting here that nobody is doing?"**
   A dirty worktree whose owning process is dead. Vendor-documented, currently remedied by hand.
   No existing tool can compute it, because it requires the process table *and* git *and* session
   metadata. **This is the product.**
2. **"Which agent owns this directory?"**
   Answered today by reading terminal scrollback. Cheap to answer correctly, constantly needed.
3. **"Are two agents about to collide?"**
   Same file modified in two live worktrees. Weaker than clash's pairwise merge simulation, and the
   README says so — but it is free once the graph exists.
4. **"Where was I working on X?"**
   Search across sessions, repos, branches, worktrees and changed files. Cheap once the graph
   exists; genuinely useful at 10+ agents.
5. **"How much of this week's capacity is this workload burning?"**
   Deliberately last. Incumbents do it better. Included only where it can be *attributed to the
   graph* — cost per worktree, which incumbents cannot produce.

## Feature triage

Aggressive by instruction. The default is REMOVE.

### MUST HAVE — v0.1 ships or it is not a product

| Feature | Why |
|---|---|
| Process discovery (cross-platform, `psutil`) | The join has no left-hand side without it |
| Claude adapter via `claude agents --json` | Authoritative, structured, already verified working |
| Codex adapter via `~/.codex` session index + process match | Second provider is what makes it provider-neutral rather than another Claude tool |
| Repo + worktree + branch + dirty + ahead/behind | The right-hand side of the join |
| **Ownership correlation with a stated basis** | The product |
| **Liveness verification, PID-reuse safe** | An orphan check that trusts a stale PID is worse than none |
| `UNCLAIMED` / `ACTIVE` / `IDLE` / `SHARED` / `UNKNOWN` states | The output |
| Per-field provenance | The honesty differentiator, and mechanically enforced |
| CLI table view + `--json` | Where the value actually lands |
| Local web UI, table-first | Asked for; also the screenshot |
| Read-only guarantee, enforced and tested | Non-negotiable; it reads other agents' live working directories |
| Secret redaction in command lines | Command lines routinely carry keys |

### SHOULD HAVE — v0.1 if it does not delay the above

Same-file collision between live worktrees; stale-base detection; multi-repo aggregation; search;
thin usage read with provenance; categorical health.

### LATER — designed for, not built

v0.2 PR/CI (GitHub via `gh` if present) · v0.3 timeline · v0.4 cleanup *recommendations*, never
execution · v0.5 semantic collision (tree-sitter) · v0.6 forecasting · v1.0 control actions.

### REMOVE — cut now, with reasons

| Cut | Reason |
|---|---|
| Map / topology view | Prettiest thing to build, least useful. The brief itself says do not sacrifice the table for it |
| Numeric health score /100 | Invented precision. Categorical health is honest; a 72/100 is not |
| Burn-rate forecasting | Two incumbents with 8,673★ and 1,920★ do it better |
| Full usage dashboard | Same |
| Agent launching / dispatch | Contradicts the core principle |
| Cleanup execution | Never delete another agent's uncommitted work |
| Semantic collision | Cannot be claimed until implemented |
| Cloud sync, accounts, telemetry | Local-first is a promise, not a setting |
| Gemini / Copilot / OpenCode adapters | `~/.gemini` and `~/.copilot` exist on the test machine but **their live-session semantics were not verified**. Shipping an unverified adapter is fabricating a capability. They ship as declared-unsupported stubs with a documented contribution path |

## The 10-second demo

One command in a terminal, no config, no keys, no network:

```
$ rollcall

  4 agents live · 7 worktrees · 3 repos                          rollcall 0.1.0

  ● ACTIVE     api-gateway-fix     claude/interactive  pid 3754467   main            clean
  ● ACTIVE     search-refactor     claude/interactive  pid 3756076   feat/search-v2  3 files
  ○ IDLE       auth-tests          codex               pid 3783212   fix/auth-tests  clean
  ! UNCLAIMED  .claude/worktrees/billing-retry         fix/billing-retry            11 files
  ! UNCLAIMED  .claude/worktrees/csv-export            feat/csv-export               2 files

  2 worktrees hold uncommitted changes and no live process owns them.
```

The reason this works as a demo is the last line. Everything above it is a nicer `ps`. The last
line is a fact about the machine that **no other tool can currently produce**, and the developer
did not know it before running the command.

The screenshot must be of a real machine. If a run produces zero unclaimed worktrees, the
screenshot shows zero — labelled clearly, never staged.

## What would prove this thesis wrong

Stated up front so the final review can check it:

1. If, on a real multi-agent machine, `UNCLAIMED` is always empty, the flagship finding is a
   non-event and this should ship as a `ps`-for-agents utility with a much smaller claim.
2. If ownership cannot be established for most worktrees, the output is a wall of `UNKNOWN` and the
   join does not pay for itself.
3. If reading git state in a worktree an agent is actively using interferes with that agent, the
   tool is harmful and must not ship.

Item 3 is the one that would kill the project outright, and it is why every git read is
`--no-optional-locks` and why read-only behaviour is enforced in tests rather than promised in prose.
