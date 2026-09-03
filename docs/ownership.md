# Ownership

> Who owns this worktree, and are they still alive?

Every other layer of rollcall exists to feed this one. Usage monitors read billing files.
Session dashboards read session files. Worktree managers know the worktrees they created
themselves. Each reads one source, and none of them can answer the question above, because
answering it needs the OS process table **and** provider session metadata **and** git, at the
same moment.

The output of the join is one `Ownership` per worktree, always. There is no "no answer" row.

---

## In plain words

You have six agents running. Four of them are working. Two exited hours ago, and one of
those left eleven modified files in a worktree you have forgotten about. Nothing on your
machine will tell you that, because the process table does not know what a worktree is and
git does not know what an agent is.

rollcall lines the two up and names the gap:

```
! UNCLAIMED  .claude/worktrees/poc-aws-move    dev/poc-aws-account-move    11 files
```

That line is the product. Everything else is a nicer `ps`.

---

## The bases

An ownership claim is never asserted without recording *how* it was reached. The confidence
attached to each basis lives in `BASIS_CONFIDENCE` in `model.py`, so the numbers are defined
once in the contract rather than invented at a call site.

| Basis | Confidence | Reached when |
|---|---:|---|
| `PROVIDER_REPORTED_CWD` | 0.95 | A session's own provider-reported working directory resolves into this worktree |
| `PROCESS_CWD` | 0.85 | A live process's working directory is inside this worktree |
| `PROCESS_CWD_ANCESTOR` | 0.45 | A live process's working directory *contains* this worktree |
| `PATH_CONVENTION` | 0.25 | The path follows a provider worktree layout, e.g. `.claude/worktrees/<name>` |
| `NONE` | 0.0 | Nothing referred to this worktree at all |

### Path convention is about origin, never about a live owner

This is the single most important rule in the layer, and getting it wrong inverts the
product.

A directory named `.claude/worktrees/poc-fix` tells you Claude created it. That fact
**outlives the process that created it**. It is still true an hour after the agent exited,
a week after, and after a reboot. It therefore says nothing whatsoever about who is in that
directory *now*.

A worktree matched only by path convention, with no live process, is exactly the
`UNCLAIMED` case. It is reported as `UNCLAIMED` with the basis recorded so the reader can
see where the provider attribution came from, and it is never reported as owned.

### An ancestor claim is real but weak

If a process's working directory is the repository root, and a worktree sits somewhere
beneath it, that process *might* be working in the worktree or might never have touched it.
Both readings are common. The claim is reported, at 0.45, and the explanation says so in
words: *"its working directory only contains this worktree, so it may never have touched it.
This is a weak claim: confirm before relying on it."*

Ancestor claims never dilute a stronger one. Only the claims at the **strongest basis
present** on a worktree count towards its state, and an ancestor claim never establishes
ownership at all -- see below.

---

## The states

| State | Meaning |
|---|---|
| `ACTIVE` | Exactly one live owner, and its session reports it is working or waiting for input |
| `IDLE` | Exactly one live owner, doing something else -- or a process owner, which has no session state to report |
| `SHARED` | More than one live owner. `competing` lists the others |
| `UNCLAIMED` | No live process owns this worktree |
| `UNKNOWN` | Ownership genuinely could not be determined |

### Only a confirmed-live claimant can establish ownership

A claim is an **owner** only when its liveness is confirmed *and* its basis puts the agent
inside the worktree. Everything else is a **contender**: it prevents a confident answer
without supplying one. Two shapes fall in that gap, and both were false CRITICALs on a real
machine before the rule existed.

*An agent positioned above the worktree.* Three agents running in one repository root is
the ordinary shape of parallel work, and that root is an ancestor of every nested worktree.
Reading each as an owner turned every nested worktree into a "two agents will overwrite each
other" warning about worktrees none of them had opened.

*An unverifiable claim.* A provider keeps listing a background session long after the daemon
behind it has exited -- verified on a real machine, where two listed sessions were backed by
no process and a roster file 13 days stale. Being listed is not evidence of life.

### `SHARED` requires two confirmed-live owners

`SHARED` feeds a CRITICAL, so it has to be earned. Where two or more claim a worktree and
fewer than two are confirmed alive, the answer is `UNKNOWN` naming how many could not be
verified -- never one of them quietly promoted to owner.

Resolution order, first match wins:

1. **Two or more confirmed-live owners** → `SHARED`.
2. **Two or more contenders, fewer than two confirmed live** → `UNKNOWN`.
3. **Exactly one confirmed-live owner** → `ACTIVE` or `IDLE`.
4. **The worktree exists but git could not be read in it** → `UNKNOWN`.
5. **A confirmed-dead owner that names a session or pid** → `UNCLAIMED`.
6. **Any remaining contender** → `UNKNOWN`.
7. **A live agent whose working directory the OS would not disclose** → `UNKNOWN`.
8. **A dead claim naming nobody** (path convention) → `UNCLAIMED`.
9. **Otherwise** → `UNCLAIMED`.

Rules 6 and 7 exist because `UNCLAIMED` is a claim the user acts on, and an agent that
could be an unseen owner is not something to declare a worktree unowned over.

