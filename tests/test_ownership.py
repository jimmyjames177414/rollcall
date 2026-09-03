"""The ownership join: who holds this worktree, and are they still alive?

Every other test file in this layer supports this one. The cases below are the reason the
tool exists, and the two that matter most are:

* **a dead owner over uncommitted work.** A worktree with changes nobody is working on is
  the finding no single-source tool can compute, and it must be produced confidently.
* **path convention alone.** ``.claude/worktrees/poc`` names how a directory was *created*.
  That fact outlives the process that created it, so reading it as a live owner would turn
  the flagship finding upside down and report abandoned work as busy.

``discovery.is_alive`` is the only thing mocked here, because the machine's real process
table cannot be arranged into the cases that need testing. Git is never mocked: the git
integration at the end runs against a real repository built by real git.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import (
    make_process,
    make_session,
    make_working_state,
    make_worktree,
    requires_git,
)
from rollcall import discovery
from rollcall.config import Config
from rollcall.gitscan import correlate_ownership, discover_repositories
from rollcall.gitscan.ownership import path_convention_provider
from rollcall.model import OwnershipBasis, OwnershipState, SessionKind, SessionState

LIVE_CREATED = 1_780_000_000.0


@pytest.fixture
def living(monkeypatch: pytest.MonkeyPatch) -> dict[int, float | None]:
    """Control which pids are alive, and with which creation time.

    ``{pid: create_time}`` means alive; ``create_time`` of ``None`` means "alive, creation
    time unknown". A pid absent from the mapping is not running.
    """
    table: dict[int, float | None] = {}

    def fake_is_alive(pid: int, create_time: float | None = None) -> bool:
        if pid not in table:
            return False
        actual = table[pid]
        if create_time is None or actual is None:
            return True
        return abs(actual - create_time) < 0.001

    monkeypatch.setattr(discovery, "is_alive", fake_is_alive)
    return table


def only(worktrees, sessions, processes):  # type: ignore[no-untyped-def]
    ownerships, notes = correlate_ownership(worktrees, sessions, processes)
    assert len(ownerships) == len(worktrees)
    return ownerships[0], notes


# --------------------------------------------------------------------- live owners


def test_a_working_session_in_its_own_worktree_is_active(living: dict) -> None:
    living[4242] = LIVE_CREATED
    worktree = make_worktree("/repo/wt")
    session = make_session(cwd="/repo/wt", pid=4242, state=SessionState.WORKING)
    process = make_process(pid=4242, cwd="/repo/wt", create_time=LIVE_CREATED)
    ownership, _ = only([worktree], [session], [process])
    assert ownership.state is OwnershipState.ACTIVE
    assert ownership.basis is OwnershipBasis.PROVIDER_REPORTED_CWD
    assert ownership.confidence == 0.95
    assert ownership.owner_alive is True
    assert ownership.session_id == "sess-1"
    assert ownership.pid == 4242
    assert ownership.explanation


def test_a_live_session_that_is_not_working_is_idle(living: dict) -> None:
    living[4242] = LIVE_CREATED
    ownership, _ = only(
        [make_worktree("/repo/wt")],
        [make_session(cwd="/repo/wt", pid=4242, state=SessionState.IDLE)],
        [make_process(pid=4242, cwd="/repo/wt", create_time=LIVE_CREATED)],
    )
    assert ownership.state is OwnershipState.IDLE
    assert ownership.owner_alive is True


def test_a_session_waiting_for_input_still_counts_as_active(living: dict) -> None:
    """Waiting on the user is the agent holding the worktree, not releasing it."""
    living[4242] = LIVE_CREATED
    ownership, _ = only(
        [make_worktree("/repo/wt")],
        [make_session(cwd="/repo/wt", pid=4242, state=SessionState.WAITING_FOR_INPUT)],
        [make_process(pid=4242, cwd="/repo/wt", create_time=LIVE_CREATED)],
    )
    assert ownership.state is OwnershipState.ACTIVE


def test_a_process_with_no_session_owns_by_its_working_directory(living: dict) -> None:
    living[77] = LIVE_CREATED
    ownership, _ = only(
        [make_worktree("/repo/wt")],
        [],
        [make_process(pid=77, cwd="/repo/wt/src/deep", create_time=LIVE_CREATED)],
    )
    assert ownership.state is OwnershipState.IDLE
    assert ownership.basis is OwnershipBasis.PROCESS_CWD
    assert ownership.confidence == 0.85
    assert ownership.pid == 77


def test_a_process_sitting_above_a_worktree_never_establishes_ownership(living: dict) -> None:
    """An ancestor claim resolves to UNKNOWN, and specifically not to IDLE.

    The agent may be in the repository root and never have touched this worktree. Reporting
    IDLE would suppress UNCLAIMED on a dirty nested worktree merely because somebody is
    running in the parent directory, which hides the one finding this project exists to
    produce. The claim is still reported, at 0.45, with the caveat in the sentence the user
    reads -- it just does not name an owner.
    """
    living[77] = LIVE_CREATED
    ownership, _ = only(
        [
            make_worktree(
                "/repo/.claude/worktrees/poc",
                repo_root="/repo",
                is_primary=False,
                state=make_working_state(dirty=("a.py",)),
            )
        ],
        [],
        [make_process(pid=77, cwd="/repo", create_time=LIVE_CREATED)],
    )
    assert ownership.state is OwnershipState.UNKNOWN
    assert ownership.state is not OwnershipState.IDLE
    assert ownership.basis is OwnershipBasis.PROCESS_CWD_ANCESTOR
    assert ownership.confidence == 0.45
    assert "may never have touched it" in ownership.explanation
    assert "weak claim" in ownership.explanation


def test_a_session_and_its_own_process_are_one_owner_not_two(living: dict) -> None:
    """Seen through two lenses, the same agent must not be reported as a collision."""
    living[4242] = LIVE_CREATED
    ownership, _ = only(
        [make_worktree("/repo/wt")],
        [make_session(cwd="/repo/wt", pid=4242)],
        [make_process(pid=4242, cwd="/repo/wt", create_time=LIVE_CREATED)],
    )
    assert ownership.state is OwnershipState.ACTIVE
    assert ownership.competing == ()


# --------------------------------------------------------------------- collisions


def test_two_live_sessions_in_one_worktree_are_shared(living: dict) -> None:
    """The true positive the rule exists for, and the regression guard for the fixes above.

    Two provider-reported sessions, two real pids, both confirmed alive. This must keep
    reporting SHARED however conservative the surrounding rules become.
    """
    living[1] = LIVE_CREATED
    living[2] = LIVE_CREATED
    ownership, _ = only(
        [make_worktree("/repo/wt")],
        [
            make_session("sess-a", cwd="/repo/wt", pid=1),
            make_session("sess-b", cwd="/repo/wt", pid=2),
        ],
        [
            make_process(pid=1, cwd="/repo/wt", create_time=LIVE_CREATED),
            make_process(pid=2, cwd="/repo/wt", create_time=LIVE_CREATED),
        ],
    )
    assert ownership.state is OwnershipState.SHARED
    assert "2 live agents hold this worktree" in ownership.explanation
    assert "sess-a" in ownership.explanation and "sess-b" in ownership.explanation
    # ``competing`` is documented as session ids, and consumers index risk subjects by them,
    # so it carries the bare id rather than the readable label used in the sentence.
    assert ownership.competing == ("sess-b",)


def test_several_agents_in_a_repository_root_are_not_a_collision(living: dict) -> None:
    """Observed on a real machine, where it raised a false CRITICAL on two worktrees.

    Three agents running in one repository root is the ordinary shape of parallel work, and
    that root is an ancestor of every nested worktree. Reading each as an owner made every
    nested worktree a two-agents-will-overwrite-each-other warning about worktrees none of
    them had opened.
    """
    for pid in (1, 2, 3):
        living[pid] = LIVE_CREATED
    ownership, _ = only(
        [make_worktree("/repo/.claude/worktrees/poc", repo_root="/repo", is_primary=False)],
        [],
        [make_process(pid=pid, cwd="/repo", create_time=LIVE_CREATED) for pid in (1, 2, 3)],
    )
    assert ownership.state is OwnershipState.UNKNOWN
    assert ownership.state is not OwnershipState.SHARED
    assert ownership.state is not OwnershipState.IDLE
    assert ownership.basis is OwnershipBasis.PROCESS_CWD_ANCESTOR
    assert "could not be confirmed as a live owner" in ownership.explanation
    assert "not reported as a collision" in ownership.explanation


def test_a_dead_second_session_does_not_make_a_worktree_shared(living: dict) -> None:
    living[1] = LIVE_CREATED
    ownership, _ = only(
        [make_worktree("/repo/wt")],
        [
            make_session("sess-a", cwd="/repo/wt", pid=1),
            make_session("sess-b", cwd="/repo/wt", pid=2),
        ],
        [
            make_process(pid=1, cwd="/repo/wt", create_time=LIVE_CREATED),
            make_process(pid=2, cwd="/repo/wt", create_time=LIVE_CREATED),
        ],
    )
    assert ownership.state is OwnershipState.ACTIVE
    assert ownership.competing == ()


def test_an_agent_in_the_repository_root_does_not_collide_with_its_worktrees(
    living: dict,
) -> None:
    """Ancestor claims never dilute a stronger one.

    Without the strongest-basis filter, one agent sitting in a repository root would add a
    weak claim to every worktree beneath it and report each as a two-owner collision.
    """
    living[1] = LIVE_CREATED
    living[2] = LIVE_CREATED
    worktrees = [
        make_worktree("/repo"),
        make_worktree("/repo/.claude/worktrees/poc", repo_root="/repo", is_primary=False),
    ]
    ownerships, _ = correlate_ownership(
        worktrees,
        [make_session("sess-poc", cwd="/repo/.claude/worktrees/poc", pid=2)],
        [
            make_process(pid=1, cwd="/repo", create_time=LIVE_CREATED),
            make_process(pid=2, cwd="/repo/.claude/worktrees/poc", create_time=LIVE_CREATED),
        ],
    )
    by_path = {o.worktree_path: o for o in ownerships}
    assert by_path["/repo"].state is OwnershipState.IDLE
    assert by_path["/repo"].pid == 1
    poc = by_path["/repo/.claude/worktrees/poc"]
    assert poc.state is OwnershipState.ACTIVE
    assert poc.basis is OwnershipBasis.PROVIDER_REPORTED_CWD
    assert poc.competing == ()


def test_a_working_directory_is_attributed_to_the_deepest_worktree(living: dict) -> None:
    """A linked worktree lives inside the repository root, so a cwd is inside both."""
    living[9] = LIVE_CREATED
    ownerships, _ = correlate_ownership(
        [
            make_worktree("/repo"),
            make_worktree("/repo/.claude/worktrees/poc", repo_root="/repo", is_primary=False),
        ],
        [],
        [make_process(pid=9, cwd="/repo/.claude/worktrees/poc/src", create_time=LIVE_CREATED)],
    )
    by_path = {o.worktree_path: o for o in ownerships}
    assert by_path["/repo/.claude/worktrees/poc"].basis is OwnershipBasis.PROCESS_CWD
    assert by_path["/repo"].basis is not OwnershipBasis.PROCESS_CWD


# --------------------------------------------------------------------- unclaimed


def test_uncommitted_work_whose_owner_has_exited_is_unclaimed(living: dict) -> None:
    """The flagship finding. No live process, real changes, and a named former owner."""
    worktree = make_worktree(
        "/repo/.claude/worktrees/poc",
        repo_root="/repo",
        is_primary=False,
        state=make_working_state(dirty=("a.py", "b.py"), untracked=("c.py",)),
    )
    ownership, _ = only(
        [worktree],
        [make_session("sess-dead", cwd="/repo/.claude/worktrees/poc", pid=4242)],
        [make_process(pid=4242, cwd="/repo/.claude/worktrees/poc", create_time=LIVE_CREATED)],
    )
    assert ownership.state is OwnershipState.UNCLAIMED
    assert ownership.owner_alive is False
    assert ownership.session_id == "sess-dead"
    assert ownership.pid == 4242
    assert worktree.state.change_count == 3
    assert "No live process owns this worktree" in ownership.explanation


def test_a_pid_reused_by_another_process_is_not_reported_alive(living: dict) -> None:
    """A pid is not an identity.

    The number is in use, but by a process created at a different time, so the agent that
    held it is gone. Trusting the pid alone would report a dead agent as working.
    """
    living[4242] = LIVE_CREATED + 5000.0
    ownership, _ = only(
        [make_worktree("/repo/wt", state=make_working_state(dirty=("a.py",)))],
        [make_session(cwd="/repo/wt", pid=4242)],
        [make_process(pid=4242, cwd="/repo/wt", create_time=LIVE_CREATED)],
    )
    assert ownership.state is OwnershipState.UNCLAIMED
    assert ownership.owner_alive is False
    assert "creation time no longer matches" in ownership.explanation


def test_a_worktree_matched_only_by_path_convention_is_never_owned(living: dict) -> None:
    """The case that would invert the product if it were read as ownership.

    ``.claude/worktrees/poc`` says Claude created this directory. That survives the process
    that created it, so it is evidence about origin and about nothing else.
    """
    ownership, _ = only(
        [
            make_worktree(
                "/repo/.claude/worktrees/poc",
                repo_root="/repo",
                is_primary=False,
                state=make_working_state(dirty=("a.py",)),
            )
        ],
        [],
        [],
    )
    assert ownership.state is OwnershipState.UNCLAIMED
    assert ownership.basis is OwnershipBasis.PATH_CONVENTION
    assert ownership.confidence == 0.25
    assert ownership.owner_alive is False
    assert ownership.provider == "claude"
    assert "not evidence of a live owner" in ownership.explanation


def test_a_worktree_nothing_refers_to_is_unclaimed_with_no_basis() -> None:
    ownership, _ = only([make_worktree("/repo/wt")], [], [])
    assert ownership.state is OwnershipState.UNCLAIMED
    assert ownership.basis is OwnershipBasis.NONE
    assert ownership.confidence == 0.0
    assert ownership.session_id is None


def test_an_unclaimed_worktree_says_how_much_work_is_sitting_there() -> None:
    ownership, _ = only(
        [make_worktree("/repo/wt", state=make_working_state(dirty=("a.py",), untracked=("b.py",)))],
        [],
        [],
    )
    assert "2 uncommitted change(s)" in ownership.explanation


def test_a_worktree_git_has_lost_can_still_be_unclaimed(living: dict) -> None:
    """Prunable is git's bookkeeping; UNCLAIMED is about agents. Both can be true at once."""
    ownership, _ = only(
        [
            make_worktree(
                "/repo/wt",
                is_prunable=True,
                exists_on_disk=False,
                state=make_working_state(error="worktree directory is not on disk: /repo/wt"),
            )
        ],
        [],
        [],
    )
    assert ownership.state is OwnershipState.UNCLAIMED


