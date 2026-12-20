"""Stable error codes for the handoff boundary."""


class AgentBufError(Exception):
    def __init__(self, code: str):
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
    """The target is already published. Only temporary-file cleanup failed."""

    committed = True

    def __init__(self, ref):
        self.ref = ref
        super().__init__("cleanup_failed")
