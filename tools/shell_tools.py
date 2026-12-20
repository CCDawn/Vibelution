# -*- coding: utf-8 -*-
"""
Shell 工具模块 - 统一的命令行和文件操作工具

整合自 cli_tools.py 和 cmd_tools.py，提供：
1. 命令执行：CLI 命令、PowerShell、批量命令
2. 文件操作：读取、创建、编辑、列表
3. 代码检查：语法检查、符号提取
4. 项目管理：备份、清理、状态查询

## 核心能力

- **万物皆可执行**: ls, cat, grep, python, pytest, pip, git 等
- **智能输出合并**: 同时捕获 stdout 和 stderr，统一返回
- **超时保护**: 防止死循环命令导致主进程假死
- **安全护栏**: 拦截危险命令
- **路径安全**: 限制在允许目录范围内操作

## 使用示例

```python
# 执行命令
execute_shell_command("ls -la")

# 读取文件
read_file("agent.py")

# 编辑文件
edit_file("agent.py", "old_code", "new_code")

# 语法检查
check_python_syntax("agent.py")
```
"""

import subprocess
import os
import shutil
import shlex
import ast
import traceback
import json
import glob as glob_module
import re
import time
import threading
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, List
from contextlib import contextmanager

from vibelution_storage import resolve_project_data_home
from contextvars import ContextVar
from datetime import datetime
import locale
import platform

from core.infrastructure.event_bus import get_event_bus, EventNames
from core.logging import debug as _debug_logger


def _ledger_pre_write(abs_path) -> None:
    """写前镜像检查点（fail-open）：账本任何失败都不影响写工具本身。"""
    try:
        from core.chat import file_change_ledger

        file_change_ledger.capture_pre_write(abs_path)
    except Exception:
        pass


def _ledger_post_write(abs_path) -> None:
    """写后快照检查点（fail-open），供轮级改动投影与 rewind 分类使用。"""
    try:
        from core.chat import file_change_ledger

        file_change_ledger.capture_post_write(abs_path)
    except Exception:
        pass


def _bound_existing_write_block(abs_path) -> str | None:
    """已有文件在绑定回合内缺少完整读取或指纹失配时返回原因。无回合则放行。"""
    from core.chat.read_file_grant import existing_file_write_block

    return existing_file_write_block(abs_path)


def _remember_full_read(abs_path) -> None:
    try:
        from core.chat.read_file_grant import remember_current_file

        remember_current_file(abs_path, source="read")
    except Exception:
        return


def _remember_written_file(abs_path) -> None:
    try:
        from core.chat.read_file_grant import remember_current_file

        remember_current_file(abs_path, source="write")
    except Exception:
        return


# ============================================================================
# 文件 Glob 搜索
# ============================================================================

# Glob 结果硬上限与单次搜索时限（deadline 需小于 tool_executor 的 30s 硬门）
GLOB_MAX_RESULTS = 100
GLOB_DEADLINE_SECONDS = 25.0


def glob_files(
    pattern: str = "**/*.py",
    search_dir: str = ".",
    _cancel_checker: Optional[Callable[[], str]] = None,
) -> str:
    """
    【文件模式匹配】按 glob 模式查找文件，返回人类可读文本结果。

    支持标准 glob 模式：*.py、**/*.ts、src/**/*.md 等。
    结果按最近改动时间倒序（最近改动优先），最多返回 GLOB_MAX_RESULTS 条；
    零匹配、目录不存在、截断、超时与取消均返回显式文案，绝不返回空容器。

    Args:
        pattern: Glob 模式（如 "*.py", "**/*.py"）
        search_dir: 搜索起始目录，默认当前目录
        _cancel_checker: 由 tool_executor 注入的取消检查器；返回非空字符串表示
            已收到停止请求（内部参数，请勿手动传入）

    Returns:
        人类可读文本：首行计数 + 相对路径列表（每行一个）；异常路径均有显式说明。
    """

    # 解析模式
    if not pattern or not isinstance(pattern, str):
        return '[Glob] 错误：pattern 参数无效（必须为非空字符串），例如 "*.py" 或 "**/*.ts"。'

    # 获取搜索目录
    try:
        abs_search_dir = str(_resolve_project_path(search_dir))
    except Exception as exc:
        return f"[Glob] 错误：无法解析搜索目录 '{search_dir}'：{exc}"
    if not os.path.exists(abs_search_dir):
        return f"[Glob] 错误：搜索目录不存在：{abs_search_dir}"

    # 使用 glob 惰性搜索：每产出一个候选即检查 cancel/deadline，避免大目录长阻塞
    collected: List[tuple] = []  # (相对路径, mtime)
    truncated = False
    timed_out = False
    cancel_reason = ""
    midway_error = ""
    deadline_at = time.monotonic() + GLOB_DEADLINE_SECONDS
    task_workspace = _local_assistant_workspace()

    try:
        for match in glob_module.iglob(
            pattern,
            root_dir=abs_search_dir,
            recursive=True,
        ):
            if callable(_cancel_checker):
                try:
                    cancel_reason = str(_cancel_checker() or "").strip()
                except Exception:
                    cancel_reason = ""
                if cancel_reason:
                    break
            if time.monotonic() >= deadline_at:
                timed_out = True
                break
            if len(collected) >= GLOB_MAX_RESULTS:
                truncated = True
                break
            abs_path = os.path.join(abs_search_dir, match)
            if task_workspace is not None and not _task_path_allowed(Path(abs_path), task_workspace):
                continue
            try:
                match_mtime = os.path.getmtime(abs_path)
            except OSError:
                match_mtime = 0.0
            collected.append((match, match_mtime))
    except Exception as e:
        _debug_logger.warning(f"glob_files: 模式 '{pattern}' 搜索失败 - {e}")
        midway_error = str(e)

    # 零结果时区分取消/超时/真实零匹配，绝不静默返回空输出
    if not collected:
        if cancel_reason:
            return f"[取消] 搜索已被终止：{cancel_reason}（尚未收集到结果）。"
        if timed_out:
            return (
                f"[超时] 搜索达到 {GLOB_DEADLINE_SECONDS:g} 秒时限且未收集到结果；"
                "请收窄 pattern 或 search_dir。"
            )
        if midway_error:
            return f"[Glob] 错误：模式 '{pattern}' 搜索失败：{midway_error}"
        return (
            f'未找到匹配文件（pattern="{pattern}"，base={abs_search_dir}）；'
            "请检查 pattern 或扩大/收窄搜索目录。"
        )

    # 按最近改动倒序输出（agent 最常寻找最近改动的文件）
    collected.sort(key=lambda item: item[1], reverse=True)

    lines = [
        f'共找到 {len(collected)} 个匹配文件（pattern="{pattern}"，base={abs_search_dir}）：'
    ]
    lines.extend(rel_path for rel_path, _ in collected)
    if truncated:
        lines.append(
            f"[截断] 结果已截断至 {GLOB_MAX_RESULTS} 条，请收窄 pattern 或 search_dir 以查看更多。"
        )
    if timed_out:
        lines.append(
            f"[超时] 搜索达到 {GLOB_DEADLINE_SECONDS:g} 秒时限，以上为部分结果；请收窄 pattern 或 search_dir。"
        )
    if cancel_reason:
        lines.insert(0, f"[取消] 搜索已被终止：{cancel_reason}；以下为部分结果。")
    if midway_error:
        lines.append(f"[Glob] 错误：搜索中途失败：{midway_error}；以上为部分结果。")

    return "\n".join(lines)


# 向后兼容别名
glob_files_tool = glob_files


# ============================================================================
# 平台检测
# ============================================================================
CURRENT_SYSTEM = platform.system().lower()  # "windows" | "linux" | "darwin"
IS_WINDOWS = CURRENT_SYSTEM == "windows"
IS_UNIX = CURRENT_SYSTEM in ("linux", "darwin")


def _subprocess_no_window_kwargs() -> dict:
    """Hide transient console windows for background tool commands on Windows.

    CREATE_NO_WINDOW alone is not always enough when ``shell=True`` spawns
    cmd.exe; also force STARTF_USESHOWWINDOW + SW_HIDE so agent cli_tool bursts
    do not flash visible consoles during long turns.
    Prefer ``shell=False`` argv form via ``_popen_command_for_route`` so cmd is
    not introduced as an intermediate console host.
    """
    if not IS_WINDOWS:
        return {}
    kwargs: dict = {}
    flags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if flags:
        kwargs["creationflags"] = flags
    try:
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= int(getattr(subprocess, "STARTF_USESHOWWINDOW", 0x1))
        startupinfo.wShowWindow = 0  # SW_HIDE
        kwargs["startupinfo"] = startupinfo
    except Exception:
        pass
    return kwargs


def _popen_command_for_route(route: "ShellCommandRoute", *, rewritten_command: str) -> tuple[str | list[str], bool]:
    """Return ``(command, shell)`` for Popen with minimal console flash on Windows.

    Prefer argv + shell=False. Only fall back to shell=True when the route string
    cannot be safely turned into a list without a shell.
    """
    if not IS_WINDOWS:
        return route.final_command, True

    original = str(rewritten_command or route.command or "").strip()
    if route.route == "cmd":
        # Avoid shell=True (implicit cmd) — invoke cmd.exe explicitly, hidden.
        # Pass ONE command-line string with shell=False: an argv list would let
        # list2cmdline escape the command's own quotes (\"…), which cmd then
        # bakes into the executable name (venv-python rewrite, quoted paths).
        # A command starting with a quoted executable gets one extra outer
        # quote pair — cmd /s strips exactly that pair, preserving the inner
        # quoted path (canonical `cmd /c ""…""` form).
        if original.startswith('"'):
            original = f'"{original}"'
        return f"cmd.exe /d /s /c {original}", False
    if route.route == "powershell":
        return [
            "powershell.exe",
            "-NoProfile",
            "-WindowStyle",
            "Hidden",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            original,
        ], False
    if route.route == "git_bash":
        bash_path = _find_git_bash()
        if bash_path:
            return [bash_path, "-c", original], False
        return route.final_command, True
    if route.route == "bash":
        # Explicit bash -c "..." already in final_command; keep shell for quoting.
        return route.final_command, True
    if route.route == "no_console_git":
        return route.final_command, False
    return route.final_command, True


def _terminate_shell_process(process: subprocess.Popen) -> None:
    """Terminate a shell command and its children without launching helper consoles."""
    pid = int(getattr(process, "pid", 0) or 0)
    if pid > 0:
        try:
            from core.runtime_manager.process_inventory import terminate_process_descendants

            terminate_process_descendants(pid, timeout_seconds=1.0)
        except Exception as exc:
            _debug_logger.warning(f"terminate_shell_process: 终止子进程树失败 - {type(exc).__name__}: {exc}")
    if process.poll() is None:
        try:
            process.terminate()
        except OSError:
            pass
    try:
        process.wait(timeout=1.0)
    except subprocess.TimeoutExpired:
        if process.poll() is None:
            try:
                process.kill()
            except OSError:
                pass


def _stop_event_from_checker(checker: object) -> threading.Event | None:
    event = getattr(checker, "_vibelution_stop_event", None)
    return event if isinstance(event, threading.Event) else None


def _read_shell_cancel_reason(checker: object) -> str:
    if not callable(checker):
        return ""
    try:
        return str(checker() or "").strip()
    except Exception:
        return ""


def _signal_shell_process_stop(process: subprocess.Popen) -> None:
    """Kill a running command without reading its pipes.

    The command loop may already be inside ``communicate``. ``wait`` or
    ``poll`` here would race that read, so this only signals the process tree.
    """

    pid = int(getattr(process, "pid", 0) or 0)
    if pid > 0:
        try:
            from core.runtime_manager.process_inventory import terminate_process_descendants

            terminate_process_descendants(pid, timeout_seconds=0.1)
        except Exception as exc:
            _debug_logger.warning(
                f"signal_shell_process_stop: 终止子进程树失败 - {type(exc).__name__}: {exc}"
            )
    for stop in (process.terminate, process.kill):
        try:
            stop()
        except OSError:
            pass


def _arm_shell_stop_kill(process: subprocess.Popen, checker: object) -> Callable[[], None]:
    """Return a closer that stops watching when the command loop finishes.

    The watcher blocks on the stop event and does not touch the process until
    that event is set. The closer releases it after a normal exit so the
    thread does not stay parked on a later turn.
    """

    event = _stop_event_from_checker(checker)
    if event is None:
        return lambda: None
    done = threading.Event()

    def _watch() -> None:
        while not done.is_set():
            if event.is_set():
                _signal_shell_process_stop(process)
                return
            event.wait(0.05)

    threading.Thread(target=_watch, name="vibelution-shell-stop", daemon=True).start()
    return done.set