# --------------------------------------------------------------------- unknown


def test_a_session_with_no_pid_is_not_treated_as_dead(living: dict) -> None:
    """Background sessions legitimately have no pid. That is not death, and not life either.

    A provider keeps listing a background session long after the daemon behind it has exited
    -- verified on a real machine, where two listed sessions were backed by no process and a
    roster file 13.6 days stale. So the claim cannot establish ownership. It is equally not
    evidence of death, so the worktree is never reported UNCLAIMED on it.

    UNKNOWN is a reported answer rather than a hole: the CLI prints "N worktrees could not be
    attributed to any session" beside the unclaimed headline, so the user is pointed at it.
    Calling it IDLE would instead assert somebody is on it, and would suppress
    PRUNABLE_WORKTREE, admit the worktree to FILE_COLLISION pairing, and raise STALE_BASE
    against an owner that does not exist.
    """
    ownership, _ = only(
        [make_worktree("/repo/wt", state=make_working_state(dirty=("a.py",)))],
        [
            make_session(
                cwd="/repo/wt", pid=None, kind=SessionKind.BACKGROUND, state=SessionState.WORKING
            )
        ],
        [],
    )
    assert ownership.state is OwnershipState.UNKNOWN
    assert ownership.state is not OwnershipState.UNCLAIMED
    assert ownership.owner_alive is None
    assert ownership.pid is None
    assert ownership.session_id == "sess-1"
    assert "no pid" in ownership.explanation
    assert "not evidence of life" in ownership.explanation


