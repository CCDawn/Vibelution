from __future__ import annotations

import subprocess
import sys
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.infrastructure import codex_cli_sandbox
from tools import shell_tools
from tools.shell_tools import workspace_root_override


def test_resolver_prefers_user_local_binary_over_windowsapps_path(tmp_path):
    from core.infrastructure.codex_sandbox import resolver

    local_executable = tmp_path / "OpenAI" / "Codex" / "bin" / "current" / "codex.exe"
    local_executable.parent.mkdir(parents=True)
    local_executable.write_bytes(b"codex")

    resolved = resolver.resolve_codex_executable(
        platform="windows",
        environ={"LOCALAPPDATA": str(tmp_path)},
        which=lambda name: r"C:\Program Files\WindowsApps\OpenAI.Codex\codex.exe",
    )

    assert resolved == str(local_executable.resolve())


def test_relative_cwd_resolves_from_active_session_workspace(tmp_path):
    candidate_worktree = tmp_path / "candidate"
    candidate_worktree.mkdir()
    (candidate_worktree / ".git").write_text("gitdir: test\n", encoding="utf-8")

    with workspace_root_override(candidate_worktree):
        resolved = codex_cli_sandbox._resolve_cwd(".")

    assert resolved == candidate_worktree.resolve()


def test_relative_cwd_ignores_non_git_agent_workspace(tmp_path):
    agent_workspace = tmp_path / "agent-workspace"
    agent_workspace.mkdir()

    with workspace_root_override(agent_workspace):
        resolved = codex_cli_sandbox._resolve_cwd(".")

    assert resolved == codex_cli_sandbox.PROJECT_ROOT.resolve()


