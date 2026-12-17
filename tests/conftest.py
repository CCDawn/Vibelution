#!/usr/bin/env python3
"""
pytest 配置和共享 fixtures

提供测试所需的共享资源：
- 单例重置（防止测试间状态泄漏）
- 隔离工作空间
- 可复用 mock 对象
"""

import pytest
import os
import sys
import ast
import tempfile
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

from core.infrastructure.owned_executor import OwnedThreadPoolExecutor
from functools import lru_cache
from pathlib import Path

# 项目根目录
PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

# Windows: pytest tmp basename 使用完整测试函数名（最长 ~60 字符），叠加
# developer-mode 沙盒/team 知识库等深层目录会超过 260 字符路径上限并抛
# WinError 206。将临时根移到短路径（优先 C:\vtmp，失败时回退系统 temp），
# 必须在 pytest 初始化 basetemp 之前生效（conftest import 时机足够早）。
if os.name == "nt":
    _short_temp_root = r"C:\vtmp"
    try:
        Path(_short_temp_root).mkdir(parents=True, exist_ok=True)
    except OSError:
        _short_temp_root = os.path.join(tempfile.gettempdir(), "vtmp")
    os.environ.setdefault("PYTEST_DEBUG_TEMPROOT", _short_temp_root)

# ============================================================================
# web/dist 自包含占位 — worktree 里 route contract 测试的环境自足
# ============================================================================
# Git worktree 只检出被追踪文件，gitignored 的 web/dist 构建产物只存在于根
# checkout。完整后端启动（create_app + TestClient）在 register_spa_routes 处
# 要求该目录存在，否则所有 route contract 测试以 RuntimeError 假红。会话开始
# 时按生产同一解析逻辑补一个最小占位目录（仅在缺失时），会话结束且无并发
# 会话持有时清理；根 checkout 存在真实构建时完全零操作。


def pytest_sessionstart(session):
    try:
        from tests.helpers.web_dist_placeholder import acquire_web_dist_placeholder

        session._web_dist_placeholder = acquire_web_dist_placeholder(PROJECT_ROOT)
    except Exception:  # noqa: BLE001 - 测试基础设施不得阻断收集
        session._web_dist_placeholder = None
    # Hang diagnosis baseline (see the block comment further down).
    try:
        session._baseline_non_daemon_threads = _alive_non_daemon_thread_count()
    except Exception:  # noqa: BLE001 - diagnostics must never block the session
        session._baseline_non_daemon_threads = None


def pytest_sessionfinish(session, exitstatus):
    placeholder = getattr(session, "_web_dist_placeholder", None)
    if placeholder is not None:
        try:
            from tests.helpers.web_dist_placeholder import release_web_dist_placeholder

            release_web_dist_placeholder(placeholder)
        except Exception:  # noqa: BLE001
            pass
    # Hang diagnosis: report leaked non-daemon threads (see block comment below).
    try:
        baseline = getattr(session, "_baseline_non_daemon_threads", None)
        if baseline is not None:
            current = _alive_non_daemon_thread_count()
            if current > baseline:
                report_path = _write_hang_thread_report(session, baseline, current)
                print(
                    f"[hang-diag] non-daemon threads {baseline} -> {current} at session finish; "
                    f"stacks written to {report_path}"
                )
    except Exception:  # noqa: BLE001 - diagnostics must never affect the exit path
        pass


# ============================================================================
# Hang diagnosis — detect non-daemon thread leaks that keep xdist workers alive
# ============================================================================
# Module-level ThreadPoolExecutors with untimed waits (e.g. condition.wait()
# without a timeout) strand non-daemon threads inside xdist workers; such a
# worker never exits and its join blocks the whole run. Record the live
# non-daemon thread count at session start; when session finish exceeds that
# baseline, dump the full stack of every live thread next to the basetemp for
# post-mortem. Best effort only: every step is wrapped and can never affect
# the normal exit path.


def _alive_non_daemon_thread_count() -> int:
    """Count live non-daemon threads; leaked executor threads show up here."""
    return sum(1 for thread in threading.enumerate() if thread.is_alive() and not thread.daemon)


def _hang_report_basetemp(session) -> Path:
    """Best-effort basetemp resolution for the hang report."""
    config = getattr(session, "config", None)
    try:
        factory = getattr(config, "_tmp_path_factory", None)
        if factory is not None:
            return Path(factory.getbasetemp())
    except Exception:  # noqa: BLE001
        pass
    configured = getattr(getattr(config, "option", None), "basetemp", None)
    if configured:
        return Path(str(configured))
    return Path(os.environ.get("PYTEST_DEBUG_TEMPROOT") or tempfile.gettempdir())


