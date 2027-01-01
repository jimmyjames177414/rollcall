# UI

How the terminal view and the local web UI present a `Snapshot`, and the rules neither of
them is allowed to break. Both are pure consumers: they read a `Snapshot` and never collect
one themselves.

## The one line that matters

```
  2 worktrees hold uncommitted changes and no live process owns them.
```

Everything above it is a nicer `ps`. That line is a fact about the machine no single-source
tool can produce, and it is printed on every run, including when the count is zero. A
suppressed line is ambiguous: the reader cannot tell "none" from "not checked". Zero is a
real answer, so it is said out loud.

An agent open in the repository root might be working in any folder beneath it, so those
folders are `UNKNOWN`. When one of them holds uncommitted changes it still counts in that line,
which then reads `no live process sits in it`, and a second line says why the owner is not known:

```
  1 worktree holds uncommitted changes and no live process sits in it.
  It may belong to an agent in a folder above, so the owner is UNKNOWN.
```

When some worktrees could not be attributed at all, another line says so separately.
`UNKNOWN` is not folded into `UNCLAIMED`: "nobody owns this" and "we could not tell" are
different answers and the tool has to be able to say which one it means.

## Terminal

```
rollcall                       # the table: one row per worktree
rollcall worktrees             # the same view, named
rollcall sessions              # one row per provider session
rollcall risks                 # only what needs attention
rollcall providers             # what each adapter can and cannot do
rollcall search <term>         # where was I working on X
rollcall serve                 # the local web UI, 127.0.0.1:8787

rollcall --wide                # + ownership basis, model, context, usage
rollcall --json                # the raw snapshot
rollcall --demo                # the bundled synthetic snapshot
rollcall --no-color            # plain ASCII, no escapes
rollcall --root PATH           # scan a repository explicitly (repeatable)
rollcall --no-usage            # skip the usage layer
rollcall --timeout SECONDS     # budget for provider subprocesses
```

Exit code 2 when any finding is CRITICAL or HIGH and 0 otherwise, so a scripted check can
read the headline from the status code. `--json` always exits 0, and `search` exits 1 when
nothing matched.

`render.py` exposes five functions, each `Snapshot -> str`. Nothing prints, nothing caches,
nothing reads the clock, so every view is testable byte-for-byte.

| Function | Used by |
|---|---|
| `render_table(snapshot, *, color, wide)` | bare `rollcall`, `rollcall worktrees`, `rollcall --wide` |
| `render_sessions(snapshot, *, color)` | `rollcall sessions` |
| `render_summary(snapshot, *, color)` | counts and the headline, without the table |
| `render_risks(snapshot, *, color)` | `rollcall risks` |
| `render_capabilities(snapshot, *, color)` | `rollcall providers` |

### Columns

`STATE · WORKTREE · OWNER · PID · BRANCH · CHANGES`

* STATE carries the glyph and the colour. Rows are sorted so problems surface first:
  `SHARED`, then dirty `UNCLAIMED`, then clean `UNCLAIMED`, then `UNKNOWN`, then `ACTIVE`,
  then `IDLE`. A long roll call scrolls; the top of it has to be the part worth reading.
* WORKTREE is the directory name for a primary worktree and the path relative to the
  repository for the rest, so `.claude/worktrees/rate-limit` stays recognisable.
* CHANGES is `clean`, `N files`, or `-`. `-` means git could not be read. A worktree whose
  state is unknown is never reported as clean.

Every column keeps a two-space gutter, so two full cells cannot run together. Width comes
from the terminal, defaulting to 100 columns and clamped to 60-200; `COLUMNS` overrides it,
which is also how the tests pin it.

### Which end a column loses

A column that overflows has to drop one end, and the next person adding one has to make the
same call:

| Column | Loses | Helper |
|---|---|---|
| worktree path, branch, working directory | its **head**: `…de/worktrees/rate-limit` | `_fit`, `_truncate_left` |
| session name, provider/kind, pid, state, model | its **tail**: `ai-agent-real-tim…` | `_fit_right`, `_truncate_right` |
| usage scope (a worktree path for some metrics, a session id for others) | whichever suits | `_truncate_smart` |

