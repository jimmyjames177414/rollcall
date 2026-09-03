"""The bundled demo snapshot.

This is synthetic. Everything that renders it must say so: ``Snapshot.is_demo`` is True and
the CLI and web UI both carry a visible DEMO banner. The rule is not decoration -- a
screenshot of fabricated agent activity presented as real would be the single most
dishonest thing this project could ship.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from .model import Snapshot

DEMO_PATH = Path(__file__).parent / "data" / "demo-snapshot.json"


def load_demo_snapshot() -> Snapshot:
    """Load the labelled synthetic snapshot shipped with the package."""
    from .serde import snapshot_from_json

    raw = json.loads(DEMO_PATH.read_text(encoding="utf-8"))
    snap = snapshot_from_json(raw)
    if not snap.is_demo:
        raise ValueError("demo snapshot must carry is_demo=true")
    return snap


def demo_created_at() -> datetime:
    return load_demo_snapshot().created_at