def test_two_unverifiable_sessions_are_not_a_collision(living: dict) -> None:
    """SHARED feeds a CRITICAL, so it requires two agents *confirmed* alive.

    Observed on a real machine: two background sessions with no pid produced a SHARED
    worktree, and both were in fact dead -- daemon not running, control socket unreachable,
    roster file 13.6 days stale, no process backing either session id. A provider keeps
    listing background entries long after the daemon behind them has died.
    """
    ownership, _ = only(
        [make_worktree("/repo/wt")],
        [
            make_session("sess-a", cwd="/repo/wt", pid=None, kind=SessionKind.BACKGROUND),
            make_session("sess-b", cwd="/repo/wt", pid=None, kind=SessionKind.BACKGROUND),
        ],
        [],
    )
    assert ownership.state is OwnershipState.UNKNOWN
    assert ownership.state is not OwnershipState.SHARED
    assert "2 of those claims could not be confirmed as a live owner" in ownership.explanation
    assert "sess-a" in ownership.explanation and "sess-b" in ownership.explanation
    assert ownership.competing == ()
    assert ownership.owner_alive is None


def test_one_live_and_one_unverifiable_claim_does_not_pick_a_winner(living: dict) -> None:
    """Two claimants and only one confirmed alive is UNKNOWN, not that one silently winning."""
    living[1] = LIVE_CREATED
    ownership, _ = only(
        [make_worktree("/repo/wt")],
        [
            make_session("sess-live", cwd="/repo/wt", pid=1),
            make_session("sess-bg", cwd="/repo/wt", pid=None, kind=SessionKind.BACKGROUND),
        ],
        [make_process(pid=1, cwd="/repo/wt", create_time=LIVE_CREATED)],
    )
    assert ownership.state is OwnershipState.UNKNOWN
    assert "1 of those claims could not be confirmed as a live owner" in ownership.explanation


