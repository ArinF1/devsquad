class SquadError(Exception):
    """Only fixed, non-sensitive messages may cross the CLI/log boundary."""


class ProviderError(SquadError):
    pass


class RetryableError(ProviderError):
    pass


class ProviderTimeout(RetryableError):
    pass


class SandboxTimeout(SquadError):
    pass


class WorkspaceError(SquadError):
    pass