def _collect_process_output(process: subprocess.Popen, *, timeout: float = 2.0) -> tuple[str, str]:
    try:
        stdout, stderr = process.communicate(timeout=max(0.1, float(timeout)))
        return stdout or "", stderr or ""
    except subprocess.TimeoutExpired:
        _terminate_shell_process(process)
        try:
            stdout, stderr = process.communicate(timeout=1.0)
            return stdout or "", stderr or ""
        except Exception:
            return "", ""


# Linux/macOS 特有命令集合（在 Windows 上需要特殊处理）
LINUX_COMMANDS = {
    'grep', 'egrep', 'fgrep', 'awk', 'sed', 'find', 'xargs',
    'sort', 'uniq', 'cut', 'tr', 'tee', 'which', 'type', 'command',
    'ls', 'rm', 'rmdir', 'cp', 'mv', 'mkdir', 'chmod', 'chown', 'ln', 'readlink',
    'realpath', 'dirname', 'basename', 'wc', 'head', 'tail', 'cat',
    'less', 'more', 'tar', 'gzip', 'gunzip', 'zip', 'unzip',
    'curl', 'wget', 'ssh', 'scp', 'rsync', 'diff', 'patch',
    'env', 'printenv', 'export', 'source', 'alias', 'echo', 'printf',
    'kill', 'pkill', 'pgrep', 'ps', 'top', 'htop',
    'df', 'du', 'free', 'mount', 'umount', 'lsof', 'netstat',
    'git', 'svn', 'hg', 'make', 'cmake', 'gcc', 'g++', 'clang',
    'pip3', 'python3', 'node', 'npm', 'yarn', 'bun', 'cargo',
    # 补全：避免落到 cmd /c 导致正斜杠路径被当 switch 解析
    'touch', 'stat', 'true', 'false', 'date', 'sleep',
    'uname', 'hostname', 'whoami', 'id', 'yes', 'seq',
}

# Windows cmd 特有命令集合（在 Linux/macOS 上需要特殊处理）
WINDOWS_COMMANDS = {
    'dir', 'copy', 'move', 'del', 'rd', 'md', 'mkdir', 'type', 'more',
    'ren', 'replace', 'attrib', 'compact', 'cipher', 'chkdsk', 'sc',
    'net', 'netstat', 'ping', 'tracert', 'pathping', 'nslookup',
    'reg', 'diskpart', 'bcdedit', 'diskutil', 'format',
    'cmd', 'where', 'color', 'cls', 'echo', 'set', 'cd', 'pushd', 'popd',
    'find', 'sort', 'fc', 'comp', 'convert', 'diskcomp',
}

# These names exist on both command families. On Unix they must remain native
# shell commands instead of being rejected merely because cmd.exe also exposes
# a builtin or executable with the same name.
UNIX_COMMANDS_SHARING_WINDOWS_NAMES = (
    LINUX_COMMANDS
    | {'cd', 'set', 'pushd', 'popd', 'ping', 'nslookup'}
)
WINDOWS_ONLY_COMMANDS = WINDOWS_COMMANDS - UNIX_COMMANDS_SHARING_WINDOWS_NAMES

# PowerShell cmdlet 特征：Verb-Noun 形式（含连字符）
# 这类命令走 powershell.exe，不走 cmd
POWERSHELL_CMDLET_PREFIXES = {
    'Get-', 'Set-', 'New-', 'Remove-', 'Invoke-', 'Select-', 'Where-',
    'ForEach-', 'Start-', 'Stop-', 'Write-', 'Read-', 'Add-', 'Clear-',
    'Compare-', 'Convert-', 'Copy-', 'Enter-', 'Exit-', 'Find-', 'Group-',
    'Import-', 'Export-', 'Install-', 'Join-', 'Measure-', 'Move-',
    'Out-', 'Pop-', 'Push-', 'Rename-', 'Reset-', 'Restart-', 'Resume-',
    'Save-', 'Send-', 'Show-', 'Skip-', 'Split-', 'Suspend-', 'Trace-',
    'Undo-', 'Unlock-', 'Update-', 'Wait-', 'Watch-', 'Test-', 'Trace-',
    'Enable-', 'Disable-', 'Publish-', 'Unpublish-', 'Register-',
    'Unregister-', 'Connect-', 'Disconnect-', 'Format-', 'Initialize-',
    'Invoke-', 'Optimize-', 'Protect-', 'Unprotect-', 'Repair-', 'Use-',
}


def _get_system_prefix() -> str:
    """
    获取系统特定的命令前缀。
    - Windows: powershell -NoProfile -ExecutionPolicy Bypass -Command
    - Unix: /bin/bash -c
    """
    if IS_WINDOWS:
        return 'powershell -NoProfile -ExecutionPolicy Bypass -Command'
    return '/bin/bash -c'


def _is_linux_command(command: str) -> bool:
    """检测命令是否为 Linux/macOS 特有命令"""
    parts = command.strip().split()
    if not parts:
        return False
    base = parts[0].lower()
    while base in ('sudo', 'env', '/usr/bin/env', '/bin/env'):
        if len(parts) > 1:
            parts = parts[1:]
            base = parts[0].lower()
        else:
            break
    return base in LINUX_COMMANDS


def parse_simple_git_argv(command: str) -> Optional[List[str]]:
    """Parse a simple ``git …`` invocation into argv (without the git binary).

    Returns ``None`` when the command is not a plain git call (pipes, redirects,
    shell chaining, or a different binary). Used to route agent ``cli_tool`` git
    commands through ``no_console_git`` so Windows never flashes bash/cmd consoles.
    """
    text = str(command or "").strip()
    if not text:
        return None
    # Reject shell composition that must stay on bash/cmd.
    if re.search(r"[|><&\n;]", text):
        return None
    try:
        parts = shlex.split(text, posix=not IS_WINDOWS)
    except ValueError:
        return None
    if not parts:
        return None
    base = parts[0].strip("\"'").lower()
    if base.endswith(".exe"):
        base = base[:-4]
    if base != "git" and not base.endswith("/git") and not base.endswith("\\git"):
        return None
    return parts[1:]


def _is_powershell_command(command: str) -> bool:
    """检测命令是否为 PowerShell 语法（cmdlet Verb-Noun 或 PowerShell 专属语法）。

    覆盖：
    1. Verb-Noun cmdlet 前缀（如 Get-ChildItem、Select-Object）
    2. 首 token 以 $ / [ 开头（变量赋值、.NET 类型调用）
    3. 文本含 $env:
    4. 以 ; 分隔的多语句中任一语句为 PowerShell 语法
    """
    text = str(command or "").strip()
    if not text:
        return False
    tokens = text.split()
    base = tokens[0]

    if any(base.startswith(prefix) for prefix in POWERSHELL_CMDLET_PREFIXES):
        return True
    if base.startswith(("$", "[")):
        return True
    if "$env:" in text.lower():
        return True
    if ";" in text:
        for segment in text.split(";"):
            seg = segment.strip()
            if not seg:
                continue
            seg_base = seg.split()[0] if seg.split() else seg
            if seg_base.startswith(("$", "[")):
                return True
            if any(seg_base.startswith(prefix) for prefix in POWERSHELL_CMDLET_PREFIXES):
                return True
    return False


def _is_windows_command(command: str) -> bool:
    """检测命令是否为 Windows cmd 特有命令"""
    parts = command.strip().split()
    if not parts:
        return False
    base = parts[0].lower()
    return base in WINDOWS_ONLY_COMMANDS


def _has_unix_shell_markers(command: str) -> bool:
    """检测命令是否包含典型 Unix shell 片段（用于 Windows 兼容拦截）。"""
    text = str(command or "")
    lowered = text.lower()
    markers = (
        "/dev/null",
        "2>/dev/null",
        "1>/dev/null",
        "<<'",
        '<<"',
        "<<-",
        "2>&1 | tail",
        "| tail",
        "| head",
        " tail -",
        " head -",
        "grep -e",
        "grep -n",
        "xargs ",
        "$(pwd)",
    )
    return any(marker in lowered for marker in markers)


def _is_explicit_bash_invocation(command: str) -> bool:
    """
    检测命令是否显式以 bash -c / "bash" -c / bash.exe -c 开头。

    含义：调用者已显式声明 "把整段交给 bash 解释"，
    Windows 拦截层不应再用 Unix marker 把它误杀。
    """
    text = str(command or "").lstrip()
    if not text:
        return False
    lowered = text.lower()
    # 形态 1: 裸 bash / bash.exe（可带绝对路径）
    prefixes = (
        "bash -c",
        "bash.exe -c",
        "/bin/bash -c",
        "/usr/bin/bash -c",
    )
    if any(lowered.startswith(p) for p in prefixes):
        return True
    # 形态 2: 引号包裹的 bash 可执行路径，如 "C:\Program Files\Git\bin\bash.exe" -c "..."
    if lowered.startswith('"') or lowered.startswith("'"):
        quote = lowered[0]
        end = lowered.find(quote, 1)
        if end > 0:
            head = lowered[1:end]
            rest = lowered[end + 1:].lstrip()
            if head.endswith("bash") or head.endswith("bash.exe"):
                if rest.startswith("-c"):
                    return True
    return False


# ============================================================================
# 配置常量 - 从配置文件加载
# ============================================================================

# 项目根目录
PROJECT_ROOT = Path(__file__).parent.parent.absolute()
_WORKSPACE_ROOT_OVERRIDE: ContextVar[str] = ContextVar("vibelution_workspace_root_override", default="")
_GIT_SAFE_DIRECTORY_OVERRIDE: ContextVar[str] = ContextVar(
    "vibelution_git_safe_directory_override",
    default="",
)


def _get_project_python_executable() -> Path:
    """返回项目默认 Python 解释器路径。"""
    if IS_WINDOWS:
        return PROJECT_ROOT / ".venv" / "Scripts" / "python.exe"
    return PROJECT_ROOT / ".venv" / "bin" / "python"


def _rewrite_default_python_command(command: str) -> str:
    """将默认 Python 相关入口改写为项目虚拟环境解释器。

    只处理命令开头的裸入口，避免误改字符串、参数或其他工具名。
    支持：
    - python / python.exe / py / py.exe
    - pytest / pytest.exe -> python -m pytest
    - pip / pip.exe -> python -m pip

    若项目虚拟环境不存在，则保持原命令不变，让系统按原有 PATH 规则执行。
    """
    if not isinstance(command, str):
        return command

    project_python = _get_project_python_executable()
    if not project_python.exists():
        return command

    pattern = r"^(?P<prefix>\s*)(?P<entry>python(?:\.exe)?|py(?:\.exe)?|pytest(?:\.exe)?|pip(?:\.exe)?)(?P<suffix>\s+|$)"
    match = re.match(pattern, command, flags=re.IGNORECASE)
    if not match:
        return command

    quoted_python = f'"{project_python}"'
    entry = match.group("entry").lower()
    rest = command[match.end():]
    suffix = match.group("suffix")
    prefix = match.group("prefix")

    if entry.startswith("pytest"):
        return f"{prefix}{quoted_python} -m pytest{suffix}{rest}"
    if entry.startswith("pip"):
        return f"{prefix}{quoted_python} -m pip{suffix}{rest}"
    return f"{prefix}{quoted_python}{suffix}{rest}"


@dataclass(frozen=True)
class ShellCommandRoute:
    """Structured shell routing decision used before subprocess execution."""

    route: str
    final_command: str
    reason: str
    command: str
    error: str = ""

    @property
    def blocked(self) -> bool:
        return bool(self.error)


def _git_bash_candidates() -> list[str]:
    return [
        "C:\\Program Files\\Git\\bin\\bash.exe",
        "C:\\Program Files (x86)\\Git\\bin\\bash.exe",
        os.path.expanduser("~\\AppData\\Local\\Programs\\Git\\bin\\bash.exe"),
    ]


def _find_git_bash() -> str:
    for candidate in _git_bash_candidates():
        if os.path.exists(candidate):
            return candidate
    return ""