def _write_hang_thread_report(session, baseline: int, current: int) -> Path:
    """Dump the full stack of every live thread under basetemp."""
    frames = dict(sys._current_frames())
    sections = [
        f"hang diagnosis at {time.strftime('%Y-%m-%d %H:%M:%S')} "
        f"(pid {os.getpid()}, sessionfinish)",
        f"non-daemon threads: baseline={baseline} current={current}",
        "",
    ]
    for thread in threading.enumerate():
        if not thread.is_alive():
            continue
        sections.append(f"Thread name={thread.name!r} daemon={thread.daemon} ident={thread.ident}")
        frame = frames.get(thread.ident)
        if frame is None:
            sections.append("    <no current frame>")
        else:
            sections.append("".join(traceback.format_stack(frame)).rstrip("\n"))
        sections.append("")
    report_path = _hang_report_basetemp(session) / (
        f"hang_threads_{time.strftime('%Y%m%d_%H%M%S')}_{os.getpid()}.txt"
    )
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text("\n".join(sections) + "\n", encoding="utf-8")
    return report_path


# Storage bootstrap modules resolve checkout-owned mutable state (runtime
# manager events, legacy .runtime trees) from ambient environment variables.
# Import-time evaluation happens after test fixtures may have monkeypatched
# those variables, so files importing them must ride the runtime-manager
# isolation stack or storage_migration step/readiness events can append into
# the real checkout's `.runtime` tree or the operator projects home.
_RUNTIME_MODULE_PREFIXES = (
    "core.web",
    "core.runtime_manager",
    "core.ui.chat_state",
    "core.infrastructure.storage_migration",
    "vibelution_storage",
)

_SINGLETON_ONLY_MODULE_PREFIXES = (
    "config.settings",
    "core.infrastructure.state",
    "core.infrastructure.agent_session",
    "core.infrastructure.event_bus",
    "core.infrastructure.tool_executor",
    "core.infrastructure.git_memory",
    "core.orchestration.task_planner",
    "core.prompt_manager",
)

_TRANSITIVE_TEST_MODULE_PREFIXES = (
    "tests._support.team_workflow",
    "tests.test_agent_config_workspace_service",
)


def _collect_import_modules(path: Path) -> frozenset[str] | None:
    """Return imported module names from a test file, or None when parsing fails."""
    try:
        source = path.read_text(encoding="utf-8", errors="ignore")
        tree = ast.parse(source, filename=str(path))
    except (OSError, SyntaxError):
        return None

    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                modules.add(node.module)
    return frozenset(modules)


def _module_matches_prefix(module: str, prefixes: tuple[str, ...]) -> bool:
    return any(module == prefix or module.startswith(f"{prefix}.") for prefix in prefixes)


def _modules_need_runtime_manager_isolation(modules: frozenset[str]) -> bool:
    for module in modules:
        if _module_matches_prefix(module, _RUNTIME_MODULE_PREFIXES):
            return True
        if module == "core.web.services" or module.startswith("core.web.services."):
            return True
        if _module_matches_prefix(module, _TRANSITIVE_TEST_MODULE_PREFIXES):
            return True
    return False


def _modules_need_singleton_reset(modules: frozenset[str]) -> bool:
    if _modules_need_runtime_manager_isolation(modules):
        return True
    return any(_module_matches_prefix(module, _SINGLETON_ONLY_MODULE_PREFIXES) for module in modules)


@lru_cache(maxsize=512)
def _test_file_needs_runtime_manager_isolation(path_value: str) -> bool:
    """Return whether a test module needs the expensive web/runtime isolation stack."""
    if not path_value:
        return False
    modules = _collect_import_modules(Path(path_value))
    if modules is None:
        return True
    return _modules_need_runtime_manager_isolation(modules)


@lru_cache(maxsize=512)
def _test_file_needs_singleton_reset(path_value: str) -> bool:
    """Return whether a test module touches singleton-heavy runtime modules."""
    if not path_value:
        return False
    modules = _collect_import_modules(Path(path_value))
    if modules is None:
        return True
    return _modules_need_singleton_reset(modules)


