"""Snapshot (de)serialisation. OWNER: implementation agent 5 (used by web + demo + --json).

``Snapshot.to_json`` already exists on the model; this module owns the inverse, plus schema
validation against ``schemas/snapshot.schema.json``.

Two things here are load-bearing rather than plumbing:

1. ``snapshot_from_json`` reconstructs every ``Observed`` through the real constructor, so
   the UNAVAILABLE/None invariant is re-checked on the way in. A snapshot file that claims
   a value *and* UNAVAILABLE fails loudly instead of rendering a fabricated number.
2. ``validate_snapshot_json`` runs a small, dependency-free subset of JSON Schema against
   the hand-written schema. ``jsonschema`` is deliberately not a dependency: a structural
   check is what ships, and a validator nobody can install is a validator nobody runs.
"""

from __future__ import annotations

import json
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from .model import (
    ActivityEvent,
    AgentProcess,
    CollectionNote,
    Ownership,
    OwnershipBasis,
    OwnershipState,
    ProviderCapabilities,
    Repository,
    Risk,
    RiskKind,
    RiskSeverity,
    Session,
    SessionKind,
    SessionState,
    Snapshot,
    UsageMetric,
    WorkingState,
    Worktree,
)
from .provenance import Observed, Provenance

__all__ = [
    "load_schema",
    "schema_path",
    "snapshot_from_json",
    "snapshot_to_json",
    "validate_snapshot_json",
]

# The schema lives at the repository root because it is a published artefact, not an
# implementation detail. The package-data location is checked first so an installed wheel
# that bundles it wins over a source checkout.
_SCHEMA_CANDIDATES: tuple[Path, ...] = (
    Path(__file__).resolve().parent / "data" / "snapshot.schema.json",
    Path(__file__).resolve().parents[2] / "schemas" / "snapshot.schema.json",
)


def schema_path() -> Path:
    """Where the schema actually is. A function, not a constant: the answer differs
    between a source checkout and an installed wheel."""
    for candidate in _SCHEMA_CANDIDATES:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(
        "snapshot.schema.json not found in " + ", ".join(str(c) for c in _SCHEMA_CANDIDATES)
    )


@lru_cache(maxsize=1)
def load_schema() -> dict[str, Any]:
    """The hand-written JSON Schema, parsed once."""
    data: dict[str, Any] = json.loads(schema_path().read_text(encoding="utf-8"))
    return data


def snapshot_to_json(snapshot: Snapshot) -> dict[str, Any]:
    return snapshot.to_json()


# --------------------------------------------------------------------------- parsing


def _dt(raw: object) -> datetime:
    """Parse an ISO-8601 timestamp.

    Every producer in this package emits an aware UTC timestamp, so the result is aware.
    A naive input is left naive rather than having an offset invented for it: this module
    is an inverse, and guessing a timezone would be fabricating provenance.
    """
    if not isinstance(raw, str):
        raise ValueError(f"expected an ISO-8601 timestamp string, got {type(raw).__name__}")
    text = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
    return datetime.fromisoformat(text)


def _observed(raw: Any, *, as_datetime: bool = False) -> Observed[Any]:
    """Rebuild an ``Observed`` through its real constructor, invariant check included."""
    if not isinstance(raw, dict):
        raise ValueError(f"expected an observed object, got {type(raw).__name__}")
    value = raw.get("value")
    if as_datetime and value is not None:
        value = _dt(value)
    at = raw.get("observed_at")
    return Observed(
        value=value,
        provenance=Provenance(raw["provenance"]),
        source=str(raw.get("source", "")),
        observed_at=_dt(at) if at is not None else None,
        note=raw.get("note"),
    )


def _opt_observed(raw: Any, *, as_datetime: bool = False) -> Observed[Any] | None:
    return None if raw is None else _observed(raw, as_datetime=as_datetime)


def _process(raw: dict[str, Any]) -> AgentProcess:
    return AgentProcess(
        pid=int(raw["pid"]),
        ppid=None if raw.get("ppid") is None else int(raw["ppid"]),
        name=str(raw["name"]),
        exe=raw.get("exe"),
        cmdline=tuple(raw.get("cmdline") or ()),
        cwd=raw.get("cwd"),
        create_time=raw["create_time"],
        tty=raw.get("tty"),
        username=raw.get("username"),
        provider_hint=raw.get("provider_hint"),
        is_agent_root=bool(raw.get("is_agent_root", True)),
    )


def _session(raw: dict[str, Any]) -> Session:
    return Session(
        provider=str(raw["provider"]),
        session_id=str(raw["session_id"]),
        kind=SessionKind(raw["kind"]),
        state=SessionState(raw["state"]),
        raw_state=raw.get("raw_state"),
        name=_observed(raw["name"]),
        cwd=_observed(raw["cwd"]),
        pid=_observed(raw["pid"]),
        model=_observed(raw["model"]),
        started_at=_observed(raw["started_at"], as_datetime=True),
        last_activity=_observed(raw["last_activity"], as_datetime=True),
        context_used_tokens=_observed(raw["context_used_tokens"]),
        context_limit_tokens=_observed(raw["context_limit_tokens"]),
        source=str(raw.get("source", "")),
    )


