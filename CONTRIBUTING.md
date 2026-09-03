# Contributing

## Setup

```bash
git clone https://github.com/jimmyjames177414/rollcall
cd rollcall
uv venv && uv pip install -e ".[dev]"
uv run pytest
```

Checks that must pass:

```bash
uv run ruff format --check .
uv run ruff check .
uv run python -m mypy --strict src/rollcall
uv run pytest
```

## The rules that matter here

Most of this is an ordinary Python project. Four things are not negotiable, because they are what
the project *is*:

1. **Read-only.** No git subcommand that writes, ever. Every git call goes through
   `gitscan.gitcmd` and carries `--no-optional-locks`, because we read working directories that
   live agents are using. `tests/test_readonly_guarantee.py` enforces both.
2. **Provenance on every value.** Anything that reaches a `Snapshot` is an `Observed[T]` carrying
   how it was obtained. If a provider does not expose something, it is `UNAVAILABLE` — never `0`,
   never omitted, never guessed. An `ESTIMATED` value must state its assumption.
3. **Declared capabilities.** A provider adapter says what it can actually do. A capability set
   with everything `True` will be sent back.
4. **No fabricated activity.** Fixtures are synthetic and labelled. The demo snapshot carries
   `is_demo` and every renderer shows a banner for it.

## Adding a provider adapter

The most useful contribution. `src/rollcall/discovery/providers/` has a `base.py` protocol,
working `claude.py` and `codex.py` adapters, and honest do-nothing stubs for Gemini, Copilot and
OpenCode. To fill one in:

1. Implement the protocol.
2. Declare `ProviderCapabilities` truthfully — a stub that returns no sessions and admits it is
   more valuable than one that guesses.
3. Add a captured (synthetic, redacted) fixture under `tests/fixtures/discovery/`.
4. Register it in `registry.py`.

Any field the provider does not expose is `unavailable(...)`. That is the whole review standard.

## Good first issues

- **Fill in the Gemini CLI adapter.** `~/.gemini` exists; its live-session semantics are
  unverified. Discover them, write a fixture, flip the capability flags that are genuinely true.
- **Fill in the Copilot CLI adapter.** Same shape; `~/.copilot` has a `session-store.db`.
- **Fill in the OpenCode adapter.**
- **macOS process-cwd permissions.** Reading another process's cwd can be denied on macOS; make
  the failure a precise `CollectionNote` rather than a generic one.
- **Windows terminal detection.** `tty` is `UNAVAILABLE` on Windows; find out whether the owning
  Windows Terminal tab is discoverable and report honestly if it is not.
- **Add an SCM adapter interface** for pull-request and CI state (GitHub via `gh` if present).
  Deliberately deferred to v0.2 — the interface is the interesting half.
- **A `--watch` mode** for the CLI that redraws on change.

## What will be turned down

- Anything that launches, resumes or kills an agent. rollcall observes; that boundary is the
  product, not a phase.
- Anything that deletes a worktree. Recommendations are welcome; execution is not.
- A numeric health score. Categorical health is honest about inputs that do not support a 72/100.
- A build step for the web UI. It is one HTML file and plain JS on purpose.
- Telemetry, in any form, opt-in included.

## Style

`ruff` for both lint and format; `mypy --strict` passes. Comments explain *why*, not *what*.
Tests use the builders in `tests/conftest.py`, and git behaviour is tested against real
repositories built in `tmp_path` — never mocks.
