# Changelog

All notable changes to this project are documented here. Format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Fixed

- An agent open in the main folder no longer drops abandoned work out of the headline. Those
  folders stay `UNKNOWN`, and are counted with the reason in a line of its own.
- Agents that have ended but were not yet collected by their parent no longer count as live.
- The main folder is no longer reported as uncommitted because of its own worktrees.
- On Windows, folders are written with `\` like everywhere else, and the main folder comes first.
- The last commit time is read on Python 3.10 when git writes UTC as `Z`.
- The docs say which leftover directories rollcall cannot see, and what it reads in session files.

## [0.1.0] - 2026-09-03

First release. Observe only.

### Added

- Ownership join: correlates the OS process table, provider session metadata and
  `git worktree list` into one read-only snapshot. Ownership is always a claim with a recorded
  basis (`PROVIDER_REPORTED_CWD`, `PROCESS_CWD`, `PROCESS_CWD_ANCESTOR`, `PATH_CONVENTION`) and a
  confidence, never an unqualified fact.
- `UNCLAIMED` detection: worktrees with uncommitted changes whose owning process is no longer
  alive. Liveness is PID-reuse safe, so a pid must match its original `create_time` to count.
- Provider adapters for Claude Code (via `claude agents --json` and `~/.claude`) and Codex (via
  `~/.codex`). Gemini, Copilot and OpenCode ship as honest do-nothing stubs with all capabilities
  declared `False`.
- Per-field provenance: `PROVIDER_REPORTED` / `OBSERVED` / `DERIVED` / `ESTIMATED` /
  `UNAVAILABLE` on every value, enforced by the type.
- Risk engine: shared worktree, dirty-unclaimed, same-file collision, stale base, prunable
  worktree, abandoned branch, high context, quota pressure. Pure function of a snapshot; every
  risk carries its evidence.
- Categorical health: `OK` / `ATTENTION` / `AT_RISK` / `UNKNOWN`.
- CLI: table view, `risks`, `sessions`, `worktrees`, `providers`, `search`, `serve`, `--json`,
  `--demo`.
- Local web UI. `rollcall serve` binds `127.0.0.1`, has no build step, and works offline.
- Zero configuration. No hooks, no wrapper, no config file. Repository roots are discovered
  from the current directory, from agent working directories, and from provider history.

### Deliberately not included

Agent launching or control, worktree deletion, PR/CI integration, activity timeline, semantic
collision detection, burn-rate forecasting, numeric health scores, and any form of telemetry.
See [PRODUCT-THESIS.md](PRODUCT-THESIS.md) for why each was cut.