**Rule 5 outranks both, deliberately.** A provider-reported session whose process is gone is
specific, positive evidence; an agent in the parent directory is not. Every
`.claude/worktrees/` entry sits under a repository where agents run, so letting an ancestor
claim outrank a named dead owner would suppress `UNCLAIMED` on almost exactly the worktrees
the tool exists to find. The nearby agents are named in the explanation instead, so the
verdict stays auditable.

---

## Liveness

**A pid is not an identity.** Pids are reused. An orphan check that trusts a stale pid
reports dead agents as alive, which is worse than not checking at all. Liveness requires the
pid *and* the process creation time to match, via `discovery.is_alive(pid, create_time)`.

| Situation | Result | Why |
|---|---|---|
| pid is a discovered agent process and the creation time matches | live owner | Confirmed |
| pid is a discovered agent process, creation time differs | `UNCLAIMED`, `owner_alive=False` | The original process exited; the number was reused |
| pid is not running at all | `UNCLAIMED`, `owner_alive=False` | The flagship case |
| pid is running but is **not** one of the discovered agent processes | `UNKNOWN` | Ambiguous. Calling it unclaimed risks telling the user to take over live work; calling it active risks hiding an orphan |
| session reports **no pid** and is not finished | `UNKNOWN`, `owner_alive=None` | Background sessions legitimately have no pid, so this is not death -- the worktree is never `UNCLAIMED` on this evidence. It is not life either: a provider lists background sessions long after their daemon has died |
| session reports no pid and the provider says it is completed, failed or stopped | `UNCLAIMED`, `owner_alive=False` | The provider has said it is over |
| `is_alive` itself raised | `UNKNOWN` plus an error note | Never a traceback, never a guess |

A session and the live process behind it are the same agent seen through two lenses. They
are folded into one owner by pid; without that fold, every worktree with a well-behaved
agent in it would be reported `SHARED`.

Helper children -- MCP servers, language servers -- share their parent's working directory
but own nothing. Only processes marked `is_agent_root` can claim a worktree.

---

## Path matching

Deciding whether a process is "in" a worktree is a string comparison, and the naive version
is wrong:

```python
"/repo/feature".startswith("/repo/feat")   # True, and completely wrong
```

Treating that as containment attaches an agent to a worktree it has never opened *and*
reports its real worktree as unowned -- two wrong findings in opposite directions from one
missing separator. `roots.is_inside` requires the separator, and it is tested from both
directions.

Every comparison runs on a canonical key: symlinks resolved, trailing separator dropped, and
the platform's case rule applied, so Windows and macOS compare case-insensitively while
Linux does not.

**A working directory is attributed to the deepest worktree that contains it.** A linked
worktree at `.claude/worktrees/poc` physically lives *inside* the repository root, which is
itself a worktree, so an agent's working directory is inside both. The agent is working in
the linked one. Attributing it to the root as well would mark the root busy and the linked
worktree unowned -- exactly backwards.

---

## What this is not

`prunable` is git's own bookkeeping: git can no longer find the working tree directory. It
is a cheap orphan signal, it is reported, and it is **not** ownership. A worktree can be
prunable and actively owned (an agent deleted its own directory), or present on disk and
owned by nobody. The two facts are independent and are kept apart.

`WorkingState.error` is never rendered as "no changes". A worktree git could not be read is
reported as unreadable, because silently reporting it as unmodified would hide the exact
case this tool exists to find.

---

## Auditability

Every `Ownership` carries a written `explanation`, because a warning the user cannot check
is worse than no warning. The explanation names the claimant, the basis in plain words, the
liveness evidence, and any caveat that applies:

> 3 agents claim this worktree (pid 1 (claude), pid 2 (claude), pid 3 (claude)) and its
> working directory only contains this worktree, so it may never have touched it, but 3 of
> those claims could not be confirmed as a live owner, so this is not reported as a
> collision and no single owner is assumed. Process 1 is running and its creation time
> matches. Its working directory is /repo.

> No live process owns this worktree, and the provider named this directory for that
> session. The process that held pid 4242 has exited (its creation time no longer matches,
> so the pid alone would have been misleading).

> No live process owns this worktree, and the path follows a provider worktree naming
> convention, which describes how the directory was created and not who is in it now. The
> directory layout says claude created it, which survives the process that created it and
> is not evidence of a live owner.

Those three are copied verbatim from a run, not written by hand.

---

## Reading the code

| File | Responsibility |
|---|---|
| `gitscan/gitcmd.py` | The only place a git process starts. Prepends `--no-optional-locks`; refuses anything off its read-only allowlist |
| `gitscan/roots.py` | Candidate directories, and the path arithmetic above |
| `gitscan/repos.py` | Repository identity via `--git-common-dir`, default branch, redacted remotes |
| `gitscan/worktrees.py` | `worktree list --porcelain` parsing, including bare, detached, locked and prunable |
| `gitscan/status.py` | `status --porcelain=v2 --branch -z`, ahead/behind, last commit |
| `gitscan/ownership.py` | The join |

Tests: `tests/test_ownership.py` for the cases above, and `tests/test_readonly_guarantee.py`
for the promise that none of this ever writes to a repository it is observing.