def _reset_agent_directory_caches(agent_directory_service):
    invalidate_repaired = getattr(agent_directory_service, "_invalidate_repaired_state_cache", None)
    if callable(invalidate_repaired):
        invalidate_repaired()
    cache_lock = getattr(agent_directory_service, "_AGENT_API_HYDRATION_CACHE_LOCK", None)
    if cache_lock is not None:
        with cache_lock:
            agent_directory_service._AGENT_API_HYDRATION_CACHE_SIGNATURE = None
            agent_directory_service._AGENT_API_HYDRATION_CACHE = None
    recent_cache = getattr(agent_directory_service, "_JSONL_RECENT_CACHE", None)
    if isinstance(recent_cache, dict):
        recent_cache.clear()
    count_cache = getattr(agent_directory_service, "_JSONL_COUNT_CACHE", None)
    if isinstance(count_cache, dict):
        count_cache.clear()
    # Process-level memo caches added for the session-list read path: drop
    # them together with the per-test PROJECT_ROOT swap so no tmp-root path
    # can leak across tests.
    try:
        from core.web.services.agent_directory import ops_residual

        ops_residual._reset_agent_workspace_event_path_cache_for_tests()
    except Exception:
        pass
    try:
        from core.web.services.session import conversation_index

        conversation_index._reset_agent_directory_stub_hidden_team_member_ids_cache_for_tests()
    except Exception:
        pass
    try:
        from core.web.services import chat_room_service

        chat_room_service.reset_chat_room_reconcile_gate_for_tests()
    except Exception:
        pass


# ============================================================================
# 单例重置 — 最关键的熵增防护机制
# ============================================================================

@pytest.fixture(autouse=True)
def reset_polling_memo_caches():
    """Keep TTL-memoized polling projections from leaking across tests."""
    from core.web.services import (
        agent_plugin_service,
        personal_assistant_service,
        personal_attention_service,
    )

    personal_attention_service._reset_human_attention_cache_for_tests()
    agent_plugin_service._reset_companion_activity_rows_cache_for_tests()
    personal_assistant_service._reset_platform_overview_cache_for_tests()
    yield
    personal_attention_service._reset_human_attention_cache_for_tests()
    agent_plugin_service._reset_companion_activity_rows_cache_for_tests()
    personal_assistant_service._reset_platform_overview_cache_for_tests()


@pytest.fixture(autouse=True)
def pin_assistant_operator_tier_gate_open(monkeypatch):
    """Keep the assistant operator-tier gate open unless a test says otherwise.

    The Launcher action catalog reads the live operator config on every
    assembly. Without a pin, a developer machine's real config.toml would
    leak into catalog-visibility assertions. The existing suite was written
    against the full catalog (the open tier restores exactly that behavior),
    so the suite-wide default pins the tier OPEN at the config-read seam.
    Tests that verify the closed default re-pin the same seam explicitly, or
    call the pure reader with a config dict directly.
    """
    from core.assistant_runtime import action_tiers

    monkeypatch.setattr(action_tiers, "read_operator_config_snapshot",
                        lambda: {"assistant": {"operator_tier_enabled": True}})


@pytest.fixture(autouse=True)
def hermetic_mxc_sandbox(monkeypatch):
    """Default MXC sandbox off + clean cache so tests stay hermetic.

    开发机可能装有真实 ``wxc-exec.exe``；不显式关闭会让任何 Windows 沙箱门
    测试触发真实 probe/verify 子进程。MXC 专项测试用 ``enable_mxc_sandbox``
    或直接删掉该环境变量 + 注入 fake executor 显式打开。
    """
    from core.infrastructure.codex_sandbox import mxc as mxc_backend

    monkeypatch.setenv(mxc_backend.MXC_DISABLE_ENV, "1")
    mxc_backend.reset_verification_cache()
    yield
    mxc_backend.reset_verification_cache()


# Product-injected process env: present only when the suite runs under a live
# workbench instance. They must never decide test behavior.
_PRODUCT_INJECTED_ENV_VARS = (
    "VIBELUTION_PORT",
    "AGENT_WORKBENCH_BACKEND_PORT",
    "VIBELUTION_FRONTEND_PORT",
    "AGENT_WORKBENCH_FRONTEND_PORT",
    "VIBELUTION_LAUNCHER_PORT",
    "AGENT_LAUNCHER_CONTROL_PORT",
    "VIBELUTION_ELECTRON_MAIN_ORCHESTRATES_WINDOWS",
)


