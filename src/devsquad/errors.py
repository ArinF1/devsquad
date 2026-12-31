from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from devsquad.models.usage import QuotaNotice, Usage


class SquadError(Exception):
    """Only fixed, non-sensitive messages may cross the CLI/log boundary."""


class ProviderError(SquadError):
    usage: "Usage | None" = None


class ProviderQuota(ProviderError):
    def __init__(self, notice: "QuotaNotice", usage: "Usage | None" = None):
        super().__init__("Provider quota exhausted")
        self.notice = notice
        self.usage = usage


class WindowExpired(Exception):
    """The foreground command can no longer admit provider calls."""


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
