# Provider adapters

What rollcall reads for each coding agent, what it deliberately does not claim, and what a
new adapter has to prove before it ships.

Everything on this page marked *verified* was observed by running the command or reading the
directory on a real machine on **2026-09-03**. Everything else says so.

## Summary

| Provider | Status | Session list | pid | Live state | Model | Context | Tokens | Cost | Quota |
|---|---|---|---|---|---|---|---|---|---|
| **claude** | verified | `claude agents --json` | interactive only | yes, and background states are corroborated against `claude daemon status` | **yes** | no | **yes** | no | no |
| **codex** | verified | session files + process table | from the process table | **no** | **yes** | no | **yes** | no | **yes** |
| gemini | declared unsupported | – | – | – | – | – | – | – | – |
| copilot | declared unsupported | – | – | – | – | – | – | – | – |
| opencode | declared unsupported | – | – | – | – | – | – | – | – |

Each adapter returns a `ProviderCapabilities` saying exactly this, and the CLI and web UI
render it.

**A capability means "this provider exposes it and rollcall reads it" — not "my adapter
reads it".** Token counts are the case that makes the distinction matter: neither
`claude agents --json` nor any Codex command reports them, but both providers write them
into their session files and the usage layer reads them there, so `token_usage` is `True`
for both. See [usage-provenance.md](usage-provenance.md) for exactly what is read.

Two tests hold this in place. One asserts no adapter declares every capability `True`. The
other builds a synthetic machine, runs discovery and the usage layer over it, and asserts
every flag equals what those layers actually produced — in both directions, so a `False`
flag with a value on screen fails just as loudly as a `True` flag with nothing behind it.
The matrix drifted once before that test existed: the provider table said Claude token
counts were unobtainable while the same run printed five of them.

**`cost` is `False` for both, and stays that way.** Neither provider reports a cost. Any
dollar figure rollcall shows is `ESTIMATED` from a static, dated price table, which is a
property of rollcall rather than a capability of the provider — and on a machine whose
models are not in that table the figure is correctly `UNAVAILABLE`.

**`model_identification` is `True` for both**, and the MODEL column is populated to match.
Both providers record a real model id in files the adapters already open: `message.model` on
Claude assistant turns, `turn_context.model` in a Codex rollout — verified 2026-09-03 to be
`gpt-5.6-sol`, not the `model_provider` string `"openai"` that `session_meta` carries. A
session with nothing to read from — a background session, or a Codex process that matched no
session file — reports `UNAVAILABLE` with a note. There is no default model to fall back to.

## claude

**Source:** `claude agents --json`, run with the wall-clock budget from `Config.timeout_s`.

The command returns a JSON array with **two entry shapes that coexist**:

```jsonc
// background: an "id", no pid at all, live state under "state"
{"id":"…","cwd":"/path","kind":"background","startedAt":1784114831363,
 "sessionId":"…","name":"nightly-refactor","state":"blocked"}

// interactive: a "pid", live state under "status"
{"pid":4242,"cwd":"/path","kind":"interactive","startedAt":1788447878842,
 "sessionId":"…","name":"widget-main","status":"idle"}
```

`startedAt` is epoch **milliseconds**. `status`/`state` are normalised into `SessionState`,
and the provider's own word is always kept on `Session.raw_state`, so normalising is never
lossy.

**A background session's pid is `UNAVAILABLE`, never `0`.** Ownership and the orphan check
are built on pid identity; a fabricated pid would silently corrupt the one finding this tool
exists to produce. The cost is stated plainly in a `CollectionNote`: a worktree held only by
a background session cannot be liveness-checked.

Not exposed **by this command**: model, context size, token counts, cost, quota. The
scoping matters. Claude Code itself writes both the model and per-message token counters
into the session transcripts; the adapter reads the model and the usage layer reads the
counters, which is why `model_identification` and `token_usage` are `True` while
`context_usage` is not — a cumulative token count for a session is not the same thing as
how full its context window currently is, and nothing on the machine reports the latter.

Quota is `False` on evidence, not on caution: verified 2026-09-03, Claude Code writes no
machine-readable remaining-allowance figure and has no `usage` subcommand. A
`statusline-state.json` may exist, but it is written by a user's own `statusline.sh` rather
than by Claude Code, so reading it would produce a number that exists on one machine and is
fabricated on every other.

**Secondary source:** `~/.claude/projects/<encoded-path>/<session-uuid>.jsonl`
(`CLAUDE_CONFIG_DIR` relocates the root, and is honoured here because the usage layer
honours it — two layers disagreeing about where a provider's files live is a silent way to
report nothing and call it zero). Only two
things are taken from it, and the transcripts themselves are never read:

1. The file's modification time, used as `last_activity` (`OBSERVED`, with a note saying it
   is a file mtime rather than a provider-reported field).
2. The directory names, decoded back into repository paths for the git layer's zero-config
   root discovery.

### The model, and reading it cheaply

