# Usage provenance

What the usage layer reads, what it refuses to read, and what was actually checked to
establish the difference. Every claim about a provider's file format was verified on a real
machine on **2026-09-03**, and the observation behind it is stated so it can be re-run. The
competitor facts in the next section come from the project's own research, not from those
machine checks, and are attributed as such.

## Use a better tool for the adjacent job

**If what you want is usage, cost, burn rate or quota tracking, do not use rollcall for it.
Use one of these.** They are better at it, they have been at it longer, and saying so is the
reason the small number of things rollcall does report can be trusted.

| Instead of this layer, use | Stars | For |
|---|---:|---|
| [Maciek-roboblog/Claude-Code-Usage-Monitor](https://github.com/Maciek-roboblog/Claude-Code-Usage-Monitor) | 8,673 | Real-time usage, burn rate, predicted cutoff |
| [Javis603/token-monitor](https://github.com/Javis603/token-monitor) | 1,920 | Usage and limits across 33+ tools |
| [jazzyalex/agent-sessions](https://github.com/jazzyalex/agent-sessions) | 841 | Live per-session quota burn against Codex and Claude 5-hour and weekly windows, with a per-model dollar lens |
| [phuryn/claude-usage](https://github.com/phuryn/claude-usage) | 2,196 | Local token/cost/session dashboard and VS Code sidebar |

Star counts from the project's competitor research, 2026-09-03; see
[NOVELTY.md](../NOVELTY.md) for the full survey.

`agent-sessions` is the sharpest boundary of the four. It already does live per-session
burn attribution against both Codex and Claude allowance windows, and it costs an Opus
orchestrator driving Sonnet subagents **per model** rather than blending them. That is well
beyond anything this layer attempts, and no amount of work here would catch up.

## What is left for this layer

One thing: **attribution to a git worktree**. None of the tools above can do it, and the
closest one says why in its own documentation. `agent-sessions` is macOS 14+ only, does not
read the OS process table, and has no git functionality at all: no repositories, branches,
worktrees or uncommitted changes. Its setup guidance tells users to *set the terminal window
title to the repo name* so they can tell sessions apart. rollcall already has the process
table and the git graph, so the join is nearly free here and impossible there.

So this layer reads only what a provider genuinely writes down, joins it onto the ownership
graph, and stops. Deliberately absent, because the tools above do them properly: burn-rate
forecasting, window projection, quota prediction, account-wide dashboards, per-model cost
breakdowns, and multi-provider pricing engines. Where a number would need one of those,
`UNAVAILABLE` with a note is the shippable answer.

The one model-aware thing that remains is not a feature: prices are looked up per model and
summed, because pricing two models at one blended rate would be wrong, and because naming
*which* model has no price on file is what makes an `UNAVAILABLE` cost auditable. rollcall
emits a single `cost_usd` per worktree, not a per-model breakdown.

## What each provider actually exposes

| | Claude Code | Codex |
|---|---|---|
| Per-session token counters | yes, in the transcript | yes, in the rollout |
| Model id | yes (`message.model`) | yes (`turn_context.model`) |
| Working directory | yes (`cwd` on each record) | yes (`session_meta.cwd`, `turn_context.cwd`) |
| Cache reads | yes (`cache_read_input_tokens`) | yes (`cached_input_tokens`, a subset of input) |
| Cache writes | yes (`cache_creation_input_tokens`) | **no** |
| Remaining allowance / quota | **no** | yes (`rate_limits`, 5h + weekly) |
| Cost | no | no |
| Background-session usage | **no transcript at all** | n/a |

### Claude Code

Transcripts live at `~/.claude/projects/<encoded-project-path>/<session-uuid>.jsonl`
(`CLAUDE_CONFIG_DIR` relocates the root). Records with `type == "assistant"` carry
`message.usage`.

Three things about that format decide whether the numbers come out right.

**The same message is written more than once.** On the file used to verify this, 35
assistant records carried only **19 distinct `message.id` values**, and the duplicates held
*identical* usage. Summing every record over-counted that session by 84%. Counters are
deduplicated by `message.id`; `tests/test_usage_claude.py` fails loudly if that is removed.

**The directory name is not a path.** The encoding maps both `/` and `-` onto `-`, so
`-home-dev-repos-My-Project` has several possible decodings. The `cwd` written inside the
records is used instead: unambiguous, and provider-reported.

**Background sessions write no transcript.** Of five live sessions on the verification
machine, the three interactive ones had a transcript and the two background ones had none,
anywhere under `~/.claude`. Their consumption is genuinely unreadable and is reported as a
limitation rather than counted as zero. This matters because Anthropic documents that
background sessions draw on the same allowance as interactive ones, so quietly omitting
them understates a real cost.

Transcripts are large: **930 MB across 680 files** on the verification machine, largest
single file **105 MB**. Every read is line-by-line and a test monkeypatches `Path.read_text`
to raise, so a regression to whole-file reads fails rather than merely slowing down.

### Codex

Rollouts live at `~/.codex/sessions/YYYY/MM/DD/rollout-<timestamp>-<session-id>.jsonl`
(`CODEX_HOME` relocates the root). The session id is in the filename.

**`total_token_usage` is cumulative, and summing it is the trap.** Each
`event_msg`/`token_count` record carries a running total, verified monotonic. On the file
used here, 16 events ran from 17,037 to 709,213 tokens; adding them up would have reported
roughly **forty times** the real consumption. The last event is the session total.

**Codex's arithmetic differs from Anthropic's.** `total_tokens == input_tokens +
output_tokens`; `cached_input_tokens` is a *subset* of `input_tokens`, not an addition, and
`reasoning_output_tokens` is a subset of `output_tokens`. Counts are re-expressed so the
parts sum the same way, and a test asserts the derived total equals Codex's own reported
total.

**`session_index.jsonl` holds no counters.** Verified: its records carry only `id`,
`thread_name` and `updated_at`. It is not read here, and that is recorded as a collection
note so the absence is not mistaken for an oversight.

## Quota: why Claude is UNAVAILABLE and Codex is not

Codex writes a genuine allowance figure into every rollout: `rate_limits.primary` and
`rate_limits.secondary`, each with `used_percent`, `window_minutes` (300 and 10080, i.e. 5
hours and 7 days) and `resets_at`. That is provider-reported and is emitted as such.

It comes with a caveat that is on the metric rather than buried here: **Codex only writes
rate limits while a session is running**, so a sample is the allowance *as of the moment it
was written*, not as of now. Only the most recently written rollout's sample is used, the
event's own timestamp is carried as `observed_at`, and the note says so. Presenting a
two-month-old sample as the current allowance would be worse than reporting nothing.

Claude Code exposes no equivalent. What was checked on 2026-09-03:

- No rate-limit file written by the CLI anywhere under the Claude home directory.
- No `claude usage` subcommand (`claude usage --help` prints the general help).
- `~/.claude/statusline-state.json` **does** contain `rl5` and `rl7` percentages, and it is
  deliberately **not read**. `grep` showed it is written by `~/.claude/statusline.sh`, a
  *user's own script*, not by Claude Code. It exists on exactly one machine. Reading it and
  labelling the result "Claude quota" would be a fabricated number everywhere else.

Anthropic's documentation that background sessions consume subscription usage the same as
interactive ones is a fact about billing, not a machine-readable quota, and is not treated
as one.

## Deliberately not read

| Source | Why not |
|---|---|
| `~/.claude/statusline-state.json` | Written by a user's own statusline script, not by Claude Code. Machine-specific. |
| `~/.claude/stats-cache.json` | A genuine Claude Code artifact with account-wide `modelUsage` and a `costUSD`, but it has **no session or cwd dimension**, so it cannot be attributed to a worktree. Reading it would rebuild an account-wide dashboard the incumbents already do better. |
| Any web UI or undocumented HTTP endpoint | rollcall makes no network request. Scraping a limits page would be inventing an interface. |
| `message.content`, tool arguments, tool output, reasoning | Counters only. A snapshot can be written to disk, served over HTTP and pasted into a bug report. A test asserts no fixture transcript text survives into serialised metrics. |

## Attribution

Consumption is joined onto the worktree that produced it. Two paths, tried in order:

1. **The ownership claim for the session.** The ownership layer already performed the
   process-table / git / session join and recorded *how* it reached each claim. Attribution
   inherits that basis rather than re-deriving it, so there is one ownership model in the
   codebase instead of two that can disagree.
2. **The working directory the provider recorded**, matched against known worktree paths,
   longest match wins. This is what rescues a session that has since exited: it still wrote
   down where it ran. Containment is only ever consulted *downwards*; a cwd sitting above a
   worktree says nothing about whether the session touched it.

| Ownership basis | Confidence | Metric provenance |
|---|---:|---|
| `PROVIDER_REPORTED_CWD` | 0.95 | `DERIVED` |
| `PROCESS_CWD` | 0.85 | `DERIVED` |
| `PROCESS_CWD_ANCESTOR` | 0.45 | `ESTIMATED`, note names the basis |
| `PATH_CONVENTION` | 0.25 | `ESTIMATED`, note names the basis |
| `NONE` | 0.0 | not attributed at all |
| recorded cwd, longest match | — | `DERIVED`, note names the directory |

When several sessions feed one worktree, the **weakest** basis among them wins: a combined
figure is only as trustworthy as its shakiest contributor.

## The reconciliation contract

Usage that cannot be tied to a worktree is put in an explicit bucket. It is never dropped,
and it is **never spread proportionally** across worktrees to make the columns add up. A
proportional spread invents an attribution the evidence does not support and is
indistinguishable in the output from a real one.

Three metric-name families make the arithmetic checkable by any consumer, not just by the
test suite:

| Name | Scope | Meaning |
|---|---|---|
| `input_tokens` | worktree path | attributed to that worktree |
| `input_tokens_unattributed` | `None` | could not be placed |
| `input_tokens_total` | `None` | the reconciling total |

For every counter and every provider:

```
sum(attributed) + unattributed == total
```

asserted directly in `tests/test_usage_provenance.py`. The total covers sessions rollcall
could **read**; anything skipped is named in a `CollectionNote` and excluded from all three.

## Pricing

`usage/pricing.py` is a static list-price table dated `2026-09-03`. It is the only source
of dollar figures, every one of which is `ESTIMATED` and carries a note naming the
assumption and its date. `provenance.estimated()` requires that note; that is deliberate.

Override it by pointing `ROLLCALL_PRICES` at a JSON file:

```json
{ "claude-sonnet-9": { "input_per_mtok": 3.0, "output_per_mtok": 15.0 } }
```

Entries merge over the built-in table. A malformed entry is skipped and surfaced as a
collection note rather than swallowed.

**A model absent from the table produces no cost at all.** Model ids resolve by longest
prefix match, but only across a release-date or version suffix: `claude-opus-4-8` does
**not** match `claude-opus-4`, because pricing a newer model at an older model's rate
produces a plausible wrong number, which is worse than an empty cell. Several current model
ids are knowingly absent, and on a machine running them the cost column is `UNAVAILABLE`.
That is the table working, not failing.

If *any* model contributing to a worktree is unpriced, the whole worktree's cost is
withheld. A partial sum would be an undercount presented as a total. This holds **regardless
of token count**: a record naming no model at all resolves to no price, so a bucket
containing one reports `UNAVAILABLE` even if its counters are zero. An earlier version
skipped zero-token models before the price lookup and so reported an available `~0.00`
there, which reads as "this cost nothing" rather than "we could not price this". A zero is a
value, and the two claims are not interchangeable.

Stated limitations: long-context tiers are not modelled; only the 5-minute cache-write
multiplier is; batch and enterprise pricing are not; and on a subscription plan a
list-price figure answers "what would this have cost on the API", which is a different
question from "what did this cost you". No OpenAI prices are listed, so Codex cost is always
`UNAVAILABLE`. If you need any of that done properly, `agent-sessions` already prices per
model against live allowance windows; this table exists only so a worktree can carry a
rough, clearly-labelled figure.

## Everything emitted as UNAVAILABLE, and why

| Metric | Provider | Why |
|---|---|---|
| `rate_limit_used_percent` (`5h`, `weekly`) | claude | No readable allowance figure exists. Verified above. |
| `rate_limit_used_percent` (`5h`, `weekly`) | codex | Only when no discovered session's rollout carried a `rate_limits` sample. Otherwise `PROVIDER_REPORTED`. |
| `cache_creation_input_tokens` and its `_unattributed` / `_total` | codex | Codex does not report cache writes at all. Emitting `0` would be a fabricated zero next to real counters. |
| `cost_usd` and its `_unattributed` / `_total` | codex | No OpenAI prices are on file, and a missing priced counter would make any figure an undercount. |
| `cost_usd` and its `_unattributed` / `_total` | claude | Whenever a contributing model is not in the price table. On a machine running current models this is the normal case. |
| `cost_usd` and its `_unattributed` / `_total` | any | Whenever a record carried usage but named no model, at any token count. The note says so rather than naming a price gap. |

Not emitted at all, with a `CollectionNote` instead of a metric: consumption for background
Claude sessions (no transcript), sessions whose transcript or rollout is missing, rollouts
with no `token_count` event, and anything skipped when the `Config.timeout_s` budget runs
out. Each note names the count so a reader can tell how much of the machine is missing from
the totals.

## Re-verifying on your own machine

```bash
ls ~/.claude/projects/*/                      # transcripts, named by session uuid
ls ~/.codex/sessions/*/*/*/rollout-*.jsonl    # rollouts, session id in the filename
claude agents --json                          # which sessions are live, and their kind
```

Then compare a session's counters against the file, remembering to deduplicate by
`message.id` for Claude and to take only the last `token_count` for Codex.
