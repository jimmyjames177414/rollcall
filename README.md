<div align="center">
<img src="https://raw.githubusercontent.com/jimmyjames177414/rollcall/main/docs/banner.jpg" alt="jimmyjames177414" width="100%">

# rollcall

**Your agents each know what they are doing. Nothing knows what they are *all* doing.**
</div>

## WHAT IS THIS?

A read-only roll call of the AI coding agents already running on your machine. It maps every
live process to the provider session, git repository, worktree and branch it is working in,
and names the work **nobody** is working on.

No wrapper. No hooks. No config file. No account. Nothing leaves the machine.

```bash
uvx rollcall
```

## WHY DOES IT EXIST?

Run four Claude Code and Codex sessions across a few worktrees and, within a day, your
machine holds more parallel work than you can hold in your head. The specific failure this
targets is **a worktree with uncommitted changes whose owning process has exited.**

That is not a hypothesis. It is in Anthropic's own documentation, and today the remedy is
manual:

> "Deleting a session in agent view removes the worktree Claude created for it, but some
> deletes keep the worktree or leave its directory on disk, so leftover directories can
> accumulate. Directories git no longer recognizes don't appear in `git worktree list`, so
> **remove those by hand**."
> — [Claude Code docs, Agent View](https://code.claude.com/docs/en/agent-view)

## SHOW ME IT WORKING

<img src="https://raw.githubusercontent.com/jimmyjames177414/rollcall/main/docs/demo.png" alt="rollcall terminal output" width="100%">

The last line is the point. Everything above it is a nicer `ps`.

## THE ONE THING NOTHING ELSE DOES

Every comparable tool reads **one** source. rollcall reads three and joins them.

| Tool | Reads | Can it tell you a dirty worktree has no live owner? |
|---|---|---|
| Usage monitors | billing / token files | No — no model of a worktree |
| Session dashboards | session files | No — never looks at the process table or git |
| Worktree managers | worktrees **they created** | No — blind to worktrees made any other way |
| Conflict detectors | git worktrees | No — no concept of *which agent* holds one |
| **rollcall** | **process table + session metadata + git** | **Yes** |

The closest cross-provider tool, [`agent-sessions`](https://github.com/jazzyalex/agent-sessions),
is macOS-only, does not read the process table, and has no git functionality — its setup
guidance tells you to *rename your terminal windows* so you can tell repos apart. That is the
correlation rollcall computes.

## HONESTY IS THE FEATURE

Four coding agents expose four different things. A tool that renders an inferred dollar
figure with the same weight as a vendor-reported token count is lying by layout, so every
value carries how it was obtained:

| Label | Meaning |
|---|---|
| `PROVIDER_REPORTED` | The provider said so |
| `OBSERVED` | Read from the OS or git directly |
| `DERIVED` | Computed by a rule with no free parameters |
| `ESTIMATED` | Uses an assumption that could be wrong — renders with a `~` and states the assumption |
| `UNAVAILABLE` | Not exposed. Shown as `-`, never as `0`, never quietly omitted |

The same rule governs ownership. It is a **claim with a recorded basis**, never a fact:

| Basis | Confidence |
|---|---:|
| Provider named this directory for that session | 0.95 |
| A live process's cwd is inside the worktree | 0.85 |
| A live process's cwd *contains* the worktree | 0.45 |
| The path looks like `.claude/worktrees/<name>` | 0.25 |

That last one is evidence about a worktree's **origin**, never about a live owner — it
outlives the process that created it, which is exactly the case it must not be mistaken for.
`UNKNOWN` is a real answer and is reported as one.

**Liveness is PID-reuse safe.** A pid is not an identity: a process counts as alive only when
its pid *and* its creation time still match. An orphan check that trusts a stale pid reports
dead agents as alive, which is worse than not checking.

## WHAT IT WILL NOT DO

- **Never writes to a repository.** Every git call carries `--no-optional-locks`, because it
  reads working directories that live agents are using. Enforced by a test that greps the
  source, inspects every call site, blocks dynamically-built write commands at runtime, and
  asserts a real scan leaves the index byte-identical.
- **Never launches, resumes, kills or controls an agent.** Observation only.
- **Never deletes a worktree.** It will tell you one looks abandoned. Acting is yours.
- **Never reads your conversations.** Session *titles* are metadata and are read. Session
  *bodies* are not.
- **Never sends anything anywhere.** The web UI binds `127.0.0.1`, vendors all its CSS and
  JS, and works with the network cable out.

## FOR USAGE AND QUOTA, USE SOMETHING ELSE

Not false modesty — [Claude-Code-Usage-Monitor](https://github.com/Maciek-roboblog/Claude-Code-Usage-Monitor)
(8,673★), [token-monitor](https://github.com/Javis603/token-monitor) (1,920★, 33+ tools),
[claude-usage](https://github.com/phuryn/claude-usage) (2,196★) and
[agent-sessions](https://github.com/jazzyalex/agent-sessions) (841★) are all better at it.
rollcall's usage layer exists for one thing they structurally cannot do: attributing
consumption **to a worktree**. Everything else it reports about usage is a courtesy.

## THE LOCAL WEB UI

```bash
rollcall serve
```

<img src="https://raw.githubusercontent.com/jimmyjames177414/rollcall/main/docs/web.png" alt="rollcall web UI" width="100%">

## COMMANDS

```bash
rollcall                 # the roll call
rollcall risks           # only what needs attention
rollcall worktrees       # one row per worktree
rollcall providers       # what each adapter can and cannot do
rollcall search oauth    # where was I working on this?
rollcall serve           # local web UI on 127.0.0.1
rollcall --json          # the whole snapshot
rollcall --demo          # bundled synthetic snapshot, clearly labelled
```

Exit code `2` means something needs a human, so `rollcall` works in a pre-push hook.

## PROVIDER SUPPORT, STATED HONESTLY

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

**Claude background sessions expose no pid**, so their owner cannot be liveness-checked.
rollcall says so rather than inventing one.

## PLATFORMS

Linux, macOS, Windows and WSL. CI runs the suite on all three OSes across Python 3.10–3.13.

**WSL is a first-class caveat, not a footnote.** Windows-side processes are not in `/proc`,
so an agent started in Windows Terminal is invisible to a rollcall running in WSL, and the
reverse. Reporting "0 agents" without saying why would be this tool's worst failure mode, so
it is detected and reported.

## INSTALL

```bash
uvx rollcall              # no install
pip install rollcall      # CLI
pip install 'rollcall[web]'  # CLI + local web UI
```

Python 3.10+. One required dependency (`psutil`).

## READ NEXT

- [NOVELTY.md](NOVELTY.md) — the prior-art gate, run before any code was written. It renamed
  this project and cut six planned features. It includes what competitors do better.
- [PRODUCT-THESIS.md](PRODUCT-THESIS.md) — who this is for, and what would prove it wrong.
- [docs/ownership.md](docs/ownership.md) — the join, in detail.
- [docs/risks.md](docs/risks.md) — every rule and every threshold.
- [docs/providers.md](docs/providers.md) — what was verified, and how.
- [SECURITY.md](SECURITY.md) — an exhaustive list of what is read.

## WHEN NOT TO USE THIS

Below about four concurrent agents, open a terminal and look at it. This earns its place when
parallel work exceeds working memory, not before.

---

<div align="center">
<img src="https://raw.githubusercontent.com/jimmyjames177414/rollcall/main/docs/avatar.png" width="80" alt="jimmyjames177414">

**[@jimmyjames177414](https://github.com/jimmyjames177414)** · Apache-2.0
</div>