def test_a_named_dead_owner_outranks_an_agent_in_the_parent_directory(living: dict) -> None:
    """The flagship finding survives the ordinary case of agents working in the repo root.

    A provider-reported session held this worktree and its process is gone: that is specific,
    positive evidence. Agents in the parent directory are not, and every `.claude/worktrees/`
    entry sits under a repository where agents run -- so letting an ancestor claim outrank a
    named dead owner would suppress UNCLAIMED on almost every worktree the tool exists to
    find. The nearby agents are named in the explanation instead.
    """
    living[9] = LIVE_CREATED
    ownership, _ = only(
        [
            make_worktree(
                "/repo/.claude/worktrees/poc",
                repo_root="/repo",
                is_primary=False,
                state=make_working_state(dirty=("a.py", "b.py")),
            )
        ],
        [make_session("sess-gone", cwd="/repo/.claude/worktrees/poc", pid=4242)],
        [
            make_process(pid=4242, cwd="/repo/.claude/worktrees/poc", create_time=LIVE_CREATED),
            make_process(pid=9, cwd="/repo", create_time=LIVE_CREATED),
        ],
    )
    assert ownership.state is OwnershipState.UNCLAIMED
    assert ownership.session_id == "sess-gone"
    assert ownership.owner_alive is False
    assert "positioned above this worktree" in ownership.explanation
    assert "may be working in it" in ownership.explanation