`claude agents --json` does not report a model. The transcripts do, on every `assistant`
record, and the adapter already opens those files for `last_activity`, so the model is read
from the same place.

**It is read from a bounded tail, not by streaming the file.** These transcripts reach tens
of megabytes — 23 MB for one session on the verification machine — and reading the last
512 KB costs the same on a 100 KB file and a 100 MB one. Only `message.model` is extracted;
no prose, tool input or tool output is read out of another agent's conversation, and none of
it reaches a `Snapshot`. A partial trailing line, which is what a transcript being appended
to right now ends with, is skipped rather than fatal.

Two things about that read are stated rather than glossed:

- **A session routinely uses several models.** An Opus session dispatching Sonnet subagents
  writes both, which on the verification machine was the norm: one transcript held
  `claude-opus-5`, `claude-fable-5-1` and `claude-sonnet-4-6`. The most recent turn is
  reported and the note says how many others appeared, because silently picking one of
  several and presenting it as *the* model is exactly the flattening this project exists to
  avoid.
- **One model in the window is not evidence of one model in the session.** When the tail did
  not cover the whole transcript, the note says so and gives the size read. Saying nothing
  would let a bounded read pass for a complete one.

`<synthetic>` is skipped. Claude Code writes it as the model on messages it generated itself
rather than from a model turn, so the most recent *real* model is reported instead.

### Background sessions and the daemon

**`claude agents --json` lists background sessions after their daemon has died.** Verified
2026-09-03: two background entries were reported, while `claude daemon status` said

```
not running

bg sessions:
  control.sock: unreachable (connect ENOENT ...)
  bg workers:   0 in roster.json (control unreachable)
  roster.json:  updated 1180573s ago
```

That roster was 13.7 days stale and no process on the machine backed either session id.
Those entries have no pid, so the ownership layer cannot liveness-check them by the usual
route, and left alone they read as two live agents holding a worktree.

So when a background session is present — and **only** then, because it costs a second
subprocess — the adapter runs `claude daemon status` under the same `Config.timeout_s`
budget and reads exactly two things out of it:

| Read | How | Why only this |
|---|---|---|
| the daemon is **not** running | first non-empty line equals `not running`, case-insensitively | the one line that was actually observed |
| roster age | `roster.json:  updated <n>s ago` | numeric and unambiguous |

Everything else in that block — socket paths, worker counts, log size — is human-readable
prose and is deliberately not parsed. **There is no "is running" branch**: the running form
of the output was never observed, so the parser can only ever conclude *down* or *could not
tell*, and only *down* changes anything.

When the daemon is confirmed down, background sessions get `SessionState.UNKNOWN`, keep the
provider's own word on `raw_state`, and have their pid re-issued as `UNAVAILABLE` against
`claude:daemon-status` — "no pid is reported for background sessions" and "no daemon is
running to have one" are different facts, and the second is the one that tells an ownership
check this cannot be a live claimant. **The sessions are still listed.** A leftover roster
entry is information; hiding it would lose it.

Two deliberate non-alarms. A daemon call that fails or times out is one `info` note and no
change to any session. Output that parses but does not match is **silent** — nothing can
distinguish a healthy daemon from a changed output format, and warning on every run of a
working machine would be worse than reporting what the CLI said. Both mean a future format
change degrades to the pre-2026-09-03 behaviour rather than to a wrong claim.

### Decoding `~/.claude/projects` directory names

The encoder replaces **both `/` and `.`** with `-`, so
`/home/dev/widget/.claude/worktrees/auth` becomes `-home-dev-widget--claude-worktrees-auth`.
Decoding is genuinely ambiguous: `-home-dev-widget-core` could be `/home/dev/widget-core` or
`/home/dev/widget/core`, and nothing in the string distinguishes them.

`resolve_project_dir()` therefore walks the real filesystem, matching each directory's own
encoding against the next tokens and preferring the longest match. A decode confirmed on
disk is `OBSERVED`; anything else is `ESTIMATED` with a note naming the point beyond which
the split is assumed. A name that decodes to more than one existing directory stays
`OBSERVED` but says so in its note. The walk is budget-capped, and a Windows-style encoded
name is not handled — no Windows sample was available to verify against.

Helpers exposed for other layers:

```python
from rollcall.discovery import claude_project_roots, resolve_project_dir
```

## codex

Codex has **no equivalent of `claude agents --json`**. Its CLI can `exec`, `resume`, `fork`,
`archive`, `delete` and more, but nothing lists live sessions — verified by reading
`codex --help`. So sessions are correlated rather than asked for:

- `~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl` — the **first line only** is read. It is a
  `session_meta` record whose payload carries `session_id`, `cwd`, a start `timestamp`,
  `cli_version` and `model_provider`. The remainder of the file is another agent's
  conversation and is never read.
