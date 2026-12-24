"""Offline capability checks shared by doctor and the workflow."""

from importlib.util import find_spec

from devsquad.config.settings import CodexOptions, ProviderName, Role
from devsquad.errors import ProviderError, ProviderTimeout
from devsquad.models.base import Model
from devsquad.providers.base import Provider
from devsquad.providers.claude_code import ClaudeCode
from devsquad.providers.codex import Codex
from devsquad.providers.mock import Mock
from devsquad.providers.process import CLIProvider


def provider(
    name: ProviderName, timeout: int, codex: CodexOptions | None = None
) -> Provider:
    match name:
        case ProviderName.CODEX:
            return Codex(timeout, codex)
        case ProviderName.CLAUDE:
            return ClaudeCode(timeout)
        case ProviderName.MOCK:
            return Mock()


class Check(Model):
    name: str
    available: bool
    detail: str
    version: str | None = None
    timed_out: bool = False
    structured_output: bool = False


def check_providers(
    selection: dict[Role, ProviderName] | None = None, codex: CodexOptions | None = None
) -> list[Check]:
    """None means inventory. An explicit selection checks only required tools."""
    names = set(ProviderName) if selection is None else set(selection.values())
    checks = []
    if (
        selection is None
        or selection.get(Role.QA, ProviderName.MOCK) != ProviderName.MOCK
    ):
        installed = find_spec("wasi_python") is not None
        checks.append(
            Check(
                name="WASI QA",
                available=installed,
                detail="installed"
                if installed
                else "missing (use uv run --extra qa devsquad)",
            )
        )
    for name in sorted(names):
        client = provider(name, 10, codex)
        if not isinstance(client, CLIProvider):
            checks.append(Check(name=name, available=True, detail="available"))
            continue
        try:
            version = client.probe()
        except ProviderError as exc:
            checks.append(
                Check(
                    name=name,
                    available=False,
                    detail=str(exc),
                    timed_out=isinstance(exc, ProviderTimeout),
                )
            )
        else:
            checks.append(
                Check(
                    name=name,
                    available=True,
                    version=version,
                    structured_output=client.structured,
                    detail="required flags available",
                )
            )
    return checks