def classify_shell_command(command: str) -> ShellCommandRoute:
    """Classify a command into the shell route used by execute_shell_command."""

    rewritten_command = _rewrite_default_python_command(command)
    stripped_command = rewritten_command.strip()

    if IS_WINDOWS:
        if stripped_command.lower() == "pwd":
            return ShellCommandRoute(
                route="powershell",
                final_command='powershell -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -Command "(Get-Location).Path"',
                reason="windows_pwd_alias",
                command=rewritten_command,
            )
        # Plain `git …` must never go through Git Bash / cmd trampolines — they flash consoles.
        if parse_simple_git_argv(stripped_command) is not None:
            return ShellCommandRoute(
                route="no_console_git",
                final_command=stripped_command,
                reason="windows_no_console_git",
                command=rewritten_command,
            )
        if _is_explicit_bash_invocation(stripped_command):
            return ShellCommandRoute(
                route="bash",
                final_command=stripped_command,
                reason="explicit_bash_invocation",
                command=rewritten_command,
            )
        if _is_linux_command(rewritten_command):
            bash_path = _find_git_bash()
            if not bash_path:
                return ShellCommandRoute(
                    route="blocked",
                    final_command="",
                    reason="git_bash_missing",
                    command=rewritten_command,
                    error=(
                        f"[跨平台警告] 在 Windows 上检测到 Linux 命令 '{rewritten_command}'，"
                        "但未找到 Git Bash。请安装 Git 或使用 Windows 原生命令。"
                    ),
                )
            return ShellCommandRoute(
                route="git_bash",
                final_command=f'"{bash_path}" -c {json.dumps(rewritten_command)}',
                reason="linux_command_on_windows",
                command=rewritten_command,
            )
        if _has_unix_shell_markers(stripped_command):
            return ShellCommandRoute(
                route="blocked",
                final_command="",
                reason="unix_shell_marker_on_windows",
                command=rewritten_command,
                error=(
                    f"[跨平台警告] 在 Windows 上检测到 Unix shell 片段: {stripped_command}\n"
                    "请改用 PowerShell/Windows 等价命令，并用有界输出；"
                    "或显式以 `bash -c \"...\"` 包裹整段命令交给 bash 解释。"
                ),
            )
        if _is_powershell_command(rewritten_command):
            return ShellCommandRoute(
                route="powershell",
                final_command=(
                    "powershell -NoProfile -WindowStyle Hidden "
                    f"-ExecutionPolicy Bypass -Command {json.dumps(rewritten_command)}"
                ),
                reason="powershell_cmdlet",
                command=rewritten_command,
            )
        return ShellCommandRoute(
            route="cmd",
            final_command=f"cmd /c {rewritten_command}",
            reason="windows_default_cmd",
            command=rewritten_command,
        )

    if _is_windows_command(rewritten_command):
        return ShellCommandRoute(
            route="blocked",
            final_command="",
            reason="windows_command_on_unix",
            command=rewritten_command,
            error=(
                f"[跨平台警告] 在 {CURRENT_SYSTEM} 上检测到 Windows 特有命令 '{rewritten_command}'。"
                f"请使用等效的 Unix 命令（如用 'ls' 替代 'dir'，用 'rm' 替代 'del'）。"
            ),
        )
    return ShellCommandRoute(
        route="bash",
        final_command=f'/bin/bash -c {json.dumps(rewritten_command)}',
        reason="unix_default_bash",
        command=rewritten_command,
    )


def shell_command_dialect_guidance(*, host_system: str | None = None, compact: bool = False) -> str:
    """Return agent-facing shell dialect rules matching classify_shell_command."""

    system = str(host_system or CURRENT_SYSTEM or "").strip()
    if not system:
        import platform

        system = platform.system()
    system_key = system.lower()

    if compact:
        # Tool schemas are sent on every request; the full rule set already ships
        # once in the system prompt. Keep the schema copy short and point at it.
        if system_key.startswith("win"):
            return (
                "=== Shell 方言 ===\n"
                "完整规则见系统提示「Shell 方言」章节；要点：默认 `cmd /c`；"
                "PowerShell 用 `powershell -NoProfile -Command`；Unix 管道片段需 `bash -c`。"
            )
        if system_key in {"linux", "darwin"}:
            return "=== Shell 方言 ===\n默认 bash/Unix；同一失败连续 2 次后改用结构化工具。"
        return "=== Shell 方言 ===\n只用短、无管道、无平台特有语法的命令。"

    if system_key.startswith("win"):
        return "\n".join(
            [
                "=== Shell 方言（Windows 宿主，与运行时路由一致）===",
                "1. 默认普通命令 → `cmd /c`（不是 bash，也不是默认 PowerShell）。",
                "2. PowerShell cmdlet/语法（`Get-*`、`Select-Object`、`$var`、`$env:`、`[Type]::`、`;` 多语句）→ 直接 `powershell -NoProfile -Command \"...\"`，**避免** `cmd /c \"powershell ...\"` 双层包装（内层引号会被 cmd 拆碎）。",
                "3. 不要用 `findstr` 搜 UTF-8 无 BOM 配置文件（系统代码页 GBK 会漏匹配）；文件内容搜索用 `grep_search_tool` / `rg -n`。",
                "4. Unix 管道片段（`| head`、`grep -n`、`xargs`、`/dev/null`）→ 拦截；需要 bash 时显式 `bash -c \"...\"`。",
                "5. 本轮选定一种写法后不要再探路；**cmd 方言下跑裸 PowerShell** 同一错误连续 2 次后改 `code_symbol_tool`/`grep_search_tool`。PowerShell 路径/引号 EXEC 失败只拦截同一条命令，改写后的 Get-Item/Get-Content 可继续；纯退出码非零（rg 无命中、git diff、pytest 红测）不算失败。",
                "推荐：`rg -n \"pattern\" path`（无管道）；读取文件内容用 `read_file_tool`。",
            ]
        )
    if system_key in {"linux", "darwin"}:
        label = "macOS" if system_key == "darwin" else "Linux"
        return "\n".join(
            [
                f"=== Shell 方言（{label} 宿主）===",
                "1. 默认 bash/Unix；不要使用 Windows 专用命令或裸 PowerShell cmdlet。",
                "2. 输出保持有界；优先 `rg -n` 与结构化工具。",
                "3. 同一失败连续 2 次后改结构化工具，不要换壳硬试；修复后重跑成功会自动解除冷却。",
            ]
        )
    return "=== Shell 方言（宿主未归类）===\n优先结构化工具；确需 shell 时只用短、无管道、无平台特有语法命令。"


# 同一进程内按「命令意图 / 失败类别」计数的 shell 失败冷却（测试可 reset）。
# exact: 同一规范化命令；class:*: 方言/路由同类连撞（Flash 常见：换写法仍 PS-on-cmd）。
# 限制=2：同一失败特征连续出现 2 次才拦截（首跑失败只给提示，给「修完重跑」留一次机会）；
# 后续同命令成功执行会清零计数（见 record_shell_success），不永久封死合法重试。
_SHELL_FAIL_COOLDOWN_LOCK = threading.Lock()
_SHELL_FAIL_COUNTS: dict[str, int] = {}
_SHELL_FAIL_COOLDOWN_LIMIT = 2


def _normalize_shell_command_key(command: str) -> str:
    return re.sub(r"\s+", " ", str(command or "").strip())


def is_shell_execution_failure(result_text: str) -> bool:
    """Whether a shell/cli result should count as a failed intent for cooldown.

    纯退出码非零（``[WARNING | Exit Code ...]``）是 shell 工具的正常语义——
    ``rg`` 无命中、``git diff --exit-code`` 返回 1、pytest 红测都是合法观察
    结果，不计入失败冷却；只有错误输出特征（错误关键字档位 EXEC FAILURE、
    方言不匹配、路由拦截、结构化 status=failed/error）才算失败意图。
    """

    text = str(result_text or "")
    if not text:
        return False
    lowered = text.lower()
    return (
        text.startswith("[跨平台警告]")
        or text.startswith("[EXEC FAILURE")
        or "shell_route_blocked" in lowered
        or "os error 123" in lowered
        or "traceback (most recent call last)" in lowered
        or "不是内部或外部命令" in text
        or "is not recognized as an internal or external command" in lowered
        or "is not recognized as a name of a cmdlet" in lowered
        or '"status": "failed"' in lowered
        or '"status":"failed"' in lowered
        or '"status": "error"' in lowered
        or '"status":"error"' in lowered
    )


def classify_shell_failure_class(command: str, result_text: str = "") -> str:
    """Classify shell failure into an exact-or-class cooldown key.

    Keep dialect classes narrow: only true cmd↔PowerShell thrash (e.g. Select-Object
    not recognized under cmd) shares a class. Runtime PowerShell EXEC FAILURE
    (broken quotes, missing path) stays exact so a corrected Get-Item/Get-Content
    is not blocked by an earlier Get-ChildItem quoting mistake.
    """

    text = str(result_text or "")
    lowered = text.lower()
    cmd = str(command or "")
    exact = _normalize_shell_command_key(cmd)

    looks_ps = bool(
        _is_powershell_command(cmd)
        or re.search(r"\b(Select-Object|Get-ChildItem|Get-Content|Where-Object|ForEach-Object)\b", cmd, re.I)
        or "$env:" in cmd
        or re.search(r"(^|[\s;])\$[A-Za-z_]", cmd)
    )
    dialect_mismatch = (
        "不是内部或外部命令" in text
        or "is not recognized as an internal or external command" in lowered
        or "is not recognized as a name of a cmdlet" in lowered
        or "is not recognized as the name of a cmdlet" in lowered
    )

    if "shell_route_blocked" in lowered or text.startswith("[跨平台警告]"):
        return "class:route_blocked"
    if dialect_mismatch:
        if looks_ps:
            return "class:windows_ps_syntax_mismatch"
        if re.search(r"python(?:\.exe)?|\\\\\.venv\\\\|/\.venv/", cmd, re.I):
            return "class:windows_python_path_mismatch"
        return "class:windows_command_not_found"
    if text.startswith("[EXEC FAILURE") or text.startswith("[WARNING | Exit Code"):
        # Non-dialect runtime failures: exact key only (do not poison all PowerShell).
        return f"exact:{exact}" if exact else "class:exec_nonzero"
    if exact:
        return f"exact:{exact}"
    return "class:unknown"


def _shell_cooldown_keys_for_command(command: str, *, result_text: str = "") -> list[str]:
    """Keys checked before/after a shell call (exact + inferred/result class)."""

    keys: list[str] = []
    exact = _normalize_shell_command_key(command)
    if exact:
        keys.append(f"exact:{exact}")
    if result_text and is_shell_execution_failure(result_text):
        cls = classify_shell_failure_class(command, result_text)
        if cls and cls not in keys:
            keys.append(cls)
        return keys
    # Pre-flight: only block pure dialect thrash (bare PS piped under cmd).
    # Do NOT attach windows_ps_syntax_mismatch to every powershell -Command line —
    # that blocked corrected Get-Item/Get-Content after one quoting EXEC FAILURE.
    cmd = str(command or "")
    bare_ps_pipeline = bool(
        re.search(
            r"\b(Select-Object|Where-Object|ForEach-Object)\b",
            cmd,
            re.I,
        )
        and not re.search(r"(?i)^\s*(powershell|pwsh)(?:\.exe)?\b", cmd)
    )
    if bare_ps_pipeline:
        keys.append("class:windows_ps_syntax_mismatch")
    return keys


def reset_shell_failure_cooldown() -> None:
    """Test helper: clear in-process shell failure counters."""

    with _SHELL_FAIL_COOLDOWN_LOCK:
        _SHELL_FAIL_COUNTS.clear()


def shell_failure_cooldown_hit(command: str, result_text: str = "") -> tuple[bool, int]:
    """Return (should_block_retry, max_previous_fail_count) for shell intent / class."""

    keys = _shell_cooldown_keys_for_command(command, result_text=result_text)
    if not keys:
        return False, 0
    with _SHELL_FAIL_COOLDOWN_LOCK:
        counts = [int(_SHELL_FAIL_COUNTS.get(key, 0)) for key in keys]
    max_count = max(counts) if counts else 0
    return max_count >= _SHELL_FAIL_COOLDOWN_LIMIT, max_count


def record_shell_failure(command: str, result_text: str = "") -> int:
    """Increment failure counts for exact + class keys; return max new count."""

    exact = _normalize_shell_command_key(command)
    if not exact:
        return 0
    keys = [f"exact:{exact}"]
    text = str(result_text or "")
    if text and is_shell_execution_failure(text):
        cls = classify_shell_failure_class(command, text)
        if cls and cls not in keys:
            keys.append(cls)

    max_count = 0
    with _SHELL_FAIL_COOLDOWN_LOCK:
        for key in keys:
            next_count = int(_SHELL_FAIL_COUNTS.get(key, 0)) + 1
            _SHELL_FAIL_COUNTS[key] = next_count
            max_count = max(max_count, next_count)
    return max_count


def record_shell_success(command: str) -> None:
    """同一命令成功执行后清零其冷却计数。

    成功（包括修完代码后的合法重跑、退出码非零但属正常语义的命令）是纠错
    信号而不是持续封禁的理由；冷却只约束「连续重复同一失败」，不永久封死。
    """

    exact = _normalize_shell_command_key(command)
    if not exact:
        return
    with _SHELL_FAIL_COOLDOWN_LOCK:
        _SHELL_FAIL_COUNTS.pop(f"exact:{exact}", None)


