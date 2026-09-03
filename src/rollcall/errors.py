"""Errors. Collectors degrade rather than raise: an unreadable repo becomes a
CollectionNote, not a crash. These exist for programmer error and for the CLI boundary."""

from __future__ import annotations


class RollcallError(Exception):
    """Base for everything this package raises deliberately."""


class ContractError(RollcallError):
    """A collector produced something the shared model forbids. Always a bug here."""


class ProviderUnavailable(RollcallError):
    """A provider adapter cannot run at all -- CLI missing, home directory absent.

    Not an error condition for the user: it becomes a declared capability of False and a
    CollectionNote.
    """
