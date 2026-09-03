"""Secret redaction. Owned by the principal architect; a security primitive.

Command lines and remote URLs routinely carry credentials. Anything that reaches a
Snapshot has been through here, because a Snapshot can be written to disk, served over
HTTP and pasted into a bug report.
"""

from __future__ import annotations

import re

REDACTED = "[REDACTED]"

# Ordered: more specific patterns first.
_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # url with inline credentials -- https://user:pass@host
    (
        re.compile(r"(?P<pre>[a-zA-Z][a-zA-Z0-9+.-]*://)[^/\s:@]+:[^/\s@]+@"),
        r"\g<pre>" + REDACTED + "@",
    ),
    # --flag=secret / --flag secret for credential-ish flag names
    (
        re.compile(
            r"(?P<flag>--?[\w.-]*(?:api[-_]?key|apikey|token|secret|password|passwd|pwd|auth|credential)s?[\w.-]*)"
            r"(?P<sep>[=\s]+)(?P<val>[^\s]+)",
            re.IGNORECASE,
        ),
        r"\g<flag>\g<sep>" + REDACTED,
    ),
    # KEY=value environment-style assignments
    (
        re.compile(
            r"(?P<key>\b[\w.]*(?:API[-_]?KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL)[\w.]*)=(?P<val>[^\s]+)",
            re.IGNORECASE,
        ),
        r"\g<key>=" + REDACTED,
    ),
    # bare high-entropy credential shapes
    (re.compile(r"\bghp_[A-Za-z0-9]{16,}\b"), REDACTED),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), REDACTED),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{16,}\b"), REDACTED),
    (re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{20,}\b"), REDACTED),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), REDACTED),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"), REDACTED),
    (re.compile(r"\bey[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"), REDACTED),
)


def redact(text: str) -> str:
    """Remove credential-shaped substrings. Idempotent."""
    out = text
    for pattern, repl in _PATTERNS:
        out = pattern.sub(repl, out)
    return out


def redact_argv(argv: list[str] | tuple[str, ...]) -> tuple[str, ...]:
    """Redact a command line, handling the ``--token VALUE`` split-across-args case that a
    per-argument regex cannot see."""
    args = list(argv)
    flag_re = re.compile(
        r"^--?[\w.-]*(?:api[-_]?key|apikey|token|secret|password|passwd|pwd|auth|credential)s?[\w.-]*$",
        re.IGNORECASE,
    )
    out: list[str] = []
    skip_next = False
    for i, a in enumerate(args):
        if skip_next:
            out.append(REDACTED)
            skip_next = False
            continue
        if flag_re.match(a) and i + 1 < len(args) and not args[i + 1].startswith("-"):
            out.append(a)
            skip_next = True
            continue
        out.append(redact(a))
    return tuple(out)