def shell_failure_cooldown_message(command: str, fail_count: int) -> str:
    preview = _normalize_shell_command_key(command)
    if len(preview) > 160:
        preview = preview[:157] + "..."
    return (
        f"[工具纪律] 同一 shell 命令意图/方言类别已连续失败 {fail_count} 次，已暂停同类重试。\n"
        f"命令: {preview}\n"
        "请改用 code_symbol_tool / grep_search_tool / glob_tool，"
        "或换完全不同的策略；不要在 cmd/PowerShell/bash 之间来回探路。"
        "若已修复根因，修正后的重跑成功会自动解除该冷却。"
    )


@contextmanager
def workspace_root_override(workspace_root: str | Path):
    """Temporarily route relative workspace file writes to a session workspace."""
    token = _WORKSPACE_ROOT_OVERRIDE.set(str(Path(workspace_root).resolve()))
    try:
        yield
    finally:
        _WORKSPACE_ROOT_OVERRIDE.reset(token)


def get_workspace_root_override() -> Optional[Path]:
    """Return the active per-session workspace root, when one is set."""
    override = _WORKSPACE_ROOT_OVERRIDE.get("").strip()
    return Path(override).resolve() if override else None


@contextmanager
def git_safe_directory_override(workspace_root: str | Path):
    """Trust one candidate worktree only for child Git commands in this context."""
    token = _GIT_SAFE_DIRECTORY_OVERRIDE.set(
        str(Path(workspace_root).resolve())
    )
    try:
        yield
    finally:
        _GIT_SAFE_DIRECTORY_OVERRIDE.reset(token)


def get_git_safe_directory_override() -> Optional[Path]:
    """Return the current child-process Git safe.directory override."""
    override = _GIT_SAFE_DIRECTORY_OVERRIDE.get("").strip()
    return Path(override).resolve() if override else None


def _with_git_safe_directory_env(process_env: dict) -> dict:
    """Merge the current Agent Git safe.directory override into a process env."""
    git_safe_directory = get_git_safe_directory_override()
    if git_safe_directory is None:
        return process_env
    merged = dict(process_env)
    git_config_count = int(merged.get("GIT_CONFIG_COUNT", "0") or "0")
    merged.update(
        {
            "GIT_CONFIG_COUNT": str(git_config_count + 1),
            f"GIT_CONFIG_KEY_{git_config_count}": "safe.directory",
            f"GIT_CONFIG_VALUE_{git_config_count}": str(git_safe_directory),
        }
    )
    return merged


def _agent_has_danger_full_access() -> bool:
    try:
        from core.infrastructure.codex_cli_sandbox import (
            _DANGER_FULL_ACCESS_SANDBOX_MODE,
            _current_agent_sandbox_mode,
        )

        return _current_agent_sandbox_mode() == _DANGER_FULL_ACCESS_SANDBOX_MODE
    except Exception:
        return False


def _path_is_within(path: Path, root: Path) -> bool:
    try:
        return path == root or path.is_relative_to(root)
    except (AttributeError, OSError, ValueError):
        try:
            path.relative_to(root)
            return True
        except (OSError, ValueError):
            return False


def _local_assistant_workspace() -> Path | None:
    from core.web.services.agent_directory_service import current_agent_runtime
    from core.web.services.local_assistant.policy import LOCAL_RUNTIME_SOURCE_PREFIX

    source = current_agent_runtime().get("runtimeToolSource", "")
    if str(source).startswith(LOCAL_RUNTIME_SOURCE_PREFIX):
        return get_workspace_root_override()
    return None


def _task_path_allowed(path: Path, workspace: Path) -> bool:
    from core.web.services.local_assistant.policy import _contained_path

    try:
        return _contained_path(str(path), workspace, workspace) is not None
    except (OSError, RuntimeError, ValueError):
        return False


def resolve_agent_tool_path(
    path_str: str | Path,
    *,
    base_dir: str | Path | None = None,
    operation: str = "access",
) -> Path:
    """Resolve an Agent file-tool path and enforce workspace-write boundaries."""

    raw = Path(str(path_str or "").strip() or ".")
    anchor = Path(base_dir).resolve() if base_dir is not None else PROJECT_ROOT.resolve()

    # Lexical join under anchor (works when target does not exist yet).
    try:
        from core.infrastructure.path_containment import contain_path

        joined = contain_path(str(anchor), str(raw) if raw.is_absolute() else str(raw))
        # contain_path treats candidate relative to project_root=anchor
        if joined.get("resolved"):
            resolved = Path(str(joined["resolved"]))
        else:
            resolved = raw.resolve() if raw.is_absolute() else (anchor / raw).resolve()
    except Exception:
        resolved = raw.resolve() if raw.is_absolute() else (anchor / raw).resolve()

    task_workspace = _local_assistant_workspace()
    if task_workspace is not None and not _task_path_allowed(resolved, task_workspace):
        raise PermissionError("操作路径超出本次派遣的工作区。")
    if _agent_has_danger_full_access():
        return resolved

    workspace_override = get_workspace_root_override()
    if workspace_override is not None and (workspace_override / ".git").exists():
        roots = [workspace_override.resolve()]
    else:
        roots = [PROJECT_ROOT.resolve()]
        if workspace_override is not None:
            roots.append(workspace_override.resolve())

    try:
        from core.infrastructure.path_containment import contain_path

        for root in roots:
            check = contain_path(str(root), str(resolved))
            if check.get("ok") and check.get("resolved"):
                return Path(str(check["resolved"]))
    except Exception:
        pass

    if any(_path_is_within(resolved, root) for root in roots):
        return resolved

    boundaries = ", ".join(str(root) for root in roots)
    raise PermissionError(
        f"{operation} 路径超出 Agent 工作区边界: {resolved}; allowed={boundaries}"
    )


def _get_workspace_root() -> Path:
    """稳定获取 workspace 根目录。"""
    override = get_workspace_root_override()
    if override is not None:
        return override
    try:
        from core.infrastructure.workspace_manager import get_workspace

        return get_workspace().root.resolve()
    except Exception:
        from config.paths import resolve_workspace_home

        return resolve_workspace_home()


def _get_allowed_root_dirs() -> list[Path]:
    """允许的稳定根目录集合。"""
    roots = [
        PROJECT_ROOT.resolve(),
        _get_workspace_root(),
        Path(__file__).resolve().parent,
    ]
    unique: list[Path] = []
    seen = set()
    for root in roots:
        root_str = str(root)
        if root_str not in seen:
            seen.add(root_str)
            unique.append(root)
    return unique


_PROJECT_STORAGE_ROOTS_CACHE: dict[str, list[Path]] = {}


def _project_storage_roots() -> list[Path]:
    """本项目自有的运行态存储根（checkout 之外，但归属本项目，不是任意系统路径）。

    工具会读写这些位置（workspace / 日志 / 缓存 / 运行态），所以它们是合法根；
    其他项目或任意系统目录不在此列。
    """
    cached = _PROJECT_STORAGE_ROOTS_CACHE.get(str(PROJECT_ROOT))
    if cached is not None:
        return list(cached)
    roots: list[Path] = []
    try:
        from vibelution_storage import (
            resolve_project_cache_home,
            resolve_project_logs_home,
            resolve_project_memory_home,
            resolve_project_runtime_home,
            resolve_project_workspace_home,
        )

        for resolver in (
            resolve_project_workspace_home,
            resolve_project_data_home,
            resolve_project_runtime_home,
            resolve_project_logs_home,
            resolve_project_memory_home,
            resolve_project_cache_home,
        ):
            try:
                roots.append(Path(resolver(PROJECT_ROOT)).resolve())
            except Exception:
                continue
    except Exception:
        roots = []
    _PROJECT_STORAGE_ROOTS_CACHE[str(PROJECT_ROOT)] = list(roots)
    return roots


def _configured_allowed_directories() -> list[Path]:
    """Operator 在 config 里显式允许的目录（`security.allowed_directories`）。

    刻意不读 `tools.allowed_directories`：它的默认值包含整个用户主目录，
    用作工具边界会把主目录下的凭据目录一起放行。
    """
    try:
        from config import get_config

        configured = list(getattr(get_config().security, "allowed_directories", []) or [])
    except Exception:
        return []
    roots: list[Path] = []
    for entry in configured:
        text = str(entry or "").strip()
        if not text:
            continue
        try:
            roots.append(Path(text).expanduser().resolve())
        except (OSError, ValueError):
            continue
    return roots


def _runner_temp_roots() -> list[Path]:
    """临时根：系统 temp，以及测试运行器声明的 basetemp 根。"""
    roots: list[Path] = []
    candidates = [tempfile.gettempdir(), os.environ.get("PYTEST_DEBUG_TEMPROOT")]
    for candidate in candidates:
        text = str(candidate or "").strip()
        if not text:
            continue
        try:
            roots.append(Path(text).resolve())
        except (OSError, ValueError):
            continue
    return roots


def _tool_path_roots() -> list[Path]:
    """Agent 文件工具的允许根集合（项目 / 工作区 / 本项目存储 / 临时 / 显式配置）。"""
    roots = [
        *_get_allowed_root_dirs(),
        *_project_storage_roots(),
        *_runner_temp_roots(),
        *_configured_allowed_directories(),
    ]
    unique: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        try:
            normalized = root.resolve()
        except (OSError, ValueError):
            continue
        key = str(normalized).rstrip("\\/") or str(normalized)
        if key and key not in seen:
            seen.add(key)
            unique.append(normalized)
    # 子目录已被父根覆盖时不再单列，报错信息与判定都更稳定。
    return [
        root
        for root in unique
        if not any(other != root and _path_is_within(root, other) for other in unique)
    ]


def _path_boundary_message(path_str: str | Path, *, operation: str) -> str:
    """越界时的可操作说明：列出允许根，并说明如何显式扩展边界。"""
    roots = ", ".join(str(root) for root in _tool_path_roots())
    return (
        f"操作路径不在允许范围内（{operation}）：{path_str}；"
        f"允许的根目录：{roots}；"
        "如需扩展请在 config 的 security.allowed_directories 中添加目录，"
        "或为该 Agent 开启 danger_full_access 沙箱模式。"
    )


def _is_path_allowed(file_path: str) -> bool:
    """路径是否落在允许根内。

    显式绝对路径不再一律放行：那让写入工具完全绕过工作区边界
    （任意绝对路径都可读写）。需要跨边界时用 `security.allowed_directories`
    或 danger_full_access 显式开启。
    """
    task_workspace = _local_assistant_workspace()
    if task_workspace is not None:
        return _task_path_allowed(Path(file_path), task_workspace)
    if _agent_has_danger_full_access():
        return True
    try:
        resolved = Path(file_path).resolve()
    except (OSError, ValueError):
        return False
    for allowed_dir in _tool_path_roots():
        if _path_is_within(resolved, allowed_dir):
            return True
    return False


def _resolve_tool_path(path_str: str, *, base_dir: Optional[Path] = None) -> Path:
    """将用户路径稳定解析到固定基准目录，而不是当前 cwd。"""
    raw = Path(path_str)
    if raw.is_absolute():
        return raw.resolve()
    anchor = (base_dir or PROJECT_ROOT).resolve()
    return (anchor / raw).resolve()


def _load_config_defaults() -> dict:
    """从配置加载默认常量"""
    try:
        from config import get_config
        cfg = get_config()
        return {
            "DEFAULT_TIMEOUT": cfg.tools.shell.default_timeout,
            "MAX_OUTPUT_LENGTH": cfg.tools.shell.max_output_length,
            "MAX_FILE_SIZE": cfg.tools.shell.max_file_size,
            "ALLOWED_SHELLS": cfg.tools.shell.allowed_shells,
            "SAFETY_CHECK": cfg.tools.shell.safety_check,
            "DANGEROUS_PATTERN_CHECK": cfg.tools.shell.dangerous_pattern_check,
            "DANGEROUS_PATTERNS": cfg.security.dangerous_commands,
            "FORBIDDEN_PATTERNS": cfg.security.forbidden_patterns,
            "FORBIDDEN_DELETE_PATTERNS": cfg.security.forbidden_delete_patterns,
            "EDITABLE_EXTENSIONS": set(cfg.tools.file.editable_extensions),
        }
    except Exception:
        # 兜底默认值
        return {}


_config_defaults = _load_config_defaults()

