import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from abc import ABC, abstractmethod
from collections.abc import Callable
from pathlib import Path
from time import perf_counter

from devsquad.errors import ProviderError, ProviderTimeout
from devsquad.models.telemetry import AttemptTrace
from devsquad.models.usage import ProviderResponse

from .base import Request


def executable(name: str) -> str:
    # Never resolve .cmd wrappers or executables in the target directory.
    search = os.pathsep.join(
        p
        for p in os.get_exec_path()
        if os.path.isabs(p) and Path(p).resolve() != Path.cwd().resolve()
    )
    binary = shutil.which(name + (".exe" if os.name == "nt" else ""), path=search)
    if (
        not binary
        or not os.path.isabs(binary)
        or Path(binary).parent.resolve() == Path.cwd().resolve()
    ):
        raise ProviderError(f"{name} executable missing")
    return binary


def invoke(
    args: list[str],
    cwd: Path,
    timeout: int,
    prompt: str = "",
    parse: Callable[[str], ProviderResponse] | None = None,
    trace: AttemptTrace | None = None,
) -> str:
    started = perf_counter()
    try:
        proc = subprocess.Popen(
            args,
            cwd=cwd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=os.name != "nt",
            shell=False,
        )
        try:
            stdout, stderr = proc.communicate(prompt.encode(), timeout=timeout)
        except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
            if sys.platform == "win32":
                proc.kill()
            else:
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            if isinstance(exc, KeyboardInterrupt):
                raise
            raise ProviderTimeout("Provider timed out") from None
    except OSError:
        raise ProviderError("Could not launch provider") from None
    finally:
        if trace is not None:
            trace.subprocess_seconds = perf_counter() - started
    if proc.returncode:
        message = (stderr + stdout).lower()
        if any(
            s in message for s in (b"auth", b"log in", b"login", b"401", b"api key")
        ):
            error = ProviderError("Provider authentication failed")
        elif proc.returncode in (130, -2, -1073741510):
            error = ProviderError("Provider cancelled")
        else:
            error = ProviderError(f"Provider exited with code {proc.returncode}")
        if parse and stdout and len(stdout) <= 500000:
            error.usage = parse(stdout.decode(errors="replace")).usage
        raise error
    if len(stdout) > 500000:
        raise ProviderError("Response too large")
    try:
        return stdout.decode().strip()
    except UnicodeError:
        raise ProviderError("Invalid provider encoding") from None


class CLIProvider(ABC):
    name: str
    version: str | None = None
    structured = False

    def __init__(self, timeout: int):
        self.timeout = timeout

    @abstractmethod
    def command(self, binary: str, cwd: Path) -> list[str]: ...

    @abstractmethod
    def parse(self, raw: str) -> ProviderResponse: ...

    def probe(self) -> str:
        """Check the CLI without supplying a prompt or entering a model session."""
        with tempfile.TemporaryDirectory() as directory:
            cwd = Path(directory)
            binary = executable(self.name)
            version = invoke([binary, "--version"], cwd, 10)
            self.command(binary, cwd)
            # Never include paths or arbitrary CLI diagnostics in a report.
            match = re.search(
                r"\b\d+\.\d+\.\d+(?:-(?:alpha|beta|rc)[.\d]*)?\b", version
            )
            return match.group() if match and len(match.group()) <= 64 else "unknown"

    def generate(self, request: Request) -> str | ProviderResponse:
        trace = request.trace

        def parse(raw: str) -> ProviderResponse:
            started = perf_counter()
            try:
                return self.parse(raw)
            finally:
                trace.parsing_seconds = perf_counter() - started

        started = perf_counter()
        with tempfile.TemporaryDirectory() as directory:
            cwd = Path(directory)
            try:
                args = self.command(executable(self.name), cwd)
            finally:
                trace.preparation_seconds = perf_counter() - started
            raw = invoke(
                args,
                cwd,
                self.timeout,
                request.render(),
                parse if self.structured else None,
                trace,
            )
            return parse(raw) if self.structured else raw


def supports(help_text: str, flag: str) -> bool:
    return bool(re.search(r"(?<![\w-])" + re.escape(flag) + r"(?![\w-])", help_text))


def require(help_text: str, *flags: str) -> None:
    if not all(supports(help_text, flag) for flag in flags):
        raise ProviderError("Installed CLI lacks required restrictions")