def test_path_convention_alone_does_not_outrank_an_agent_in_the_parent(living: dict) -> None:
    """Without a named former owner there is nothing positive to weigh against the ancestor."""
    living[9] = LIVE_CREATED
    ownership, _ = only(
        [
            make_worktree(
                "/repo/.claude/worktrees/poc",
                repo_root="/repo",
                is_primary=False,
                state=make_working_state(dirty=("a.py",)),
            )
        ],
        [],
        [make_process(pid=9, cwd="/repo", create_time=LIVE_CREATED)],
    )
    assert ownership.state is OwnershipState.UNKNOWN
    assert ownership.basis is OwnershipBasis.PROCESS_CWD_ANCESTOR


def test_a_finished_session_with_no_pid_does_not_hold_its_worktree(living: dict) -> None:
    ownership, _ = only(
        [make_worktree("/repo/wt", state=make_working_state(dirty=("a.py",)))],
        [make_session(cwd="/repo/wt", pid=None, state=SessionState.COMPLETED)],
        [],
    )
    assert ownership.state is OwnershipState.UNCLAIMED
    assert ownership.owner_alive is False


def test_a_running_pid_that_is_not_a_discovered_agent_is_unknown(living: dict) -> None:
    """Ambiguous rather than dead: the number is in use, but not provably by this agent.

    Calling it UNCLAIMED would risk telling the user to take over work that is in progress;
    calling it ACTIVE would risk hiding an orphan. UNKNOWN is the honest answer.
    """
    living[4242] = None
    ownership, _ = only(
        [make_worktree("/repo/wt", state=make_working_state(dirty=("a.py",)))],
        [make_session(cwd="/repo/wt", pid=4242)],
        [],
    )
    assert ownership.state is OwnershipState.UNKNOWN
    assert ownership.owner_alive is None
    assert "not one of the discovered agent processes" in ownership.explanation