# 危险命令黑名单（合并两个文件的并集）
DANGEROUS_PATTERNS = _config_defaults.get("DANGEROUS_PATTERNS", [
    # 磁盘操作危险命令
    "rm -rf /",
    "rm -rf /*",
    "mkfs",
    "dd if=/dev/zero of=/dev/sda",
    "> /dev/sda",
    # Windows 危险命令
    "format",
    "del /f /s /q",
    "rmdir /s /q",
    "rm -rf",
    "cipher /w:",
    # 系统危险命令
    "shutdown",
    "sysprep",
    ":(){ :|:& };:",  # Fork bomb
])

# 默认配置
# tools.shell.safety_check: total gate for blacklist + whitelist checks.
# tools.shell.dangerous_pattern_check: blacklist only; whitelist still runs.
SAFETY_CHECK_ENABLED = bool(_config_defaults.get("SAFETY_CHECK", True))
DANGEROUS_PATTERN_CHECK_ENABLED = bool(
    _config_defaults.get("DANGEROUS_PATTERN_CHECK", True)
)
# tools.shell.allowed_shells: shell families the router may hand a command
# to. git_bash is the Windows implementation of the bash family, and
# no_console_git spawns no shell at all, so neither needs its own entry.
ALLOWED_SHELLS = list(
    _config_defaults.get("ALLOWED_SHELLS", ["powershell", "cmd", "bash"])
)
_ALLOWED_SHELL_FAMILIES = {
    "powershell": "powershell",
    "cmd": "cmd",
    "bash": "bash",
    "git_bash": "bash",
}
DEFAULT_TIMEOUT = _config_defaults.get("DEFAULT_TIMEOUT", 60)
MAX_OUTPUT_LENGTH = _config_defaults.get("MAX_OUTPUT_LENGTH", 10000)
MAX_FILE_SIZE = _config_defaults.get("MAX_FILE_SIZE", 10 * 1024 * 1024)

# 禁止访问的文件模式
FORBIDDEN_PATTERNS = _config_defaults.get("FORBIDDEN_PATTERNS", [
    '.env', '.password', '.secret', '.key', 'id_rsa', 'credentials.json',
])

# 允许编辑的文件扩展名
EDITABLE_EXTENSIONS = _config_defaults.get("EDITABLE_EXTENSIONS", {
    '.py', '.js', '.ts', '.jsx', '.tsx', '.java', '.kt', '.go', '.rs',
    '.c', '.cpp', '.h', '.hpp', '.rb', '.php', '.html', '.css', '.scss',
    '.json', '.yaml', '.yml', '.toml', '.ini', '.cfg', '.md', '.txt',
    '.sh', '.sql', '.xml', '.svg'
})


# tools.file.* switches: edit/create gates and the encoding probe order.
DEFAULT_ENCODING_PRIORITY = (
    "utf-8", "utf-8-sig", "gbk", "gb2312", "latin-1", "cp1252",
)


def _file_tool_policy() -> dict:
    """Resolve tools.file switches for write/edit/encoding behaviour.

    A config failure keeps every capability on with the historical defaults:
    a broken config must not silently disable writing.
    """
    try:
        from config import get_config

        file_cfg = get_config().tools.file
        priority = [
            str(item).strip()
            for item in (getattr(file_cfg, "encoding_priority", None) or ())
            if str(item).strip()
        ]
        return {
            "edit_enabled": bool(getattr(file_cfg, "edit_enabled", True)),
            "create_enabled": bool(getattr(file_cfg, "create_enabled", True)),
            "encoding_priority": priority or list(DEFAULT_ENCODING_PRIORITY),
        }
    except Exception:
        return {
            "edit_enabled": True,
            "create_enabled": True,
            "encoding_priority": list(DEFAULT_ENCODING_PRIORITY),
        }

# 禁止删除的文件/目录模式
FORBIDDEN_DELETE_PATTERNS = _config_defaults.get("FORBIDDEN_DELETE_PATTERNS", [
    '.env', '.password', '.secret', '.key', 'id_rsa', 'credentials.json',
    'config.py', 'config.toml', '.git', 'core/restarter_manager/restarter.py', 'agent.py',
    '__pycache__', '.pytest_cache', '.gitignore',
])

# ============================================================================
# 安全检查函数 - 双层验证（黑名单 + 白名单）
# ============================================================================

def _check_command_whitelist(command: str) -> tuple[bool, str]:
    """Whitelist validation shared by both danger gates."""
    try:
        from core.infrastructure.security import validate_shell_command
        is_safe, error_msg = validate_shell_command(command, "powershell")
        if not is_safe:
            return True, f"[Whitelist Block] {error_msg}"
    except Exception as e:
        from core.logging import debug as _debug_logger
        _debug_logger.warning(f"Security module load failed: {e}")
    return False, ""


def _shell_route_blocked(route: str) -> str:
    """Apply tools.shell.allowed_shells after the command was routed.

    ``git_bash`` and ``bash`` share the bash family; routes that never
    spawn a shell (``no_console_git``) and already-blocked routes are not
    gated here.
    """
    family = _ALLOWED_SHELL_FAMILIES.get(str(route or "").strip().lower())
    if not family:
        return ""
    allowed = {
        str(item).strip().lower() for item in ALLOWED_SHELLS if str(item).strip()
    }
    if family in allowed:
        return ""
    listed = ", ".join(sorted(allowed)) or "(empty)"
    return (
        f"[Shell 拦截] 当前配置不允许使用 {family} shell"
        f"（tools.shell.allowed_shells={listed}）"
    )


def _is_command_dangerous(
    command: str, *, pattern_check: bool = True
) -> tuple[bool, str]:
    """检查命令是否危险（黑名单 + 白名单双层验证）。

    ``pattern_check=False`` skips only the blacklist; the whitelist still
    validates the command. The caller turns the whole gate off through
    ``SAFETY_CHECK_ENABLED`` instead.
    """
    if not pattern_check:
        return _check_command_whitelist(command)
    cmd_lower = command.lower().strip()
    from core.infrastructure.security import command_invokes_executable
    if command_invokes_executable(command, "del") and re.search(r"\bdel\s+.*(?:/s\b|/q\b|/f\b)", cmd_lower) and (
        "c:\\windows" in cmd_lower
        or "c:/windows" in cmd_lower
        or "c:\\" in cmd_lower
        or "c:/" in cmd_lower
    ):
        return True, "危险命令拦截: del system path"
    # `cd ..`/`pushd ..`/`Set-Location ..` 属目录导航，无破坏力也不扩大权限
    # 边界（真正的越界防护在 _is_path_allowed/_resolve_tool_path），不再判危险。
    for pattern in DANGEROUS_PATTERNS:
        normalized_pattern = pattern.lower().strip()
        if re.fullmatch(r"[a-z0-9_.-]+", normalized_pattern):
            matched = command_invokes_executable(command, normalized_pattern)
        else:
            pattern_head = normalized_pattern.split(maxsplit=1)[0]
            if re.fullmatch(r"[a-z0-9_.-]+", pattern_head):
                matched = (
                    command_invokes_executable(command, pattern_head)
                    and normalized_pattern in cmd_lower
                )
            else:
                matched = normalized_pattern in cmd_lower
        if matched:
            return True, f"危险命令拦截: {pattern}"
    return _check_command_whitelist(command)


def _resolve_project_path(path_str: str) -> Path:
    """相对路径一律锚定到项目根目录。"""
    base = PROJECT_ROOT
    override = get_workspace_root_override()
    if override is not None:
        from core.web.services.agent_directory_service import current_agent_runtime
        runtime = current_agent_runtime()
        if str((runtime or {}).get("runtimeToolSource", "")).startswith("launcher_assistant_task:"):
            base = override
    return _resolve_tool_path(path_str, base_dir=base)


def _resolve_workspace_path(path_str: str) -> Path:
    """相对路径一律锚定到 workspace 根目录。"""
    return _resolve_tool_path(path_str, base_dir=_get_workspace_root())


def _is_path_safe(file_path: str) -> bool:
    """检查路径是否包含敏感文件"""
    abs_path = os.path.abspath(file_path).lower()
    for pattern in FORBIDDEN_PATTERNS:
        if pattern.lower() in abs_path:
            return False
    return True


def _detect_encoding(file_path: Path) -> str:
    """自动检测文件编码（顺序来自 tools.file.encoding_priority）"""
    encodings = _file_tool_policy()["encoding_priority"]
    for enc in encodings:
        try:
            with open(file_path, 'r', encoding=enc) as f:
                f.read()
            return enc
        except:
            continue
    return 'utf-8'


def _is_binary_content(content: str, threshold: float = 0.30) -> bool:
    """判断内容是否为二进制"""
    if not content:
        return False
    printable_ascii = set(range(32, 127)) | {9, 10, 13}
    chinese_range = (0x4e00, 0x9fff)
    cjk_range = [(0x3000, 0x303f), (0xff00, 0xffef)]
    
    total_chars = len(content)
    non_text_chars = 0
    
    for char in content:
        code = ord(char)
        if code in printable_ascii:
            continue
        if chinese_range[0] <= code <= chinese_range[1]:
            continue
        is_cjk = any(r[0] <= code <= r[1] for r in cjk_range)
        if is_cjk:
            continue
        non_text_chars += 1
    
    return non_text_chars / max(total_chars, 1) > threshold


# ============================================================================
# 命令执行函数
# ============================================================================

def execute_shell_command(
    command: str,
    timeout: int = 60,
    cwd: Optional[str] = None,
    check_safety: bool = True,
    _cancel_checker: Optional[Callable[[], str]] = None,
) -> str:
    """
    执行 Shell 命令的万能工具（跨平台支持）

    Args:
        command: 要执行的 Shell 命令
        timeout: 超时时间（秒），默认 60 秒
        cwd: 工作目录，默认为项目根目录
        check_safety: 是否进行安全检查，默认 True

    Returns:
        str: 合并后的命令输出（stdout + stderr）
    """
    # 安全检查：safety_check 是总闸，dangerous_pattern_check 只关黑名单。
    if check_safety and SAFETY_CHECK_ENABLED:
        is_dangerous, msg = _is_command_dangerous(
            command, pattern_check=DANGEROUS_PATTERN_CHECK_ENABLED
        )
        if is_dangerous:
            return f"[安全拦截] {msg}\n该危险命令已被系统安全策略禁止执行。"

    # 设置工作目录
    if cwd is None:
        cwd = str(PROJECT_ROOT)

    # 确保工作目录存在
    if not os.path.exists(cwd):
        return f"[错误] 工作目录不存在: {cwd}"

    # -------------------------------------------------------------------------
    # 跨平台命令适配
    # -------------------------------------------------------------------------
    route = classify_shell_command(command)
    if route.blocked:
        return route.error
    shell_route_block = _shell_route_blocked(route.route)
    if shell_route_block:
        return shell_route_block
    final_command = route.final_command

    try:
        system_encoding = locale.getpreferredencoding(False) or 'utf-8'

        # 强制转换为 int，防止 string/float 类型传入 subprocess 导致 TypeError（Python 3.14+）
        try:
            timeout_int = int(timeout)
        except (TypeError, ValueError):
            timeout_int = 60

        started_at = time.monotonic()
        process_env = _with_git_safe_directory_env(os.environ.copy())
        process_encoding = system_encoding
        popen_kwargs: dict = {}
        # Pure git on Windows: never shell=True / bash trampoline (console flash root cause).
        # The process stays in the same cancel loop as other commands so a stop
        # can kill it after it has started.
        if route.route == "no_console_git":
            from core.infrastructure.no_console_git import (
                apply_no_console_git_env,
                no_console_subprocess_kwargs,
                resolve_git_executable,
            )

            git_args = parse_simple_git_argv(str(command or "").strip())
            if git_args is None:
                git_args = parse_simple_git_argv(final_command) or []
            cancelled_early = _read_shell_cancel_reason(_cancel_checker)
            if cancelled_early:
                return f"[取消] 命令已因停止请求终止：{cancelled_early} (0ms)"
            git_exe = resolve_git_executable()
            process_env = apply_no_console_git_env(process_env, git_exe=git_exe)
            process_encoding = "utf-8"
            popen_command = [git_exe, *git_args]
            use_shell = False
            popen_kwargs = {
                "stdin": subprocess.DEVNULL,
                **no_console_subprocess_kwargs(),
            }
        else:
            # When agent still hits git via bash/cmd (complex pipes), still apply no-console git env.
            if re.match(r"^\s*git(?:\.exe)?\b", str(command or ""), flags=re.IGNORECASE):
                try:
                    from core.infrastructure.no_console_git import apply_no_console_git_env, resolve_git_executable

                    process_env = apply_no_console_git_env(process_env, git_exe=resolve_git_executable())
                except Exception:
                    pass
            # Prefer argv + shell=False on Windows. shell=True always goes through cmd.exe
            # and is the main source of visible console flashes during agent turns.
            popen_command, use_shell = _popen_command_for_route(
                route,
                rewritten_command=str(route.command or command or "").strip() or final_command,
            )
            popen_kwargs = _subprocess_no_window_kwargs()
        process = subprocess.Popen(
            popen_command,
            shell=use_shell,
            cwd=cwd,
            env=process_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding=process_encoding,
            errors="replace",
            **popen_kwargs,
        )
        stop_watching = _arm_shell_stop_kill(process, _cancel_checker)
        deadline = time.monotonic() + max(float(timeout_int), 0.1)
        cancelled_reason = ""
        stdout = ""
        stderr = ""

        try:
            while True:
                cancelled_reason = _read_shell_cancel_reason(_cancel_checker)
                if cancelled_reason:
                    _terminate_shell_process(process)
                    stdout, stderr = _collect_process_output(process)
                    break

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    _terminate_shell_process(process)
                    stdout, stderr = _collect_process_output(process)
                    return f"[超时] 命令执行超过 {timeout} 秒被强制终止。\n请检查命令是否陷入死循环。"

                try:
                    stdout, stderr = process.communicate(timeout=min(0.05, remaining))
                    stdout = stdout or ""
                    stderr = stderr or ""
                    if not cancelled_reason:
                        cancelled_reason = _read_shell_cancel_reason(_cancel_checker)
                        if cancelled_reason and process.poll() is None:
                            _terminate_shell_process(process)
                    break
                except subprocess.TimeoutExpired:
                    continue
        finally:
            stop_watching()

        if cancelled_reason:
            output_preview = "\n\n".join(
                part
                for part in [
                    str(stdout or "").strip(),
                    f"[STDERR]\n{str(stderr or '').strip()}" if str(stderr or "").strip() else "",
                ]
                if part
            )
            suffix = f"\n\n{output_preview}" if output_preview else ""
            elapsed_ms = int((time.monotonic() - started_at) * 1000)
            return f"[取消] 命令已因停止请求终止：{cancelled_reason} ({elapsed_ms}ms){suffix}"

        output_parts = []

        if stdout:
            output_parts.append(stdout.strip())

        if stderr:
            output_parts.append(f"[STDERR]\n{stderr.strip()}")

        if not output_parts:
            output_parts.append("[命令执行完成，无输出]")

        output = "\n\n".join(output_parts)

        if process.returncode != 0:
            has_error_keywords = any(kw in output.lower() for kw in
                ["error", "exception", "failed", "fail", "traceback", "syntaxerror", "indentationerror"])
            if has_error_keywords:
                return f"[EXEC FAILURE | Exit Code: {process.returncode}]\n{output}"
            else:
                return f"[WARNING | Exit Code: {process.returncode}]\n{output}"

        return output

    except subprocess.TimeoutExpired:
        return f"[超时] 命令执行超过 {timeout} 秒被强制终止。\n请检查命令是否陷入死循环。"

    except FileNotFoundError:
        return f"[错误] 命令未找到: {command}\n请检查命令是否正确，或使用完整路径。"

    except PermissionError:
        return f"[权限错误] 无法执行命令: {command}\n可能需要管理员权限。"

    except Exception as e:
        return f"[执行错误] {type(e).__name__}: {str(e)}"


