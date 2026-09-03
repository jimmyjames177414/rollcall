# Risks

What the risk engine fires on, what it deliberately refuses to fire on, and every threshold
it uses. Source: `src/rollcall/risk/`.

## The contract

`evaluate(snapshot) -> list[Risk]` is a **pure function**. Same `Snapshot` in, same `Risk`
list out, in the same order. No clock, no filesystem, no network, no subprocess: anything
time-relative is measured against `Snapshot.created_at`, so a snapshot read back off disk
months later reports what was true when it was taken rather than what is true now. Two tests
enforce this structurally — one greps every module for clock calls, the other walks the AST
and asserts the package imports nothing outside `datetime`, `typing` and `collections.abc`.

Results are sorted most severe first, then by kind, subjects, title and explanation. Nothing
in the ordering depends on the order collectors happened to report worktrees or sessions in,
because a warning list that reshuffles between two runs of the same machine reads as noise.

**Every risk carries `evidence`: the concrete facts that produced it** — pids, session ids,
paths, counts, file names, and the provenance label of any number quoted. A warning the user
cannot audit is worse than no warning, and that line is the difference between an
intelligence layer and a horoscope.

## The rules

| Kind | Severity | Fires when |
|---|---|---|
| `SHARED_WORKTREE` | CRITICAL | Two or more live sessions hold one worktree |
| `DIRTY_UNCLAIMED` | HIGH | Uncommitted changes, no live process owns them |
| `FILE_COLLISION` | HIGH | The same repo-relative path is uncommitted in two live worktrees |
| `STALE_BASE` | MEDIUM | A live worktree is ≥ 20 commits behind its base |
| `PRUNABLE_WORKTREE` | MEDIUM | git reports the registration prunable, or the directory is gone |
| `ABANDONED_BRANCH` | INFO | No live owner, clean tree, no commit for ≥ 14 days |
| `HIGH_CONTEXT` | MEDIUM | A live session is ≥ 85% through a **provider-reported** context window |
| `QUOTA_PRESSURE` | MEDIUM | A **provider-reported** rate-limit window is ≥ 80% consumed |

### `SHARED_WORKTREE` — CRITICAL

Fires on `OwnershipState.SHARED`, or on a non-empty `Ownership.competing` list whose recorded
owner is **confirmed alive**. That second condition is the guard: a `competing` list left
behind by a session that has since exited is not a live collision, it is an unclaimed
worktree, and `DIRTY_UNCLAIMED` is the rule that should speak about it.

This is the only rule here that can silently destroy work. Two agents editing one working
copy do not coordinate: each reads a file, each writes it back, the second write wins, and
neither agent is told. Everything else in this table costs a rebase or a wasted branch.

If the correlator records `SHARED` without naming two sessions, the risk still fires — the
ownership record is itself the evidence — and the evidence says explicitly that the claimants
could not be enumerated, rather than leaving the reader to assume the list was empty by
accident.

### `DIRTY_UNCLAIMED` — HIGH

The flagship. It needs the process table (is the owner alive?), provider session metadata
(who was the owner?) and git (is there anything here?) at once, which is why no single-source
tool can compute it. The explanation always states the file count and that no live process
owns the worktree.

Two false positives are guarded explicitly, because either one would discredit the tool:

- **Unreadable git is not a dirty tree, and it is not a clean one.** If `WorkingState.error`
  is set, cleanliness is unknown and this rule stays silent. Claiming uncommitted work from a
  failed `git status` would be inventing the finding the tool is named for. The honest
  surface is `health_for_worktree` returning `UNKNOWN` plus the `CollectionNote` the git
  layer emits.
- **`UNKNOWN` ownership is not `UNCLAIMED`.** "We could not tell who owns this" and "nobody
  owns this" are different answers. Conflating them turns every worktree the correlator could
  not resolve into a headline warning.

It also declines to fire on a record that says `UNCLAIMED` and `owner_alive=True` at the same
time. That record contradicts itself, the liveness fact is the more specific one, and HIGH is
too loud to raise on contradictory input.

### `FILE_COLLISION` — HIGH

**This is same-file overlap and nothing more.** It compares the sets of uncommitted paths in
two worktrees of the same repository and reports the intersection. Read that as the weak
signal it is:

