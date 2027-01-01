# Security

## Reporting

Open a [private security advisory](https://github.com/jimmyjames177414/rollcall/security/advisories/new).
Please do not open a public issue for a vulnerability.

## What rollcall reads

Exhaustively, so you can audit the claim rather than trust it:

| Source | What is read | Why |
|---|---|---|
| OS process table (`psutil`) | pid, ppid, name, exe, **redacted** command line, cwd, create time, tty, username, status | The left-hand side of the ownership join |
| `claude agents --json` | session id, cwd, kind, state, name, start time, pid | Authoritative session list |
| `~/.claude/projects/` | **directory names only** for repository candidates; from session files the token counters, and the model name, which it looks for in the last 512 KB of each | Zero-config root discovery; usage attribution; the MODEL column |
| `~/.codex/` | session index entries and rollout file metadata | Codex session discovery |
| `git` | `worktree list`, `status`, `rev-parse`, `rev-list`, `for-each-ref`, `log -1` | Worktree and working-copy state |

## What rollcall never does

- **Never writes to a repository.** No `commit`, `add`, `checkout`, `reset`, `clean`, `push`,
  `fetch`, `merge`, `rebase`, `stash`, `prune`, `gc`, `worktree add`, `worktree remove`. This is
  enforced by a test that greps the source, not by good intentions.
- **Never runs a git command without `--no-optional-locks`.** rollcall reads working directories
  that live agents are actively using; contending for `index.lock` would make it harmful rather
  than merely useless.
- **Never keeps or shows conversation content.** Session *titles* are metadata and are read.
  Session *bodies* are your private conversation with a model. The counters and the model name
  stand in the same files, line by line beside it, so rollcall opens those files, takes these
  fields out of each line, and drops the rest. No prose, tool input or tool output gets into a
  snapshot.
- **Never sends anything anywhere.** No telemetry, no account, no update check, no CDN. The web UI
  binds `127.0.0.1`, vendors all of its CSS and JS, and works with the network cable out.
- **Never launches, resumes, kills or controls an agent.** Observation only.

## Secret redaction

Command lines and remote URLs routinely carry credentials. Everything passes through
`rollcall.redact` before it can enter a `Snapshot`, because a snapshot can be written to disk,
served over HTTP and pasted into a bug report. Redacted shapes include `--api-key`/`--token`-style
flags and their values (including the split-across-two-argv case), `KEY=value` assignments,
inline URL credentials, and the literal shapes of GitHub, OpenAI/Anthropic, AWS, Slack and JWT
tokens.

If you find a credential shape that survives redaction, that is a security bug and the advisory
link above is the right place for it.

## Threat model, honestly

rollcall runs with your own privileges and reads your own processes. It does not sandbox itself and
it is not a security tool. Two risks are realistic. Accidental disclosure: a snapshot carrying a
token, or a screenshot carrying a private path. Accidental interference with a running agent. Both
are addressed above. It does not defend against a hostile local user, who already has everything it
reads.
