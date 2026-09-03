"""The provider table: which adapters exist, and which of them this machine warrants.

Registration is a literal tuple rather than a plugin scan. There are five adapters, the
set changes when someone verifies a new provider against a real machine, and an import
hook that silently picks up whatever is installed would make the honest-capability promise
unauditable.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from ...config import Config
from .base import CommandRunner, ProviderAdapter
from .claude import ClaudeAdapter
from .codex import CodexAdapter
from .copilot import CopilotAdapter
from .gemini import GeminiAdapter
from .opencode import OpenCodeAdapter

__all__ = ["ADAPTERS", "adapters_for", "build_adapters", "provider_names"]

ADAPTERS: tuple[Callable[..., ProviderAdapter], ...] = (
    ClaudeAdapter,
    CodexAdapter,
    GeminiAdapter,
    CopilotAdapter,
    OpenCodeAdapter,
)
"""Ordered: verified adapters first, declared-unsupported ones after."""


def provider_names() -> list[str]:
    return [adapter().name for adapter in ADAPTERS]


def build_adapters(
    *,
    home: Path | None = None,
    runner: CommandRunner | None = None,
    which: Callable[[str], str | None] | None = None,
) -> list[ProviderAdapter]:
    """Every registered adapter, constructed.

    ``home``, ``runner`` and ``which`` are the three seams that keep this testable: where
    provider files are read from, how a provider CLI is run, and how one is found on PATH.
    Without the third, "is this provider available?" would answer differently on every
    developer's machine.
    """
    return [factory(home=home, runner=runner, which=which) for factory in ADAPTERS]


def adapters_for(
    config: Config,
    *,
    home: Path | None = None,
    runner: CommandRunner | None = None,
    which: Callable[[str], str | None] | None = None,
) -> list[ProviderAdapter]:
    """The adapters worth running here.

    An explicit ``config.providers`` wins outright, including over availability: asking for
    a provider that is not installed should produce its declared capabilities and a note
    saying so, not silence. Otherwise only adapters that found something on this machine
    are used, so a laptop with one agent does not report four empty providers.
    """
    requested = set(config.providers)
    chosen: list[ProviderAdapter] = []
    for adapter in build_adapters(home=home, runner=runner, which=which):
        if requested:
            if adapter.name in requested:
                chosen.append(adapter)
            continue
        if adapter.is_available():
            chosen.append(adapter)
    return chosen