The rule is *what identifies the value*. A path is identified by its tail: `rate-limit`
says which worktree, `/home/dev/src` does not. A name is identified by its head:
`ai-agent-real-tim…` is recognisable, `…me-implementation` is not. `_truncate_smart` picks
between the two by looking for a path separator, for the columns that can hold either.

Worth knowing how this was found: every session name in the test fixtures was short enough
to fit, so the tests were green while `rollcall sessions` was left-truncating real names on
a live machine. Fixtures show the shapes someone thought of.

### The MODEL column

`rollcall sessions` drops a leading provider name from the model id, so `claude-sonnet-4-5`
under `claude/interactive` reads `sonnet-4-5`. The provider is already in the OWNER column
one cell to the left, and repeating it costs width the id needs.

The rule only removes text that is literally on the same row. That is what makes it safe
against model ids nobody has seen yet: `gpt-5-codex` under `codex` shares no prefix and
comes back untouched, and the full id is always recoverable as `<provider>-<shown>`. A rule
that stripped "the vendor prefix" in general would turn `gpt-5-codex` into `5-codex`, and
there is no way to know in advance which ids that would ruin.

This is a display transform and nothing else. `Session.model`, `--json`, `--wide` and the
web UI all carry the full id, because that is the string someone pastes into a bug report.

The column is then sized to what it actually holds rather than to a guessed constant, and
the working directory takes what is left: `opus-5` and `claude-opus-4-1-20260805` want very
different widths, and the path is the most compressible thing on the row.

CTX is six cells wide, not five. It reads `-` for every adapter today because neither
reports context usage, but the widest value it can hold is `100%`, and a five-wide column
truncated that to `10…` the moment a provider reported a full window.

### Provenance on screen

Every value goes through `Observed.render()`:

| Provenance | Renders as | Why it looks like that |
|---|---|---|
| `PROVIDER_REPORTED`, `OBSERVED`, `DERIVED` | `3` | Someone actually knows this |
| `ESTIMATED` | `~3` | Computed from a stated assumption, never a plain number |
| `UNAVAILABLE` | `-` | Not exposed. Never `0`, never blank, never omitted |

`--wide` adds the basis line under each row (session id, ownership basis and confidence,
model, context percentage, ahead/behind, repository) plus the ownership explanation and a
usage block. The usage block prints the provenance label next to every metric, and an
`ESTIMATED` or `UNAVAILABLE` value prints its note underneath. That block is the honest
version of a usage dashboard: it says where each number came from and admits the ones the
provider does not expose.

### Colour and glyphs

Colour is emitted only when `color=True`; `--no-color` and a non-tty produce clean ASCII.

The glyph set is chosen by trying to encode it, not by matching encoding names: if
`sys.stdout.encoding` cannot represent `●·═…✅❌`, the ASCII set (`*`, `o`, `!`, `#`, `?`)
is used instead. A `UnicodeEncodeError` at print time would take the whole roll call with
it, and Windows consoles report several encodings that differ in exactly this. The
capability matrix pads on display width, so the double-width `✅`/`❌` still line up.

### Sessions

`rollcall sessions` is one row per provider session: provider and kind, session name, the
provider's own state, pid, model, context and working directory.

```
    OWNER               SESSION             STATE     PID      MODEL   CTX  WORKING DIRECTORY
  ! claude/background   nightly docs sweep  working   -        -       -    /home/dev/src/docs-site
  ● claude/interactive  payments audit      working   49110    -       -    /home/dev/src/payments
  ○ codex/interactive   payments            unknown   ~49220   -       -    /home/dev/src/payments

  1 session owns no worktree (marked ! above).
```

The glyph carries the **ownership** fact, because that is the question this view answers:
`!` for a session holding no worktree, `●` for one holding a worktree and working, `○` for
one holding a worktree and not. Those `!` rows sort to the top and are counted on the
closing line, which is printed whether the count is zero or not.