def test_a_worktree_git_cannot_be_read_in_is_unknown_not_unclaimed(living: dict) -> None:
    ownership, _ = only(
        [
            make_worktree(
                "/repo/wt",
                exists_on_disk=True,
                state=make_working_state(error="fatal: not a git repository"),
            )
        ],
        [],
        [],
    )
    assert ownership.state is OwnershipState.UNKNOWN
    assert "not a git repository" in ownership.explanation


def test_an_agent_with_an_unreadable_working_directory_prevents_a_false_unclaimed(
    living: dict,
) -> None:
    """UNCLAIMED is a claim the user acts on, so it is not made over a blind spot.

    A live agent whose working directory the OS will not disclose could be the owner of any
    worktree, so worktrees with no other evidence are reported UNKNOWN and the limitation is
    recorded as a note.
    """
    living[55] = LIVE_CREATED
    ownership, notes = only(
        [make_worktree("/repo/wt", state=make_working_state(dirty=("a.py",)))],
        [],
        [make_process(pid=55, cwd=None, create_time=LIVE_CREATED)],
    )
    assert ownership.state is OwnershipState.UNKNOWN
    assert "did not disclose a working directory" in ownership.explanation
    assert any("did not disclose" in n.message for n in notes)


def test_a_named_dead_owner_survives_a_blind_process(living: dict) -> None:
    """Positive evidence beats a blind spot: a known-exited owner still reads UNCLAIMED."""
    living[55] = LIVE_CREATED
    ownership, _ = only(
        [make_worktree("/repo/wt", state=make_working_state(dirty=("a.py",)))],
        [make_session("sess-dead", cwd="/repo/wt", pid=4242)],
        [
            make_process(pid=4242, cwd="/repo/wt", create_time=LIVE_CREATED),
            make_process(pid=55, cwd=None, create_time=LIVE_CREATED),
        ],
    )
    assert ownership.state is OwnershipState.UNCLAIMED
    assert "cannot be ruled out" in ownership.explanation


