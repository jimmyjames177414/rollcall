# Changelog

All notable changes to this project are documented here. Format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
[Semantic Versioning](https://semver.org/).

## [0.1.0] - 2026-09-03

First release. Observe only.

### Added

- **Ownership join** — correlates the OS process table, provider session metadata and
  `git worktree list` into one read-only snapshot. Ownership is always a claim with a recorded
  basis (`PROVIDER_REPORTED_CWD`, `PROCESS_CWD`, `PROCESS_CWD_ANCESTOR`, `PATH_CONVENTION`) and a
  confidence, never an unqualified fact.
- **`UNCLAIMED` detection** — worktrees with uncommitted changes whose owning process is no longer
  alive. Liveness is PID-reuse safe: a pid must match its original `create_time` to count.
- **Provider adapters** — Claude Code (via `claude agents --json` and `~/.claude`) and Codex (via
  `~/.codex`). Gemini, Copilot and OpenCode ship as honest do-nothing stubs with all capabilities
  declared `False`.
- **Per-field provenance** — `PROVIDER_REPORTED` / `OBSERVED` / `DERIVED` / `ESTIMATED` /
  `UNAVAILABLE` on every value, enforced by the type.
- **Risk engine** — shared worktree, dirty-unclaimed, same-file collision, stale base, prunable
  worktree, abandoned branch, high context, quota pressure. Pure function of a snapshot; every
  risk carries its evidence.
- **Categorical health** — `OK` / `ATTENTION` / `AT_RISK` / `UNKNOWN`.
- **CLI** — table view, `risks`, `sessions`, `worktrees`, `providers`, `search`, `serve`, `--json`,
  `--demo`.
- **Local web UI** — `rollcall serve`, bound to `127.0.0.1`, no build step, fully offline.
- **Zero configuration** — no hooks, no wrapper, no config file. Repository roots are discovered
  from the current directory, from agent working directories, and from provider history.

### Deliberately not included

Agent launching or control, worktree deletion, PR/CI integration, activity timeline, semantic
collision detection, burn-rate forecasting, numeric health scores, and any form of telemetry.
See [PRODUCT-THESIS.md](PRODUCT-THESIS.md) for why each was cut.
