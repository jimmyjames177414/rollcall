"""The join: who owns this worktree, and are they still alive?

Every other module in rollcall is scaffolding around this one. Usage monitors read billing
files, session dashboards read session files, worktree managers know only the worktrees
they created themselves. None of them can answer the question this module answers, because
answering it needs the OS process table *and* provider session metadata *and* git at the
same time.

Four rules that shape the whole implementation:

**Ownership is a claim, never a fact.** Nothing here asserts an owner without recording the
:class:`~rollcall.model.OwnershipBasis` that produced the claim and the confidence that goes
with it, and the confidence comes from ``BASIS_CONFIDENCE`` in the model rather than being
invented at the call site.

**Path convention is evidence about origin, never about a live owner.** A directory named
``.claude/worktrees/poc-fix`` was created by Claude. That fact outlives the process that
created it, so it says nothing whatsoever about who is there *now*. A worktree matched only
by path convention is the UNCLAIMED case, and treating it as owned would invert the single
finding this tool exists to produce.

**A pid is not an identity.** Liveness requires the pid *and* the creation time to match. An
orphan check that trusts a stale pid reports dead agents as alive, which is worse than not
checking at all.

**Never claim UNCLAIMED without the evidence for it.** UNCLAIMED means "nobody is doing this
work" and a user will act on it. Where something is genuinely unresolvable -- a live agent
whose working directory the OS will not disclose, a repository git cannot read -- the answer
is UNKNOWN, and UNKNOWN is a real answer rather than a failure to produce one.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterable, Sequence

from ..model import (
    BASIS_CONFIDENCE,
    AgentProcess,
    CollectionNote,
    Ownership,
    OwnershipBasis,
    OwnershipState,
    Session,
    SessionState,
    Worktree,
)
from .roots import is_inside, is_strict_ancestor, path_key

_BASIS_STRENGTH: tuple[OwnershipBasis, ...] = (
    OwnershipBasis.PROVIDER_REPORTED_CWD,
    OwnershipBasis.PROCESS_CWD,
    OwnershipBasis.PROCESS_CWD_ANCESTOR,
    OwnershipBasis.PATH_CONVENTION,
    OwnershipBasis.NONE,
)

_WORKING_STATES = frozenset({SessionState.WORKING, SessionState.WAITING_FOR_INPUT})

_FINISHED_STATES = frozenset(
    {
        SessionState.COMPLETED,
        SessionState.FAILED,
        SessionState.STOPPED,
    }
)

PROVIDER_WORKTREE_DIRS: dict[str, str] = {
    ".claude": "claude",
    ".codex": "codex",
}
"""Directory names whose ``<name>/worktrees/<x>`` layout identifies the creating provider."""


# ------------------------------------------------------------------------- claims


@dataclasses.dataclass(frozen=True)
class Claim:
    """One reason to believe somebody holds a worktree."""

    identity: str
    """De-duplication key for the claimant. Two claims with the same identity are the same
    agent seen through two lenses, not two agents."""

    label: str
    """How the claimant is named in ``competing`` and in explanations."""

    basis: OwnershipBasis
    provider: str | None
    session_id: str | None
    pid: int | None
    session_state: SessionState | None
    alive: bool | None
    """True live, False confirmed gone, None unverifiable."""

    counts_as_owner: bool
    """Whether this claim contributes to ACTIVE / IDLE / SHARED."""

    blocks_determination: bool
    """Whether this claim makes the answer UNKNOWN rather than resolving it."""

    detail: str
    """One clause, folded into the human-readable explanation."""

    @property
    def strength(self) -> int:
        return _BASIS_STRENGTH.index(self.basis)

    @property
    def key(self) -> str:
        """Stable identifier for ``Ownership.competing``.

        The session id when the claimant is a session, else ``pid:<n>``. Deliberately not
        ``label``: that is display text, and it used to travel into ``Risk.subjects`` and
        therefore into ``Risk.id``, making a risk's identity depend on its formatting.
        """
        if self.session_id:
            return self.session_id
        if self.pid is not None:
            return f"pid:{self.pid}"
        return self.label


def correlate_ownership(
    worktrees: Sequence[Worktree],
    sessions: Sequence[Session],
    processes: Sequence[AgentProcess],
) -> tuple[list[Ownership], list[CollectionNote]]:
    """Decide ownership for every worktree. One :class:`Ownership` per worktree, always."""
    notes: _Notes = _Notes()
    liveness = _Liveness(processes, notes)

    keyed: list[tuple[str, Worktree]] = [(path_key(w.path), w) for w in worktrees]
    by_key: dict[str, list[Claim]] = {key: [] for key, _ in keyed}

    root_processes = [p for p in processes if p.is_agent_root]
    blind = [p for p in root_processes if not p.cwd]
    if blind:
        notes.add(
            "limitation",
            f"{len(blind)} live agent process(es) did not disclose a working directory "
            f"(pids {', '.join(str(p.pid) for p in sorted(blind, key=lambda x: x.pid))}); "
            "worktrees with no other evidence are reported UNKNOWN rather than UNCLAIMED",
        )
    if sessions and not processes:
        notes.add(
            "limitation",
            "provider sessions were found but the process table produced nothing, so no "
            "session owner can be confirmed live",
        )

    for claim, cwd in _session_claims(sessions, liveness, notes):
        target = _deepest_containing(keyed, cwd)
        if target is not None:
            by_key[target].append(claim)

    for proc in root_processes:
        if not proc.cwd:
            continue
        cwd = path_key(proc.cwd)
        alive, detail, blocks = liveness.check(proc.pid, expect_create_time=proc.create_time)
        target = _deepest_containing(keyed, cwd)
        if target is not None:
            by_key[target].append(
                _process_claim(proc, OwnershipBasis.PROCESS_CWD, alive, detail, blocks, cwd)
            )
        for key, _ in keyed:
            if key != target and is_strict_ancestor(cwd, key):
                by_key[key].append(
                    _process_claim(
                        proc, OwnershipBasis.PROCESS_CWD_ANCESTOR, alive, detail, blocks, cwd
                    )
                )

    ownerships: list[Ownership] = []
    for key, worktree in keyed:
        convention = path_convention_provider(worktree.path)
        if convention is not None:
            by_key[key].append(_convention_claim(convention, worktree.path))
        ownerships.append(_decide(worktree, by_key[key], blind_process_count=len(blind)))
    return ownerships, notes.drain()


# ------------------------------------------------------------------------- decision


def _decide(worktree: Worktree, claims: list[Claim], *, blind_process_count: int) -> Ownership:
    """Turn the claims on one worktree into a state, a basis and a sentence.

    Two rules here were written against false positives seen on a real machine, and both
    exist because a wrong CRITICAL is more expensive than a missing one.

    **An agent positioned above the worktree never establishes ownership.** Three agents
    running in one repository root is the ordinary shape of parallel work, and that root is
    an ancestor of every nested worktree. Reading each as an owner turned every nested
    worktree into a collision warning about worktrees none of them had opened. An ancestor
    claim is a ``contender``: it prevents a confident answer without supplying one.

    **SHARED requires two owners confirmed alive.** ``SHARED`` feeds a CRITICAL "these
    agents will overwrite each other", and that warning has to be earned. Where two or more
    claim a worktree and fewer than two are confirmed alive, the answer is ``UNKNOWN`` naming
    how many could not be verified -- never one of them quietly picked as the owner.

    **An unverifiable claim never establishes ownership either**, even alone. A provider goes
    on listing a background session long after the daemon behind it has died, so being listed
    is not evidence of life, and a lone such claim resolves to ``UNKNOWN``. It is still never
    ``UNCLAIMED``: not confirming an owner is not the same as confirming there is none.

    ``UNKNOWN`` is a reported answer rather than a hole -- the CLI prints "N worktrees could
    not be attributed to any session" next to the unclaimed headline -- whereas ``IDLE`` would
    state that somebody is on it. Calling a dead session's worktree owned also suppresses the
    ``PRUNABLE_WORKTREE`` rule, admits it to ``FILE_COLLISION`` pairing, and raises
    ``STALE_BASE`` against an owner that does not exist.
    """
    deduped = _dedupe(claims)
    contenders = _strongest([c for c in deduped if c.counts_as_owner or c.blocks_determination])
    owners = [c for c in contenders if c.counts_as_owner]
    # SHARED's precondition restated where it is used rather than left to be inferred from
    # the three claim constructors that currently happen to guarantee it.
    confirmed = [c for c in owners if c.alive is True]

    if len(confirmed) > 1:
        primary = confirmed[0]
        return _ownership(
            worktree,
            OwnershipState.SHARED,
            primary,
            # ``competing`` is typed as session ids, so it carries the bare id whenever the
            # claimant has one. A process-only owner has none; its label goes in rather than
            # dropping the claimant entirely, and the readable form is in the explanation.
            competing=tuple(c.key for c in confirmed[1:]),
            explanation=(
                f"{len(confirmed)} live agents hold this worktree "
                f"({', '.join(c.label for c in confirmed)}) and {_basis_phrase(primary)}. "
                "Concurrent agents in one working tree overwrite each other's edits."
            ),
        )

    if len(contenders) > 1:
        primary = contenders[0]
        unverified = len(contenders) - len(confirmed)
        return _ownership(
            worktree,
            OwnershipState.UNKNOWN,
            primary,
            unresolved=True,
            explanation=(
                f"{len(contenders)} agents claim this worktree "
                f"({', '.join(c.label for c in contenders)}) and {_basis_phrase(primary)}, "
                f"but {unverified} of those claims could not be confirmed as a live owner, "
                "so this is not reported as a collision and no single owner is assumed. "
                f"{primary.detail}"
            ),
        )

    if len(owners) == 1:
        primary = owners[0]
        working = primary.session_state in _WORKING_STATES
        state = OwnershipState.ACTIVE if working else OwnershipState.IDLE
        activity = (
            f"reports it is {primary.session_state.value}"
            if primary.session_state is not None
            else "has no provider-reported session state"
        )
        return _ownership(
            worktree,
            state,
            primary,
            explanation=(
                f"{primary.label} {activity} and {_basis_phrase(primary)}. {primary.detail}"
                + _caveat(primary)
            ),
        )

    if worktree.exists_on_disk and worktree.state.error:
        return _unknown_without_claimant(
            worktree,
            f"git could not be read in this worktree ({worktree.state.error}), so its "
            "ownership cannot be established.",
        )

    # Claims that name a specific former owner on a basis that put it *inside* the worktree.
    # An ancestor claim is excluded by construction: it never established ownership, so it
    # cannot establish that ownership ended.
    positional_dead = [
        c
        for c in deduped
        if c.alive is False and c.basis is not OwnershipBasis.PROCESS_CWD_ANCESTOR
    ]
    named_dead = _strongest(
        [c for c in positional_dead if c.session_id is not None or c.pid is not None]
    )
    if named_dead:
        primary = named_dead[0]
        return _ownership(
            worktree,
            OwnershipState.UNCLAIMED,
            primary,
            explanation=(
                f"No live process owns this worktree, and {_basis_phrase(primary)}. "
                f"{primary.detail}{_unseen_owner_caveat(contenders, blind_process_count)}"
            ),
        )

    if contenders:
        primary = contenders[0]
        return _ownership(
            worktree,
            OwnershipState.UNKNOWN,
            primary,
            unresolved=True,
            explanation=(
                f"Ownership could not be determined for the claim that "
                f"{_basis_phrase(primary)}. {primary.detail}{_caveat(primary)}"
            ),
        )

    if blind_process_count:
        return _unknown_without_claimant(
            worktree,
            f"nothing claims this worktree, but {blind_process_count} live agent "
            "process(es) did not disclose a working directory, so it cannot be confirmed "
            "unowned.",
        )

    residual_dead = _strongest(positional_dead)
    if residual_dead:
        primary = residual_dead[0]
        return _ownership(
            worktree,
            OwnershipState.UNCLAIMED,
            primary,
            explanation=(
                f"No live process owns this worktree, and {_basis_phrase(primary)}. "
                f"{primary.detail}"
            ),
        )

    return _ownership(
        worktree,
        OwnershipState.UNCLAIMED,
        None,
        explanation=(
            "No session and no live process refers to this worktree"
            + (
                f", and its {worktree.state.change_count} uncommitted change(s) are not "
                "being worked on."
                if worktree.state.is_dirty
                else "."
            )
        ),
    )


def _unseen_owner_caveat(contenders: Sequence[Claim], blind_process_count: int) -> str:
    """What is still unresolved when a named owner is reported gone.

    An UNCLAIMED verdict over a named dead owner is kept -- it is the finding the tool
    exists for, and losing it whenever some agent happens to be running in the parent
    repository would gut the product -- but anything that could still be an unseen owner is
    stated so the reader can judge it.
    """
    parts: list[str] = []
    if contenders:
        parts.append(
            f" {len(contenders)} live agent(s) are positioned above this worktree "
            f"({', '.join(c.label for c in contenders)}) and may be working in it."
        )
    if blind_process_count:
        parts.append(
            f" {blind_process_count} live agent process(es) did not disclose a working "
            "directory, so an unseen owner cannot be ruled out."
        )
    return "".join(parts)


def _ownership(
    worktree: Worktree,
    state: OwnershipState,
    claim: Claim | None,
    *,
    competing: tuple[str, ...] = (),
    explanation: str = "",
    unresolved: bool = False,
) -> Ownership:
    """Build the record.

    ``competing`` is only ever passed on a ``SHARED`` record. The model states that a
    non-empty ``competing`` implies ``SHARED``, and consumers rely on that: the
    ``SHARED_WORKTREE`` rule treats competing claims against a live owner as a collision
    even when the state says otherwise, so populating the field on an ``UNKNOWN`` record
    raises the CRITICAL this layer just decided *not* to raise. Rival claimants on an
    unresolved record are named in the explanation instead, where they inform without
    asserting.

    ``unresolved`` says no owner was established at all, so ``owner_alive`` -- a fact *about
    the owner* -- has no subject and is left unset rather than borrowed from a claimant that
    was not accepted as the owner.
    """
    basis = claim.basis if claim else OwnershipBasis.NONE
    return Ownership(
        worktree_path=worktree.path,
        state=state,
        provider=claim.provider if claim else None,
        session_id=claim.session_id if claim else None,
        pid=claim.pid if claim else None,
        basis=basis,
        owner_alive=None if unresolved or claim is None else claim.alive,
        confidence=BASIS_CONFIDENCE[basis],
        competing=competing,
        explanation=explanation.strip(),
    )


def _unknown_without_claimant(worktree: Worktree, reason: str) -> Ownership:
    return Ownership(
        worktree_path=worktree.path,
        state=OwnershipState.UNKNOWN,
        basis=OwnershipBasis.NONE,
        owner_alive=None,
        confidence=BASIS_CONFIDENCE[OwnershipBasis.NONE],
        explanation=f"Ownership could not be determined: {reason}",
    )


def _dedupe(claims: Iterable[Claim]) -> list[Claim]:
    """One claim per claimant, keeping its strongest basis.

    A session that reports pid 4242 and the live process 4242 are the same agent; without
    this fold, that agent would look like two owners and every worktree it holds would be
    reported SHARED.
    """
    best: dict[str, Claim] = {}
    for claim in claims:
        current = best.get(claim.identity)
        if current is None or claim.strength < current.strength:
            best[claim.identity] = claim
    by_pid: dict[int, Claim] = {
        c.pid: c for c in best.values() if c.pid is not None and c.session_id is not None
    }
    out = [
        c
        for c in best.values()
        if not (c.session_id is None and c.pid is not None and c.pid in by_pid)
    ]
    return sorted(out, key=lambda c: (c.strength, c.label))


def _strongest(claims: Sequence[Claim]) -> list[Claim]:
    """Only the claims at the strongest basis present.

    Without this, an agent sitting in a repository root would add a weak ancestor claim to
    every nested worktree and turn each one into a false SHARED.
    """
    if not claims:
        return []
    best = min(c.strength for c in claims)
    return [c for c in claims if c.strength == best]


def _basis_phrase(claim: Claim) -> str:
    return {
        OwnershipBasis.PROVIDER_REPORTED_CWD: "the provider named this directory for that session",
        OwnershipBasis.PROCESS_CWD: "its working directory is inside this worktree",
        OwnershipBasis.PROCESS_CWD_ANCESTOR: (
            "its working directory only contains this worktree, so it may never have touched it"
        ),
        OwnershipBasis.PATH_CONVENTION: (
            "the path follows a provider worktree naming convention, which describes how the "
            "directory was created and not who is in it now"
        ),
        OwnershipBasis.NONE: "no basis was established",
    }[claim.basis]


def _caveat(claim: Claim) -> str:
    if claim.basis is OwnershipBasis.PROCESS_CWD_ANCESTOR:
        return " This is a weak claim: confirm before relying on it."
    if claim.alive is None:
        return " Liveness is unverified."
    return ""


# ------------------------------------------------------------------------- claim sources


def _session_claims(
    sessions: Iterable[Session], liveness: _Liveness, notes: _Notes
) -> list[tuple[Claim, str]]:
    out: list[tuple[Claim, str]] = []
    for session in sessions:
        cwd = session.cwd.value
        if not cwd:
            notes.add(
                "limitation",
                f"session {session.session_id} ({session.provider}) reports no working "
                "directory, so it cannot be matched to a worktree",
            )
            continue
        pid = session.pid.value
        label = f"{session.provider} session {session.session_id}"
        if pid is None:
            finished = session.state in _FINISHED_STATES
            out.append(
                (
                    Claim(
                        identity=f"session:{session.provider}:{session.session_id}",
                        label=label,
                        basis=OwnershipBasis.PROVIDER_REPORTED_CWD,
                        provider=session.provider,
                        session_id=session.session_id,
                        pid=None,
                        session_state=session.state,
                        alive=False if finished else None,
                        counts_as_owner=False,
                        blocks_determination=not finished,
                        detail=(
                            f"The provider reports it as {session.state.value}."
                            if finished
                            else (
                                "The provider exposes no pid for this session, which is "
                                "normal for a background session, so its liveness cannot be "
                                "checked against the process table. A provider will list a "
                                "background session long after the daemon behind it has "
                                "died, so being listed is not evidence of life."
                            )
                        ),
                    ),
                    path_key(cwd),
                )
            )
            continue

        alive, detail, blocks = liveness.check(pid)
        out.append(
            (
                Claim(
                    identity=f"session:{session.provider}:{session.session_id}",
                    label=f"{label} (pid {pid})",
                    basis=OwnershipBasis.PROVIDER_REPORTED_CWD,
                    provider=session.provider,
                    session_id=session.session_id,
                    pid=pid,
                    session_state=session.state,
                    alive=alive,
                    counts_as_owner=alive is True,
                    blocks_determination=blocks,
                    detail=detail,
                ),
                path_key(cwd),
            )
        )
    return out


def _process_claim(
    proc: AgentProcess,
    basis: OwnershipBasis,
    alive: bool | None,
    detail: str,
    blocks: bool,
    cwd: str,
) -> Claim:
    """A live process's claim on a worktree.

    An ancestor claim -- the process sits *above* the worktree -- never establishes
    ownership, whatever its liveness. Several agents running in one repository root is the
    ordinary shape of parallel work, not a collision, and treating each as an owner of every
    worktree beneath them produced a CRITICAL collision warning on worktrees none of them
    had opened. It still blocks a confident answer, because an agent in the parent may
    genuinely be editing files in the worktree, which is what the 0.45 confidence says.
    """
    ancestor = basis is OwnershipBasis.PROCESS_CWD_ANCESTOR
    return Claim(
        identity=f"process:{proc.pid}:{proc.create_time}",
        label=f"pid {proc.pid} ({proc.name})",
        basis=basis,
        provider=proc.provider_hint,
        session_id=None,
        pid=proc.pid,
        session_state=None,
        alive=alive,
        counts_as_owner=alive is True and not ancestor,
        blocks_determination=blocks or (ancestor and alive is not False),
        detail=f"{detail} Its working directory is {cwd}.",
    )


def _convention_claim(provider: str, path: str) -> Claim:
    return Claim(
        identity=f"convention:{path}",
        label=f"{provider} worktree layout",
        basis=OwnershipBasis.PATH_CONVENTION,
        provider=provider,
        session_id=None,
        pid=None,
        session_state=None,
        alive=False,
        counts_as_owner=False,
        blocks_determination=False,
        detail=(
            f"The directory layout says {provider} created it, which survives the process "
            "that created it and is not evidence of a live owner."
        ),
    )


def path_convention_provider(path: str) -> str | None:
    """The provider whose worktree layout this path follows, if any.

    Matches ``<anything>/.claude/worktrees/<name>`` and the equivalent for other providers.
    Suggestive of origin only -- see the module docstring.
    """
    parts = [p for p in path.replace("\\", "/").split("/") if p]
    for index in range(len(parts) - 2):
        provider = PROVIDER_WORKTREE_DIRS.get(parts[index].lower())
        if provider is not None and parts[index + 1].lower() == "worktrees":
            return provider
    return None


# ------------------------------------------------------------------------- liveness


class _Liveness:
    """Liveness lookups, cached, PID-reuse safe, and never fatal.

    Two failure shapes are deliberately kept apart. A pid that is simply gone is a confirmed
    dead owner and produces UNCLAIMED -- the finding this tool exists for. A pid that is
    running but is not one of the discovered agent processes is *ambiguous*: the number may
    have been reused by something unrelated, so it produces UNKNOWN rather than a
    confident answer in either direction.
    """

    def __init__(self, processes: Sequence[AgentProcess], notes: _Notes) -> None:
        self._by_pid = {p.pid: p for p in processes}
        self._notes = notes
        self._cache: dict[tuple[int, float | None], tuple[bool | None, str, bool]] = {}

    def check(
        self, pid: int, *, expect_create_time: float | None = None
    ) -> tuple[bool | None, str, bool]:
        """``(alive, human detail, blocks determination)``."""
        known = self._by_pid.get(pid)
        create_time = (
            expect_create_time
            if expect_create_time is not None
            else (known.create_time if known else None)
        )
        cache_key = (pid, create_time)
        if cache_key in self._cache:
            return self._cache[cache_key]
        result = self._evaluate(pid, create_time, known is not None)
        self._cache[cache_key] = result
        return result

    def _evaluate(
        self, pid: int, create_time: float | None, discovered: bool
    ) -> tuple[bool | None, str, bool]:
        try:
            alive = self._is_alive(pid, create_time)
        except Exception as exc:
            self._notes.add(
                "error",
                f"liveness could not be verified ({type(exc).__name__}: {exc}); affected "
                "worktrees are reported UNKNOWN",
            )
            return None, f"Liveness for pid {pid} could not be verified.", True

        if not alive:
            if create_time is not None:
                return (
                    False,
                    f"The process that held pid {pid} has exited (its creation time no "
                    "longer matches, so the pid alone would have been misleading).",
                    False,
                )
            return False, f"No process with pid {pid} is running.", False

        if not discovered:
            return (
                None,
                f"A process with pid {pid} is running, but it is not one of the discovered "
                "agent processes, so it cannot be confirmed as this owner.",
                True,
            )
        return True, f"Process {pid} is running and its creation time matches.", False

    @staticmethod
    def _is_alive(pid: int, create_time: float | None) -> bool:
        from .. import discovery

        return bool(discovery.is_alive(pid, create_time))


class _Notes:
    """Collection notes, de-duplicated by message so one bad input cannot flood the output."""

    def __init__(self) -> None:
        self._seen: dict[str, CollectionNote] = {}

    def add(self, level: str, message: str) -> None:
        self._seen.setdefault(message, CollectionNote(level, "gitscan.ownership", message))

    def drain(self) -> list[CollectionNote]:
        return list(self._seen.values())


def _deepest_containing(keyed: Sequence[tuple[str, Worktree]], cwd: str) -> str | None:
    """The most specific worktree containing ``cwd``.

    Specificity is the whole point. ``.claude/worktrees/poc`` sits *inside* the repository
    root, which is itself a worktree, so a cwd in the linked worktree is inside both. The
    agent is working in the linked one; attributing it to the root as well would mark the
    root as busy and the linked worktree as unowned, exactly backwards.
    """
    best: str | None = None
    for key, _ in keyed:
        if is_inside(cwd, key) and (best is None or len(key) > len(best)):
            best = key
    return best