def test_a_liveness_check_that_fails_produces_unknown_and_a_note(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(pid: int, create_time: float | None = None) -> bool:
        raise RuntimeError("process table unavailable")

    monkeypatch.setattr(discovery, "is_alive", boom)
    ownership, notes = only([make_worktree("/repo/wt")], [make_session(cwd="/repo/wt", pid=1)], [])
    assert ownership.state is OwnershipState.UNKNOWN
    assert any(n.level == "error" for n in notes)


# --------------------------------------------------------------------- path traps


def test_a_worktree_whose_name_prefixes_another_is_not_captured(living: dict) -> None:
    """``/repo/feature`` is not inside ``/repo/feat``.

    A naive prefix test gets this wrong, which would report the agent's real worktree as
    unowned and an unrelated one as busy -- both findings wrong, in opposite directions.
    """
    living[7] = LIVE_CREATED
    ownerships, _ = correlate_ownership(
        [make_worktree("/repo/feat"), make_worktree("/repo/feature")],
        [],
        [make_process(pid=7, cwd="/repo/feature", create_time=LIVE_CREATED)],
    )
    by_path = {o.worktree_path: o for o in ownerships}
    assert by_path["/repo/feature"].state is OwnershipState.IDLE
    assert by_path["/repo/feat"].state is OwnershipState.UNCLAIMED
    assert by_path["/repo/feat"].pid is None

    # And the same trap in the other direction: an agent in ``/repo/feat`` must not be
    # read as sitting above ``/repo/feature`` and claiming it as a descendant.
    ownerships, _ = correlate_ownership(
        [make_worktree("/repo/feat"), make_worktree("/repo/feature")],
        [],
        [make_process(pid=7, cwd="/repo/feat", create_time=LIVE_CREATED)],
    )
    by_path = {o.worktree_path: o for o in ownerships}
    assert by_path["/repo/feat"].state is OwnershipState.IDLE
    assert by_path["/repo/feature"].state is OwnershipState.UNCLAIMED
    assert by_path["/repo/feature"].basis is OwnershipBasis.NONE


def test_a_trailing_separator_does_not_break_matching(living: dict) -> None:
    living[7] = LIVE_CREATED
    ownership, _ = only(
        [make_worktree("/repo/wt/")],
        [],
        [make_process(pid=7, cwd="/repo/wt", create_time=LIVE_CREATED)],
    )
    assert ownership.state is OwnershipState.IDLE


def test_a_session_with_no_working_directory_is_a_note_not_a_crash(living: dict) -> None:
    ownership, notes = only([make_worktree("/repo/wt")], [make_session(cwd=None, pid=None)], [])
    assert ownership.state is OwnershipState.UNCLAIMED
    assert any("no working directory" in n.message for n in notes)


def test_a_helper_child_process_does_not_claim_ownership(living: dict) -> None:
    """MCP servers and language servers share the agent's directory but own nothing."""
    living[88] = LIVE_CREATED
    ownership, _ = only(
        [make_worktree("/repo/wt")],
        [],
        [make_process(pid=88, cwd="/repo/wt", create_time=LIVE_CREATED, is_agent_root=False)],
    )
    assert ownership.state is OwnershipState.UNCLAIMED


def test_every_worktree_gets_exactly_one_auditable_answer(living: dict) -> None:
    """A warning the user cannot audit is worse than no warning."""
    living[1] = LIVE_CREATED
    worktrees = [
        make_worktree("/repo"),
        make_worktree("/repo/wt/a", repo_root="/repo", is_primary=False),
        make_worktree("/other/.claude/worktrees/b", repo_root="/other", is_primary=False),
    ]
    ownerships, _ = correlate_ownership(
        worktrees, [], [make_process(pid=1, cwd="/repo/wt/a", create_time=LIVE_CREATED)]
    )
    assert [o.worktree_path for o in ownerships] == [w.path for w in worktrees]
    assert all(o.explanation for o in ownerships)
    assert all(0.0 <= o.confidence <= 1.0 for o in ownerships)


def test_only_a_shared_record_ever_carries_competing_claims(living: dict) -> None:
    """``model.py``: a non-empty ``competing`` implies SHARED, and consumers rely on it.

    The SHARED_WORKTREE rule treats competing claims against a live owner as a collision
    even when the state disagrees, so leaving the field populated on an UNKNOWN record
    raises the exact CRITICAL this layer decided not to raise. Observed live: three
    ancestor-only worktrees correctly read UNKNOWN and still produced three CRITICALs.
    """
    for pid in (1, 2, 3, 4):
        living[pid] = LIVE_CREATED
    worktrees = [
        make_worktree("/repo"),
        make_worktree("/repo/wt/shared", repo_root="/repo", is_primary=False),
        make_worktree("/repo/.claude/worktrees/poc", repo_root="/repo", is_primary=False),
        make_worktree("/repo/wt/quiet", repo_root="/repo", is_primary=False),
    ]
    ownerships, _ = correlate_ownership(
        worktrees,
        [
            make_session("sess-a", cwd="/repo/wt/shared", pid=1),
            make_session("sess-b", cwd="/repo/wt/shared", pid=2),
            make_session("sess-bg", cwd="/repo/wt/quiet", pid=None, kind=SessionKind.BACKGROUND),
        ],
        [
            make_process(pid=1, cwd="/repo/wt/shared", create_time=LIVE_CREATED),
            make_process(pid=2, cwd="/repo/wt/shared", create_time=LIVE_CREATED),
            # Two agents in the repository root: ancestors of every nested worktree, and the
            # exact shape that produced the false CRITICALs.
            make_process(pid=3, cwd="/repo", create_time=LIVE_CREATED),
            make_process(pid=4, cwd="/repo", create_time=LIVE_CREATED),
        ],
    )
    by_path = {o.worktree_path: o for o in ownerships}
    assert by_path["/repo/wt/shared"].state is OwnershipState.SHARED
    assert by_path["/repo/wt/shared"].competing != ()
    assert by_path["/repo/.claude/worktrees/poc"].state is OwnershipState.UNKNOWN
    for ownership in ownerships:
        if ownership.state is not OwnershipState.SHARED:
            assert ownership.competing == (), ownership
    for ownership in ownerships:
        if ownership.state is OwnershipState.UNKNOWN:
            assert ownership.owner_alive is None, ownership


def test_nothing_at_all_produces_nothing_at_all() -> None:
    assert correlate_ownership([], [], []) == ([], [])


# --------------------------------------------------------------------- conventions


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/repo/.claude/worktrees/poc", "claude"),
        ("/repo/.codex/worktrees/poc", "codex"),
        ("C:\\dev\\repo\\.claude\\worktrees\\poc", "claude"),
        ("/repo/.claude/worktrees", None),
        ("/repo/worktrees/poc", None),
        ("/repo/src/claude/worktrees/poc", None),
        ("/repo", None),
    ],
)
def test_path_convention_recognises_provider_worktree_layouts(
    path: str, expected: str | None
) -> None:
    assert path_convention_provider(path) == expected