def _repository(raw: dict[str, Any]) -> Repository:
    return Repository(
        root=str(raw["root"]),
        name=str(raw["name"]),
        default_branch=_observed(raw["default_branch"]),
        remotes=tuple((str(r[0]), str(r[1])) for r in raw.get("remotes") or ()),
    )


def _working_state(raw: dict[str, Any]) -> WorkingState:
    return WorkingState(
        dirty_files=tuple(raw.get("dirty_files") or ()),
        staged_files=tuple(raw.get("staged_files") or ()),
        untracked_files=tuple(raw.get("untracked_files") or ()),
        ahead=_opt_observed(raw.get("ahead")),
        behind=_opt_observed(raw.get("behind")),
        base_branch=_opt_observed(raw.get("base_branch")),
        last_commit_at=_opt_observed(raw.get("last_commit_at"), as_datetime=True),
        error=raw.get("error"),
    )


def _worktree(raw: dict[str, Any]) -> Worktree:
    return Worktree(
        path=str(raw["path"]),
        repo_root=str(raw["repo_root"]),
        branch=_observed(raw["branch"]),
        head=_observed(raw["head"]),
        is_primary=bool(raw["is_primary"]),
        is_detached=bool(raw.get("is_detached", False)),
        is_locked=bool(raw.get("is_locked", False)),
        is_prunable=bool(raw.get("is_prunable", False)),
        exists_on_disk=bool(raw.get("exists_on_disk", True)),
        state=_working_state(raw.get("state") or {}),
    )


def _ownership(raw: dict[str, Any]) -> Ownership:
    return Ownership(
        worktree_path=str(raw["worktree_path"]),
        state=OwnershipState(raw["state"]),
        provider=raw.get("provider"),
        session_id=raw.get("session_id"),
        pid=None if raw.get("pid") is None else int(raw["pid"]),
        basis=OwnershipBasis(raw.get("basis", OwnershipBasis.NONE.value)),
        owner_alive=raw.get("owner_alive"),
        confidence=raw.get("confidence", 0.0),
        competing=tuple(raw.get("competing") or ()),
        explanation=str(raw.get("explanation", "")),
    )


def _usage(raw: dict[str, Any]) -> UsageMetric:
    return UsageMetric(
        provider=str(raw["provider"]),
        name=str(raw["name"]),
        value=_observed(raw["value"]),
        unit=str(raw["unit"]),
        window=str(raw.get("window", "session")),
        resets_at=_opt_observed(raw.get("resets_at"), as_datetime=True),
        scope=raw.get("scope"),
        account=raw.get("account"),
    )


def _risk(raw: dict[str, Any]) -> Risk:
    # ``id`` is a derived property on the model; it is emitted but never read back.
    return Risk(
        kind=RiskKind(raw["kind"]),
        severity=RiskSeverity(raw["severity"]),
        title=str(raw["title"]),
        explanation=str(raw["explanation"]),
        subjects=tuple(raw.get("subjects") or ()),
        evidence=tuple(raw.get("evidence") or ()),
        suggested_action=raw.get("suggested_action"),
    )


def _event(raw: dict[str, Any]) -> ActivityEvent:
    return ActivityEvent(
        at=_dt(raw["at"]),
        kind=str(raw["kind"]),
        subject=str(raw["subject"]),
        detail=str(raw.get("detail", "")),
        source=str(raw.get("source", "")),
    )


def _capabilities(raw: dict[str, Any]) -> ProviderCapabilities:
    return ProviderCapabilities(
        provider=str(raw["provider"]),
        session_discovery=bool(raw.get("session_discovery", False)),
        process_mapping=bool(raw.get("process_mapping", False)),
        session_state=bool(raw.get("session_state", False)),
        model_identification=bool(raw.get("model_identification", False)),
        context_usage=bool(raw.get("context_usage", False)),
        token_usage=bool(raw.get("token_usage", False)),
        cost=bool(raw.get("cost", False)),
        quota=bool(raw.get("quota", False)),
        notes=str(raw.get("notes", "")),
    )


def _note(raw: dict[str, Any]) -> CollectionNote:
    return CollectionNote(
        level=str(raw["level"]),
        scope=str(raw["scope"]),
        message=str(raw["message"]),
    )


