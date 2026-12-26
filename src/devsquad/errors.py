from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from devsquad.models.usage import Usage


class SquadError(Exception):
    """Only fixed, non-sensitive messages may cross the CLI/log boundary."""


class ProviderError(SquadError):
    usage: "Usage | None" = None


class RetryableError(ProviderError):
    pass


class ProviderTimeout(RetryableError):
    pass


class SandboxTimeout(SquadError):
    pass


class WorkspaceError(SquadError):
    pass


class ContextLimit(SquadError):
    """Required role input cannot fit. No provider reservation was made."""
