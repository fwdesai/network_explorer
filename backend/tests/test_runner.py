"""Subprocess runner: allowlist, argument handling and failure classification."""

from __future__ import annotations

import json
import os
import stat
import sys

import pytest

from app.collectors.runner import DiagnosticsLog, SubprocessRunner


@pytest.fixture
def runner(tmp_path):
    not_executable = tmp_path / "not-executable"
    not_executable.write_text("#!/bin/sh\necho hi\n")
    not_executable.chmod(stat.S_IRUSR | stat.S_IWUSR)
    commands = {"py": sys.executable, "missing": str(tmp_path / "does-not-exist"), "noexec": str(not_executable)}
    return SubprocessRunner(commands, diagnostics=DiagnosticsLog())


def test_ok_and_restricted_environment(runner):
    script = "import json, os; print(json.dumps(dict(os.environ)))"
    result = runner.run("py", ["-c", script], timeout=10)
    assert result.ok and result.returncode == 0
    env = json.loads(result.stdout)
    assert env.get("LC_ALL") == "C" and env.get("PATH") == "/usr/bin:/bin:/usr/sbin:/sbin"
    assert "HOME" not in env and not any(k.startswith("NETWORK_EXPLORER") for k in env)


def test_nonzero_exit(runner):
    result = runner.run("py", ["-c", "import sys; sys.exit(3)"], timeout=10)
    assert result.status == "nonzero_exit" and result.returncode == 3
    assert "exited with status 3" in result.describe()


def test_permission_text_in_stderr(runner):
    result = runner.run(
        "py", ["-c", "import sys; sys.stderr.write('Operation not permitted'); sys.exit(1)"], timeout=10
    )
    assert result.status == "permission_denied"


def test_timeout(runner):
    result = runner.run("py", ["-c", "import time; time.sleep(5)"], timeout=0.3)
    assert result.status == "timeout" and result.returncode is None


def test_missing_command_and_permission_denied(runner):
    assert runner.run("missing", [], timeout=5).status == "missing_command"
    assert runner.run("noexec", [], timeout=5).status == "permission_denied"


def test_allowlist_and_argument_types(runner):
    with pytest.raises(ValueError):
        runner.run("sh", ["-c", "echo nope"], timeout=5)
    with pytest.raises(TypeError):
        runner.run("py", ["-c", 1], timeout=5)  # type: ignore[list-item]


def test_shell_metacharacters_are_not_interpreted(runner):
    result = runner.run("py", ["-c", "import sys; print(sys.argv[1])", "$(echo injected); ls"], timeout=10)
    assert result.stdout.strip() == "$(echo injected); ls"


def test_diagnostics_do_not_keep_output_by_default():
    log = DiagnosticsLog()
    runner = SubprocessRunner({"py": sys.executable}, diagnostics=log)
    runner.run("py", ["-c", "print('00:00:5e:00:53:01')"], timeout=10)
    (entry,) = log.latest_by_command()
    assert entry.stdout is None and entry.status == "ok"
    capturing = DiagnosticsLog(capture_output=True)
    SubprocessRunner({"py": sys.executable}, diagnostics=capturing).run("py", ["-c", "print('x')"], timeout=10)
    assert capturing.latest_by_command()[0].stdout == "x\n"


def test_default_allowlist_uses_absolute_paths():
    from app.collectors.runner import MACOS_COMMANDS

    assert all(os.path.isabs(path) for path in MACOS_COMMANDS.values())


def test_ping_probe_arguments():
    from app.collectors.fixture import FileFixtureRunner
    from app.collectors.macos import MacOSProber

    class RecordingRunner(FileFixtureRunner):
        def run(self, name, args, timeout):
            result = super().run(name, args, timeout)
            result.status, result.returncode = "nonzero_exit", 2  # no reply
            return result

    from pathlib import Path

    runner = RecordingRunner(Path("/nonexistent"))
    prober = MacOSProber(runner)
    assert prober.probe("10.20.30.40", "en5", 1000).result == "did_not_respond"
    name, *args = runner.calls[-1]
    assert name == "ping" and args[:4] == ["-n", "-q", "-c", "1"]
    assert args[args.index("-W") + 1] == "1000" and args[args.index("-b") + 1] == "en5" and args[-1] == "10.20.30.40"
    prober.probe("fe80::1", "en5", 1000)
    name, *args = runner.calls[-1]
    assert name == "ping6" and args[args.index("-B") + 1] == "en5" and args[-1] == "fe80::1%en5"
    assert prober.probe("10.20.30.40", "en5; rm", 1000).result == "error"  # invalid interface never reaches a command