# 向后兼容别名
execute_cli_command = execute_shell_command
run_cmd = execute_shell_command


def run_powershell(command: str, timeout: int = DEFAULT_TIMEOUT, cwd: Optional[str] = None) -> str:
    """通过 PowerShell 执行命令"""
    ps_command = (
        f'powershell -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -Command "{command}"'
    )
    return execute_shell_command(ps_command, timeout=timeout, cwd=cwd, check_safety=True)


def run_batch(commands: List[str], timeout: int = DEFAULT_TIMEOUT, cwd: Optional[str] = None) -> str:
    """批量执行多个命令（跨平台）"""
    if not commands:
        return "[错误] 命令列表为空"
    if IS_WINDOWS:
        converted_commands = [
            re.sub(r"%([A-Za-z_][A-Za-z0-9_]*)%", r"!\1!", command)
            for command in commands
        ]
        combined_command = " & ".join(converted_commands)
        return execute_shell_command(
            f"cmd /V:ON /c {json.dumps(combined_command)}",
            timeout=timeout,
            cwd=cwd,
        )
    sep = " && " if not IS_WINDOWS else " & "
    combined_command = sep.join(commands)
    return execute_shell_command(combined_command, timeout=timeout, cwd=cwd)


def quick_ping(host: str = "8.8.8.8", count: int = 1) -> str:
    """快速网络连通性检测（跨平台）"""
    if IS_WINDOWS:
        cmd = f"ping -n {count} {host}"
    else:
        cmd = f"ping -c {count} {host}"
    return execute_shell_command(cmd, timeout=10)


# ============================================================================
# Python 代码检查
# ============================================================================

def check_python_syntax(file_path: str) -> str:
    """
    检查 Python 文件的语法正确性（使用 AST 解析，更精确）

    Args:
        file_path: Python 文件路径

    Returns:
        检查结果
    """
    if not file_path:
        return "[语法检查] 错误: 文件路径不能为空"

    file_path = file_path.strip()

    try:
        abs_path = _resolve_project_path(file_path)
    except Exception as e:
        return f"[语法检查] 错误: 无效的路径 - {e}"

    if not abs_path.exists():
        return f"[语法检查] 错误: 文件不存在 - {abs_path}"

    if abs_path.suffix.lower() != '.py':
        return f"[语法检查] 错误: 仅支持 .py 文件 - {abs_path}"

    try:
        with open(abs_path, 'r', encoding='utf-8', errors='replace') as f:
            source = f.read()

        ast.parse(source, filename=str(abs_path))
        return "Syntax OK"

    except SyntaxError as e:
        lines = [
            "=" * 60,
            "[语法检查] 发现语法错误",
            "=" * 60,
            f"文件: {abs_path}",
            f"行号: {e.lineno}",
            f"错误: {e.msg if hasattr(e, 'msg') else str(e)}",
            "",
            traceback.format_exception(type(e).__name__, e, e.__traceback__)[-1],
            "=" * 60,
            "建议修复后重新调用 check_python_syntax",
            "=" * 60,
        ]
        return '\n'.join(lines)

    except Exception as e:
        return f"[语法检查] 错误: {str(e)}"


def run_pytest(test_path: str = "tests/", verbose: bool = True, timeout: int = 120) -> str:
    """运行 pytest 测试"""
    v_flag = "-v" if verbose else ""
    return execute_shell_command(
        f"pytest {test_path} {v_flag}",
        timeout=timeout
    )


# ============================================================================
# 文件读取操作
# ============================================================================

def read_file(
    file_path: str,
    encoding: Optional[str] = None,
    max_lines: Optional[int] = None,
    show_line_numbers: bool = True,
    offset: int = 0
) -> str:
    """
    读取本地文件内容

    Args:
        file_path: 文件路径
        encoding: 编码格式，默认自动检测
        max_lines: 最大读取行数，None 表示读取全部
        show_line_numbers: 是否显示行号
        offset: 从第几行开始读取（0-based）

    Returns:
        文件内容
    """
    if not file_path or not isinstance(file_path, str):
        return "[文件读取] 错误: 路径不能为空"

    file_path = file_path.strip()
    if not file_path:
        return "[文件读取] 错误: 路径不能为空"

    try:
        # A bound worktree is authoritative. Private chat files use the
        # same relative path as create_file, with repo reads still available.
        workspace = get_workspace_root_override()
        abs_path = _resolve_project_path(file_path)
        if workspace is not None and not Path(file_path).is_absolute():
            candidate = _resolve_tool_path(file_path, base_dir=workspace)
            if (workspace / ".git").exists() or candidate.is_file():
                abs_path = candidate
    except Exception as e:
        return f"[文件读取] 错误: 无效的路径格式 - {file_path}"

    if not _is_path_allowed(str(abs_path)):
        return "[文件读取] 错误: " + _path_boundary_message(abs_path, operation="读取文件")

    if not _is_path_safe(str(abs_path)):
        return f"[文件读取] 错误: 禁止读取敏感文件 - {abs_path.name}"

    if not abs_path.exists():
        return f"[文件读取] 错误: 文件不存在 - {abs_path}"

    if not abs_path.is_file():
        return f"[文件读取] 错误: 路径不是文件 - {abs_path}"

    try:
        stat = abs_path.stat()
        file_size = stat.st_size

        if file_size > MAX_FILE_SIZE:
            size_mb = file_size / (1024 * 1024)
            max_mb = MAX_FILE_SIZE / (1024 * 1024)
            return f"[文件读取] 错误: 文件过大 ({size_mb:.1f} MB > {max_mb:.0f} MB)"

        if encoding is None:
            encoding = _detect_encoding(abs_path)

        adaptive_max_lines = max_lines
        if adaptive_max_lines is None:
            adaptive_max_lines = None
        elif adaptive_max_lines <= 0:
            adaptive_max_lines = None
        elif file_size > 64 * 1024 and adaptive_max_lines > 80:
            adaptive_max_lines = 80
        elif file_size > 24 * 1024 and adaptive_max_lines > 100:
            adaptive_max_lines = 100

        with open(abs_path, 'r', encoding=encoding, errors='replace') as f:
            skipped_lines = 0
            if offset > 0:
                for _ in range(offset):
                    if not f.readline():
                        break
                    skipped_lines += 1

            if adaptive_max_lines is not None:
                displayed_lines = []
                for _ in range(adaptive_max_lines):
                    line = f.readline()
                    if not line:
                        break
                    displayed_lines.append(line.rstrip())
                content = '\n'.join(displayed_lines)
                f.seek(0)
                total_lines = sum(1 for _ in f)
                truncated = total_lines > (skipped_lines + adaptive_max_lines)
            else:
                content = f.read()
                displayed_lines = content.split('\n') if content else []
                if content.endswith('\n'):
                    displayed_lines.pop()
                total_lines = skipped_lines + len(displayed_lines)
                truncated = False

        if _is_binary_content(content):
            return f"[文件读取] 错误: 二进制文件不支持 - {abs_path}"

        file_size_str = f"{file_size / 1024:.1f} KB" if file_size < 1024 * 1024 else f"{file_size / (1024 * 1024):.1f} MB"
        shown_line_count = len(displayed_lines)
        if shown_line_count:
            start_line = skipped_lines + 1
            end_line = skipped_lines + shown_line_count
        else:
            start_line = 0
            end_line = 0
        remaining_lines = max(total_lines - (skipped_lines + shown_line_count), 0)

        result_lines = [
            f"[文件] {abs_path}",
            f"[编码] {encoding} | [行数] {total_lines}" + (" (已截断)" if truncated else "") + f" | [大小] {file_size_str} | [行数口径] 物理行",
            f"[区间] 第 {start_line}-{end_line} 行 | 已显示 {shown_line_count} 行 | 剩余 {remaining_lines} 行",
        ]

        if truncated and adaptive_max_lines is not None:
            result_lines.extend([
                f"[剩余] 还有 {remaining_lines} 行未显示。",
            ])

        result_lines.extend([
            "",
            "--- Content ---",
        ])

        if show_line_numbers:
            for i, line in enumerate(displayed_lines, skipped_lines + 1):
                result_lines.append(f"第 {i:>5} 行 | {line}")
        else:
            result_lines.append(content)

        result_lines.append("--- End ---")

        if offset <= 0 and not truncated:
            _remember_full_read(abs_path)

        return '\n'.join(result_lines)

    except PermissionError:
        return f"[文件读取] 错误: 权限不足 - {abs_path}"
    except UnicodeDecodeError as e:
        return f"[文件读取] 错误: 编码错误 - {e}"
    except Exception as e:
        return f"[文件读取] 错误: {str(e)}"


# 向后兼容别名
read_local_file = read_file


# ============================================================================
# 目录列表操作
# ============================================================================