@pytest.fixture(autouse=True)
def isolate_workbench_process_env(monkeypatch):
    """Keep the running product's process env out of test semantics.

    The suite is routinely executed by the workbench backend itself (closeout,
    pre-merge gates), so the child pytest inherits the live instance's ports and
    orchestration switches. Those values silently change branch selection inside
    the code under test: ``_electron_main_orchestrates_windows`` flips to True and
    ``configured_backend_port`` overrides the configured port, so assertions
    written against a clean process fail only while the product is running.
    Tests that need a value set it explicitly.
    """
    for name in _PRODUCT_INJECTED_ENV_VARS:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def reset_singletons(request):
    """
    每个测试前后重置所有模块级单例变量，防止测试间状态泄漏。

    覆盖：
    - StateManager (state.py)
    - EventBus (event_bus.py)
    - TaskManager (task_planner.py)
    - ToolExecutor (tool_executor.py)
    - PromptManager (prompt_manager.py)
    """
    path_value = str(getattr(request.node, "path", "") or getattr(request.node, "fspath", "") or "")
    if not _test_file_needs_singleton_reset(path_value):
        yield
        return

    # 保存并重置 state.py 单例
    import core.infrastructure.state as _state_mod
    _orig_state = _state_mod._state_manager
    _state_mod._state_manager = None

    # 保存并重置 config.settings 单例
    import config.settings as _settings_mod
    _orig_settings = _settings_mod._settings
    _orig_config_path = _settings_mod._config_path
    _settings_mod._settings = None
    _settings_mod._config_path = None

    # 保存并重置 agent_session.py 单例
    import core.infrastructure.agent_session as _session_mod
    _orig_session = _session_mod._agent_session
    _session_mod._agent_session = None

    # 保存并重置 event_bus.py 单例
    import core.infrastructure.event_bus as _eb_mod
    _orig_bus = _eb_mod._event_bus
    _eb_mod._event_bus = None

    # 保存并重置 task_planner.py 单例
    try:
        import core.orchestration.task_planner as _tp_mod
        _orig_tp = _tp_mod._task_manager_instance
        _tp_mod._task_manager_instance = None
        _orig_tp_root = _tp_mod._task_manager_root
        _tp_mod._task_manager_root = None
    except ImportError:
        pass

    # 保存并重置 tool_executor.py 单例
    try:
        import core.infrastructure.tool_executor as _te_mod
        _orig_te = _te_mod._tool_executor
        _te_mod._tool_executor = None
    except ImportError:
        pass

    # 保存并重置 prompt_manager.py 单例
    try:
        import core.prompt_manager.prompt_manager as _pm_mod
        _orig_pm = _pm_mod._prompt_manager
        _pm_mod._prompt_manager = None
    except ImportError:
        pass

    # 保存并重置 git_memory.py 单例
    try:
        import core.infrastructure.git_memory as _gm_mod
        _orig_gm = _gm_mod._git_memory_service
        _gm_mod._git_memory_service = None
    except ImportError:
        pass

    yield

    # 测试后恢复原始单例（或保持 None）
    _state_mod._state_manager = _orig_state
    _settings_mod._settings = _orig_settings
    _settings_mod._config_path = _orig_config_path
    _session_mod._agent_session = _orig_session
    _eb_mod._event_bus = _orig_bus
    try:
        _tp_mod._task_manager_instance = _orig_tp
        _tp_mod._task_manager_root = _orig_tp_root
    except (NameError, AttributeError):
        pass
    try:
        _te_mod._tool_executor = _orig_te
    except (NameError, AttributeError):
        pass
    try:
        _pm_mod._prompt_manager = _orig_pm
    except (NameError, AttributeError):
        pass
    try:
        _gm_mod._git_memory_service = _orig_gm
    except (NameError, AttributeError):
        pass


@pytest.fixture(autouse=True)
def isolate_team_workflow_review_llm(monkeypatch):
    """Team-workflow review runners must never resolve a real model in tests.

    ``llm_review_runners`` wires the operator-configured LLM into digest
    drafting and the hypothesis review chain.  Tests must stay on the
    deterministic DEV fixtures even when the host machine carries real
    provider credentials, so resolution is pinned to ``None``; tests that
    exercise the real path inject their own fake ``llm`` mapping.
    """
    try:
        from core.web.services.team_workflow import llm_review_runners
    except Exception:
        return

    monkeypatch.setattr(llm_review_runners, "resolve_review_llm", lambda: None)


@pytest.fixture(autouse=True)
def isolate_candidate_doi_enrichment_network(monkeypatch):
    """Candidate DOI enrichment must never hit OpenAlex from unrelated tests.

    ``doi_enrichment`` reverse-looks-up missing candidate DOIs against the
    real OpenAlex endpoint from finding writebacks and extraction context
    reads.  Unrelated source-collection tests would otherwise issue real
    network calls (one per DOI-less lead), so the single transport seam is
    pinned to a negative result and the process cache is cleared per test;
    tests that exercise the lookup monkeypatch their own fake transport.
    """
    try:
        from core.web.services.team_workflow.source_collection import doi_enrichment
    except Exception:  # noqa: BLE001 - test isolation must never fail collection
        return

    monkeypatch.setattr(
        doi_enrichment,
        "_openalex_transport_fetch",
        lambda url: None,
    )
    monkeypatch.setattr(doi_enrichment, "_ENRICHMENT_CACHE", {})


