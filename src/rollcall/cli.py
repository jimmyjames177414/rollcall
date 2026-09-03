"""Command line. Owned by the principal architect so five layers cannot fight over one file.

Design: the default invocation -- bare ``rollcall`` -- must produce the useful answer. A
tool that needs a subcommand to tell you what is running has already lost the ten seconds
it was competing for.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence

from .config import Config
from .version import __version__


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="rollcall",
        description=(
            "Roll call for the AI coding agents running on this machine: which worktree "
            "each one owns, and which work nobody owns. Read-only."
        ),
    )
    p.add_argument("--version", action="version", version=f"rollcall {__version__}")
    p.add_argument("--json", action="store_true", help="emit the raw snapshot as JSON")
    p.add_argument("--demo", action="store_true", help="render the bundled synthetic demo snapshot")
    p.add_argument("--no-color", action="store_true")
    p.add_argument("--wide", action="store_true", help="show every column")
    p.add_argument(
        "--root",
        action="append",
        default=[],
        metavar="PATH",
        help="repository root to scan (repeatable; default is to discover them)",
    )
    p.add_argument("--no-usage", action="store_true", help="skip the usage layer")
    p.add_argument(
        "--timeout",
        type=float,
        default=10.0,
        metavar="SECONDS",
        help="budget for provider subprocesses (default: 10)",
    )

    sub = p.add_subparsers(dest="command")
    sub.add_parser("risks", help="only the things that need attention")
    sub.add_parser("sessions", help="one row per provider session")
    sub.add_parser("worktrees", help="one row per worktree")
    sub.add_parser("providers", help="what each provider adapter can and cannot do")
    s = sub.add_parser("search", help="find where you were working on something")
    s.add_argument("query", nargs="+")
    srv = sub.add_parser("serve", help="local web UI on 127.0.0.1")
    srv.add_argument("--port", type=int, default=8787)
    srv.add_argument("--host", default="127.0.0.1")
    srv.add_argument("--no-open", action="store_true")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    color = sys.stdout.isatty() and not args.no_color

    # An explicit --root means "look here", not "look here as well as everywhere you can
    # find". Leaving the discovery sources on made --root useless for scoping: a live
    # dogfood run asked for three directories and scanned thirteen repositories, because
    # every agent's working directory was still being added behind the flag.
    explicit = bool(args.root)
    cfg = Config(
        roots=tuple(args.root),
        scan_cwd=not explicit,
        scan_process_cwds=not explicit,
        scan_provider_history=not explicit,
        include_usage=not args.no_usage,
        timeout_s=args.timeout,
        demo=args.demo,
    )

    from . import render
    from . import snapshot as snapshot_mod

    if args.command == "serve":
        from .web import serve

        serve(
            host=args.host,
            port=args.port,
            snapshot_provider=lambda: snapshot_mod.collect(cfg),
            open_browser=not args.no_open,
        )
        return 0

    snap = snapshot_mod.collect(cfg)

    if args.json:
        json.dump(snap.to_json(), sys.stdout, indent=2, default=str)
        sys.stdout.write("\n")
        return 0

    if args.command == "search":
        from .search import search

        hits = search(snap, " ".join(args.query))
        if not hits:
            print("no matches")
            return 1
        for h in hits:
            print(f"{h.kind:<11} {h.label}")
            if h.path:
                print(f"            {h.path}")
            if h.detail:
                print(f"            {h.detail}")
        return 0

    out = {
        "risks": lambda: render.render_risks(snap, color=color),
        "providers": lambda: render.render_capabilities(snap, color=color),
        # `sessions` used to render the wide worktree table. A subcommand named for one
        # entity that prints a different one is a bug, not a shortcut: the question it
        # answers is "which sessions exist and which own nothing", which the worktree
        # table cannot show, because a session owning no worktree has no row there.
        "sessions": lambda: render.render_sessions(snap, color=color),
    }.get(args.command)

    if out is not None:
        print(out())
    else:
        print(render.render_table(snap, color=color, wide=args.wide))

    # Exit code carries the headline: non-zero when something needs a human.
    from .model import RiskSeverity

    if any(r.severity in (RiskSeverity.CRITICAL, RiskSeverity.HIGH) for r in snap.risks):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
