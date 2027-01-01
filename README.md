<div align="center">
<img src="https://raw.githubusercontent.com/jimmyjames177414/rollcall/main/docs/banner.jpg" alt="jimmyjames177414" width="100%">

# rollcall

**Finds the git worktree full of uncommitted work whose owning agent process is already dead.**

[![ci](https://github.com/jimmyjames177414/rollcall/actions/workflows/ci.yml/badge.svg)](https://github.com/jimmyjames177414/rollcall/actions/workflows/ci.yml)
[![license: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![python: 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)

</div>

https://github.com/user-attachments/assets/bc1a3346-230d-4ff9-9c19-36c5e853ea4b

<p align="center"><sub>74 seconds: four agents work in four folders, one window is closed, and rollcall finds the six changed files it left behind. The output shown is from a real run with Claude Code sessions in a made-up project. The voices are computer-made.</sub></p>

That state is not a hypothesis. It is in Anthropic's own documentation:

> "Deleting a session in agent view removes the worktree Claude created for it, but some
> deletes keep the worktree or leave its directory on disk, so leftover directories can
> accumulate."
> Source: [Claude Code docs, Agent View](https://code.claude.com/docs/en/agent-view)

rollcall finds the ones that are still in `git worktree list`. A directory that git no longer
recognizes is not in that list, so rollcall does not show it either.

```bash
uvx --from "git+https://github.com/jimmyjames177414/rollcall" rollcall --demo
```

```
  5 agents live · 1 background session · 8 worktrees · 3 repos                      rollcall 0.1.0

  ● ACTIVE     …de/worktrees/search-v2  claude/interactive  pid 48990    feat/search-v2    3 files
  ! UNCLAIMED  …e/worktrees/rate-limit  -                   -            feat/rate-limit   11 files
  ? UNKNOWN    .worktrees/ledger-fix    -                   -            …ledger-rounding  2 files

  1 worktree holds uncommitted changes and no live process owns it.
  1 worktree could not be attributed to any session.
```

`--demo` renders a bundled synthetic snapshot and says so in a header. The excerpt above leaves
that out, together with five of the eight rows and the notes at the end. Drop the flag and it reads this machine. Nothing is written, nothing is sent, and no
account, hook, wrapper or config file is involved.

<img src="https://raw.githubusercontent.com/jimmyjames177414/rollcall/main/docs/demo.png" alt="rollcall terminal output" width="100%">

The findings at the bottom are the point. Everything above them is a nicer `ps`.

## Why one source cannot answer this

Every comparable tool reads exactly one source. rollcall reads three and joins them, and
the interesting states exist only in the join.

```mermaid
flowchart LR
  P["OS process table<br/>pid, creation time, cwd"] --> J{{"ownership join"}}
  S["provider session metadata<br/>Claude agent list, Codex session files"] --> J
  G["git worktree list<br/>branch, dirty, ahead / behind"] --> J
  J --> A["ACTIVE<br/>a live process owns this worktree"]
  J --> U["UNCLAIMED<br/>uncommitted changes, no live owner"]
  J --> K["UNKNOWN<br/>no basis strong enough to claim one"]
```

Take away any one input and `UNCLAIMED` becomes uncomputable. Without the process table you
cannot know the owner died; without git you cannot know the work was left dirty; without
session metadata you cannot say which agent it was.

| Tool | Reads | Can it tell you a dirty worktree has no live owner? |
|---|---|---|
| Usage monitors | billing / token files | No: no model of a worktree |
| Session dashboards | session files | No: never looks at the process table or git |
| Worktree managers | worktrees **they created** | No: blind to worktrees made any other way |
| Conflict detectors | git worktrees | No: no concept of *which agent* holds one |
| **rollcall** | **process table + session metadata + git** | **Yes** |

The closest cross-provider tool, [`agent-sessions`](https://github.com/jazzyalex/agent-sessions),
is macOS-only, does not read the process table, and has no git functionality. Its setup
guidance tells you to *rename your terminal windows* so you can tell repos apart. That is the
correlation rollcall computes.

## Every number says where it came from

Four coding agents expose four different things. A tool that renders an inferred dollar figure
with the same weight as a vendor-reported token count is lying by layout, so every value
carries how it was obtained:

| Label | Meaning |
|---|---|
| `PROVIDER_REPORTED` | The provider said so |
| `OBSERVED` | Read from the OS or git directly |
| `DERIVED` | Computed by a rule with no free parameters |
| `ESTIMATED` | Uses an assumption that could be wrong; renders with a `~` and states the assumption |
| `UNAVAILABLE` | Not exposed. Shown as `-`, never as `0`, never quietly omitted |

The same rule governs ownership. It is a **claim with a recorded basis**, never a fact:

| Basis | Confidence |
|---|---:|
| Provider named this directory for that session | 0.95 |
| A live process's cwd is inside the worktree | 0.85 |
| A live process's cwd *contains* the worktree | 0.45 |
| The path looks like `.claude/worktrees/<name>` | 0.25 |

That last one is evidence about a worktree's origin, never about a live owner. It outlives the
process that created it, which is exactly the case it must not be mistaken for. `UNKNOWN` is a
real answer and is reported as one.

Liveness is PID-reuse safe. A pid is not an identity: a process counts as alive only when
its pid *and* its creation time still match. An orphan check that trusts a stale pid reports
dead agents as alive, which is worse than not checking at all.

## What it will not do

- **Never writes to a repository.** Every git call carries `--no-optional-locks`, because it
  reads working directories that live agents are using. Enforced by a test that greps the
  source, inspects every call site, blocks dynamically-built write commands at runtime, and
  asserts a real scan leaves the index byte-identical.
- **Never launches, resumes, kills or controls an agent.** Observation only.
- **Never deletes a worktree.** It will tell you one looks abandoned. Acting is yours.
- **Never keeps or shows your conversations.** Session *titles* are metadata and are read. Of the
  session files themselves it keeps only the model name and the token counters.
- **Never sends anything anywhere.** The web UI binds `127.0.0.1`, vendors all its CSS and JS,
  and works with the network cable out.

## For usage and quota, use something else

Not false modesty. [Claude-Code-Usage-Monitor](https://github.com/Maciek-roboblog/Claude-Code-Usage-Monitor)
(8,673★), [token-monitor](https://github.com/Javis603/token-monitor) (1,920★, 33+ tools),
[claude-usage](https://github.com/phuryn/claude-usage) (2,196★) and
[agent-sessions](https://github.com/jazzyalex/agent-sessions) (841★) are all better at it.
rollcall's usage layer exists for one thing they structurally cannot do: attributing
consumption to a worktree. Everything else it reports about usage is a courtesy.

## The local web UI

The same snapshot, in a browser, on `127.0.0.1`, with every asset vendored:

```bash
uvx --from "rollcall[web] @ git+https://github.com/jimmyjames177414/rollcall" rollcall serve
```

<img src="https://raw.githubusercontent.com/jimmyjames177414/rollcall/main/docs/web.png" alt="rollcall web UI" width="100%">

## Commands

```bash
rollcall                 # the roll call
rollcall risks           # only what needs attention
rollcall worktrees       # one row per worktree
rollcall sessions        # one row per provider session
rollcall providers       # what each adapter can and cannot do
rollcall search oauth    # where was I working on this?
rollcall serve           # local web UI on 127.0.0.1
rollcall --json          # the whole snapshot
rollcall --demo          # bundled synthetic snapshot, clearly labelled
```

## The snapshot is the whole API

`rollcall --json` emits one complete read of the machine, validated against
[`schemas/snapshot.schema.json`](schemas/snapshot.schema.json) by a checker that pulls in no
third-party dependency. Every provenance label and every ownership basis is in there, so
anything the terminal shows can be recomputed by something else.

Exit codes carry the headline, which is what makes it usable unattended:

| Code | Meaning |
|---:|---|
| `0` | No CRITICAL or HIGH finding. A folder whose owner is `UNKNOWN` does not raise one, so read the headline too |
| `2` | At least one CRITICAL or HIGH finding; a dirty worktree with no live owner is one |

```bash
# .git/hooks/pre-push: don't push while work is stranded in another worktree
rollcall risks || exit 1
```

## Install

Nothing here is published to a package index. Run it straight from git:

```bash
# one-off, no install
uvx --from "git+https://github.com/jimmyjames177414/rollcall" rollcall

# with the local web UI
uvx --from "rollcall[web] @ git+https://github.com/jimmyjames177414/rollcall" rollcall serve
```

Python 3.10+. One required dependency (`psutil`); the `web` extra adds Starlette and Uvicorn.
For a checkout you can hack on, see [CONTRIBUTING.md](CONTRIBUTING.md).

## What each provider actually exposes

| Provider | Sessions | Process | Live state | Model | Tokens | Cost | Quota |
|---|---|---|---|---|---|---|---|
| **Claude Code** | ✅ `claude agents --json` | ✅ | ✅ | ✅ | ✅ | ❌ | ❌ |
| **Codex** | ✅ session files + process match | ✅ | ❌ | ✅ | ✅ | ❌ | ✅ |
| Gemini CLI | ❌ declared unsupported | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| Copilot CLI | ❌ declared unsupported | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| OpenCode | ❌ declared unsupported | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |

Those three stubs are honest absences, not oversights: their live-session semantics were not
verified, and shipping an adapter that guesses would be fabricating a capability. They are
[good first issues](CONTRIBUTING.md#good-first-issues).

Claude background sessions expose no pid, so their owner cannot be liveness-checked.
rollcall says so rather than inventing one.

## Platforms, and the WSL blind spot

Linux, macOS, Windows and WSL. CI runs the suite on all three OSes, on Python 3.10 and 3.13.

WSL is a first-class caveat. Windows-side processes are not in `/proc`, so an agent started in
Windows Terminal is invisible to a rollcall running in WSL, and the reverse. Reporting
"0 agents" without saying why would be this tool's worst failure mode, so it is detected and
printed as a limitation on every run that hits it.

## Read next

- [NOVELTY.md](NOVELTY.md): the prior-art gate, run before any code was written. It renamed
  this project and cut six planned features. It includes what competitors do better.
- [PRODUCT-THESIS.md](PRODUCT-THESIS.md): who this is for, and what would prove it wrong.
- [docs/ownership.md](docs/ownership.md): the join, in detail.
- [docs/risks.md](docs/risks.md): every rule and every threshold.
- [docs/providers.md](docs/providers.md): what was verified, and how.
- [docs/ui.md](docs/ui.md): what the terminal and web renderers show, and why.
- [SECURITY.md](SECURITY.md): an exhaustive list of what is read.

## When not to use this

Below about four concurrent agents, open a terminal and look at it. This earns its place when
parallel work exceeds working memory, not before.

---

<div align="center">
<img src="https://raw.githubusercontent.com/jimmyjames177414/rollcall/main/docs/avatar.png" width="80" alt="jimmyjames177414">

**[@jimmyjames177414](https://github.com/jimmyjames177414)** · Apache-2.0
</div>