@pytest.fixture(autouse=True)
def isolate_review_wave_stagger(monkeypatch):
    """Review wave stagger must never add sleeps to unrelated tests.

    The wave dispatcher (``llm_review_runners._begin_review_wave_call``)
    delays calls 2..N of one concurrent review wave so the first call warms
    the shared prompt-cache prefix.  Production default is 15s per step;
    tests that do not assert the stagger must stay instantaneous, so the
    feature is pinned off here and re-enabled (with tiny durations) inside
    the stagger tests via ``monkeypatch.setenv``.
    """
    monkeypatch.setenv("VIBELUTION_REVIEW_WAVE_STAGGER_SECONDS", "0")
    try:
        from core.web.services.team_workflow import llm_review_runners

        llm_review_runners.reset_review_wave_stagger_for_tests()
    except Exception:  # noqa: BLE001 - test isolation must never fail collection
        pass
    yield
    try:
        from core.web.services.team_workflow import llm_review_runners

        llm_review_runners.reset_review_wave_stagger_for_tests()
    except Exception:  # noqa: BLE001
        pass


@pytest.fixture(autouse=True)
def isolate_team_workflow_literature_contrast(monkeypatch):
    """Hypothesis review must never hit real literature providers in tests.

    The executor's pre-review literature contrast retrieval is a real HTTP
    side effect (shared rate-limited arXiv/OpenAlex transport).  Tests pin it
    to a ``None`` stub — the executor treats that as "no contrast available"
    and keeps byte-identical candidate shapes.  Tests that exercise the
    contrast path inject their own fake retriever via ``monkeypatch``.
    """
    try:
        from core.web.services.team_workflow import literature_contrast
    except Exception:
        return

    monkeypatch.setattr(
        literature_contrast, "retrieve_literature_contrast", lambda *a, **k: None
    )


@pytest.fixture(autouse=True)
def isolate_source_collection_dashscope_key(monkeypatch):
    """Source collection must never reach DashScope with operator credentials.

    The run-level qwen_web_search deep-search supplement activates whenever
    ``DASHSCOPE_API_KEY`` is present, so a developer/CI machine carrying the
    real key would otherwise fire a live billed Responses API call from any
    test that executes a source-collection search.  The key is removed for
    every test (fail-open skip path); tests that exercise the deep search
    inject their own fake key and stubbed transport via ``monkeypatch``.
    """
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)


@pytest.fixture(autouse=True)
def isolate_closeout_post_merge_prebuild(monkeypatch):
    """Closeout must never spawn a real desktop-shell prebuild helper in tests.

    The post-merge hook fires on every successful closeout; without this pin a
    test that reaches ``merged_clean`` would schedule a detached staging build
    against the developer's real checkout.  Tests that exercise the hook inject
    a fake ``schedule_desktop_shell_prebuild`` and remove the pin via
    ``monkeypatch.delenv``.
    """
    monkeypatch.setenv("VIBELUTION_CLOSEOUT_DISABLE_POST_MERGE_PREBUILD", "1")


