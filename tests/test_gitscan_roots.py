"""Candidate roots and the path arithmetic every later comparison depends on.

The decoder tests matter more than they look. ``~/.claude/projects`` records a working
directory by replacing each non-alphanumeric character of its path with ``-``, which is not
invertible: ``-home-dev-repos-my-thing`` could be ``/home/dev/repos/my/thing`` or
``/home/dev/repos/my-thing`` and nothing in the name says which. The decoder therefore
resolves against the filesystem instead of guessing, and the tests below build both readings
on disk to prove it returns candidates rather than a preference.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from conftest import make_process, make_session
from rollcall.config import Config
from rollcall.gitscan.roots import (
    candidate_roots,
    decode_project_dir_name,
    is_inside,
    is_strict_ancestor,
    path_key,
    provider_history_roots,
)
from rollcall.provenance import estimated, observed

windows_names_are_not_decoded = pytest.mark.skipif(
    sys.platform == "win32",
    reason="a name with a drive letter is not decoded, see docs/providers.md",
)

# --------------------------------------------------------------------- path keys


def test_path_key_drops_a_trailing_separator(tmp_path: Path) -> None:
    assert path_key(str(tmp_path) + os.sep) == path_key(str(tmp_path))


def test_path_key_resolves_a_symlink(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    try:
        link.symlink_to(real, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable on this platform")
    assert path_key(str(link)) == path_key(str(real))


def test_path_key_survives_a_path_that_does_not_exist(tmp_path: Path) -> None:
    """A worktree git remembers may already have been deleted, and still needs comparing."""
    gone = tmp_path / "gone" / ".." / "gone"
    assert path_key(str(gone)) == path_key(str(tmp_path / "gone"))


def test_a_directory_is_inside_itself() -> None:
    assert is_inside(path_key("/repo"), path_key("/repo"))


def test_a_child_is_inside_its_parent() -> None:
    assert is_inside(path_key("/repo/src/deep"), path_key("/repo"))


def test_a_sibling_sharing_a_name_prefix_is_not_inside() -> None:
    """The trap a naive ``startswith`` falls into, and the reason :func:`is_inside` exists.

    ``/repo/feature`` starts with ``/repo/feat``. Treating that as containment would attach
    an agent working in one worktree to a completely different one and report the real
    owner's worktree as unowned.
    """
    assert not is_inside(path_key("/repo/feature"), path_key("/repo/feat"))
    assert not is_inside(path_key("/repo/feat"), path_key("/repo/feature"))


def test_strict_ancestor_excludes_equality() -> None:
    assert is_strict_ancestor(path_key("/repo"), path_key("/repo/wt"))
    assert not is_strict_ancestor(path_key("/repo"), path_key("/repo"))
    assert not is_strict_ancestor(path_key("/repo/wt"), path_key("/repo"))


# --------------------------------------------------------------------- candidates


def _config(**kw: object) -> Config:
    base: dict[str, object] = {
        "scan_cwd": False,
        "scan_process_cwds": True,
        "scan_provider_history": False,
        "max_depth": 0,
    }
    base.update(kw)
    return Config(**base)  # type: ignore[arg-type]


def test_process_and_session_directories_become_candidates(tmp_path: Path) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    roots, notes = candidate_roots(
        _config(), [make_process(cwd=str(a))], [make_session(cwd=str(b))]
    )
    paths = [r.path for r in roots]
    assert path_key(str(a)) in paths
    assert path_key(str(b)) in paths
    assert notes == []


def test_the_same_directory_is_offered_once(tmp_path: Path) -> None:
    same = tmp_path / "same"
    same.mkdir()
    roots, _ = candidate_roots(
        _config(roots=(str(same),)),
        [make_process(cwd=str(same) + os.sep)],
        [make_session(cwd=str(same))],
    )
    assert [r.path for r in roots].count(path_key(str(same))) == 1


def test_process_directories_are_excluded_when_the_flag_is_off(tmp_path: Path) -> None:
    """``scan_process_cwds=False`` has to mean something.

    An explicit ``--root`` sets every scan flag off, meaning "look here", not "look here as
    well as everywhere any agent happens to be sitting". A tool that prints working-directory
    paths on screen widening its own scope past what was asked is a privacy problem as much
    as a correctness one -- and a config field that is declared but never consulted is worse
    than one that does not exist, because the caller reasonably believes it works.
    """
    process_dir, session_dir = tmp_path / "process", tmp_path / "session"
    process_dir.mkdir()
    session_dir.mkdir()
    processes = [make_process(cwd=str(process_dir))]
    sessions = [make_session(cwd=str(session_dir))]

    on, _ = candidate_roots(_config(scan_process_cwds=True), processes, sessions)
    assert {path_key(str(process_dir)), path_key(str(session_dir))} <= {r.path for r in on}

    off, _ = candidate_roots(_config(scan_process_cwds=False), processes, sessions)
    assert off == []


def test_the_current_directory_is_excluded_when_the_flag_is_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    on, _ = candidate_roots(_config(scan_cwd=True), [], [])
    assert [r.origin for r in on] == ["cwd"]
    off, _ = candidate_roots(_config(scan_cwd=False), [], [])
    assert off == []


def test_provider_history_is_excluded_when_the_flag_is_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rollcall.discovery.providers import claude as claude_provider

    real = tmp_path / "history"
    real.mkdir()
    monkeypatch.setattr(claude_provider, "claude_project_roots", lambda *a, **kw: [str(real)])
    on, _ = candidate_roots(_config(scan_provider_history=True), [], [])
    assert [r.path for r in on] == [path_key(str(real))]
    off, _ = candidate_roots(_config(scan_provider_history=False), [], [])
    assert off == []


def test_configured_roots_outrank_process_directories(tmp_path: Path) -> None:
    configured, process_dir = tmp_path / "configured", tmp_path / "process"
    configured.mkdir()
    process_dir.mkdir()
    roots, _ = candidate_roots(
        _config(roots=(str(configured),)), [make_process(cwd=str(process_dir))], []
    )
    assert [r.origin for r in roots][:2] == ["config", "process"]


def test_a_directory_that_does_not_exist_is_dropped(tmp_path: Path) -> None:
    roots, _ = candidate_roots(_config(), [make_process(cwd=str(tmp_path / "nope"))], [])
    assert roots == []


def test_a_process_with_no_working_directory_is_survivable() -> None:
    roots, _ = candidate_roots(_config(), [make_process(cwd=None)], [])
    assert roots == []


def test_nested_repositories_are_found_within_max_depth(tmp_path: Path) -> None:
    near = tmp_path / "level1" / "near"
    far = tmp_path / "level1" / "level2" / "level3" / "far"
    for path in (near, far):
        (path / ".git").mkdir(parents=True)
    roots, _ = candidate_roots(_config(roots=(str(tmp_path),), max_depth=2), [], [])
    found = {r.path for r in roots}
    assert path_key(str(near)) in found
    assert path_key(str(far)) not in found


def test_nested_scan_is_off_at_depth_zero(tmp_path: Path) -> None:
    (tmp_path / "inner" / ".git").mkdir(parents=True)
    roots, _ = candidate_roots(_config(roots=(str(tmp_path),), max_depth=0), [], [])
    assert [r.path for r in roots] == [path_key(str(tmp_path))]


def test_a_symlinked_directory_is_not_descended_into(tmp_path: Path) -> None:
    """A link pointing outside the root must not drag the scan somewhere unasked-for."""
    outside = tmp_path / "outside" / "secret"
    (outside / ".git").mkdir(parents=True)
    root = tmp_path / "root"
    root.mkdir()
    try:
        (root / "link").symlink_to(tmp_path / "outside", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable on this platform")
    roots, _ = candidate_roots(_config(roots=(str(root),), max_depth=3), [], [])
    assert path_key(str(outside)) not in {r.path for r in roots}


# --------------------------------------------------------------------- decoding


def test_decoding_resolves_a_segment_that_contains_a_hyphen(tmp_path: Path) -> None:
    """The ambiguity the encoding creates, resolved by looking at the disk."""
    target = tmp_path / "home" / "dev" / "repos" / "roll-call"
    target.mkdir(parents=True)
    assert decode_project_dir_name("-home-dev-repos-roll-call", start=tmp_path) == [str(target)]


def test_both_readings_are_returned_when_both_exist_on_disk(tmp_path: Path) -> None:
    """Ambiguity that survives the filesystem is reported, not silently resolved."""
    (tmp_path / "home" / "dev" / "roll-call").mkdir(parents=True)
    (tmp_path / "home" / "dev" / "roll" / "call").mkdir(parents=True)
    found = decode_project_dir_name("-home-dev-roll-call", start=tmp_path)
    assert sorted(found) == sorted(
        [
            str(tmp_path / "home" / "dev" / "roll-call"),
            str(tmp_path / "home" / "dev" / "roll" / "call"),
        ]
    )


def test_decoding_a_name_matching_nothing_returns_nothing(tmp_path: Path) -> None:
    assert decode_project_dir_name("-home-dev-absent", start=tmp_path) == []


def test_decoding_recovers_a_dot_directory(tmp_path: Path) -> None:
    """The encoding flattens ``.`` too, so ``/home/dev/.config`` arrives as ``-home-dev--config``."""
    target = tmp_path / "home" / "dev" / ".config"
    target.mkdir(parents=True)
    assert decode_project_dir_name("-home-dev--config", start=tmp_path) == [str(target)]


def test_decoding_recovers_an_underscore_segment(tmp_path: Path) -> None:
    target = tmp_path / "home" / "dev" / "my_project"
    target.mkdir(parents=True)
    assert decode_project_dir_name("-home-dev-my-project", start=tmp_path) == [str(target)]


def test_a_name_that_is_not_an_encoded_path_is_ignored(tmp_path: Path) -> None:
    assert decode_project_dir_name("notapath", start=tmp_path) == []


def test_decoding_does_not_walk_outside_the_start(tmp_path: Path) -> None:
    (tmp_path / "home" / "dev").mkdir(parents=True)
    assert decode_project_dir_name("-etc-passwd", start=tmp_path) == []


@windows_names_are_not_decoded
def test_provider_history_returns_only_directories_that_exist(tmp_path: Path) -> None:
    home = tmp_path / "home" / "dev"
    projects = home / ".claude" / "projects"
    projects.mkdir(parents=True)
    real = tmp_path / "srv" / "code" / "thing"
    real.mkdir(parents=True)
    encoded = str(real).replace(os.sep, "-").replace(".", "-")
    (projects / encoded).mkdir()
    (projects / "-nowhere-at-all").mkdir()
    found, notes = provider_history_roots(home=home)
    assert found == [path_key(str(real))]
    assert notes == []


def test_provider_history_is_empty_when_there_is_no_history(tmp_path: Path) -> None:
    found, notes = provider_history_roots(home=tmp_path)
    assert found == []
    assert notes == []


def test_the_discovery_layers_own_decoder_is_preferred(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Layer 1 owns the Claude adapter, so its decoder is the authority when present."""
    from rollcall.discovery.providers import claude as claude_provider

    real = tmp_path / "srv" / "code" / "thing"
    real.mkdir(parents=True)
    monkeypatch.setattr(
        claude_provider,
        "claude_project_roots",
        lambda *a, **kw: [observed(str(real), "claude:session-file")],
    )
    found, notes = provider_history_roots(home=tmp_path)
    assert found == [path_key(str(real))]
    assert notes == []


def test_a_decode_the_adapter_could_not_confirm_is_still_dropped_if_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every candidate is checked against the filesystem, whatever its provenance."""
    from rollcall.discovery.providers import claude as claude_provider

    monkeypatch.setattr(
        claude_provider,
        "claude_project_roots",
        lambda *a, **kw: [
            estimated(str(tmp_path / "guessed"), "claude:session-file", "assumed split")
        ],
    )
    found, _ = provider_history_roots(home=tmp_path)
    assert found == []


@windows_names_are_not_decoded
def test_the_local_decoder_is_used_when_the_adapter_is_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """gitscan does not depend on layer 1 having landed."""
    from rollcall.discovery.providers import claude as claude_provider

    monkeypatch.delattr(claude_provider, "claude_project_roots")
    home = tmp_path / "home" / "dev"
    projects = home / ".claude" / "projects"
    projects.mkdir(parents=True)
    real = tmp_path / "srv" / "code" / "thing"
    real.mkdir(parents=True)
    (projects / str(real).replace(os.sep, "-").replace(".", "-")).mkdir()
    found, notes = provider_history_roots(home=home)
    assert found == [path_key(str(real))]
    assert notes == []
