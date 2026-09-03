"""HIGH_CONTEXT -- a live session is near its context limit. MEDIUM.

Conditional on the provider actually saying so. ``Session.context_used_tokens`` and
``context_limit_tokens`` are both ``Observed``; if either is UNAVAILABLE this rule emits
nothing at all. It never estimates a context window from a message count, a transcript size
or a model name in order to have something to warn about -- an invented denominator would
make this warning indistinguishable from a guess, and the whole provenance model exists so
that distinction survives to the screen.
"""

from __future__ import annotations

from ...model import Risk, RiskKind, RiskSeverity, Session, SessionState, Snapshot

KIND = RiskKind.HIGH_CONTEXT
SEVERITY = RiskSeverity.MEDIUM

HIGH_CONTEXT_FRACTION = 0.85
"""Fraction of the provider-reported context window at which this is worth saying.

Set where there is still room to act: at 85% a session can usually still finish the thing it
is doing and hand over deliberately, whereas a threshold at 95% reports a problem the
developer is about to hit anyway and a threshold at 60% fires on ordinary long sessions. It
is a named constant so it appears once, here, and in docs/risks.md.
"""

TERMINAL_STATES = frozenset({SessionState.COMPLETED, SessionState.FAILED, SessionState.STOPPED})
"""A finished session's context is history, not pressure -- nothing is going to be truncated
in a session that has already stopped."""


def evaluate(snapshot: Snapshot) -> list[Risk]:
    risks: list[Risk] = []
    for session in sorted(snapshot.sessions, key=lambda s: (s.provider, s.session_id)):
        if session.state in TERMINAL_STATES:
            continue
        if not (
            session.context_used_tokens.is_available and session.context_limit_tokens.is_available
        ):
            continue
        fraction = session.context_fraction
        if fraction is None or fraction < HIGH_CONTEXT_FRACTION:
            continue
        risks.append(_risk(session, fraction))
    return risks


def _risk(session: Session, fraction: float) -> Risk:
    used = session.context_used_tokens
    limit = session.context_limit_tokens
    percent = f"{fraction:.0%}"

    evidence = [
        f"session {session.session_id}: provider={session.provider} state={session.state.value}",
        f"context_used_tokens={used.value} provenance={used.provenance.value} source={used.source}",
        f"context_limit_tokens={limit.value} provenance={limit.provenance.value} source={limit.source}",
        f"used/limit = {percent} (threshold {HIGH_CONTEXT_FRACTION:.0%})",
        f"cwd={session.cwd.render()} pid={session.pid.render()} model={session.model.render()}",
    ]

    return Risk(
        kind=KIND,
        severity=SEVERITY,
        title=f"{session.provider} session {session.name.render()} is at {percent} of its context window",
        explanation=(
            f"The provider reports {used.value} of {limit.value} context tokens used in session "
            f"{session.session_id} ({percent}). Both numbers are provider-reported, not "
            "estimated. There is little room left for this session to take on more."
        ),
        subjects=(session.session_id,),
        evidence=tuple(evidence),
        suggested_action=(
            "Let this session finish what it is doing and start a fresh one for the next task."
        ),
    )