# --------------------------------------------------------------------- against real git


@requires_git
def test_a_live_agent_in_a_real_worktree_reads_as_active(
    git_repo_with_worktrees: Path, living: dict
) -> None:
    living[4242] = LIVE_CREATED
    dirty = str(git_repo_with_worktrees.parent / "wt" / "dirty")
    config = Config(
        roots=(str(git_repo_with_worktrees),),
        scan_cwd=False,
        scan_provider_history=False,
        scan_process_cwds=False,
    )
    _, worktrees, _ = discover_repositories(config, [], [])
    ownerships, _ = correlate_ownership(
        worktrees,
        [make_session("sess-live", cwd=dirty, pid=4242, state=SessionState.WORKING)],
        [make_process(pid=4242, cwd=dirty, create_time=LIVE_CREATED)],
    )
    held = next(o for o in ownerships if o.worktree_path == dirty)
    assert held.state is OwnershipState.ACTIVE
    assert held.session_id == "sess-live"


@requires_git
def test_real_uncommitted_work_with_a_dead_owner_is_unclaimed(
    git_repo_with_worktrees: Path, living: dict
) -> None:
    """End to end, against real git: the sentence the demo is built on."""
    dirty = str(git_repo_with_worktrees.parent / "wt" / "dirty")
    config = Config(
        roots=(str(git_repo_with_worktrees),),
        scan_cwd=False,
        scan_provider_history=False,
        scan_process_cwds=False,
    )
    _, worktrees, _ = discover_repositories(config, [], [])
    ownerships, _ = correlate_ownership(
        worktrees,
        [make_session("sess-gone", cwd=dirty, pid=4242)],
        [make_process(pid=4242, cwd=dirty, create_time=LIVE_CREATED)],
    )
    held = next(o for o in ownerships if o.worktree_path == dirty)
    worktree = next(w for w in worktrees if w.path == dirty)
    assert held.state is OwnershipState.UNCLAIMED
    assert held.owner_alive is False
    assert worktree.state.is_dirty
    assert worktree.state.change_count == 2
