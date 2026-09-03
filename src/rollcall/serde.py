"""Snapshot (de)serialisation. OWNER: implementation agent 5 (used by web + demo + --json).

``Snapshot.to_json`` already exists on the model; this module owns the inverse, plus schema
validation against ``schemas/snapshot.schema.json``.
"""

from __future__ import annotations

from typing import Any

from .model import Snapshot

__all__ = ["snapshot_from_json", "snapshot_to_json", "validate_snapshot_json"]


def snapshot_to_json(snapshot: Snapshot) -> dict[str, Any]:
    return snapshot.to_json()


def snapshot_from_json(data: dict[str, Any]) -> Snapshot:
    """Round-trip inverse of ``Snapshot.to_json``. Must satisfy
    ``snapshot_from_json(s.to_json()).to_json() == s.to_json()`` for every fixture."""
    raise NotImplementedError


def validate_snapshot_json(data: dict[str, Any]) -> list[str]:
    """Return a list of schema violations; empty means valid."""
    raise NotImplementedError
