"""Stable error codes for the handoff boundary."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .reference import Reference


class AgentBufError(Exception):
    code: str

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class VersionError(AgentBufError):
    pass


class PathError(AgentBufError):
    pass


class LimitError(AgentBufError):
    pass


class IntegrityError(AgentBufError):
    pass


class StructureError(AgentBufError):
    pass


class ValueDomainError(AgentBufError):
    pass


class PublishCommittedError(AgentBufError):
    """The target is already published. Post-commit cleanup failed."""

    committed: bool = True
    ref: Reference

    def __init__(self, ref: Reference) -> None:
        self.ref = ref
        super().__init__("cleanup_failed")