def test_workspace_write_rejects_cwd_outside_active_git_workspace(monkeypatch, tmp_path):
    candidate_worktree = tmp_path / "candidate"
    candidate_worktree.mkdir()
    (candidate_worktree / ".git").write_text("gitdir: test\n", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()

    monkeypatch.setattr(
        codex_cli_sandbox,
        "_resolve_codex_executable",
        lambda: (_ for _ in ()).throw(
            AssertionError("outside cwd must be rejected before resolving Codex")
        ),
    )

    with workspace_root_override(candidate_worktree):
        result = codex_cli_sandbox.start_codex_sandbox_terminal_session(
            "echo must-not-run",
            cwd=str(outside),
        )

    assert result["status"] == "failed"
    assert result["code"] == "CWD_OUTSIDE_SANDBOX"
    assert str(candidate_worktree.resolve()) in result["message"]


def test_candidate_runtime_environment_scrubs_credentials_and_redirects_user_home(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setenv("OPENAI_API_KEY", "top-secret")
    monkeypatch.setenv("VIBELUTION_LLM_MODEL_RELAY_API_KEY", "relay-secret")
    monkeypatch.setenv("USERPROFILE", str(tmp_path.parent / "formal-user"))
    monkeypatch.setenv("APPDATA", str(tmp_path.parent / "formal-appdata"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path.parent / "formal-localappdata"))

    environment, sandbox_temp = codex_cli_sandbox._sandbox_process_environment(
        tmp_path,
        "candidate-runtime",
        environment_policy="candidate_runtime",
    )

    assert "OPENAI_API_KEY" not in environment
    assert "VIBELUTION_LLM_MODEL_RELAY_API_KEY" not in environment
    assert Path(environment["USERPROFILE"]).is_relative_to(sandbox_temp)
    assert Path(environment["APPDATA"]).is_relative_to(sandbox_temp)
    assert Path(environment["LOCALAPPDATA"]).is_relative_to(sandbox_temp)
    assert environment["PYTHONNOUSERSITE"] == "1"


class _CompletedProcess:
    pid = 4242
    returncode = 0

    def poll(self):
        return self.returncode

    def communicate(self, timeout=None):
        return "sandbox ok\n", ""


def test_unix_execute_uses_native_codex_sandbox_without_host_shell(monkeypatch, tmp_path):
    recorded = {}

    monkeypatch.setenv(
        "VIBELUTION_DATA_HOME",
        str(tmp_path.parent / "formal-vibelution-data"),
    )
    monkeypatch.setenv(
        "VIBELUTION_CONFIG_HOME",
        str(tmp_path.parent / "formal-vibelution-config"),
    )
    monkeypatch.setenv(
        "VIBELUTION_CONFIG_PATH",
        str(tmp_path.parent / "formal-vibelution-config" / "config.toml"),
    )
    monkeypatch.setattr(shell_tools, "CURRENT_SYSTEM", "linux")
    monkeypatch.setattr(shell_tools, "IS_WINDOWS", False)
    monkeypatch.setattr(shell_tools, "IS_UNIX", True)
    monkeypatch.setattr(codex_cli_sandbox, "_host_platform", lambda: "linux")
    monkeypatch.setattr(
        codex_cli_sandbox,
        "_current_agent_sandbox_mode",
        lambda: "workspace_write",
    )
    monkeypatch.setattr(
        codex_cli_sandbox,
        "_resolve_codex_executable",
        lambda: r"C:\Codex\codex.exe",
    )
    monkeypatch.setattr(codex_cli_sandbox, "_unix_shell_executable", lambda: "/bin/bash")

    def fake_popen(argv, **kwargs):
        recorded["argv"] = argv
        recorded["kwargs"] = kwargs
        recorded["vibelution_data_home_exists"] = Path(
            kwargs["env"]["VIBELUTION_DATA_HOME"]
        ).is_dir()
        recorded["vibelution_config_home_exists"] = Path(
            kwargs["env"]["VIBELUTION_CONFIG_HOME"]
        ).is_dir()
        return _CompletedProcess()

    monkeypatch.setattr(codex_cli_sandbox.subprocess, "Popen", fake_popen)

    result = codex_cli_sandbox.execute_codex_sandbox_command(
        command="ls",
        timeout=5,
        cwd=str(tmp_path),
    )

    assert result == "sandbox ok"
    assert recorded["argv"] == [
        r"C:\Codex\codex.exe",
        "sandbox",
        "-c",
        'sandbox_mode="workspace-write"',
        "-c",
        "sandbox_workspace_write.network_access=false",
        "--",
        "/bin/bash",
        "-c",
        "ls",
    ]
    assert recorded["kwargs"]["shell"] is False
    assert recorded["kwargs"]["errors"] == "surrogateescape"
    assert recorded["kwargs"]["cwd"] == str(tmp_path)
    assert recorded["kwargs"]["env"]["TMP"].startswith(
        str(tmp_path / ".runtime" / "codex-cli")
    )
    assert "--basetemp=.runtime/codex-cli/" in recorded["kwargs"]["env"]["PYTEST_ADDOPTS"]
    sandbox_temp = Path(recorded["kwargs"]["env"]["VIBELUTION_CODEX_SANDBOX_TEMP"])
    assert Path(recorded["kwargs"]["env"]["VIBELUTION_DATA_HOME"]) == (
        sandbox_temp / "vibelution-data"
    )
    assert Path(recorded["kwargs"]["env"]["VIBELUTION_CONFIG_HOME"]) == (
        sandbox_temp / "vibelution-config"
    )
    assert Path(recorded["kwargs"]["env"]["VIBELUTION_CONFIG_PATH"]) == (
        sandbox_temp / "vibelution-config" / "config.toml"
    )
    assert recorded["vibelution_data_home_exists"] is True
    assert recorded["vibelution_config_home_exists"] is True
    assert not list((tmp_path / ".runtime" / "codex-cli").glob("*"))


def test_sandbox_runs_rewritten_python_command_without_cmd_quote_roundtrip(monkeypatch):
    monkeypatch.setattr(codex_cli_sandbox, "_host_platform", lambda: "windows")
    python_executable = r"C:\Project\.venv\Scripts\python.exe"
    route = SimpleNamespace(
        route="cmd",
        command=f'"{python_executable}" -c "print(123)"',
    )

    argv = codex_cli_sandbox._sandbox_argv(r"C:\Codex\codex.exe", route)

    assert argv[-3:] == [python_executable, "-c", "print(123)"]
    assert "cmd.exe" not in argv


def test_unknown_runtime_sandbox_mode_falls_back_to_read_only(monkeypatch):
    from core.web.services import agent_directory_service

    monkeypatch.setattr(
        agent_directory_service,
        "current_agent_runtime",
        lambda: {"runtimePermissions": {"sandboxMode": "unrecognized_mode"}},
    )

    assert codex_cli_sandbox._current_agent_sandbox_mode() == "read_only"


def test_unix_read_only_execution_requires_native_codex_binary(monkeypatch, tmp_path):
    monkeypatch.setattr(codex_cli_sandbox, "_host_platform", lambda: "linux")
    monkeypatch.setattr(codex_cli_sandbox, "_current_agent_sandbox_mode", lambda: "read_only")
    monkeypatch.setattr(codex_cli_sandbox, "_resolve_codex_executable", lambda: "")

    # `dir` routes as Windows-only: tools.shell_tools classification reads the
    # real host platform, so a POSIX dev host would fail with
    # SHELL_ROUTE_BLOCKED before reaching the codex-executable check this
    # test is about. `echo` is shared by both routing tables.
    result = codex_cli_sandbox.start_codex_sandbox_terminal_session(
        "echo hi",
        cwd=str(tmp_path),
    )

    assert result["status"] == "failed"
    assert result["code"] == "CODEX_SANDBOX_UNAVAILABLE"


def test_windows_offline_terminal_fails_closed_before_resolving_or_spawning(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setattr(codex_cli_sandbox, "_host_platform", lambda: "windows")
    monkeypatch.setattr(
        codex_cli_sandbox,
        "_current_agent_sandbox_mode",
        lambda: "workspace_write",
    )
    monkeypatch.setattr(
        codex_cli_sandbox,
        "_resolve_codex_executable",
        lambda: (_ for _ in ()).throw(AssertionError("must not resolve Codex")),
    )
    monkeypatch.setattr(
        codex_cli_sandbox.subprocess,
        "Popen",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("must not spawn")),
    )

    result = codex_cli_sandbox.start_codex_sandbox_terminal_session(
        "echo must-not-run",
        cwd=str(tmp_path),
    )

    assert result["status"] == "failed"
    assert result["code"] == "SANDBOX_UNVERIFIED"
    assert "Windows 原生 Codex 离线 shell 隔离未通过运行时验证" in result["message"]


def test_windows_offline_execute_fails_closed_before_resolving_or_spawning(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setattr(codex_cli_sandbox, "_host_platform", lambda: "windows")
    monkeypatch.setattr(
        codex_cli_sandbox,
        "_current_agent_sandbox_mode",
        lambda: "read_only",
    )
    monkeypatch.setattr(
        codex_cli_sandbox,
        "_resolve_codex_executable",
        lambda: (_ for _ in ()).throw(AssertionError("must not resolve Codex")),
    )
    monkeypatch.setattr(
        codex_cli_sandbox.subprocess,
        "Popen",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("must not spawn")),
    )

    result = codex_cli_sandbox.execute_codex_sandbox_command(
        "echo must-not-run",
        cwd=str(tmp_path),
    )

    assert "SANDBOX_UNVERIFIED" in result
    assert "命令未执行" in result


def test_windows_explicit_full_access_is_not_treated_as_offline(monkeypatch, tmp_path):
    recorded = {}
    monkeypatch.setattr(shell_tools, "CURRENT_SYSTEM", "windows")
    monkeypatch.setattr(shell_tools, "IS_WINDOWS", True)
    monkeypatch.setattr(shell_tools, "IS_UNIX", False)
    monkeypatch.setattr(codex_cli_sandbox, "_host_platform", lambda: "windows")
    monkeypatch.setattr(
        codex_cli_sandbox,
        "_current_agent_sandbox_mode",
        lambda: "danger_full_access",
    )
    monkeypatch.setattr(
        codex_cli_sandbox,
        "_windows_command_interpreter",
        lambda: r"C:\Windows\System32\cmd.exe",
    )

    def fake_popen(command_line, **kwargs):
        recorded["command_line"] = command_line
        return _CompletedProcess()

    monkeypatch.setattr(codex_cli_sandbox.subprocess, "Popen", fake_popen)

    result = codex_cli_sandbox.execute_codex_sandbox_command(
        "dir explicit-full-access",
        cwd=str(tmp_path),
    )

    assert result == "sandbox ok"
    assert recorded["command_line"] == (
        r'C:\Windows\System32\cmd.exe /d /s /c "dir explicit-full-access"'
    )


def test_sandbox_runs_relative_python_command_with_escaped_code_quotes_without_cmd_roundtrip(monkeypatch):
    monkeypatch.setattr(codex_cli_sandbox, "_host_platform", lambda: "windows")
    route = SimpleNamespace(
        route="cmd",
        command=r'.\.venv\Scripts\python.exe -c "print(\"READY\")"',
    )

    argv = codex_cli_sandbox._sandbox_argv(r"C:\Codex\codex.exe", route)

    assert argv[-3:] == [
        r".\.venv\Scripts\python.exe",
        "-c",
        'print("READY")',
    ]
    assert "cmd.exe" not in argv


def test_sandbox_runs_explicit_powershell_command_without_cmd_quote_roundtrip(monkeypatch):
    monkeypatch.setattr(codex_cli_sandbox, "_host_platform", lambda: "windows")
    monkeypatch.setattr(
        codex_cli_sandbox,
        "_powershell_executable",
        lambda: r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
    )
    route = shell_tools.classify_shell_command(
        'powershell -NoProfile -Command "Get-Location"'
    )

    argv = codex_cli_sandbox._sandbox_argv(r"C:\Codex\codex.exe", route)

    assert argv[-4:] == [
        r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
        "-NoProfile",
        "-Command",
        "Get-Location",
    ]
    assert "cmd.exe" not in argv


def test_sandbox_unwraps_cmd_c_wrapped_powershell_to_native_argv(monkeypatch):
    """Nested cmd /c \"powershell -Command ...\" must not be re-fed to cmd /c."""
    monkeypatch.setattr(codex_cli_sandbox, "_host_platform", lambda: "windows")
    monkeypatch.setattr(
        codex_cli_sandbox,
        "_powershell_executable",
        lambda: r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
    )
    route = shell_tools.classify_shell_command(
        r'cmd /c "powershell -NoProfile -Command \"Get-ChildItem -Path $env:APPDATA\""'
    )
    argv = codex_cli_sandbox._sandbox_argv(r"C:\Codex\codex.exe", route)
    assert argv[-4:] == [
        r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
        "-NoProfile",
        "-Command",
        "Get-ChildItem -Path $env:APPDATA",
    ]
    assert not any(str(part).lower().endswith("cmd.exe") for part in argv)


def test_full_access_argv_bypasses_codex_workspace_write_sandbox(monkeypatch):
    monkeypatch.setattr(codex_cli_sandbox, "_host_platform", lambda: "windows")
    monkeypatch.setattr(
        codex_cli_sandbox,
        "_windows_command_interpreter",
        lambda: r"C:\Windows\System32\cmd.exe",
    )
    route = SimpleNamespace(route="cmd", command="echo unrestricted")

    argv = codex_cli_sandbox._sandbox_argv(
        r"C:\Codex\codex.exe",
        route,
        sandbox_mode="danger_full_access",
    )

    assert argv == [
        r"C:\Windows\System32\cmd.exe",
        "/d",
        "/s",
        "/c",
        "echo unrestricted",
    ]
    assert "sandbox" not in argv
    assert "workspace-write" not in argv


def test_execute_full_access_does_not_require_codex_sandbox_binary(monkeypatch, tmp_path):
    recorded = {}
    monkeypatch.setattr(shell_tools, "CURRENT_SYSTEM", "windows")
    monkeypatch.setattr(shell_tools, "IS_WINDOWS", True)
    monkeypatch.setattr(shell_tools, "IS_UNIX", False)
    monkeypatch.setattr(codex_cli_sandbox, "_host_platform", lambda: "windows")
    monkeypatch.setattr(
        codex_cli_sandbox,
        "_current_agent_sandbox_mode",
        lambda: "danger_full_access",
    )
    monkeypatch.setattr(
        codex_cli_sandbox,
        "_resolve_codex_executable",
        lambda: (_ for _ in ()).throw(
            AssertionError("full access must not resolve codex sandbox")
        ),
    )
    monkeypatch.setattr(
        codex_cli_sandbox,
        "_windows_command_interpreter",
        lambda: r"C:\Windows\System32\cmd.exe",
    )

    def fake_popen(command_line, **kwargs):
        recorded["command_line"] = command_line
        recorded["kwargs"] = kwargs
        return _CompletedProcess()

    monkeypatch.setattr(codex_cli_sandbox.subprocess, "Popen", fake_popen)

    result = codex_cli_sandbox.execute_codex_sandbox_command(
        command="dir unrestricted",
        cwd=str(tmp_path),
    )

    assert result == "sandbox ok"
    assert recorded["command_line"] == r'C:\Windows\System32\cmd.exe /d /s /c "dir unrestricted"'
    assert recorded["kwargs"]["shell"] is False


def test_sandbox_uses_cmd_for_native_windows_and_chain(monkeypatch):
    monkeypatch.setattr(codex_cli_sandbox, "_host_platform", lambda: "windows")
    monkeypatch.setattr(
        codex_cli_sandbox,
        "_windows_command_interpreter",
        lambda: r"C:\Windows\System32\cmd.exe",
    )
    native_commands = {
        "git": r"C:\Program Files\Git\cmd\git.exe",
        "rg": r"C:\Codex\bin\rg.exe",
    }
    monkeypatch.setattr(
        codex_cli_sandbox.shutil,
        "which",
        lambda name: native_commands.get(name),
    )
    command = (
        'git status --short && git rev-parse --show-toplevel '
        '&& rg -n "candidate" .'
    )
    route = SimpleNamespace(route="git_bash", command=command)

    argv = codex_cli_sandbox._sandbox_argv(
        r"C:\Codex\codex.exe",
        route,
        git_bash_executable=r"C:\Program Files\Git\bin\bash.exe",
    )

    assert argv[-7:] == [
        r"C:\Windows\System32\cmd.exe",
        "/d",
        "/v:off",
        "/s",
        "/c",
        "call",
        "%VIBELUTION_CODEX_SANDBOX_COMMAND%",
    ]


def test_sandbox_uses_cmd_for_single_native_windows_command(monkeypatch):
    monkeypatch.setattr(codex_cli_sandbox, "_host_platform", lambda: "windows")
    monkeypatch.setattr(
        codex_cli_sandbox,
        "_windows_command_interpreter",
        lambda: r"C:\Windows\System32\cmd.exe",
    )
    monkeypatch.setattr(
        codex_cli_sandbox.shutil,
        "which",
        lambda name: r"C:\Program Files\Git\cmd\git.exe" if name == "git" else None,
    )
    route = SimpleNamespace(route="git_bash", command="git status --short")

    argv = codex_cli_sandbox._sandbox_argv(
        r"C:\Codex\codex.exe",
        route,
        git_bash_executable=r"C:\Program Files\Git\bin\bash.exe",
    )

    assert argv[-7:] == [
        r"C:\Windows\System32\cmd.exe",
        "/d",
        "/v:off",
        "/s",
        "/c",
        "call",
        "%VIBELUTION_CODEX_SANDBOX_COMMAND%",
    ]


def test_sandbox_uses_mingw_git_for_no_console_git_route(monkeypatch):
    """cli_tool plain git must not fall through to cmd /c after classify no_console_git."""
    from tools import shell_tools

    mingw_git = r"C:\Program Files\Git\mingw64\bin\git.exe"
    monkeypatch.setattr(codex_cli_sandbox, "_host_platform", lambda: "windows")
    monkeypatch.setattr(shell_tools, "IS_WINDOWS", True)
    monkeypatch.setattr(
        "core.infrastructure.no_console_git.resolve_git_executable",
        lambda: mingw_git,
    )
    route = shell_tools.classify_shell_command("git status --short")
    assert route.route == "no_console_git"

    argv = codex_cli_sandbox._sandbox_argv(
        r"C:\Codex\codex.exe",
        route,
        git_bash_executable=r"C:\Program Files\Git\bin\bash.exe",
        sandbox_mode=codex_cli_sandbox._DANGER_FULL_ACCESS_SANDBOX_MODE,
    )

    assert argv == [mingw_git, "status", "--short"]
    assert "cmd.exe" not in " ".join(argv).lower()
    assert "bash.exe" not in " ".join(argv).lower()


def test_windows_offline_execute_blocks_native_chain_before_environment(monkeypatch, tmp_path):
    command = 'git status --short && rg -n "candidate" .'
    native_commands = {
        "git": r"C:\Program Files\Git\cmd\git.exe",
        "rg": r"C:\Codex\bin\rg.exe",
    }
    monkeypatch.setattr(shell_tools, "CURRENT_SYSTEM", "windows")
    monkeypatch.setattr(shell_tools, "IS_WINDOWS", True)
    monkeypatch.setattr(shell_tools, "IS_UNIX", False)
    monkeypatch.setattr(codex_cli_sandbox, "_host_platform", lambda: "windows")
    monkeypatch.setattr(
        codex_cli_sandbox.shutil,
        "which",
        lambda name: native_commands.get(name),
    )
    monkeypatch.setattr(
        shell_tools,
        "_find_git_bash",
        lambda: r"C:\Program Files\Git\bin\bash.exe",
    )

    monkeypatch.setattr(
        codex_cli_sandbox.subprocess,
        "Popen",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("must not spawn")),
    )

    result = codex_cli_sandbox.execute_codex_sandbox_command(
        command=command,
        timeout=5,
        cwd=str(tmp_path),
    )

    assert "SANDBOX_UNVERIFIED" in result
    assert "命令未执行" in result


def test_sandbox_keeps_unix_and_chain_on_git_bash(monkeypatch):
    monkeypatch.setattr(codex_cli_sandbox, "_host_platform", lambda: "windows")
    monkeypatch.setattr(codex_cli_sandbox.shutil, "which", lambda name: None)
    command = 'ls && grep -n "candidate" README.md'
    route = SimpleNamespace(route="git_bash", command=command)

    argv = codex_cli_sandbox._sandbox_argv(
        r"C:\Codex\codex.exe",
        route,
        git_bash_executable=r"C:\Program Files\Git\bin\bash.exe",
    )

    assert argv[-3:] == [
        r"C:\Program Files\Git\bin\bash.exe",
        "-c",
        command,
    ]


def test_sandbox_keeps_single_unix_command_on_git_bash(monkeypatch):
    monkeypatch.setattr(codex_cli_sandbox, "_host_platform", lambda: "windows")
    monkeypatch.setattr(
        codex_cli_sandbox.shutil,
        "which",
        lambda name: r"C:\Program Files\Git\usr\bin\ls.exe" if name == "ls" else None,
    )
    command = "ls core"
    route = SimpleNamespace(route="git_bash", command=command)

    argv = codex_cli_sandbox._sandbox_argv(
        r"C:\Codex\codex.exe",
        route,
        git_bash_executable=r"C:\Program Files\Git\bin\bash.exe",
    )

    assert argv[-3:] == [
        r"C:\Program Files\Git\bin\bash.exe",
        "-c",
        command,
    ]


def test_sandbox_routes_native_command_with_quoted_and_through_cmd(monkeypatch):
    monkeypatch.setattr(codex_cli_sandbox, "_host_platform", lambda: "windows")
    monkeypatch.setattr(
        codex_cli_sandbox,
        "_windows_command_interpreter",
        lambda: r"C:\Windows\System32\cmd.exe",
    )
    monkeypatch.setattr(
        codex_cli_sandbox.shutil,
        "which",
        lambda name: r"C:\Program Files\Git\cmd\git.exe",
    )
    command = 'git log --format="subject && body"'
    route = SimpleNamespace(route="git_bash", command=command)

    argv = codex_cli_sandbox._sandbox_argv(
        r"C:\Codex\codex.exe",
        route,
        git_bash_executable=r"C:\Program Files\Git\bin\bash.exe",
    )

    assert argv[-7:] == [
        r"C:\Windows\System32\cmd.exe",
        "/d",
        "/v:off",
        "/s",
        "/c",
        "call",
        "%VIBELUTION_CODEX_SANDBOX_COMMAND%",
    ]


def test_execute_fails_closed_when_native_codex_is_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(codex_cli_sandbox, "_host_platform", lambda: "linux")
    monkeypatch.setattr(codex_cli_sandbox, "_resolve_codex_executable", lambda: "")

    def unexpected_popen(*args, **kwargs):
        raise AssertionError("missing sandbox must not execute the command")

    monkeypatch.setattr(codex_cli_sandbox.subprocess, "Popen", unexpected_popen)

    result = codex_cli_sandbox.execute_codex_sandbox_command(
        command="echo must-not-run",
        cwd=str(tmp_path),
    )

    assert "Codex CLI 沙盒不可用" in result
    assert "未回退到非沙盒模式" in result


def test_execute_rejects_dangerous_command_before_start(monkeypatch, tmp_path):
    monkeypatch.setattr(
        codex_cli_sandbox,
        "_resolve_codex_executable",
        lambda: r"C:\Codex\codex.exe",
    )

    def unexpected_popen(*args, **kwargs):
        raise AssertionError("dangerous command must not reach the sandbox process")

    monkeypatch.setattr(codex_cli_sandbox.subprocess, "Popen", unexpected_popen)

    result = codex_cli_sandbox.execute_codex_sandbox_command(
        command="rmdir /s /q C:\\",
        cwd=str(tmp_path),
    )

    assert "[安全拦截]" in result


class _RunningProcess:
    pid = 4343
    returncode = None

    def poll(self):
        return self.returncode

    def communicate(self, timeout=None):
        if self.returncode is None:
            raise subprocess.TimeoutExpired(cmd="sandbox", timeout=timeout)
        return "", ""

    def wait(self, timeout=None):
        self.returncode = 1


class _TerminalSessionInput:
    def __init__(self, process):
        self.process = process
        self.writes = []

    def write(self, value):
        self.writes.append(value)
        self.process.returncode = 0

    def flush(self):
        return None


class _TerminalSessionProcess:
    pid = 5151

    def __init__(self):
        self.returncode = None
        self.stdout = StringIO("ready\\n")
        self.stderr = StringIO("")
        self.stdin = _TerminalSessionInput(self)

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if self.returncode is None:
            self.returncode = 1
        return self.returncode


def test_terminal_session_exec_and_stdin_keep_one_explicit_session_id(monkeypatch, tmp_path):
    process = _TerminalSessionProcess()
    codex_cli_sandbox._SANDBOX_TERMINAL_SESSIONS.clear()
    monkeypatch.setattr(codex_cli_sandbox, "_host_platform", lambda: "linux")
    monkeypatch.setattr(codex_cli_sandbox, "_resolve_codex_executable", lambda: r"C:\\Codex\\codex.exe")
    monkeypatch.setattr(codex_cli_sandbox.subprocess, "Popen", lambda *args, **kwargs: process)
    monkeypatch.setattr(codex_cli_sandbox.uuid, "uuid4", lambda: SimpleNamespace(hex="session0000000000"))

    try:
        started = codex_cli_sandbox.start_codex_sandbox_terminal_session(
            "echo ready",
            cwd=str(tmp_path),
            yield_time_ms=0,
        )
        session_id = started["terminalSessionId"]
        continued = codex_cli_sandbox.write_codex_sandbox_terminal_stdin(
            session_id,
            "exit\\n",
            yield_time_ms=0,
        )
    finally:
        codex_cli_sandbox._SANDBOX_TERMINAL_SESSIONS.clear()

    assert session_id == "sandbox-session000000000"
    assert started["status"] == "running"
    assert started["sessionOpen"] is True
    assert process.stdin.writes == ["exit\\n"]
    assert continued["terminalSessionId"] == session_id
    assert continued["status"] == "completed"
    assert continued["sessionOpen"] is False


def test_terminal_session_write_refreshes_idle_deadline_after_approval_roundtrip(monkeypatch, tmp_path):
    clock = {"now": 0.0}
    monkeypatch.setattr(codex_cli_sandbox.time, "monotonic", lambda: clock["now"])
    process = _TerminalSessionProcess()
    sandbox_temp = tmp_path / ".runtime" / "codex-cli" / "approval-roundtrip"
    sandbox_temp.mkdir(parents=True)
    session = codex_cli_sandbox._SandboxTerminalSession(
        session_id="sandbox-approval-roundtrip",
        process=process,
        command_hash="approval-roundtrip",
        workdir=tmp_path,
        sandbox_temp=sandbox_temp,
        timeout_seconds=60,
    )
    codex_cli_sandbox._SANDBOX_TERMINAL_SESSIONS.clear()
    codex_cli_sandbox._SANDBOX_TERMINAL_SESSIONS[session.session_id] = session
    clock["now"] = 75.0

    try:
        result = codex_cli_sandbox.write_codex_sandbox_terminal_stdin(
            session.session_id,
            "ORBIT-71\n",
            yield_time_ms=0,
        )
    finally:
        codex_cli_sandbox._SANDBOX_TERMINAL_SESSIONS.clear()

    assert process.stdin.writes == ["ORBIT-71\n"]
    assert result["status"] == "completed"
    assert result["timedOut"] is False


def test_terminal_session_stdin_rejects_unknown_session_without_starting_process():
    codex_cli_sandbox._SANDBOX_TERMINAL_SESSIONS.clear()

    result = codex_cli_sandbox.write_codex_sandbox_terminal_stdin("sandbox-missing", "hello")

    assert result["status"] == "failed"
    assert result["code"] == "TERMINAL_SESSION_NOT_FOUND"
    assert result["terminalSessionId"] == "sandbox-missing"


def test_terminal_session_late_empty_poll_returns_cached_completion_without_stdin_failure(tmp_path):
    process = _TerminalSessionProcess()
    process.returncode = 0
    sandbox_temp = tmp_path / ".runtime" / "codex-cli" / "late-poll"
    sandbox_temp.mkdir(parents=True)
    session = codex_cli_sandbox._SandboxTerminalSession(
        session_id="sandbox-late-poll",
        process=process,
        command_hash="late-poll-command",
        workdir=tmp_path,
        sandbox_temp=sandbox_temp,
        timeout_seconds=60,
    )
    session._stdout_pending = "final output\n"
    codex_cli_sandbox._SANDBOX_TERMINAL_SESSIONS.clear()
    codex_cli_sandbox._SANDBOX_TERMINAL_SESSIONS[session.session_id] = session

    try:
        first = codex_cli_sandbox.write_codex_sandbox_terminal_stdin(
            session.session_id,
            "",
            yield_time_ms=0,
        )
        second = codex_cli_sandbox.write_codex_sandbox_terminal_stdin(
            session.session_id,
            "",
            yield_time_ms=0,
        )
    finally:
        codex_cli_sandbox._SANDBOX_TERMINAL_SESSIONS.clear()

    assert first["status"] == "completed"
    assert first["sessionOpen"] is False
    assert first["formattedOutput"] == "final output"
    assert "TERMINAL_STDIN_UNAVAILABLE" not in str(first)
    assert second == first


def test_terminal_session_nonzero_exit_is_completed_with_business_failure_outcome(tmp_path):
    process = _TerminalSessionProcess()
    process.returncode = 1
    sandbox_temp = tmp_path / ".runtime" / "codex-cli" / "nonzero"
    sandbox_temp.mkdir(parents=True)
    session = codex_cli_sandbox._SandboxTerminalSession(
        session_id="sandbox-nonzero",
        process=process,
        command_hash="nonzero-command",
        workdir=tmp_path,
        sandbox_temp=sandbox_temp,
        timeout_seconds=60,
    )
    session._stderr_pending = "command failed\n"

    result = session.snapshot(max_output_chars=12000)

    assert result["status"] == "completed"
    assert result["outcomeStatus"] == "nonzero_exit"
    assert result["exitCode"] == 1
    assert result["failureClass"] == "process_exit"


def test_terminal_session_prune_cleans_finished_unpolled_sandbox(monkeypatch, tmp_path):
    process = _TerminalSessionProcess()
    process.returncode = 0
    sandbox_temp = tmp_path / ".runtime" / "codex-cli" / "orphaned"
    sandbox_temp.mkdir(parents=True)
    session = codex_cli_sandbox._SandboxTerminalSession(
        session_id="sandbox-finished",
        process=process,
        command_hash="test-command",
        workdir=tmp_path,
        sandbox_temp=sandbox_temp,
        timeout_seconds=60,
    )
    session.last_accessed_at -= codex_cli_sandbox._TERMINAL_SESSION_TTL_SECONDS + 1
    cleaned = []
    codex_cli_sandbox._SANDBOX_TERMINAL_SESSIONS.clear()
    codex_cli_sandbox._SANDBOX_TERMINAL_SESSIONS[session.session_id] = session
    monkeypatch.setattr(
        codex_cli_sandbox,
        "_cleanup_sandbox_temp",
        lambda workdir, temp: cleaned.append((workdir, temp)),
    )

    codex_cli_sandbox._prune_sandbox_terminal_sessions()

    assert session.session_id not in codex_cli_sandbox._SANDBOX_TERMINAL_SESSIONS
    assert cleaned == [(tmp_path, sandbox_temp)]


def test_execute_terminates_sandbox_when_cancelled(monkeypatch, tmp_path):
    process = _RunningProcess()
    terminated = {"value": False}

    monkeypatch.setattr(codex_cli_sandbox, "_host_platform", lambda: "linux")
    monkeypatch.setattr(
        codex_cli_sandbox,
        "_resolve_codex_executable",
        lambda: r"C:\Codex\codex.exe",
    )
    monkeypatch.setattr(
        codex_cli_sandbox.subprocess,
        "Popen",
        lambda *args, **kwargs: process,
    )

    def fake_terminate(target):
        assert target is process
        terminated["value"] = True
        process.returncode = 1

    monkeypatch.setattr(codex_cli_sandbox, "_terminate_process_tree", fake_terminate)

    result = codex_cli_sandbox.execute_codex_sandbox_command(
        command="python -c \"while True: pass\"",
        timeout=30,
        cwd=str(tmp_path),
        _cancel_checker=lambda: "用户停止",
    )

    assert terminated["value"] is True
    assert "[取消]" in result
    assert "用户停止" in result


# ---------------------------------------------------------------------------
# Linux / injected-platform behavior (never mutates the global os.name)
# ---------------------------------------------------------------------------

def test_linux_workspace_write_argv_has_no_windows_configuration(monkeypatch):
    monkeypatch.setattr(codex_cli_sandbox, "_host_platform", lambda: "linux")
    monkeypatch.setattr(codex_cli_sandbox, "_unix_shell_executable", lambda: "/bin/bash")
    route = SimpleNamespace(route="bash", command="pwd && ls -la")
    executable = "/opt/codex-cli/codex"

    argv = codex_cli_sandbox._sandbox_argv(executable, route)

    assert argv[0] == executable
    assert argv[1] == "sandbox"
    assert 'sandbox_mode="workspace-write"' in argv
    assert "windows.sandbox" not in argv
    assert "codex.exe" not in " ".join(argv)
    assert argv[-3:] == ["/bin/bash", "-c", "pwd && ls -la"]


def test_linux_full_access_argv_uses_unix_shell_without_codex(monkeypatch):
    monkeypatch.setattr(codex_cli_sandbox, "_host_platform", lambda: "linux")
    monkeypatch.setattr(codex_cli_sandbox, "_unix_shell_executable", lambda: "/bin/bash")
    route = SimpleNamespace(route="bash", command="echo unrestricted")

    argv = codex_cli_sandbox._sandbox_argv(
        "",
        route,
        sandbox_mode="danger_full_access",
    )

    assert argv == ["/bin/bash", "-c", "echo unrestricted"]
    assert "sandbox" not in argv
    assert "codex" not in " ".join(argv).lower()


def test_linux_execute_does_not_install_windows_sitecustomize(monkeypatch, tmp_path):
    monkeypatch.setattr(codex_cli_sandbox, "_host_platform", lambda: "linux")
    monkeypatch.setenv("OPENAI_API_KEY", "top-secret")

    environment, sandbox_temp = codex_cli_sandbox._sandbox_process_environment(
        tmp_path,
        "linux-temp",
    )

    assert not (sandbox_temp / "sitecustomize.py").exists()
    assert "OPENAI_API_KEY" not in environment
    assert Path(environment["VIBELUTION_CONFIG_PATH"]) == (
        sandbox_temp / "vibelution-config" / "config.toml"
    )


def test_default_environment_scrubs_credential_entries(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENAI_API_KEY", "api-secret")
    monkeypatch.setenv("VIBELUTION_LLM_RELAY_TOKEN", "relay-token")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "aws-secret")
    monkeypatch.setenv("DB_PASSWORD", "db-password")
    monkeypatch.setenv("GIT_SSH_COMMAND", "ssh -i /tmp/id_rsa")
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("LANG", "en_US.UTF-8")

    environment, _sandbox_temp = codex_cli_sandbox._sandbox_process_environment(
        tmp_path,
        "credential-scrub",
    )

    for name in (
        "OPENAI_API_KEY",
        "VIBELUTION_LLM_RELAY_TOKEN",
        "AWS_SECRET_ACCESS_KEY",
        "DB_PASSWORD",
        "GIT_SSH_COMMAND",
    ):
        assert name not in environment
    assert environment["PATH"] == str(tmp_path)
    assert environment["LANG"] == "en_US.UTF-8"
    assert "PYTHONPATH" in environment
    assert environment["VIBELUTION_CONFIG_PATH"].endswith("config.toml")


def test_platform_probe_does_not_depend_on_mutated_os_name():
    import os

    from core.infrastructure.codex_sandbox.platform import host_platform

    assert host_platform() in {"windows", "linux", "darwin"}
    assert os.name in {"nt", "posix"}  # real global value; never rewritten


@pytest.mark.skipif(sys.platform != "win32", reason="mbcs codec is Windows-only")
def test_recover_terminal_text_decodes_windows_ansi_error_output():
    mojibake = "错误：无法找到路径".encode("gbk").decode("utf-8", errors="surrogateescape")

    assert codex_cli_sandbox._recover_terminal_text(mojibake) == "错误：无法找到路径"


@pytest.mark.skipif(sys.platform != "win32", reason="mbcs codec is Windows-only")
def test_recover_terminal_text_recovers_mixed_lines_without_touching_utf8():
    mojibake = "路径错误".encode("gbk").decode("utf-8", errors="surrogateescape")

    assert codex_cli_sandbox._recover_terminal_text("正常输出\n" + mojibake + "\n") == "正常输出\n路径错误\n"


def test_recover_terminal_text_is_noop_for_plain_text():
    text = "plain ascii output\n"

    assert codex_cli_sandbox._recover_terminal_text(text) is text
