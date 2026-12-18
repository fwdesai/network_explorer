"""Allowlisted subprocess execution with explicit failure classification.

Only commands named in ``MACOS_COMMANDS`` can run. Arguments are always passed as a list
(``shell=False``), every call has a timeout, and the environment is reduced to a fixed
``PATH`` and the C locale so output formats are predictable. Command output is returned to
the caller but never logged here.
"""

from __future__ import annotations

import logging
import subprocess
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from threading import Lock
from typing import Literal, Protocol

logger = logging.getLogger(__name__)

CommandStatus = Literal["ok", "nonzero_exit", "missing_command", "timeout", "permission_denied", "error"]

MACOS_COMMANDS: dict[str, str] = {
    "ifconfig": "/sbin/ifconfig",
    "networksetup": "/usr/sbin/networksetup",
    "netstat": "/usr/sbin/netstat",
    "route": "/sbin/route",
    "arp": "/usr/sbin/arp",
    "ndp": "/usr/sbin/ndp",
    "ping": "/sbin/ping",
    "ping6": "/sbin/ping6",
    "ipconfig": "/usr/sbin/ipconfig",
    "system_profiler": "/usr/sbin/system_profiler",
    "scutil": "/usr/sbin/scutil",
}

SAFE_ENV = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C", "LANG": "C"}

_PERMISSION_MARKERS = ("operation not permitted", "permission denied", "not authorized")


@dataclass
class CommandResult:
    name: str
    args: list[str]
    status: CommandStatus
    returncode: int | None
    stdout: str
    stderr: str
    duration_ms: float
    started_at: datetime
    message: str | None = None

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    def describe(self) -> str:
        """Short, privacy-safe description (no command output)."""
        command = " ".join([self.name, *self.args])
        if self.status == "ok":
            return f"`{command}` succeeded"
        detail = {
            "nonzero_exit": f"exited with status {self.returncode}",
            "missing_command": "command not found",
            "timeout": "timed out",
            "permission_denied": "permission denied",
            "error": self.message or "failed to run",
        }[self.status]
        return f"`{command}` {detail}"


class CommandRunner(Protocol):
    def run(self, name: str, args: list[str], timeout: float) -> CommandResult: ...


@dataclass
class CommandRecord:
    """Privacy-safe diagnostics entry: no stdout/stderr content unless debug capture is on."""

    name: str
    args: list[str]
    status: CommandStatus
    returncode: int | None
    duration_ms: float
    started_at: datetime
    stdout: str | None = None
    stderr: str | None = None


@dataclass
class DiagnosticsLog:
    """Bounded in-memory record of recent command executions."""

    capture_output: bool = False
    max_entries: int = 200
    _entries: deque[CommandRecord] = field(default_factory=deque)
    _lock: Lock = field(default_factory=Lock)

    def record(self, result: CommandResult) -> None:
        entry = CommandRecord(
            name=result.name,
            args=list(result.args),
            status=result.status,
            returncode=result.returncode,
            duration_ms=round(result.duration_ms, 1),
            started_at=result.started_at,
            stdout=result.stdout if self.capture_output else None,
            stderr=result.stderr if self.capture_output else None,
        )
        with self._lock:
            self._entries.append(entry)
            while len(self._entries) > self.max_entries:
                self._entries.popleft()

    def latest_by_command(self) -> list[CommandRecord]:
        with self._lock:
            latest: dict[tuple[str, str], CommandRecord] = {}
            for entry in self._entries:
                latest[(entry.name, " ".join(entry.args[:2]))] = entry
            return sorted(latest.values(), key=lambda e: (e.name, e.args))


class SubprocessRunner:
    """Runs allowlisted executables by absolute path."""

    def __init__(self, commands: dict[str, str] | None = None, diagnostics: DiagnosticsLog | None = None):
        self._commands = dict(MACOS_COMMANDS if commands is None else commands)
        self._diagnostics = diagnostics

    def run(self, name: str, args: list[str], timeout: float) -> CommandResult:
        if name not in self._commands:
            raise ValueError(f"command {name!r} is not allowlisted")
        if not all(isinstance(a, str) for a in args):
            raise TypeError("command arguments must be strings")
        executable = self._commands[name]
        started_at = datetime.now(UTC)
        start = time.monotonic()
        try:
            completed = subprocess.run(
                [executable, *args],
                shell=False,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=timeout,
                env=SAFE_ENV,
                stdin=subprocess.DEVNULL,
                check=False,
            )
        except FileNotFoundError:
            result = self._result(name, args, "missing_command", None, "", "", start, started_at)
        except PermissionError:
            result = self._result(name, args, "permission_denied", None, "", "", start, started_at)
        except subprocess.TimeoutExpired as exc:
            stdout = exc.stdout.decode(errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            result = self._result(name, args, "timeout", None, stdout, "", start, started_at)
        except OSError as exc:
            result = self._result(name, args, "error", None, "", "", start, started_at, message=type(exc).__name__)
        else:
            status: CommandStatus = "ok"
            if completed.returncode != 0:
                lowered = completed.stderr.lower()
                status = "permission_denied" if any(m in lowered for m in _PERMISSION_MARKERS) else "nonzero_exit"
            result = self._result(
                name, args, status, completed.returncode, completed.stdout, completed.stderr, start, started_at
            )
        if self._diagnostics is not None:
            self._diagnostics.record(result)
        if not result.ok:
            # Arguments can include user-entered addresses, so only the command name is logged.
            logger.debug("command %s finished with status %s", name, result.status)
        return result

    @staticmethod
    def _result(
        name: str,
        args: list[str],
        status: CommandStatus,
        returncode: int | None,
        stdout: str,
        stderr: str,
        start: float,
        started_at: datetime,
        message: str | None = None,
    ) -> CommandResult:
        return CommandResult(
            name=name,
            args=list(args),
            status=status,
            returncode=returncode,
            stdout=stdout,
            stderr=stderr,
            duration_ms=(time.monotonic() - start) * 1000,
            started_at=started_at,
            message=message,
        )