def list_directory(
    path: str = ".",
    show_hidden: bool = False,
    recursive: bool = False,
    max_output_chars: int = 8000
) -> str:
    """列出目录内容

    Args:
        path: 目录路径
        show_hidden: 是否显示隐藏文件
        recursive: 是否递归
        max_output_chars: 最大输出字符数，默认8000，防止上下文爆炸

    Returns:
        JSON 格式的目录列表结果
    """
    import json

    if not path or not isinstance(path, str):
        return json.dumps({"status": "error", "code": "INVALID_PATH", "message": "目录路径不能为空"}, ensure_ascii=False)

    path = path.strip()
    if not path:
        path = "."

    try:
        abs_path = _resolve_project_path(path)
    except Exception as e:
        return json.dumps({"status": "error", "code": "INVALID_PATH", "message": f"无效的路径格式 - {path}"}, ensure_ascii=False)

    if not _is_path_allowed(str(abs_path)):
        return json.dumps({"status": "error", "code": "PATH_NOT_ALLOWED", "message": _path_boundary_message(abs_path, operation="列出目录")}, ensure_ascii=False)

    if not abs_path.exists():
        return json.dumps({"status": "error", "code": "PATH_NOT_EXISTS", "message": f"路径不存在 - {abs_path}"}, ensure_ascii=False)

    if not abs_path.is_dir():
        return json.dumps({"status": "error", "code": "NOT_A_DIRECTORY", "message": f"路径不是目录 - {abs_path}"}, ensure_ascii=False)

    try:
        result_data = {
            "status": "success",
            "path": str(abs_path),
            "directories": [],
            "files": [],
            "total": 0
        }
        items = list(abs_path.iterdir())

        dirs = []
        files = []
        for item in items:
            if not show_hidden and item.name.startswith('.'):
                continue
            if item.is_dir():
                dirs.append(item)
            else:
                files.append(item)

        result_data["total"] = len(dirs) + len(files)

        for d in sorted(dirs):
            try:
                mtime = os.path.getmtime(d)
                dt = datetime.fromtimestamp(mtime)
                time_str = dt.strftime("%Y-%m-%d %H:%M")
                result_data["directories"].append({"name": d.name, "mtime": time_str})
            except Exception:
                result_data["directories"].append({"name": d.name})

        for f in sorted(files):
            try:
                stat = f.stat()
                size = stat.st_size
                mtime = os.path.getmtime(f)
                dt = datetime.fromtimestamp(mtime)
                time_str = dt.strftime("%Y-%m-%d %H:%M")
                result_data["files"].append({"name": f.name, "size": size, "mtime": time_str})
            except Exception:
                result_data["files"].append({"name": f.name})

        if recursive and dirs:
            subdirs_data = []
            for d in sorted(dirs):
                sub_result = list_directory(str(d), show_hidden, recursive, max_output_chars)
                try:
                    subdirs_data.append(json.loads(sub_result))
                except (json.JSONDecodeError, TypeError):
                    subdirs_data.append({"name": d.name, "error": "subdirectory_read_failed"})
            result_data["subdirectories"] = subdirs_data

        # 序列化结果
        result_json = json.dumps(result_data, ensure_ascii=False)

        # 如果超过最大输出长度，截断并添加提示
        if len(result_json) > max_output_chars:
            # 保留基本信息，截断文件列表
            truncated_data = {
                "status": "success",
                "path": str(abs_path),
                "directories": result_data["directories"],
                "files": result_data["files"][:10],  # 只保留前10个文件
                "total": result_data["total"],
                "truncated": True,
                "message": f"结果已截断，原有 {result_data['total']} 个项目，仅显示前 10 个文件"
            }
            if "subdirectories" in result_data:
                truncated_data["subdirectories"] = result_data["subdirectories"][:3]
                truncated_data["subdirectories_truncated"] = True
            result_json = json.dumps(truncated_data, ensure_ascii=False)

        return result_json

    except PermissionError:
        return json.dumps({"status": "error", "code": "PERMISSION_DENIED", "message": f"权限不足 - {abs_path}"}, ensure_ascii=False)
    except Exception as e:
        return json.dumps({"status": "error", "code": "UNKNOWN_ERROR", "message": str(e)}, ensure_ascii=False)


# 向后兼容别名
list_dir = list_directory


# ============================================================================
# 文件创建操作
# ============================================================================

def create_file(
    file_path: str,
    content: str,
    use_workspace: bool = True
) -> str:
    """
    创建新文件或覆盖现有文件

    Args:
        file_path: 文件路径
        content: 文件内容
        use_workspace: 是否使用 workspace 目录前缀

    Returns:
        操作结果
    """
    if not _file_tool_policy()["create_enabled"]:
        return "[创建文件] [禁用] 文件创建已在配置中关闭（tools.file.create_enabled=false）。"
    # 获取绝对路径（稳定锚定到 project/workspace，而不是当前 cwd）
    original_is_absolute = os.path.isabs(file_path)
    if use_workspace and not original_is_absolute:
        normalized = file_path
        if not os.path.isabs(normalized) and normalized.startswith("workspace"):
            normalized = normalized[len("workspace"):].lstrip("/\\")
        abs_path = str(_resolve_workspace_path(normalized))
    else:
        abs_path = file_path if original_is_absolute else str(_resolve_project_path(file_path))

    existed_before = os.path.exists(abs_path)

    # 边界校验对相对与绝对输入一视同仁：以往绝对路径直接跳过校验，
    # 于是 write_file_tool 可以覆盖任意系统路径。
    # 这里取代了原先的 PathSandbox 调用：PathSandbox 只认项目根，而本工具的
    # 合法写入目标（实例 workspace / 运行态存储）本就在项目根之外，它此前靠
    # “绝对路径一律放行”才没有拦住正常写入；边界规则现在只有这一个权威来源。
    if not _is_path_allowed(abs_path):
        return "[创建文件] [SECURITY] " + _path_boundary_message(abs_path, operation="创建/覆盖文件")

    if os.path.isfile(abs_path):
        block = _bound_existing_write_block(abs_path)
        if block:
            return f"[创建文件] [ERROR] {block}"

    # 确保目录存在
    parent_dir = os.path.dirname(abs_path)
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)

    try:
        _ledger_pre_write(abs_path)
        with open(abs_path, 'w', encoding='utf-8') as f:
            f.write(content)

        if os.path.exists(abs_path):
            _ledger_post_write(abs_path)
            file_size = os.path.getsize(abs_path)
            line_count = content.count('\n') + 1 if content else 0

            # 发布文件创建事件
            try:
                bus = get_event_bus()
                bus.publish(EventNames.WORKSPACE_FILE_CREATED, {
                    "path": abs_path,
                    "tool_name": "write_file_tool",
                    "size": file_size,
                })
            except Exception:
                pass

            action = "覆盖" if existed_before else "成功"
            _remember_written_file(abs_path)
            return f"[创建文件] [OK] {action}\n文件: {abs_path}\n大小: {file_size} 字节\n行数: {line_count}"
        else:
            return "[创建文件] [FAIL] 创建失败"

    except Exception as e:
        return f"[创建文件] [ERROR] {type(e).__name__}: {str(e)}"


# 向后兼容别名
create_file_tool = create_file


# ============================================================================
# 文件编辑操作
# ============================================================================

def edit_file(
    file_path: str,
    search_string: str,
    replace_string: str,
    create_backup: bool = True
) -> str:
    """
    编辑本地文件，替换指定内容

    Args:
        file_path: 要编辑的文件路径
        search_string: 要替换的原字符串
        replace_string: 替换后的新字符串
        create_backup: 是否创建备份，默认 True

    Returns:
        操作结果
    """
    if not _file_tool_policy()["edit_enabled"]:
        return "[文件编辑] [禁用] 文件编辑已在配置中关闭（tools.file.edit_enabled=false）。"
    if not file_path or not search_string:
        return "[文件编辑] 错误: 文件路径和搜索字符串不能为空"

    try:
        abs_path = Path(file_path).resolve()
    except Exception as e:
        return f"[文件编辑] 错误: 无效的路径 - {e}"

    # 编辑同样受边界约束（此前 edit_file 完全没有包含性检查）。
    if not _is_path_allowed(str(abs_path)):
        return "[文件编辑] [SECURITY] " + _path_boundary_message(abs_path, operation="编辑文件")

    if not abs_path.exists():
        return f"[文件编辑] 错误: 文件不存在 - {abs_path}"

    ext = abs_path.suffix.lower()
    if ext and ext not in EDITABLE_EXTENSIONS:
        return f"[文件编辑] 错误: 不支持的文件类型 - {ext}"

    abs_str = str(abs_path).lower()
    for pattern in FORBIDDEN_PATTERNS:
        if pattern in abs_str:
            return f"[文件编辑] 错误: 禁止编辑敏感文件 - {abs_path}"

    block = _bound_existing_write_block(abs_path)
    if block:
        return f"[文件编辑] 错误: {block}"

    try:
        with open(abs_path, 'r', encoding='utf-8', errors='replace') as f:
            old_content = f.read()
            lines = old_content.split('\n')

        # 多匹配检测
        count = old_content.count(search_string)
        if count == 0:
            return "[文件编辑] 错误: 未找到目标代码"
        if count > 1:
            match_lines = []
            for i, line in enumerate(lines, 1):
                if search_string in line:
                    match_lines.append(f"  - 第 {i} 行: {line.strip()[:60]}")
            return (
                f"[文件编辑] 错误: 找到 {count} 个匹配项，非唯一匹配！\n"
                f"匹配位置:\n" + "\n".join(match_lines) +
                "\n\n【必须】提供更长的上下文（目标行及其前后各 2 行）以确保唯一匹配。"
            )

        if create_backup:
            backup_dir = abs_path.parent / "backups"
            backup_dir.mkdir(exist_ok=True)
            timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
            backup_path = backup_dir / f"{abs_path.stem}_{timestamp}{abs_path.suffix}"
            shutil.copy2(abs_path, backup_path)

        new_content = old_content.replace(search_string, replace_string, 1)

        _ledger_pre_write(str(abs_path))
        with open(abs_path, 'w', encoding='utf-8') as f:
            f.write(new_content)
        _ledger_post_write(str(abs_path))
        _remember_written_file(abs_path)

        result = [
            "=" * 50,
            "[文件编辑] 成功",
            f"文件: {abs_path}",
            f"修改: {count} 处",
            "=" * 50,
            "建议: 立即调用 check_python_syntax 进行语法自检",
            "=" * 50,
        ]
        return '\n'.join(result)

    except PermissionError:
        return "[文件编辑] 错误: 权限不足"
    except Exception as e:
        return f"[文件编辑] 错误: {str(e)}"


# 向后兼容别名
edit_local_file = edit_file


# ============================================================================
# 符号提取（AST）
# ============================================================================

def extract_symbols(file_path: str) -> str:
    """
    提取 Python 文件中的符号大纲（类、函数、全局变量）

    Args:
        file_path: Python 文件路径

    Returns:
        格式化的符号列表
    """
    if not file_path:
        return "[符号提取] 错误: 文件路径不能为空"

    try:
        abs_path = Path(file_path).resolve()
    except Exception as e:
        return f"[符号提取] 错误: 无效的路径 - {e}"

    if not abs_path.exists():
        return f"[符号提取] 错误: 文件不存在 - {abs_path}"

    if abs_path.suffix.lower() != '.py':
        return f"[符号提取] 错误: 仅支持 .py 文件 - {abs_path}"

    try:
        with open(abs_path, 'r', encoding='utf-8', errors='replace') as f:
            source = f.read()

        tree = ast.parse(source, filename=str(abs_path))
        symbols = []

        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                bases = []
                for base in node.bases:
                    if isinstance(base, ast.Name):
                        bases.append(base.id)
                    elif isinstance(base, ast.Attribute):
                        bases.append(ast.unparse(base) if hasattr(ast, 'unparse') else 'object')

                symbols.append({
                    'type': 'CLASS',
                    'name': node.name,
                    'line': node.lineno,
                    'bases': bases if bases else None,
                })

            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.col_offset == 0:
                is_async = isinstance(node, ast.AsyncFunctionDef)
                symbols.append({
                    'type': 'ASYNC_DEF' if is_async else 'DEF',
                    'name': node.name,
                    'line': node.lineno,
                    'args': [arg.arg for arg in node.args.args],
                })

            elif isinstance(node, ast.Assign):
                if node.col_offset == 0:
                    for target in node.targets:
                        if isinstance(target, ast.Name):
                            symbols.append({
                                'type': 'GLOBAL',
                                'name': target.id,
                                'line': node.lineno,
                            })

        if not symbols:
            return f"[符号] {abs_path.name}\n(文件为空或不包含顶层定义)"

        result_lines = [
            f"[符号] {abs_path.name}",
            f"[总计] {len(symbols)} 个符号",
            "",
        ]

        current_type = None
        for sym in symbols:
            if sym['type'] != current_type:
                current_type = sym['type']
                result_lines.append(f"\n[{current_type}]")

            if sym['type'] == 'CLASS':
                bases_str = f" ({', '.join(sym['bases'])})" if sym['bases'] else ""
                result_lines.append(f"  {sym['name']}{bases_str}  @L{sym['line']}")
            elif sym['type'] in ('DEF', 'ASYNC_DEF'):
                args_str = ', '.join(sym['args'][:5])
                if len(sym['args']) > 5:
                    args_str += ', ...'
                result_lines.append(f"  {sym['name']}({args_str})  @L{sym['line']}")
            else:
                result_lines.append(f"  {sym['name']}  @L{sym['line']}")

        return '\n'.join(result_lines)

    except SyntaxError as e:
        return f"[符号提取] 语法错误: 第 {e.lineno} 行 - {e.msg}"
    except Exception as e:
        return f"[符号提取] 错误: {str(e)}"