- `~/.codex/session_index.jsonl` — `{"id", "thread_name", "updated_at"}` per session, used
  for the session's display name. `updated_at` carries **nanosecond** precision and a `Z`
  suffix (`2026-06-29T21:00:21.778088342Z`), which `datetime.fromisoformat` cannot parse on
  Python 3.10; the shared parser normalises both.
- the live process table, for what is running now.

**The join is by working directory and start time, within a two-minute window.** It is an
assumption, and two Codex sessions started seconds apart in one directory would defeat it,
so every field that depends on it is `ESTIMATED`. Each session file is claimed by at most
one process, so two processes in one directory cannot both report the same session id.

A live Codex process that matches no session file — a resumed session keeps its original
start time, which is the usual cause — is still listed, with a **rollcall-local**
identifier of the form `codex:pid-<pid>` and a note saying so. Omitting a live agent would
be a worse failure than admitting it cannot be named.

**`session_state` is declared `False`.** Codex publishes no live state, so state is
`UNKNOWN`. A blank column that says why is worth more than a filled-in one that is invented.

**`token_usage` and `quota` are declared `True`**, and unlike the fields above they do not
depend on the correlation. Every rollout carries `total_token_usage`, and `rate_limits` with
a `primary` (300-minute) and `secondary` (10080-minute) window, each with `used_percent` and
`resets_at`. Both are genuinely provider-reported and the usage layer reads both. The caveat
travels on the metric rather than only here: **Codex writes a rate-limit sample only while a
session is running**, so the value is the allowance as of the moment it was written, and on
a machine with no recent session `quota` still comes back `UNAVAILABLE`. `CODEX_HOME`
relocates the root and is honoured, for the same reason `CLAUDE_CONFIG_DIR` is.

Codex also keeps sqlite files whose names carry a version-dependent number — `logs_2.sqlite`,
`queue_1.sqlite`, `state_5.sqlite` on one install. They are **probed by suffix, never by
hard-coded name, and never opened**: a running Codex holds write-ahead locks on them, and
opening a live database is not the read-only behaviour this tool promises.

## gemini, copilot, opencode — declared unsupported

`~/.gemini` and `~/.copilot` exist on the machine this was developed against, and a Copilot
process is recognisable in the process table. Nothing else about them was verified: no
session-listing command was confirmed, and their on-disk layouts were never checked against
a running session. OpenCode was not available at all, so even its storage location is a
candidate rather than a fact.

These adapters therefore detect presence, return **zero sessions**, and declare **every
capability `False`** with a note saying what is missing. Shipping an adapter that looks like
it works for a provider nobody has observed would fabricate a capability, which is the exact
failure the provenance model exists to prevent.

## Contributing an adapter

A pull request promoting one of the stubs is welcome. To be accepted an adapter has to:

1. **Name its sources.** Which command, which file, which key. "Probably in `~/.x`" is not a
   source.
2. **Declare capabilities honestly, and against the whole tool.** A flag means "this
   provider exposes it and rollcall reads it", wherever in rollcall that happens — not
   "my adapter reads it". Everything the provider does not expose is `False`, and the
   corresponding `Session` field is `unavailable(...)` with a note — never `0`, never
   omitted. Add the provider to the capability-matrix test so the claim is checked against
   the code that satisfies it.
3. **Label provenance per field.** `PROVIDER_REPORTED` for what the vendor said,
   `OBSERVED` for what the OS said, `DERIVED` for a rule with no free parameters,
   `ESTIMATED` for anything resting on an assumption, with the assumption written down.
4. **Degrade instead of raising.** A missing binary, a timeout, malformed JSON and an
   unexpected top-level shape are each a `CollectionNote` plus `session_discovery=False`.
   One broken provider must not cost the user the rest of the roll call.
5. **Stay read-only.** Directory listings, `stat`, and first lines of files. No writes, no
   opening a live database, no network.
6. **Ship fixtures, not a live CLI.** Captured or synthetic output under
   `tests/fixtures/discovery/`, with no real session ids, usernames or machine paths.
   Anything that needs the real machine is marked `@pytest.mark.live`.

## Process discovery

Independent of any provider: `psutil` matches each process against a table of known agent
CLIs by executable basename, OS process name, and `argv[1]` when `argv[0]` is an interpreter
(`node`, `python`, `bun`, …), with narrow command-line markers as a fallback for agents that
run as `node …/index.js`.

- Command lines pass through `redact.redact_argv` **before** they reach an `AgentProcess`.
- `create_time` is mandatory. A process whose start time cannot be read is skipped with a
  note, because liveness that trusts a bare pid is worse than no liveness at all.
- Helper children — MCP and language servers — are kept with `is_agent_root=False` when
  their parent chain reaches a discovered agent. Ordinary children (`git`, `rg`) are dropped.
- A process vanishing mid-scan is the normal case and produces no note. Permission denials
  are aggregated into one.
- **WSL emits a `limitation` note.** Windows-side agents are not in the Linux process table
  and vice versa; reporting "0 agents" without saying why would be this tool's worst failure
  mode.