def snapshot_from_json(data: dict[str, Any]) -> Snapshot:
    """Round-trip inverse of ``Snapshot.to_json``. Must satisfy
    ``snapshot_from_json(s.to_json()).to_json() == s.to_json()`` for every fixture."""
    return Snapshot(
        version=str(data["version"]),
        created_at=_dt(data["created_at"]),
        host=str(data["host"]),
        platform=str(data["platform"]),
        tool_version=str(data["tool_version"]),
        processes=tuple(_process(p) for p in data.get("processes") or ()),
        sessions=tuple(_session(s) for s in data.get("sessions") or ()),
        repositories=tuple(_repository(r) for r in data.get("repositories") or ()),
        worktrees=tuple(_worktree(w) for w in data.get("worktrees") or ()),
        ownerships=tuple(_ownership(o) for o in data.get("ownerships") or ()),
        usage=tuple(_usage(u) for u in data.get("usage") or ()),
        risks=tuple(_risk(r) for r in data.get("risks") or ()),
        events=tuple(_event(e) for e in data.get("events") or ()),
        capabilities=tuple(_capabilities(c) for c in data.get("capabilities") or ()),
        notes=tuple(_note(n) for n in data.get("notes") or ()),
        is_demo=bool(data.get("is_demo", False)),
        collect_ms=int(data.get("collect_ms", 0)),
    )


# ------------------------------------------------------------------------ validation

_JSON_TYPES: dict[str, type | tuple[type, ...]] = {
    "object": dict,
    "array": list,
    "string": str,
    "boolean": bool,
    "null": type(None),
    "number": (int, float),
    "integer": int,
}


def _type_ok(node: object, name: str) -> bool:
    expected = _JSON_TYPES.get(name)
    if expected is None:
        return True
    if name in ("number", "integer") and isinstance(node, bool):
        return False  # bool is a subclass of int; JSON says otherwise
    return isinstance(node, expected)


def _resolve(schema: dict[str, Any], root: dict[str, Any]) -> dict[str, Any]:
    ref = schema.get("$ref")
    if not isinstance(ref, str):
        return schema
    if not ref.startswith("#/"):
        raise ValueError(f"only local $ref is supported, got {ref!r}")
    node: Any = root
    for part in ref[2:].split("/"):
        node = node[part]
    merged = {k: v for k, v in schema.items() if k != "$ref"}
    return {**node, **merged}


def _check(node: Any, schema: dict[str, Any], path: str, root: dict[str, Any]) -> list[str]:
    """A deliberately small JSON Schema subset: enough to validate this one document."""
    schema = _resolve(schema, root)
    errors: list[str] = []

    types = schema.get("type")
    if types is not None:
        names = [types] if isinstance(types, str) else list(types)
        if not any(_type_ok(node, n) for n in names):
            return [f"{path}: expected {'|'.join(names)}, got {type(node).__name__}"]

    if "enum" in schema and node not in schema["enum"]:
        errors.append(f"{path}: {node!r} is not one of {schema['enum']}")
    if "const" in schema and node != schema["const"]:
        errors.append(f"{path}: expected {schema['const']!r}, got {node!r}")
    if "not" in schema and not _check(node, schema["not"], path, root):
        errors.append(f"{path}: matched a forbidden shape")
    if "anyOf" in schema and not any(not _check(node, sub, path, root) for sub in schema["anyOf"]):
        errors.append(f"{path}: matched none of the permitted shapes")

    if isinstance(node, dict):
        errors.extend(_check_object(node, schema, path, root))
    elif isinstance(node, list):
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for i, item in enumerate(node):
                errors.extend(_check(item, item_schema, f"{path}[{i}]", root))
        min_items = schema.get("minItems")
        if isinstance(min_items, int) and len(node) < min_items:
            errors.append(f"{path}: expected at least {min_items} items, got {len(node)}")
    elif isinstance(node, (int, float)) and not isinstance(node, bool):
        minimum, maximum = schema.get("minimum"), schema.get("maximum")
        if minimum is not None and node < minimum:
            errors.append(f"{path}: {node} is below the minimum {minimum}")
        if maximum is not None and node > maximum:
            errors.append(f"{path}: {node} is above the maximum {maximum}")

    return errors


def _check_object(
    node: dict[str, Any], schema: dict[str, Any], path: str, root: dict[str, Any]
) -> list[str]:
    errors: list[str] = []
    properties: dict[str, Any] = schema.get("properties", {})
    for key in schema.get("required", []):
        if key not in node:
            errors.append(f"{path}: missing required property {key!r}")
    for key, value in node.items():
        sub = properties.get(key)
        if sub is not None:
            errors.extend(_check(value, sub, f"{path}.{key}", root))
        elif schema.get("additionalProperties") is False:
            errors.append(f"{path}: unexpected property {key!r}")
    return errors


def validate_snapshot_json(data: dict[str, Any]) -> list[str]:
    """Return a list of schema violations; empty means valid."""
    schema = load_schema()
    return _check(data, schema, "$", schema)