- It does **not** simulate a merge. It neither proves a conflict — two edits to different
  regions of one file usually merge cleanly — nor rules one out, since a genuine conflict can
  arise between edits to two different files.
- It does **not** parse the files. There is no semantic or AST-level analysis anywhere in
  rollcall, and none may be claimed until there is.
- **[clash-sh/clash](https://github.com/clash-sh/clash) does this properly**, by simulating
  the actual pairwise merge between every pair of worktrees. On this specific question it is
  strictly stronger than rollcall and the suggested action on the risk says so by name. This
  rule exists because it is nearly free once the ownership join exists, not because it is the
  best available answer.

Guards: paths are compared **repo-relative**, never absolute — two worktrees of one repo hold
the same file at two different absolute paths, so comparing absolute paths would find no
collisions at all. Worktrees with different `repo_root` values are never compared, because two
unrelated projects each holding a modified `README.md` is not a collision. Both sides need a
live owner, and both need a readable working state.

**Known gap: the MEDIUM branch is not implemented.** The intended distinction was HIGH when
both sides are uncommitted and MEDIUM when one side is committed-but-unmerged. `WorkingState`
carries no list of the files touched by the commits a worktree is ahead by, so the only way to
emit MEDIUM today would be to see `ahead > 0` and guess that one of those commits touched this
file. That is a guess wearing a warning's clothes. It is left unimplemented rather than
approximated; the model would need something like
`WorkingState.committed_unmerged_files: tuple[str, ...]` for it to be real.

### `STALE_BASE` — MEDIUM

`STALE_BASE_MIN_COMMITS_BEHIND = 20`, in `rules/stale_base.py`.

Twenty, not five and not two hundred. Below roughly this, a rebase is usually mechanical and
warning about it would put a row on the table for every worktree on any repository with an
active main branch, which is how a warning column becomes wallpaper. Well above it, the agent
working in that worktree is reasoning about a version of the codebase that no longer exists.

The number is deliberately coarse, and it is a named constant rather than an inline literal so
it can be tuned in one place: commit count is a weak proxy for divergence, since one
repository-wide reformat is one commit and twenty typo fixes are twenty. It buys a hint, not a
measurement.

Requires a live owner and an available `behind` count. A worktree nobody is working in being
behind is not urgent, and an unavailable count is never treated as zero.

### `PRUNABLE_WORKTREE` — MEDIUM

Fires on `Worktree.is_prunable` or `not exists_on_disk`, and the evidence says which.

Anthropic documents this accumulating in normal use: deleting a session in Agent View is meant
to remove the worktree it created, some deletes leave the directory behind, and directories
git no longer recognises never appear in `git worktree list` at all — so the remedy in the
vendor's own docs is to remove them by hand.

The suggested action therefore names `git worktree remove <path>` and `git worktree prune`.
**That is advice text.** rollcall executes no git subcommand that writes, ever; a test in this
repository greps the source to prove it.

### `ABANDONED_BRANCH` — INFO

`ABANDONED_MIN_AGE_DAYS = 14.0`, in `rules/abandoned_branch.py`.

A fortnight is longer than any plausible pause in an active agent workflow — a branch parked
over a weekend, a week off — and short enough to still surface things genuinely dropped.
Because the severity is INFO, the cost of the threshold being wrong is one extra line of
output rather than a false alarm, which is why it is set by judgement and stated here rather
than tuned.

Age is measured from `WorkingState.last_commit_at` to `Snapshot.created_at`, never to a live
clock. If the two timestamps cannot be compared (one aware, one naive) the rule says nothing
rather than raising.

Guards: primary worktrees are excluded, because a repository's own checkout sitting clean and
old is the normal resting state of every repository on the machine. Prunable worktrees are
excluded, because `PRUNABLE_WORKTREE` already says something more specific about them. The
tree must be clean and readable, and ownership must be `UNCLAIMED` — `UNKNOWN` is not
`UNCLAIMED` here for the same reason as in `DIRTY_UNCLAIMED`.

### `HIGH_CONTEXT` — MEDIUM

`HIGH_CONTEXT_FRACTION = 0.85`, in `rules/high_context.py`. Set where there is still room to
act: at 85% a session can usually finish what it is doing and hand over deliberately, while a
threshold at 95% reports a problem the developer is about to hit anyway and one at 60% fires
on ordinary long sessions.

**Fires only when the provider reports both numbers.** If `context_used_tokens` or
`context_limit_tokens` is `UNAVAILABLE`, this rule emits nothing at all. It never estimates a
context window from a message count, a transcript size or a model name in order to have
something to warn about — an invented denominator would make the warning indistinguishable
from a guess, and the provenance model exists so that distinction survives to the screen. The
evidence line quotes both provenance labels for exactly this reason.

Finished sessions (`COMPLETED`, `FAILED`, `STOPPED`) are skipped: their context is history,
not pressure.

### `QUOTA_PRESSURE` — MEDIUM

`QUOTA_PRESSURE_FRACTION = 0.80`, in `rules/quota_pressure.py`. Lower than the context
threshold on purpose: a full context window ends a session, while an exhausted quota window
ends every session at once and the wait is measured in hours, so the warning has to arrive
with enough of the window left to change plans.

**It is never derived from a session count.** "Four agents are running, that is probably a lot
of quota" is a guess wearing a warning's clothes. The module reads neither `snapshot.sessions`
nor `snapshot.processes`; a test asserts that a snapshot with a dozen live sessions and no
usage metrics produces nothing here.

It reads only `PROVIDER_REPORTED` values (`ESTIMATED` numbers off a price table are skipped)
over a window in `QUOTA_WINDOWS = {5h, daily, weekly, billing}`. `session` and `lifetime` are
excluded: a session total against a session limit is context pressure, which `HIGH_CONTEXT`
already covers, and a lifetime total has no window to be running out of.

Two metric shapes are understood, and this is a **contract with the usage layer**:

1. **A value already relative to its window** — unit `percent` (scaled by 100) or unit
   `fraction`. This is the shape the usage layer emits today: `rate_limit_used_percent`,
   window `5h` or `weekly`, provider-reported when a running Codex session wrote one.
2. **A pair** — `<name>` and `<name>_limit` in the same `(provider, account, window, scope)`
   group. The fraction is `used / limit`; a limit of zero or less is skipped.

A raw count with no limit beside it and no unit relative to the window says nothing about how
much of that window is gone, so it is skipped rather than approximated. Claude emits
`rate_limit_used_percent` as `UNAVAILABLE` with the reason attached, because it does not
expose allowances; that stays a `CollectionNote` and never becomes a risk.

For usage tracking proper, Claude-Code-Usage-Monitor and token-monitor do it far better than
rollcall does, and the suggested action says so. The only thing rollcall adds is attribution:
when a metric carries a `scope`, that scope becomes a subject on the risk.

## Health

Categorical, four answers, no fifth: `OK`, `ATTENTION`, `AT_RISK`, `UNKNOWN`. A score out of a
hundred was cut in the product thesis because the inputs do not support that precision —
ownership is a claim with a confidence, liveness is a pid plus a create-time match, dirtiness
is a file count — and combining those into a single number would invent a precision none of
them have. There is no internal numeric form either: a test parses `health.py` and asserts it
contains no numeric literal and no arithmetic.

`health_for_worktree(snapshot, worktree_path)`, in order:

1. The worktree is not in the snapshot → `UNKNOWN`.
2. A CRITICAL or HIGH risk names it → `AT_RISK`.
3. A MEDIUM risk names it → `ATTENTION`.
4. Its working state could not be read, or ownership is missing or `UNKNOWN` → `UNKNOWN`.
5. Otherwise → `OK`.

Known trouble outranks unknown inputs, which is why step 2 comes before step 4: a shared
worktree whose git could not be read is still a shared worktree. INFO findings fall through to
`OK` deliberately, so that `ATTENTION` keeps meaning something.

**`UNKNOWN` is never a default.** Reporting a worktree whose git state could not be read as
healthy is the failure that costs a developer real work, because it is the row they scroll
past.

`overall_health(snapshot)` applies the same precedence to the whole machine, and additionally
returns `UNKNOWN` when any `CollectionNote` has level `error` — a collector failing outright
means the absence of findings is not evidence of health. Declared *limitations* (level
`limitation`, e.g. Windows-side processes being invisible from inside WSL) do not force
`UNKNOWN`: they are surfaced as notes and are a known, stated boundary rather than a broken
read.

Both functions use `snapshot.risks` when the snapshot already carries them, so health can
never disagree with the risk table rendered beside it, and evaluate the rules otherwise.
