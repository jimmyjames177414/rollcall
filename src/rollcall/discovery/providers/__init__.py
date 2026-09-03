"""Provider session adapters.

One module per coding agent, all of them behind ``base.ProviderAdapter`` and listed in
``registry.ADAPTERS``. Two are verified against a real machine (Claude, Codex); the rest
are declared-unsupported stubs that detect presence and say what is missing, which is the
only honest thing to ship for a provider whose live-session semantics nobody has observed.
"""

from __future__ import annotations

from .base import CommandResult, CommandRunner, ProviderAdapter, UnverifiedAdapter
from .claude import ClaudeAdapter, claude_project_roots, resolve_project_dir
from .codex import CodexAdapter, codex_recent_cwds
from .copilot import CopilotAdapter
from .gemini import GeminiAdapter
from .opencode import OpenCodeAdapter
from .registry import ADAPTERS, adapters_for, build_adapters, provider_names

__all__ = [
    "ADAPTERS",
    "ClaudeAdapter",
    "CodexAdapter",
    "CommandResult",
    "CommandRunner",
    "CopilotAdapter",
    "GeminiAdapter",
    "OpenCodeAdapter",
    "ProviderAdapter",
    "UnverifiedAdapter",
    "adapters_for",
    "build_adapters",
    "claude_project_roots",
    "codex_recent_cwds",
    "provider_names",
    "resolve_project_dir",
]