`-` is reserved for what a provider does not expose, so "this session owns no worktree"
(a fact rollcall established rather than one it failed to get) is stated in words and
never as a dash. In the row above, the background session's `-` under PID is the real
thing: `claude agents --json` reports no pid for a background session, so its owner cannot
be liveness-checked at all. A `~` before a pid means the session was matched to a process
by working directory and start time rather than reported, which is how the Codex adapter
has to work.

### Notes

`CollectionNote` entries at level `limitation` or `error` are printed under the table.
A "0 agents" result without its explanation is this tool's worst failure mode: under WSL,
Windows-side agents are not in `/proc` and are invisible, and the note is how the reader
finds that out. `info` notes are not warnings and stay out of the table.

### Demo

When `snapshot.is_demo` is true, every view opens with

```
  ════════════════════════════════════════════════
  DEMO DATA — synthetic, not this machine
  ════════════════════════════════════════════════
```

(`-` instead of the em dash in ASCII mode). This is not decoration. A screenshot of
fabricated agent activity presented as real would be the most dishonest thing this project
could ship, so the banner is asserted in the tests rather than left to good intentions.

## Web UI

```
rollcall serve                          # 127.0.0.1:8787, opens a browser
rollcall serve --port N --no-open
rollcall serve --host ::1               # loopback only; anything else is refused
```

`create_app(snapshot_provider)` returns a Starlette app with the provider injected, so tests
serve a fixture and never touch the machine. `serve()` binds the socket itself: a busy port
produces one clear sentence and a suggested `--port`, not a traceback.

| Route | Returns |
|---|---|
| `/` | the page |
| `/app.js`, `/style.css` | the only two assets, both local |
| `/api/health` | liveness. Does not collect a snapshot |
| `/api/snapshot` | the snapshot as JSON, re-read per request |
| `/api/events` | SSE. `?limit=N` bounds the stream, `?interval=S` paces it |

The page itself polls `/api/snapshot`; `/api/events` exists for anything else that wants a
push. A collector that raises becomes `{"error": "..."}` with a 500 and a message on the
page, because a partial answer beats a blank screen.

### Guarantees

* **Binds 127.0.0.1 only.** A non-loopback `--host` is refused with a message and rewritten
  to loopback.
* **Offline by construction.** No CDN, no font, no analytics, no account, no telemetry, no
  outbound request of any kind. A test reads the three static files and fails on
  `http://`, `https://`, `//cdn`, `@import` or `integrity=`.
* **No build step.** One HTML file, one plain JS file, one stylesheet. No npm, no bundler,
  no framework. A Python package that needs `node` to render is one most people will not
  run.
* **Read-only.** Only `GET` is routed; every other method is a 405.
* Every response carries `Content-Security-Policy: default-src 'none'` plus `nosniff`,
  `no-referrer` and `no-store`. The front end builds nodes with `textContent` and never
  assembles HTML from data: paths, branch names and command lines come from other programs
  and arrive here as untrusted input.

### Layout

Risks first, then the headline sentence, then worktrees in the same problem-first order as
the CLI, then sessions, usage, provider capabilities, and finally what the run could not
see. Clicking a worktree row expands the ownership basis and confidence, whether the owner
is alive, competing claims, the explanation, the changed files, and any findings that name
that worktree. Unavailable values render `-` with a muted `not exposed` chip; estimates
render `~` with an `estimated` chip; hovering either shows the provenance, source and note.
When `is_demo` is true a yellow banner sticks to the top of the page and the tab title
becomes `rollcall (demo data)`.

## Search

`search(snapshot, query, *, limit=20)` ranks across session names and ids, repositories,
branches, worktree paths, changed filenames and risk titles and subjects.

Scoring is deliberately explainable: exact `1.0` > prefix `0.75` > substring `0.5` >
some-terms-of-many `0.35 × fraction`, with `+0.2` for anything a live session owns. Every
hit carries `matched_on` ("branch", "changed file", "session name"), so a result the user
did not expect can be understood rather than guessed at.

**Transcripts are never searched.** Session *titles* are metadata; session *bodies* are the
user's private conversation and are out of scope. The test for it patches `open` and
`Path.read_text` to raise, which is the only way to demonstrate that kind of negative.