# 向后兼容别名
list_symbols_in_file = extract_symbols


# ============================================================================
# 项目备份
# ============================================================================

def backup_project(version_note: str = "") -> str:
    """创建项目备份"""
    import zipfile

    project_root = PROJECT_ROOT.resolve()
    backup_dir = resolve_project_data_home(project_root) / "backups" / "project-snapshots"
    backup_dir.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    backup_name = f"backup_{timestamp}.zip"
    backup_path = backup_dir / backup_name

    try:
        with zipfile.ZipFile(backup_path, 'w', zipfile.ZIP_DEFLATED) as zf:
            for pattern in ['*.py', '*.json', '*.toml', '*.md']:
                for f in project_root.glob(pattern):
                    if 'backup' not in str(f) and '__pycache__' not in str(f):
                        arcname = f.relative_to(project_root)
                        zf.write(f, arcname)

            tools_dir = project_root / 'tools'
            if tools_dir.exists():
                for f in tools_dir.glob('*.py'):
                    arcname = f.relative_to(project_root)
                    zf.write(f, arcname)

        size = backup_path.stat().st_size
        size_str = f"{size / 1024:.1f} KB" if size < 1024 * 1024 else f"{size / (1024 * 1024):.1f} MB"

        result = [
            "=" * 50,
            "[备份] [OK] 备份成功",
            f"文件: {backup_path}",
            f"大小: {size_str}",
            f"说明: {version_note or '无'}",
            "=" * 50,
        ]
        return '\n'.join(result)

    except Exception as e:
        return f"[备份] 错误: {str(e)}"


# 向后兼容别名
backup_project_tool = backup_project


# ============================================================================
# 测试文件清理
# ============================================================================

def cleanup_test_files(directory: str = ".", dry_run: bool = False) -> str:
    """
    清理指定目录下的测试相关临时文件

    Args:
        directory: 要扫描的目录，默认为当前目录
        dry_run: 是否仅模拟运行（不实际删除）

    Returns:
        操作结果
    """
    if not directory or not isinstance(directory, str):
        return "[清理测试文件] 错误: 目录路径不能为空"

    try:
        abs_dir = _resolve_project_path(directory)
    except Exception as e:
        return f"[清理测试文件] 错误: 无效的路径 - {e}"

    if not abs_dir.exists():
        return f"[清理测试文件] 错误: 目录不存在 - {abs_dir}"

    if not abs_dir.is_dir():
        return f"[清理测试文件] 错误: 路径不是目录 - {abs_dir}"

    CLEANUP_PATTERNS = [
        '**/test_*.py',
        '**/__pycache__',
        '**/*.pyc',
        '**/*.pyo',
        '**/.pytest_cache',
        '**/*.tmp',
        '**/*.log',
        '**/workspace/backups/*',
    ]

    found_files = []
    protected_files = []

    try:
        for pattern in CLEANUP_PATTERNS:
            for item in abs_dir.glob(pattern):
                is_protected = False
                for protected in FORBIDDEN_DELETE_PATTERNS:
                    if protected.lower() in str(item).lower():
                        is_protected = True
                        break

                if is_protected:
                    protected_files.append(str(item))
                    continue

                if item.name in ['agent.py', 'config.py', 'restarter_manager']:
                    protected_files.append(str(item))
                    continue

                found_files.append(item)

        if not found_files:
            return f"[清理测试文件] 未找到需要清理的文件\n扫描目录: {abs_dir}"

        total_size = sum(f.stat().st_size for f in found_files if f.is_file())

        result = [
            "=" * 50,
            "[清理测试文件] 扫描结果",
            f"扫描目录: {abs_dir}",
            f"找到文件: {len(found_files)} 个",
            f"总大小: {total_size / 1024:.1f} KB",
            "",
            "[可清理文件]",
        ]

        for f in found_files[:20]:
            if f.is_file():
                size = f.stat().st_size
                result.append(f"  {f.relative_to(abs_dir)} ({size} 字节)")
            else:
                result.append(f"  {f.relative_to(abs_dir)}/ (目录)")

        if len(found_files) > 20:
            result.append(f"  ... 还有 {len(found_files) - 20} 个文件")

        if protected_files:
            result.append("")
            result.append("[受保护文件] (跳过)")
            for pf in protected_files[:10]:
                result.append(f"  {pf}")

        result.append("=" * 50)

        if dry_run:
            result.append("[提示] 这是模拟运行，文件未被实际删除")
            result.append("如需删除，请使用 cleanup_test_files 确认删除")
        else:
            deleted_count = 0
            for f in found_files:
                try:
                    if f.is_file():
                        f.unlink()
                    else:
                        shutil.rmtree(f)
                    deleted_count += 1
                except Exception as e:
                    result.append(f"  警告: 删除失败 {f.name} - {e}")

            result.append(f"[完成] 已删除 {deleted_count}/{len(found_files)} 个文件")

        result.append("=" * 50)
        return '\n'.join(result)

    except Exception as e:
        return f"[清理测试文件] 错误: {str(e)}"


# ============================================================================
# Agent 状态与测试
# ============================================================================

def run_test_for(source_path: str, timeout: int = 120) -> str:
    """
    根据源文件路径自动查找对应测试文件并运行 pytest。

    映射规则：<dir>/xxx.py → tests/test_xxx.py（先按源文件所在项目根推导，
    找不到时回落主仓 PROJECT_ROOT/tests，保持旧行为）
    相对 source_path 优先按当前 workspace override（如任务 worktree）解析，
    使任务工作区内的源码能在同一个 worktree 里跑测试。
    修改代码后调用此函数验证。

    Args:
        source_path: 源文件路径（相对或绝对，如 "tools/shell_tools.py"）
        timeout: 超时时间（秒），默认 120

    Returns:
        格式化的测试结果
    """
    if not source_path:
        return "[运行测试] 错误: 源文件路径不能为空"

    source = Path(source_path)
    if not source.is_absolute():
        base = get_workspace_root_override()
        source = (base or PROJECT_ROOT) / source

    if not source.exists():
        return f"[运行测试] 错误: 源文件不存在 - {source}"

    # 推导测试文件路径：tools/xxx.py → tests/test_xxx.py，根取源文件的上两级
    # （worktree 里的 scripts/xxx.py → 该 worktree 的 tests/test_xxx.py）。
    test_name = f"test_{source.stem}{source.suffix}"
    candidate_roots = [source.parent.parent, PROJECT_ROOT]
    test_path = next(
        (root / "tests" / test_name for root in candidate_roots if (root / "tests" / test_name).exists()),
        candidate_roots[0] / "tests" / test_name,
    )

    if not test_path.exists():
        return (
            f"[运行测试] 未找到对应测试文件\n"
            f"  源文件: {source}\n"
            f"  期望测试: {test_path}\n"
            f"  提示: 请先创建测试文件，或手动运行 pytest"
        )

    pytest_cmd = f"python -m pytest {test_path} -v --tb=short"
    return execute_shell_command(pytest_cmd, timeout=timeout)


def self_test() -> str:
    """运行 Agent 核心功能的自我测试"""
    results = []
    all_passed = True

    results.append("=" * 50)
    results.append("[自检] Agent 核心功能测试")
    results.append("=" * 50)

    try:
        from tools import web_tools, memory_tools
        results.append("[OK] 核心模块导入成功")
    except Exception as e:
        results.append(f"[FAIL] 核心模块导入失败: {e}")
        all_passed = False

    try:
        from config import get_config
        cfg = get_config()
        results.append(f"[OK] 配置加载成功 (模型: {cfg.llm.get_profile(role='primary').model})")
    except Exception as e:
        results.append(f"[!] 配置加载失败: {e}")

    try:
        result = check_python_syntax(__file__)
        if "Syntax OK" in result or "语法检查" in result:
            results.append("[OK] 语法检查功能正常")
        else:
            results.append(f"[FAIL] 语法检查异常: {result[:100]}")
    except Exception as e:
        results.append(f"[FAIL] 语法检查失败: {e}")

    try:
        from tools.memory_tools import get_generation_tool, get_current_goal
        gen = get_generation_tool()
        goal = get_current_goal()
        results.append(f"[OK] 记忆系统正常 (G{gen})")
    except Exception as e:
        results.append(f"[FAIL] 记忆系统失败: {e}")
        all_passed = False

    # 检查 core.restarter_manager 模块
    try:
        import core.restarter_manager
        results.append("[OK] core.restarter_manager 存在")
    except ImportError:
        results.append("[FAIL] core.restarter_manager 不存在 (危险!)")
        all_passed = False

    results.append("")

    results.append("=" * 50)
    if all_passed:
        results.append("[自检] [OK] 所有测试通过")
    else:
        results.append("[自检] 部分测试失败，请检查")
    results.append("=" * 50)

    return '\n'.join(results)


def get_agent_status() -> str:
    """获取 Agent 当前状态概览"""
    try:
        from config import get_config
        cfg = get_config()
        model = cfg.llm.get_profile(role="primary").model
        interval = cfg.agent.awake_interval
    except:
        model = "未知"
        interval = 60

    try:
        from tools.memory_tools import get_generation_tool, get_current_goal, get_core_context
        gen = get_generation_tool()
        goal = get_current_goal()
        context = get_core_context()
    except:
        gen = "?"
        goal = "未知"
        context = "无法获取"

    lines = [
        "=" * 50,
        "[状态] Agent 运行状态",
        "=" * 50,
        f"世代: G{gen}",
        f"模型: {model}",
        f"苏醒间隔: {interval}秒",
        f"启动时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"工作目录: {PROJECT_ROOT}",
        "",
        f"当前目标: {goal or '未设置'}",
        "",
        f"核心上下文: {context[:100]}{'...' if len(context) > 100 else ''}",
        "=" * 50,
    ]
    return '\n'.join(lines)


# ============================================================================
# 工具注册函数
# ============================================================================

def get_shell_tools():
    """
    获取所有 Shell 工具的字典映射

    Returns:
        工具名称到函数的映射字典
    """
    return {
        # 命令执行
        'execute_shell_command': execute_shell_command,
        'run_powershell': run_powershell,
        'run_batch': run_batch,
        'quick_ping': quick_ping,
        # Python 检查
        'check_python_syntax': check_python_syntax,
        'run_pytest': run_pytest,
        'run_test_for': run_test_for,
        # 文件操作
        'read_file': read_file,
        'list_directory': list_directory,
        'create_file': create_file,
        'edit_file': edit_file,
        'extract_symbols': extract_symbols,
        # 项目管理
        'backup_project': backup_project,
        'cleanup_test_files': cleanup_test_files,
        # Agent 状态
        'self_test': self_test,
        'get_agent_status': get_agent_status,
    }


# 向后兼容：保留旧函数名
def create_cli_tools():
    """创建 CLI 工具集（向后兼容）"""
    return get_shell_tools()


# ============================================================================
# 更多向后兼容别名（在 __all__ 之前定义）
# ============================================================================

# create_new_file 别名
create_new_file = create_file

# check_syntax 别名
check_syntax = check_python_syntax


# ============================================================================
# 模块初始化
# ============================================================================

# 导出所有主要函数
__all__ = [
    # 命令执行
    'ShellCommandRoute',
    'classify_shell_command',
    'shell_command_dialect_guidance',
    'is_shell_execution_failure',
    'classify_shell_failure_class',
    'shell_failure_cooldown_hit',
    'record_shell_failure',
    'shell_failure_cooldown_message',
    'reset_shell_failure_cooldown',
    'execute_shell_command',
    'execute_cli_command',
    'run_cmd',
    'run_powershell',
    'run_batch',
    'quick_ping',
    # Python 检查
    'check_python_syntax',
    'run_pytest',
    'run_test_for',
    # 文件操作
    'read_file',
    'read_local_file',
    'list_directory',
    'list_dir',
    'create_file',
    'create_file_tool',
    'edit_file',
    'edit_local_file',
    'extract_symbols',
    'list_symbols_in_file',
    # 项目管理
    'backup_project',
    'backup_project_tool',
    'cleanup_test_files',
    # Agent 状态
    'self_test',
    'get_agent_status',
    # 工具注册
    'get_shell_tools',
    'create_cli_tools',
]
