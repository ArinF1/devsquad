import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from abc import ABC, abstractmethod
from pathlib import Path

from devsquad.errors import ProviderError, ProviderTimeout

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


def invoke(args: list[str], cwd: Path, timeout: int, prompt: str = "") -> str:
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
    if proc.returncode:
        message = (stderr + stdout).lower()
        if any(
            s in message for s in (b"auth", b"log in", b"login", b"401", b"api key")
        ):
            raise ProviderError("Provider authentication failed")
        if proc.returncode in (130, -2, -1073741510):
            raise ProviderError("Provider cancelled")
        raise ProviderError(f"Provider exited with code {proc.returncode}")
    if len(stdout) > 500000:
        raise ProviderError("Response too large")
    return stdout.decode(errors="replace").strip()


class CLIProvider(ABC):
    name: str

    def __init__(self, timeout: int):
        self.timeout = timeout

    @abstractmethod
    def command(self, binary: str, cwd: Path) -> list[str]: ...

    def probe(self) -> str:
        """Check the CLI without supplying a prompt or entering a model session."""
        with tempfile.TemporaryDirectory() as directory:
            cwd = Path(directory)
            binary = executable(self.name)
            version = invoke([binary, "--version"], cwd, 10)
            self.command(binary, cwd)
            # Never include paths or arbitrary CLI diagnostics in a report.
            match = re.search(r"\b\d+\.\d+\.\d+(?:-[\w.-]+)?\b", version)
            return match.group() if match else "unknown"

    def generate(self, request: Request) -> str:
        with tempfile.TemporaryDirectory() as directory:
            cwd = Path(directory)
            args = self.command(executable(self.name), cwd)
            return invoke(args, cwd, self.timeout, request.render())


def require(help_text: str, *flags: str) -> None:
    if not all(
        re.search(r"(?<![\w-])" + re.escape(flag) + r"(?![\w-])", help_text)
        for flag in flags
    ):
        raise ProviderError("Installed CLI lacks required restrictions")