@pytest.fixture(autouse=True)
def isolate_runtime_manager_evolution_store(tmp_path, monkeypatch, request, reset_singletons):
    """Keep manager-owned evolution snapshots out of the real .runtime tree."""
    path_value = str(getattr(request.node, "path", "") or getattr(request.node, "fspath", "") or "")
    # Every data-root resolution funnels through `vibelution_storage`, whose
    # identity branch reads VIBELUTION_DATA_HOME before any module-level
    # PROJECT_ROOT patch can help, so pin it for ALL tests (not just the
    # runtime-manager isolation set).  This is what keeps tests that never
    # opt into `_use_tmp_project_root` from writing the live operator
    # instance's workspace.  A test that deliberately needs the real data
    # home must opt out with an explicit `monkeypatch.delenv` and say why.
    monkeypatch.setenv("VIBELUTION_DATA_HOME", str(tmp_path))
    if not _test_file_needs_runtime_manager_isolation(path_value):
        yield
        return

    from core.runtime_manager import evolution_store
    from core.runtime_manager import work_run_store
    from core.runtime_manager import scene_logging as scene_logging_module
    from core.infrastructure import developer_sandbox
    from core.infrastructure import storage_migration as storage_migration_module
    from core.web.services import runtime_scene_service
    from core.web.services import agent_directory_service
    from core.web.services import agent_mode_binding_service
    from core.web.services import prompt_template_service
    from core.web.services import supervised_agent_service
    from core.web.services import team_service
    from core.web.services import chat_room_service
    from core.web.services.team_workflow.research_runtime.formal_read_runtime import (
        reset_formal_read_runtime_for_tests,
    )
    from core.web.services.team_workflow.research_runtime.formal_write_runtime import (
        reset_formal_write_runtime_for_tests,
    )
    try:
        from core.web.services import session_service
    except Exception:
        session_service = None

    reset_formal_read_runtime_for_tests()
    reset_formal_write_runtime_for_tests()

    runtime_manager_dir = tmp_path / ".runtime" / "runtime-manager"
    evolution_dir = runtime_manager_dir / "evolution"
    self_runs_dir = evolution_dir / "self" / "runs"
    supervised_runs_dir = evolution_dir / "supervised" / "runs"
    work_runs_dir = runtime_manager_dir / "work_runs"
    launcher_state_path = tmp_path / ".runtime" / "launcher" / "state.json"

    monkeypatch.setattr(developer_sandbox, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(developer_sandbox, "resolve_workspace_home", lambda *args, **kwargs: tmp_path / "workspace")
    monkeypatch.setattr(evolution_store, "EVOLUTION_DIR", evolution_dir)
    monkeypatch.setattr(evolution_store, "SELF_RUNS_DIR", self_runs_dir)
    monkeypatch.setattr(evolution_store, "SUPERVISED_RUNS_DIR", supervised_runs_dir)
    monkeypatch.setattr(evolution_store, "SELF_INDEX_PATH", evolution_dir / "self" / "index.json")
    monkeypatch.setattr(evolution_store, "SUPERVISED_INDEX_PATH", evolution_dir / "supervised" / "index.json")
    monkeypatch.setattr(evolution_store, "_WORK_RUN_STORE", work_run_store.WorkRunStore(root=evolution_dir))
    monkeypatch.setattr(work_run_store, "WORK_RUNS_DIR", work_runs_dir)
    monkeypatch.setattr(runtime_scene_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(runtime_scene_service, "LAUNCHER_STATE_PATH", launcher_state_path)
    # Runtime-manager file events must never reach the real checkout or the
    # operator projects home: `EVENTS_PATH` is a module constant evaluated at
    # (possibly lazy, environment-sensitive) import time, so pin it to tmp_path
    # together with its directory bootstrap.
    runtime_manager_events_path = runtime_manager_dir / "events.jsonl"
    monkeypatch.setattr(scene_logging_module, "EVENTS_PATH", runtime_manager_events_path)
    monkeypatch.setattr(
        scene_logging_module,
        "ensure_runtime_manager_dirs",
        lambda: runtime_manager_events_path.parent.mkdir(parents=True, exist_ok=True),
    )
    # The readiness-blocked flood suppressor keeps per-signature timestamps in
    # module state; without a reset an earlier test's signature silently drops
    # later tests' readiness_blocked events within the 300s window.
    storage_migration_module._readiness_blocked_log_state.clear()
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    _reset_agent_directory_caches(agent_directory_service)
    monkeypatch.setattr(agent_mode_binding_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(prompt_template_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(supervised_agent_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(team_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(chat_room_service, "PROJECT_ROOT", tmp_path)
    previous_chat_room_executor = chat_room_service._CHAT_ROOM_EXECUTOR
    # OwnedThreadPoolExecutor (like production) so a second app lifespan in the
    # same test can reopen the pool after the first lifespan shut it down; a
    # plain ThreadPoolExecutor cannot prove retirement and fails reopen.
    isolated_chat_room_executor = OwnedThreadPoolExecutor(
        max_workers=1, thread_name_prefix="pytest-chat-room"
    )
    monkeypatch.setattr(chat_room_service, "_CHAT_ROOM_EXECUTOR", isolated_chat_room_executor)
    with chat_room_service._CHAT_ROOM_ROUND_CONTROLS_LOCK:
        chat_room_service._CHAT_ROOM_ROUND_CONTROLS.clear()
    with chat_room_service._CHAT_ROOM_STREAM_SUBSCRIBERS_LOCK:
        chat_room_service._CHAT_ROOM_STREAM_SUBSCRIBERS.clear()
    if session_service is not None:
        previous_executor = session_service._SESSION_EXECUTOR
        isolated_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pytest-web-chat-turn")
        previous_projection_executor = session_service._SESSION_CYCLE_PROJECTION_EXECUTOR
        isolated_projection_executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="pytest-web-chat-cycle-projection",
        )
        monkeypatch.setattr(session_service, "_SESSION_EXECUTOR", isolated_executor)
        monkeypatch.setattr(
            session_service,
            "_SESSION_CYCLE_PROJECTION_EXECUTOR",
            isolated_projection_executor,
        )
        monkeypatch.setattr(session_service, "_WORK_RUN_STORE", work_run_store.WorkRunStore(root=work_runs_dir))
        monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
        with session_service._RUNNING_SESSIONS_LOCK:
            session_service._RUNNING_SESSION_IDS.clear()
            session_service._SESSION_ACTIVE_TURN_IDS.clear()
            session_service._SESSION_ACTIVE_TURN_LEASES.clear()
        if hasattr(session_service, "_SESSION_TURN_SCHEDULER"):
            session_service._SESSION_TURN_SCHEDULER.clear()
        else:
            with session_service._SESSION_AGENT_SCHEDULER_LOCK:
                session_service._SESSION_AGENT_ACTIVE_TURN_IDS.clear()
                session_service._SESSION_AGENT_QUEUES.clear()
        with session_service._SESSION_TURN_CONTROLS_LOCK:
            session_service._SESSION_TURN_CONTROLS.clear()

        def finish_background_work():
            # Restore storage roots only after their producers and async reads
            # finish. Modules may drain early; executor shutdown is idempotent.
            isolated_chat_room_executor.shutdown(wait=True, cancel_futures=True)
            isolated_executor.shutdown(wait=True, cancel_futures=True)
            isolated_projection_executor.shutdown(wait=True, cancel_futures=True)
            from tests.helpers.session_background_reads import settle_session_background_reads

            settle_session_background_reads()
            session_service._invalidate_session_list_cache()

        try:
            yield finish_background_work
        finally:
            with chat_room_service._CHAT_ROOM_ROUND_CONTROLS_LOCK:
                chat_room_service._CHAT_ROOM_ROUND_CONTROLS.clear()
            with chat_room_service._CHAT_ROOM_STREAM_SUBSCRIBERS_LOCK:
                chat_room_service._CHAT_ROOM_STREAM_SUBSCRIBERS.clear()
            try:
                finish_background_work()
            finally:
                monkeypatch.setattr(chat_room_service, "_CHAT_ROOM_EXECUTOR", previous_chat_room_executor)
                try:
                    isolated_executor.shutdown(wait=True, cancel_futures=True)
                finally:
                    try:
                        isolated_projection_executor.shutdown(wait=True, cancel_futures=True)
                    finally:
                        monkeypatch.setattr(session_service, "_SESSION_EXECUTOR", previous_executor)
                        monkeypatch.setattr(
                            session_service,
                            "_SESSION_CYCLE_PROJECTION_EXECUTOR",
                            previous_projection_executor,
                        )
            with session_service._RUNNING_SESSIONS_LOCK:
                session_service._RUNNING_SESSION_IDS.clear()
                session_service._SESSION_ACTIVE_TURN_IDS.clear()
                session_service._SESSION_ACTIVE_TURN_LEASES.clear()
            if hasattr(session_service, "_SESSION_TURN_SCHEDULER"):
                session_service._SESSION_TURN_SCHEDULER.clear()
            else:
                with session_service._SESSION_AGENT_SCHEDULER_LOCK:
                    session_service._SESSION_AGENT_ACTIVE_TURN_IDS.clear()
                    session_service._SESSION_AGENT_QUEUES.clear()
            with session_service._SESSION_TURN_CONTROLS_LOCK:
                session_service._SESSION_TURN_CONTROLS.clear()
            reset_formal_read_runtime_for_tests()
            reset_formal_write_runtime_for_tests()
            _reset_agent_directory_caches(agent_directory_service)
    else:
        try:
            yield
        finally:
            with chat_room_service._CHAT_ROOM_ROUND_CONTROLS_LOCK:
                chat_room_service._CHAT_ROOM_ROUND_CONTROLS.clear()
            with chat_room_service._CHAT_ROOM_STREAM_SUBSCRIBERS_LOCK:
                chat_room_service._CHAT_ROOM_STREAM_SUBSCRIBERS.clear()
            reset_formal_read_runtime_for_tests()
            reset_formal_write_runtime_for_tests()
            isolated_chat_room_executor.shutdown(wait=True, cancel_futures=True)
            monkeypatch.setattr(chat_room_service, "_CHAT_ROOM_EXECUTOR", previous_chat_room_executor)
            _reset_agent_directory_caches(agent_directory_service)


@pytest.fixture(autouse=True)
def isolate_runtime_manager_state_paths(tmp_path, monkeypatch, request):
    """Keep runtime-manager state/pid writes inside the test temp dir.

    ``daemon.load_runtime_snapshot()`` persists a reconciled snapshot through
    ``state_store.save_state`` whenever the reconciliation materializes
    (manager pid, daemonRunning, workbench phase/message ...).  Without pinning
    the module globals, any test that stubs ``load_state`` with a synthetic
    payload writes that payload over the operator's live
    ``runtime-manager/state.json``; Electron main-line retire handles are read
    from launcher state, but the runtime-manager state is still the projection
    the status CLI and UI trust."""
    path_value = str(getattr(request.node, "path", "") or getattr(request.node, "fspath", "") or "")
    if not _test_file_needs_runtime_manager_isolation(path_value):
        yield
        return

    from core.runtime_manager import state_store

    runtime_manager_dir = tmp_path / ".runtime" / "runtime-manager"
    runtime_manager_dir.mkdir(parents=True, exist_ok=True)
    state_path = runtime_manager_dir / "state.json"
    pid_path = runtime_manager_dir / "daemon.pid"
    identity_path = runtime_manager_dir / "daemon.identity.json"
    monkeypatch.setattr(state_store, "STATE_PATH", state_path)
    monkeypatch.setattr(state_store, "PID_PATH", pid_path)
    monkeypatch.setattr(state_store, "DAEMON_IDENTITY_PATH", identity_path)
    monkeypatch.setattr(
        state_store,
        "ensure_runtime_manager_dirs",
        lambda: runtime_manager_dir.mkdir(parents=True, exist_ok=True),
    )

    try:
        from core.runtime_manager import daemon as runtime_daemon
    except Exception:  # noqa: BLE001 - isolation must never fail collection
        runtime_daemon = None
    if runtime_daemon is not None:
        for name, value in (
            ("STATE_PATH", state_path),
            ("PID_PATH", pid_path),
            ("DAEMON_IDENTITY_PATH", identity_path),
        ):
            if hasattr(runtime_daemon, name):
                monkeypatch.setattr(runtime_daemon, name, value)
    yield


# ============================================================================
# 隔离工作空间
# ============================================================================

@pytest.fixture
def isolated_workspace(tmp_path):
    """
    提供隔离的 workspace 目录结构，确保测试不触碰真实 workspace/。

    目录结构：
        tmp_path/
        └── workspace/
            ├── memory/
            │   └── archives/
            └── prompts/
    """
    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "memory").mkdir()
    (ws / "memory" / "archives").mkdir()
    (ws / "prompts").mkdir()
    return ws


# ============================================================================
# 可复用 Mock 对象
# ============================================================================

@pytest.fixture
def mock_llm_response():
    """返回可自定义的 mock LLM 响应。"""
    from unittest.mock import MagicMock
    resp = MagicMock()
    resp.content = "This is a test response."
    resp.tool_calls = []
    resp.usage_metadata = {"input_tokens": 100, "output_tokens": 50}
    return resp


@pytest.fixture
def project_root():
    """返回项目根目录（Path 对象）。"""
    return PROJECT_ROOT


# ============================================================================
# 自动标记 — 根据文件路径自动应用 pytest markers
# ============================================================================

def pytest_collection_modifyitems(items):
    """
    根据测试文件路径自动应用 markers，无需在每个文件手动加装饰器。

    标记规则：
    - tests/test_xxx.py (tools/)  → tools
    - tests/test_xxx.py (core/infrastructure/) → infrastructure
    - tests/test_xxx.py (core/orchestration/)  → orchestration
    - tests/test_xxx.py (config/)  → config
    - 非 Windows 平台：带 windows 标记的用例自动加 skip（保持收集可见，
      不产生 Linux 假红，也不丢 Windows 上的覆盖）。

    """
    from pathlib import Path

    source_cache: dict[Path, str] = {}

    for item in items:
        fspath = Path(str(item.fspath))
        rel = fspath.relative_to(PROJECT_ROOT).as_posix()
        item_path = str(item.fspath)

        # Source-based markers (inferred from test file name)
        stem = fspath.stem  # e.g., "test_shell_tools" → "shell_tools"

        # Heuristic: check what the test file imports to determine layer
        source = source_cache.get(fspath)
        if source is None:
            source = fspath.read_text(encoding="utf-8")[:2000]
            source_cache[fspath] = source
        if "core.infrastructure" in source or "core/infrastructure" in source:
            item.add_marker(pytest.mark.infrastructure)
        elif "core.orchestration" in source or "core/orchestration" in source:
            item.add_marker(pytest.mark.orchestration)
        elif "config" in stem and "tools" not in stem:
            item.add_marker(pytest.mark.config)
        elif "tools." in source or "from tools" in source or "import tools" in source:
            item.add_marker(pytest.mark.tools)

        if os.name != "nt" and item.get_closest_marker("windows") is not None:
            item.add_marker(pytest.mark.skip(reason="requires Windows"))
