"""Launcher native runtime contracts run in fresh, isolated processes."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
TEST_MODEL_CONFIG = '''
[llm]
schema_version = 2
[llm.providers.local]
# Providers default to disabled since 9943e0471; the synthetic fixture models
# an operator who opted in, so its models stay settable through the bridge.
enabled = true
label = "Isolated test provider"
service_class = "local_runtime"
vendor = "custom"
driver = "openai"
base_url = "http://127.0.0.1:9/v1"
auth_kind = "none"
credential_ref = "none"
requires_credential = false
[llm.providers.local.protocols]
default = "chat_completions"
allowed = ["chat_completions"]
[llm.providers.local.models.test]
upstream_id = "test"
label = "Test"
enabled = true
context_window = 8192
[llm.profiles.primary]
model_ref = "local/test"
'''


@pytest.fixture(autouse=True)
def _private_operator_config(tmp_path, monkeypatch, reset_singletons):
    # In-process native admission tests also load model settings. DATA_HOME
    # alone does not isolate the config loader's persisted schema upgrades.
    config_path = tmp_path / "operator" / "config.toml"
    config_path.parent.mkdir()
    config_path.write_text(TEST_MODEL_CONFIG, encoding="utf-8")
    monkeypatch.setenv("VIBELUTION_CONFIG_PATH", str(config_path))
    monkeypatch.setenv("VIBELUTION_CONFIG_HOME", str(config_path.parent))
    from config import settings

    monkeypatch.setattr(settings, "_settings", None)
    monkeypatch.setattr(settings, "_config_path", str(config_path))


def _run(tmp_path: Path, code: str, *, role: str = "launcher_assistant", root: str | None = None, config_text: str = ""):
    native_root = tmp_path / "native"
    native_root.mkdir(exist_ok=True)
    config = tmp_path / "config.toml"
    # The synthetic operator config mirrors the suite-wide conftest pin: the
    # historical suites exercise the full catalog, so child processes also run
    # with the operator tier open. A test that pins the closed tier passes its
    # own config_text containing the [assistant] section.
    child_config_text = config_text
    if "[assistant]" not in child_config_text:
        child_config_text += "\n[assistant]\noperator_tier_enabled = true\n"
    config.write_text(child_config_text, encoding="utf-8")
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith("VIBELUTION_") and "API_KEY" not in key.upper()
           and key.upper() != "OPENAI_ADMIN_KEY"}
    private_user = tmp_path / "user"
    private_local = private_user / "AppData" / "Local"
    private_roaming = private_user / "AppData" / "Roaming"
    private_temp = tmp_path / "tmp"
    for directory in (private_local, private_roaming, private_temp):
        directory.mkdir(parents=True, exist_ok=True)
    env.update({
        "VIBELUTION_PROCESS_ROLE": role,
        "VIBELUTION_ASSISTANT_NATIVE_ROOT": str(native_root) if root is None else root,
        "VIBELUTION_DATA_HOME": str(native_root / "data"),
        "VIBELUTION_CONFIG_PATH": str(config),
        "VIBELUTION_PROJECTS_HOME": str(tmp_path / "projects"),
        "USERPROFILE": str(private_user),
        "HOME": str(private_user),
        "LOCALAPPDATA": str(private_local),
        "APPDATA": str(private_roaming),
        "TEMP": str(private_temp), "TMP": str(private_temp), "TMPDIR": str(private_temp),
        # The OpenAI SDK requires a nonempty key even for this loopback mock.
        # Never inherit an operator credential into the synthetic provider.
        "OPENAI_API_KEY": "isolated-loopback-test-key",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONIOENCODING": "utf-8",
        "ASSISTANT_TEST_WRITE_ROOT": str(tmp_path),
    })
    audit = """
import os, sys
from pathlib import Path
_write_root = Path(os.environ['ASSISTANT_TEST_WRITE_ROOT']).resolve()
def _audit(event, args):
    if event == 'open':
        path, mode, flags = args
        if isinstance(path, int) or not (flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)):
            return
        paths = [path]
    elif event in ('os.mkdir', 'os.remove', 'os.rmdir'):
        paths = [args[0]]
    elif event in ('os.rename', 'os.replace'):
        paths = list(args[:2])
    else:
        return
    for path in paths:
        # Python/platform subprocess probing opens the standard discard device.
        # It is not a persisted file; every other outside write stays forbidden.
        if event == 'open' and os.path.normcase(os.fsdecode(path)) == os.path.normcase(os.devnull):
            continue
        raw = os.fsdecode(path)
        # Native knowledge storage uses extended drive paths on Windows.
        # Resolve both spellings against the same isolated write root.
        if os.name == 'nt' and Path(raw).as_posix().startswith('//?/') and raw[5:6] == ':':
            raw = raw[4:]
        resolved = Path(raw).resolve()
        if (resolved.name == 'active.json' and resolved.is_relative_to(_write_root / 'projects')
                and event == 'open'):
            import traceback
            traceback.print_stack(limit=14)
        if not resolved.is_relative_to(_write_root):
            raise AssertionError('native runtime wrote outside isolated home: ' + str(resolved))
sys.addaudithook(_audit)
"""
    result = subprocess.run(
        [sys.executable, "-c", audit + textwrap.dedent(code)], cwd=REPO, env=env,
        capture_output=True, text=True, encoding="utf-8", timeout=90, check=False,
    )
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-6000:]


@pytest.mark.parametrize("role", ["", "workbench"])
def test_native_root_requires_explicit_process_role(tmp_path, role):
    _run(tmp_path, """
        from pathlib import Path
        from core.infrastructure.native_runtime import resolve_native_project_root, is_launcher_assistant_process
        default = Path.cwd()
        assert resolve_native_project_root(default) == default
        assert not is_launcher_assistant_process()
        from core.web.services import session_service, agent_directory_service
        from core.launcher import desktop_shell
        from core.runtime_manager.work_run_store import WorkRunStore
        from core.runtime_manager import constants
        from importlib import import_module
        from vibelution_storage import resolve_active_project_storage_paths
        assert session_service.PROJECT_ROOT == default
        assert agent_directory_service.PROJECT_ROOT == default
        assert desktop_shell.PROJECT_ROOT == default
        assert session_service._WORK_RUN_STORE.root == WorkRunStore().root
        assert constants.PROJECT_ROOT == default
        assert constants.PROJECT_STORAGE == resolve_active_project_storage_paths(default)
        logger_module = import_module('core.logging.logger')
        assert logger_module._PROJECT_ROOT == default
        assert Path(logger_module.LOG_ROOT) == constants.PROJECT_STORAGE.logs
        from core.web.services import runtime_scene_service, team_service, team_knowledge_service, virtual_human_life_service, tool_registry_service, personal_affairs_service
        for owner in (runtime_scene_service, team_service, team_knowledge_service, virtual_human_life_service, tool_registry_service, personal_affairs_service):
            assert owner.PROJECT_ROOT == default
        assert personal_affairs_service.get_personal_affairs_service().store.plugin_root('ordinary-agent') == default / 'agents' / 'ordinary-agent' / 'plugins' / 'personal-affairs'
        assert tool_registry_service.SOURCE_ROOT == default
        from core.assistant_runtime import native
        try:
            native.bootstrap(default)
        except RuntimeError:
            pass
        else:
            raise AssertionError('ordinary process provisioned a Launcher assistant')
    """, role=role)


@pytest.mark.parametrize("root", ["", "relative/native"])
def test_assistant_role_rejects_missing_or_relative_root(tmp_path, root):
    _run(tmp_path, """
        try:
            import core.infrastructure.native_runtime
        except ValueError:
            pass
        else:
            raise AssertionError("invalid assistant root accepted")
    """, root=root)


def test_native_process_root_is_frozen_before_service_import(tmp_path):
    _run(tmp_path, """
        import os
        from pathlib import Path
        from core.infrastructure.native_runtime import resolve_native_project_root, is_launcher_assistant_process
        expected = Path(os.environ['VIBELUTION_ASSISTANT_NATIVE_ROOT']).resolve()
        os.environ['VIBELUTION_ASSISTANT_NATIVE_ROOT'] = str(expected / 'changed')
        os.environ['VIBELUTION_PROCESS_ROLE'] = 'workbench'
        from core.web.services import session_service, agent_directory_service
        from core.launcher import desktop_shell
        assert resolve_native_project_root(Path.cwd()) == expected
        assert is_launcher_assistant_process()
        assert session_service.PROJECT_ROOT == expected
        assert agent_directory_service.PROJECT_ROOT == expected
        assert desktop_shell.PROJECT_ROOT == expected
    """)


def test_native_role_preserves_explicit_target_runtime_descriptor(tmp_path):
    _run(tmp_path, """
        import json, os
        from pathlib import Path
        from core.infrastructure.native_runtime import assistant_native_root
        from core.runtime_manager import constants
        from core.external_agent.backend_client import ManagedAgentBackendClient
        from vibelution_storage import resolve_project_runtime_home
        root = assistant_native_root()
        target = root.parent / 'registered-target'
        identity = target / '.vibelution' / 'project.json'
        identity.parent.mkdir(parents=True)
        identity.write_text(json.dumps({'schemaVersion': 1, 'projectId': 'assistant-target-test'}))
        runtime = resolve_project_runtime_home(target)
        assert runtime != constants.RUNTIME_ROOT
        assert not runtime.is_relative_to(root)
        descriptor = runtime / 'launcher' / 'state.json'
        descriptor.parent.mkdir(parents=True)
        descriptor.write_text(json.dumps({'url': 'http://127.0.0.1:12345', 'runtimeProjectRoot': str(target)}))
        client = ManagedAgentBackendClient(target, state_path=root / 'test-client.json')
        assert client._runtime_descriptor()['baseUrl'] == 'http://127.0.0.1:12345'
        assert constants.RUNTIME_ROOT == root / '.runtime'
    """)


@pytest.mark.parametrize("developer_mode", [False, True])
def test_native_bootstrap_uses_real_directory_and_keeps_custom_policy(tmp_path, developer_mode):
    _run(tmp_path, """
        import os
        from pathlib import Path
        from core.assistant_runtime import native
        from core.web.services import session_service, agent_directory_service as directory
        from core.web.services.personal_assistant_service import DEV_TOOLS
        from core.web.services.session import directory_runtime
        from core.authorization.tool_authorization_service import resolve_enforced_authorization
        from core.infrastructure.tool_executor import get_tool_executor
        executor = get_tool_executor()
        assert executor._resolve_timeout('personal_assistant_manage_tool', {}) == 30
        assert executor._resolve_timeout('personal_assistant_action_tool', {}) == 30
        root = Path(os.environ['VIBELUTION_ASSISTANT_NATIVE_ROOT'])
        legacy_tools = ['personal_assistant_action_tool', 'personal_assistant_manage_tool',
            'personal_affairs_tool', 'append_personal_memory_tool', 'supersede_personal_memory_tool',
            'search_agent_private_memory_tool', 'compress_context_tool']
        expected_tools = [*legacy_tools, 'personal_assistant_computer_observe_tool',
            'personal_assistant_computer_action_tool', *DEV_TOOLS,
            'personal_assistant_dev_toolbox_tool', 'unified_memory_search_tool',
            'read_knowledge_item_tool', 'write_agent_private_knowledge_tool']
        original_create = directory.create_agent_instance
        def checked_create(**kwargs):
            assert kwargs['initial_tool_policy']['allowedTools'] == expected_tools
            assert kwargs['initial_tool_policy']['preferredTools'] == expected_tools
            return original_create(**kwargs)
        directory.create_agent_instance = checked_create
        try:
            first = native.bootstrap(root)['assistant']
            assert executor._resolve_timeout('personal_assistant_manage_tool', {}) == 130
            assert executor._resolve_timeout('personal_assistant_action_tool', {}) == 90
            assert executor._resolve_timeout('exec_command', {}) == 60
            assert directory_runtime.is_directory_store_open()
            assert directory_runtime.directory_store_project_root() == root
            assert directory_runtime.conversation_store_path(root).exists()
            assert not (root / '.vibelution' / 'project.json').exists()
            assert not (root / '.git').exists()
            assert directory.registry_path().is_relative_to(root.parent)
            assert directory_runtime.conversation_store_path(root).is_relative_to(root.parent)
            assert session_service._WORK_RUN_STORE.root.is_relative_to(root)
            other_project_files = [str(path.relative_to(root.parent)) for path in (root.parent / 'projects').rglob('*') if path.is_file()]
            assert not other_project_files, other_project_files[:12]
            assert first['profile'] == 'personal_assistant_v1'
            assert first['setupStatus'] == 'ready'
            sid = first['directSessionId']
            assert sid and native.get_detail(sid)['id'] == sid
            agent = directory.get_agent(first['agentId'])
            assert agent['toolPolicy']['allowedTools'] == expected_tools
            assert agent['toolPolicy']['preferredTools'] == expected_tools
            with directory.active_agent_runtime(first['agentId'], session_id=sid, turn_id='dispatch-policy') as runtime:
                before = tuple(runtime['toolPolicy']['allowedTools'])
                decision = resolve_enforced_authorization(runtime=runtime).decision
                assert set(expected_tools[-3:]) <= set(decision.executable_tools)
                assert 'personal_assistant_action_tool' in decision.visible_tools, [
                    reason for name, reason in decision.denied if name == 'personal_assistant_action_tool'
                ]
                assert 'personal_assistant_action_tool' in decision.executable_tools
                assert 'personal_assistant_git_tool' in decision.visible_tools
                assert 'personal_assistant_startup_diagnosis_tool' in decision.visible_tools
                assert tuple(runtime['toolPolicy']['allowedTools']) == before
            assert 'project_id' in agent['taskProfile']['constraints']
            for capability in ('personal_affairs_tool', 'append_personal_memory_tool', 'supersede_personal_memory_tool', 'search_agent_private_memory_tool', 'compress_context_tool'):
                assert capability in agent['taskProfile']['responsibilities']
            responsibilities = agent['taskProfile']['responsibilities']
            assert 'write_agent_private_knowledge_tool' in responsibilities
            assert 'knowledge_ingestion_tool' not in responsibilities
            agents = directory.list_agents(detail='summary')
            assert len(agents) == 1, [(row['displayName'], row.get('createdBy')) for row in agents]
            assert native.bootstrap(root)['assistant']['agentId'] == first['agentId']
            for unknown in ('', 'not-owned'):
                try:
                    native.get_detail(unknown)
                except session_service.SessionNotFoundError:
                    pass
                else:
                    raise AssertionError('foreign session accepted')
            try:
                native.bootstrap(root / 'other')
            except ValueError:
                pass
            else:
                raise AssertionError('runtime root switched')
            policy = directory.get_agent(first['agentId'])['toolPolicy']
            directory.update_agent_instance(first['agentId'], tool_policy={
                **policy, 'allowedTools': legacy_tools, 'preferredTools': legacy_tools,
            })
            assert native.shutdown()['closed']
            assert not directory_runtime.is_directory_store_open()
            second = native.bootstrap(root)['assistant']
            assert second['directSessionId'] == sid
            assert directory.get_agent(first['agentId'])['toolPolicy']['allowedTools'] == expected_tools
            directory.update_agent_instance(first['agentId'], tool_policy={'allowedTools': [], 'networkAccess': 'none'})
            assert native.shutdown()['closed']
            assert native.bootstrap(root)['assistant']['directSessionId'] == sid
            assert directory.get_agent(first['agentId'])['toolPolicy']['allowedTools'] == []
            with directory.active_agent_runtime(first['agentId'], session_id=sid, turn_id='custom-empty') as runtime:
                assert not resolve_enforced_authorization(runtime=runtime).decision.visible_tools
        finally:
            native.shutdown()
    """, config_text='[launcher.developer_mode]\nenabled = true\n' if developer_mode else '')


def test_native_submit_reuses_journal_idempotency(tmp_path):
    _run(tmp_path, """
        import os
        from pathlib import Path
        from core.assistant_runtime import native
        from core.web.services import session_service as sessions
        root = Path(os.environ['VIBELUTION_ASSISTANT_NATIVE_ROOT'])
        try:
            sid = native.bootstrap(root)['assistant']['directSessionId']
            # Keep the native admission, journal, and directory real. Only the
            # model worker is disabled so this test cannot contact a provider.
            scheduled = []
            original_submit = sessions._SESSION_EXECUTOR.submit
            sessions._SESSION_EXECUTOR.submit = lambda *args, **kwargs: scheduled.append((args, kwargs))
            first = native.submit('请记住这个测试请求', 'native-request-1')
            second = native.submit('请记住这个测试请求', 'native-request-1')
            assert first['turnId'] == second['turnId']
            assert len(scheduled) == 1
            try:
                native.submit('不同的请求内容', 'native-request-1')
            except native.AssistantSessionError as error:
                assert error.code == 'SESSION_INVALID'
            else:
                raise AssertionError('conflicting request id accepted')
            for request_id in ('', '   '):
                try:
                    native.submit('hello', request_id)
                except ValueError:
                    pass
                else:
                    raise AssertionError('missing idempotency key accepted')
            sessions._SESSION_EXECUTOR.submit = original_submit
            # No worker owns this test turn; settle its running marker before
            # invoking the production shutdown path.
            sessions._set_session_running(sid, False)
            detail = native.get_detail(sid)
            assert sum(item.get('role') == 'user' for item in detail['messages']) == 1
        finally:
            native.shutdown()
    """, config_text=TEST_MODEL_CONFIG)


def test_native_bootstrap_recovers_crash_left_turn_and_queue(tmp_path):
    _run(tmp_path, """
        import json, os
        from pathlib import Path
        from core.assistant_runtime import native
        from core.web.services import session_service as sessions
        root = Path(os.environ['VIBELUTION_ASSISTANT_NATIVE_ROOT'])
        sid = native.bootstrap(root)['assistant']['directSessionId']
        sessions._SESSION_EXECUTOR.submit = lambda *args, **kwargs: None
        receipt = native.submit('恢复前未完成的请求', 'crash-request-1')
        queued = native.submit('恢复后继续的排队请求', 'crash-request-2')
        assert queued['status'] == 'queued'
        sessions._WORK_RUN_STORE.persist_snapshot('chat_turn', {
            'runId': receipt['turnId'], 'runKind': 'chat_turn', 'sessionId': sid,
            'status': 'running', 'finishedAt': '',
        }, active_run_id=receipt['turnId'])
        (root / 'test-crash.json').write_text(json.dumps({'sessionId': sid, 'turnId': receipt['turnId']}))
        os._exit(0)
    """, config_text=TEST_MODEL_CONFIG)
    _run(tmp_path, """
        import json, os
        from pathlib import Path
        from core.assistant_runtime import native
        from core.web.services import session_service as sessions
        from core.chat.turn_journal import load_turn_events, EVENT_SESSION_RECOVERY_RESUMED
        root = Path(os.environ['VIBELUTION_ASSISTANT_NATIVE_ROOT'])
        old = json.loads((root / 'test-crash.json').read_text())
        scheduled = []
        sessions._SESSION_EXECUTOR.submit = lambda *args, **kwargs: scheduled.append((args, kwargs))
        try:
            current = native.bootstrap(root)['assistant']
            assert current['directSessionId'] == old['sessionId']
            events = load_turn_events(root, old['sessionId'])
            recovered = [event for event in events if event.event_type == EVENT_SESSION_RECOVERY_RESUMED]
            assert len(recovered) == 1
            assert recovered[0].payload['recovery']['recoveredTurnId'] == old['turnId']
            # The resumed turn owns the slot until settlement releases its queue.
            assert len(scheduled) == 1
            state = sessions.load_session_chat_state(root, old['sessionId'])
            assert [row["content"] for row in state["queued_turns"]] == ["恢复后继续的排队请求"]
            assert state['session_recovery']['attempts'] == 1
            native.bootstrap(root)
            assert len([event for event in load_turn_events(root, old['sessionId']) if event.event_type == EVENT_SESSION_RECOVERY_RESUMED]) == 1
            sessions._set_session_running(old['sessionId'], False)
        finally:
            native.shutdown()
    """, config_text=TEST_MODEL_CONFIG)


@pytest.mark.parametrize("developer_mode", [False, True])
def test_native_model_worker_keeps_default_stores_in_profile(tmp_path, developer_mode):
    _run(tmp_path, """
        import json, os, threading, time
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from pathlib import Path

        # This checks the real worker's storage ownership, not SDK cold-start
        # latency. Load provider dependencies before native background probes
        # compete for their module locks and before the 30s worker deadline.
        # Match core.llm.client's offline default when importing LiteLLM first.
        os.environ.setdefault('LITELLM_LOCAL_MODEL_COST_MAP', 'True')
        import openai
        import httpx
        import litellm

        requests = []
        class Provider(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass
            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                requests.append(payload)
                self.send_response(200)
                if payload.get('stream'):
                    self.send_header('Content-Type', 'text/event-stream')
                    self.end_headers()
                    for delta, reason in [({'role': 'assistant'}, None), ({'content': 'NATIVE_WORKER_OK'}, None), ({}, 'stop')]:
                        item = {'id': 'local-test', 'object': 'chat.completion.chunk', 'model': 'test', 'choices': [{'index': 0, 'delta': delta, 'finish_reason': reason}]}
                        self.wfile.write(('data: ' + json.dumps(item) + '\\n\\n').encode())
                    self.wfile.write(b'data: [DONE]\\n\\n')
                else:
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({'id': 'local-test', 'object': 'chat.completion', 'model': 'test', 'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'NATIVE_WORKER_OK'}, 'finish_reason': 'stop'}], 'usage': {'prompt_tokens': 10, 'completion_tokens': 4, 'total_tokens': 14}}).encode())

        provider = ThreadingHTTPServer(('127.0.0.1', 0), Provider)
        thread = threading.Thread(target=provider.serve_forever, daemon=True)
        thread.start()
        config_path = Path(os.environ['VIBELUTION_CONFIG_PATH'])
        config_path.write_text(config_path.read_text().replace('127.0.0.1:9', '127.0.0.1:' + str(provider.server_port)))

        from core.assistant_runtime import native
        from core.chat.conversation_ledger import conversation_ledger_path
        from core.web.services import session_service as sessions
        from core.runtime_manager import constants, evolution_store, work_run_store
        from core.logging.unified_logger import logger
        from core.infrastructure.workspace_manager import get_workspace
        from core.prompt_manager.prompt_manager import _get_dynamic_root, _get_static_root
        from core.web.services import prompt_template_service
        from core.llm.usage_ledger import usage_ledger_path
        root = Path(os.environ['VIBELUTION_ASSISTANT_NATIVE_ROOT'])
        try:
            sid = native.bootstrap(root)['assistant']['directSessionId']
            receipt = native.submit('请只回复完成标记', 'native-worker-1')
            deadline = time.monotonic() + 30
            while sessions._is_session_running(sid) and time.monotonic() < deadline:
                time.sleep(0.02)
            assert not sessions._is_session_running(sid), 'native worker did not settle'
            detail = native.get_detail(sid)
            assert requests, ('native worker never reached the local provider', detail['messages'])
            assert 'NATIVE_WORKER_OK' in json.dumps(detail['messages'], ensure_ascii=False), detail['messages']
            assert constants.PROJECT_ROOT == root
            assert constants.RUNTIME_ROOT == root / '.runtime'
            assert evolution_store.EVOLUTION_DIR.is_relative_to(root)
            assert work_run_store.WORK_RUNS_DIR.is_relative_to(root)
            assert Path(logger.conversation._log_dir).is_relative_to(root)
            owned_paths = [get_workspace()._db_path, usage_ledger_path(),
                           _get_dynamic_root() / 'DYNAMIC.md', prompt_template_service.prompt_template_path()]
            assert all(path.exists() and path.is_relative_to(root) for path in owned_paths), owned_paths
            assert _get_static_root().is_dir()
            assert not _get_static_root().is_relative_to(root)
            assert prompt_template_service.KNOWLEDGE_STEWARD_PROMPT_PATH.is_file()
            assert not prompt_template_service.KNOWLEDGE_STEWARD_PROMPT_PATH.is_relative_to(root)
            # Reproduce the real-worker lease/index reads without injecting a
            # store: even a read may create the native lock sidecar.
            evolution_store.load_active_run_snapshot('self')
            evolution_store.load_active_run_snapshot('supervised')
            work_run_store.WorkRunStore().load_active_snapshot('agent_run')
            assert native.submit('请只回复完成标记', 'native-worker-1')['turnId'] == receipt['turnId']
            assert native.shutdown()['closed']
            logger.transcript.shutdown(timeout=2)
            other_files = [str(path.relative_to(root.parent)) for path in (root.parent / 'projects').rglob('*') if path.is_file()]
            assert not other_files, other_files[:15]
            ledger = conversation_ledger_path(root, sid)
            assert ledger.is_relative_to(root) and ledger.is_file(), ledger
            assert not (root / '.vibelution' / 'project.json').exists()
        finally:
            native.shutdown()
            provider.shutdown()
            provider.server_close()
            thread.join(timeout=2)
    """, config_text=TEST_MODEL_CONFIG + ('\n[launcher.developer_mode]\nenabled = true\n' if developer_mode else ''))


def test_private_detail_uses_native_light_projection_and_keeps_identity_gate(monkeypatch):
    import threading
    from types import SimpleNamespace

    from core.assistant_runtime import native
    calls = []
    class MissingSession(ValueError):
        pass
    def detail(session_id, **kwargs):
        calls.append((session_id, kwargs))
        return {"id": session_id, "agentId": "assistant-1", "messages": []}
    monkeypatch.setattr(native, "_STARTED", True)
    monkeypatch.setattr(native, "_SESSION_ID", "session-1")
    monkeypatch.setattr(native, "_AGENT_ID", "assistant-1")
    monkeypatch.setattr(native, "_STOP_REQUESTED", threading.Event())
    monkeypatch.setattr(native, "_projection", lambda: {"assistant": {"agentId": "assistant-1", "directSessionId": "session-1"}})
    monkeypatch.setattr(native, "_services", lambda: (None, None, SimpleNamespace(
        get_session_detail=detail, SessionNotFoundError=MissingSession), None))
    assert native.get_detail("session-1")["id"] == "session-1"
    # The resident renderer polls this endpoint: the recent-window limit and the
    # chat-page window scope keep each response under the desktop bridge's
    # 8 MiB envelope on long sessions.
    assert calls == [("session-1", {
        "include_secondary": False,
        "message_limit": native.LAUNCHER_ASSISTANT_DETAIL_MESSAGE_LIMIT,
        "transcript_scope": "window",
        "read_only": True,
    })]
    assert 100 <= native.LAUNCHER_ASSISTANT_DETAIL_MESSAGE_LIMIT <= 200
    with pytest.raises(MissingSession):
        native.get_detail("another-session")
    assert len(calls) == 1
    native.get_detail("session-1", before_message_index=61)
    assert calls[-1][1]["before_message_index"] == 61


def test_private_detail_returns_only_the_recent_message_window(assistant_command_session, tmp_path):
    from core.chat.conversation_ledger import append_conversation_event

    native, sessions, sid, _, _, _ = assistant_command_session
    total = native.LAUNCHER_ASSISTANT_DETAIL_MESSAGE_LIMIT + 60
    for index in range(total):
        append_conversation_event(tmp_path, sid, f"window-turn-{index}", "user_message",
                                  payload={"content": f"window message {index}"}, status="")
    detail = native.get_detail(sid)
    window = detail.get("messageWindow") or {}
    assert window.get("hasEarlier") is True
    assert window.get("hasLater") is False
    assert window.get("returnedMessages") == native.LAUNCHER_ASSISTANT_DETAIL_MESSAGE_LIMIT
    assert window.get("totalMessages") >= total
    # The newest window keeps the recent tail that acceptance readback and the
    # conversation view rely on; the oldest rows are the truncated ones.
    assert detail["messages"][-1]["content"] == f"window message {total - 1}"
    assert len(detail["messages"]) == native.LAUNCHER_ASSISTANT_DETAIL_MESSAGE_LIMIT
    earlier = native.get_detail(sid, before_message_index=window["nextBeforeMessageIndex"])
    assert any(message.get("content") == "window message 0" for message in earlier["messages"])
    assert earlier["messageWindow"]["oldestMessageIndex"] == 1
    assert earlier["messageWindow"]["hasEarlier"] is False
    assert earlier["messageWindow"]["hasLater"] is True


@pytest.fixture
def assistant_command_session(tmp_path, monkeypatch):
    import threading

    from core.assistant_runtime import native
    from core.chat.conversation_branches import analyze_conversation_branches
    from core.chat.conversation_ledger import (
        append_conversation_event,
        load_conversation_events,
    )
    from core.web.services import session_service as sessions
    from tests.helpers.web_chat_state import _reset_seeded_session_runtime
    from tests.test_session_submit import _prepare_default_submit_session

    sid = _prepare_default_submit_session(tmp_path, monkeypatch)
    for kind, payload in (("turn_started", {}), ("user_message", {"content": "original request"}),
                          ("assistant_message", {"content": "partial answer"}), ("turn_interrupted", {})):
        append_conversation_event(tmp_path, sid, "old-turn", kind, payload=payload,
                                  status="stopped" if kind == "turn_interrupted" else "")
    events = load_conversation_events(tmp_path, sid)
    agent_id = sessions.load_session_chat_state(tmp_path, sid)["agent_id"]
    expected = {"turnId": "old-turn", "headId": analyze_conversation_branches(events).active_leaf_id,
                "ledgerSeq": events[-1].sequence, "agentId": agent_id}
    identity = {"agentId": agent_id, "directSessionId": sid}
    monkeypatch.setattr(native, "_STARTED", True)
    monkeypatch.setattr(native, "_SESSION_ID", sid)
    monkeypatch.setattr(native, "_AGENT_ID", agent_id, raising=False)
    monkeypatch.setattr(native, "_STOP_REQUESTED", threading.Event())
    monkeypatch.setattr(native, "_projection", lambda: {"assistant": identity})
    scheduled = []
    monkeypatch.setattr(sessions, "_schedule_session_turn", lambda context: scheduled.append(context))
    yield native, sessions, sid, expected, scheduled, identity
    _reset_seeded_session_runtime(sid)


def test_slow_detail_projection_does_not_block_message_acceptance(assistant_command_session, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    native, sessions, sid, _, scheduled, identity = assistant_command_session
    entered = threading.Event()
    release = threading.Event()

    def slow_detail(session_id, **_):
        entered.set()
        assert release.wait(10)
        return {"id": session_id, "agentId": identity["agentId"], "messages": []}

    monkeypatch.setattr(sessions, "get_session_detail", slow_detail)
    with ThreadPoolExecutor(max_workers=2) as executor:
        detail = executor.submit(native.get_detail, sid)
        try:
            assert entered.wait(3)
            accepted = executor.submit(native.submit, "isolated test message", "send-while-reading").result(timeout=5)
            assert accepted["accepted"] is True
            assert len(scheduled) == 1
            assert not detail.done()
        finally:
            release.set()
        assert detail.result(timeout=3)["id"] == sid


def test_launcher_detail_only_projects_existing_state(assistant_command_session, monkeypatch):
    native, sessions, sid, _, _, _ = assistant_command_session
    for operation in ("_ensure_session_conversation_record", "_ensure_session_workspace",
                      "reconcile_stale_chat_turn_work_runs", "_release_stale_chat_turn_work_run",
                      "_active_chat_turn_work_run_for_session", "save_session_chat_state"):
        monkeypatch.setattr(sessions, operation, lambda *_a, **_k: pytest.fail("read entered a repair path"))

    def reconcile(*_args, **_kwargs):
        raise RuntimeError("ordinary detail still reconciles")

    monkeypatch.setattr(sessions, "_reconcile_stale_session_ledger", reconcile)
    assert sessions.get_session_detail("missing-session", read_only=True) is None
    assert native.get_detail(sid)["id"] == sid
    with pytest.raises(RuntimeError, match="ordinary detail still reconciles"):
        sessions.get_session_detail(sid, include_secondary=False)


def test_detail_repairs_respect_shutdown_deadline(assistant_command_session, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    native, sessions, sid, _, _, identity = assistant_command_session
    entered = threading.Event()
    release = threading.Event()

    def slow_detail(session_id, **_):
        entered.set()
        assert release.wait(10)
        return {"id": session_id, "agentId": identity["agentId"], "messages": []}

    monkeypatch.setattr(sessions, "get_session_detail", slow_detail)
    monkeypatch.setattr(sessions, "record_restart_resume_pending", lambda: pytest.fail("shutdown raced a detail repair"))
    with ThreadPoolExecutor(max_workers=1) as executor:
        detail = executor.submit(native.get_detail, sid)
        try:
            assert entered.wait(3)
            assert native.shutdown(timeout=0) == {"closed": False, "code": "NATIVE_SHUTDOWN_ADMISSION_BUSY"}
        finally:
            release.set()
        with pytest.raises(native.AssistantSessionError, match="ASSISTANT_STOPPING"):
            detail.result(timeout=3)


def test_detail_repairs_wait_for_migration_quiescence_to_end(assistant_receipt_session, monkeypatch):
    native, sessions, sid, _, _, identity = assistant_receipt_session
    projected = []

    def detail(session_id, **_):
        projected.append(session_id)
        return {"id": session_id, "agentId": identity["agentId"], "messages": []}

    monkeypatch.setattr(sessions, "get_session_detail", detail)
    with native.session_quiescence():
        with pytest.raises(native.AssistantSessionError, match="ASSISTANT_QUIESCING"):
            native.get_detail(sid)
        assert not projected
        assert native.get_submission_receipt(sid, "unknown-submission")["acceptance"] is None
    assert native.get_detail(sid)["id"] == sid
    assert projected == [sid]


@pytest.mark.parametrize(("change", "code"), [
    ("agentId", "ASSISTANT_IDENTITY_INVALID"),
    ("directSessionId", "ASSISTANT_IDENTITY_INVALID"),
    ("shutdown", "ASSISTANT_STOPPING"),
    ("restart", "ASSISTANT_IDENTITY_INVALID"),
])
def test_slow_detail_discarded_when_binding_changes(assistant_command_session, monkeypatch, change, code):
    native, sessions, sid, _, _, identity = assistant_command_session
    agent_id = identity["agentId"]

    def detail(session_id, **_):
        if change == "shutdown":
            native._STOP_REQUESTED.set()
        elif change == "restart":
            monkeypatch.setattr(native, "_LIFECYCLE_GENERATION", native._LIFECYCLE_GENERATION + 1)
        else:
            identity[change] = "replacement"
        return {"id": session_id, "agentId": agent_id, "messages": []}

    monkeypatch.setattr(sessions, "get_session_detail", detail)
    with pytest.raises(native.AssistantSessionError) as error:
        native.get_detail(sid)
    assert error.value.code == code


@pytest.fixture
def assistant_receipt_session(assistant_command_session, tmp_path, monkeypatch):
    from collections import OrderedDict

    from core.web.services import personal_assistant_service
    from core.web.services.session import directory_runtime

    native, _, _, _, _, identity = assistant_command_session
    monkeypatch.setattr(native, "_RECENT_ACCEPTED_TURNS", OrderedDict())
    monkeypatch.setattr(personal_assistant_service, "_profile_agent", lambda: {**identity, "status": "active"})
    directory_runtime.initialize_session_directory_runtime(project_root=tmp_path, migrate_legacy_chat_state=False)
    assert directory_runtime.pin_open_directory_store(tmp_path) is not None
    try:
        yield assistant_command_session
    finally:
        directory_runtime.shutdown_session_directory_runtime()


def test_submission_receipt_requires_durable_exact_user_event(assistant_receipt_session, tmp_path, monkeypatch):
    from core.chat.conversation_ledger import (
        append_conversation_event,
        load_conversation_events,
    )

    native, sessions, sid, _, scheduled, _ = assistant_receipt_session
    request_id = "exact-submission"
    unresolved = {"sessionId": sid, "requestId": request_id, "acceptance": None}
    monkeypatch.setattr(sessions, "get_session_detail", lambda *_a, **_kw: pytest.fail("read projected the transcript"))
    assert native.get_submission_receipt(sid, request_id) == unresolved
    append_conversation_event(tmp_path, sid, "not-a-receipt", "turn_started", correlation_id=request_id)
    append_conversation_event(tmp_path, sid, "not-a-receipt", "user_message", correlation_id="other-submission",
                              payload={"content": "isolated test message"})
    assert native.get_submission_receipt(sid, request_id) == unresolved

    accepted = native.submit("isolated test message", request_id)
    native._RECENT_ACCEPTED_TURNS.clear()
    count = len(load_conversation_events(tmp_path, sid))
    assert native.get_submission_receipt(sid, request_id) == {
        "sessionId": sid, "requestId": request_id,
        "acceptance": {"accepted": True, "sessionId": sid, "clientSubmissionId": request_id,
                       "turnId": accepted["turnId"], "turnActive": True},
    }
    assert len(scheduled) == 1
    assert len(load_conversation_events(tmp_path, sid)) == count
    with pytest.raises(native.AssistantSessionError) as error:
        native.get_submission_receipt("another-session", request_id)
    assert error.value.code == "ASSISTANT_IDENTITY_INVALID"


def test_recent_turn_receipt_does_not_wait_on_journal_projection(assistant_receipt_session, monkeypatch):
    from core.web.services.session import journal_bridge

    native, sessions, sid, _, _, _ = assistant_receipt_session
    accepted = native.submit("isolated test message", "mirror-proof")
    monkeypatch.setattr(journal_bridge, "load_session_conversation_events_by_correlation",
                        lambda *_a, **_k: pytest.fail("warm receipt entered journal single-flight"))
    monkeypatch.setattr(sessions, "load_session_chat_state",
                        lambda *_a, **_k: pytest.fail("receipt reopened chat-state store"))
    receipt = native.get_submission_receipt(sid, "mirror-proof")
    assert receipt == {"sessionId": sid, "requestId": "mirror-proof", "acceptance": {
        "accepted": True, "sessionId": sid, "clientSubmissionId": "mirror-proof",
        "turnId": accepted["turnId"], "turnActive": True,
    }}
    with sessions._RUNNING_SESSIONS_LOCK:
        sessions._RUNNING_SESSION_IDS.discard(sid)
        sessions._SESSION_ACTIVE_TURN_IDS.pop(sid, None)
    assert native.get_submission_receipt(sid, "mirror-proof")["acceptance"]["turnActive"] is False


def test_submission_receipt_follows_persisted_queue_promotion(assistant_receipt_session, tmp_path):
    from core.chat.conversation_ledger import append_conversation_event

    native, sessions, sid, _, scheduled, _ = assistant_receipt_session
    native.submit("isolated active message", "active-submission")
    queued = native.submit("isolated queued message", "queued-submission")
    assert native.get_submission_receipt(sid, "queued-submission") == {
        "sessionId": sid, "requestId": "queued-submission",
        "acceptance": {"accepted": True, "sessionId": sid, "clientSubmissionId": "queued-submission",
                       "queuedTurnId": queued["queuedTurnId"]},
    }

    # Queue promotion journals the user's message before removing its row.
    append_conversation_event(tmp_path, sid, "promoted-turn", "user_message", correlation_id="queued-submission",
                              payload={"content": "isolated queued message"})
    conversation = sessions.load_session_chat_state(tmp_path, sid)
    conversation.pop("queued_turns")
    sessions.save_session_chat_state(tmp_path, sid, conversation)
    assert native.get_submission_receipt(sid, "queued-submission") == {
        "sessionId": sid, "requestId": "queued-submission",
        "acceptance": {"accepted": True, "sessionId": sid, "clientSubmissionId": "queued-submission",
                       "turnId": "promoted-turn", "turnActive": False},
    }
    assert len(scheduled) == 1


def test_fixed_session_continue_uses_real_snapshot_admission_and_same_request_replay(assistant_command_session, tmp_path, monkeypatch):
    from core.chat.conversation_ledger import load_conversation_events

    native, sessions, sid, expected, scheduled, _ = assistant_command_session
    monkeypatch.setattr(native, "submit", lambda *_: pytest.fail("continue used unguarded string submission"))
    first = native.continue_turn("continue-1", expected)
    again = native.continue_turn("continue-1", expected)
    assert first["turnId"] == again["turnId"] != "old-turn"
    assert len(scheduled) == 1 and scheduled[0]["raw_user_message"] == "继续"
    users = [event for event in load_conversation_events(tmp_path, sid) if event.event_type == "user_message"]
    assert [event.payload["content"] for event in users][-2:] == ["original request", "继续"]
    assert users[-1].correlation_id == "continue-1"
    assert not sessions.load_session_chat_state(tmp_path, sid).get("queued_turns")


def test_assistant_quiescence_rejects_concurrent_commands_without_losing_original_request(assistant_command_session, tmp_path):
    import threading
    from core.chat.conversation_ledger import load_conversation_events

    native, sessions, sid, expected, scheduled, _ = assistant_command_session
    before = load_conversation_events(tmp_path, sid)
    results = []
    draft, request_id = "保留草稿 e\u0301", "original-request-123"
    def submit():
        try:
            native.submit(draft, request_id)
        except native.AssistantSessionError as exc:
            results.append(exc.code)
    with native.session_quiescence():
        thread = threading.Thread(target=submit)
        thread.start()
        thread.join(timeout=2)
        assert not thread.is_alive()
        with pytest.raises(native.AssistantSessionError, match="ASSISTANT_QUIESCING"):
            native.continue_turn("continue-original", expected)
        with pytest.raises(native.AssistantSessionError, match="ASSISTANT_QUIESCING"):
            native.stop("old-turn")
        assert native.shutdown() == {"closed": False, "code": "NATIVE_QUIESCENCE_ACTIVE"}
        assert not native._STOP_REQUESTED.is_set()
        assert results == ["ASSISTANT_QUIESCING"]
        assert load_conversation_events(tmp_path, sid) == before and not scheduled
    receipt = native.submit(draft, request_id)
    users = [event for event in load_conversation_events(tmp_path, sid) if event.event_type == "user_message"]
    assert users[-1].payload["content"] == draft and users[-1].correlation_id == request_id
    assert native.submit(draft, request_id)["turnId"] == receipt["turnId"]
    assert len(scheduled) == 1


def test_assistant_quiescence_will_not_stop_running_or_queued_turns(assistant_command_session, tmp_path, monkeypatch):
    from core.chat.conversation_ledger import load_conversation_events
    from core.web.services.session.queued_turns import enqueue_session_queued_turn

    native, sessions, sid, _, _, _ = assistant_command_session
    sessions._set_session_running(sid, True)
    try:
        before = load_conversation_events(tmp_path, sid)
        with pytest.raises(native.AssistantSessionError, match="ASSISTANT_QUIESCENCE_BUSY"):
            with native.session_quiescence():
                pytest.fail("running session entered quiescence")
        assert sessions._is_session_running(sid)
        assert load_conversation_events(tmp_path, sid) == before
    finally:
        sessions._set_session_running(sid, False)
    # The real native queue stores and preserves the user's accepted draft.
    monkeypatch.setattr(sessions, "_schedule_session_queued_turn_drain", lambda _: None)
    enqueue_session_queued_turn(sid, content="queued draft", attachments=[], references=[],
                                mental_model_enabled=None, runtime_status_enabled=None,
                                turn_mode="chat", write_intent=None, client_submission_id="queued-original")
    before_state = sessions.load_session_chat_state(tmp_path, sid)
    assert native.lifecycle_status() == {"schemaVersion": 1, "state": "active"}
    with pytest.raises(native.AssistantSessionError, match="ASSISTANT_QUIESCENCE_BUSY"):
        with native.session_quiescence():
            pytest.fail("queued session entered quiescence")
    assert sessions.load_session_chat_state(tmp_path, sid) == before_state


@pytest.mark.anyio
async def test_assistant_quiescence_does_not_cancel_an_external_running_dispatch(assistant_command_session, tmp_path):
    from tests.test_assistant_runtime_dispatch import ClientProbe, adapter, start

    native, _, _, _, _, _ = assistant_command_session
    probe = ClientProbe()
    service = adapter(tmp_path, probe)
    receipt = await start(service)
    assert receipt["receipt"]["status"] == "running"
    before = service.list_dispatches()
    # This component deliberately does not certify external dispatches as
    # drained; the owner must fence and drain them before a real migration.
    with native.session_quiescence():
        assert service.list_dispatches() == before
    assert service.list_dispatches() == before
    assert not any(name in {"cancel", "shutdown"} for name, _ in probe.calls)


@pytest.mark.parametrize("status", ["pending", "unknown"])
def test_assistant_quiescence_refuses_pending_or_unknown_approval(assistant_command_session, monkeypatch, status):
    from core.web.services.session import tool_approvals

    native, _, _, _, _, _ = assistant_command_session
    monkeypatch.setattr(tool_approvals, "list_tool_approval_requests", lambda _: [{"status": status}])
    with pytest.raises(native.AssistantSessionError, match="ASSISTANT_QUIESCENCE_BUSY"):
        with native.session_quiescence():
            pytest.fail("unsettled approval entered quiescence")
    assert not native._QUIESCING


@pytest.mark.parametrize("approval", [None, "pending", "unknown"])
def test_lifecycle_status_preserves_session_and_unsettled_approvals(assistant_command_session, monkeypatch, approval):
    from core.web.services.session import tool_approvals
    native, sessions, sid, _, _, _ = assistant_command_session
    monkeypatch.setattr(tool_approvals, "list_tool_approval_requests", lambda _: [] if approval is None else [{"status": approval}])
    before = sessions.load_session_chat_state(sessions.PROJECT_ROOT, sid)
    assert native.lifecycle_status() == {"schemaVersion": 1, "state": "idle" if approval is None else "active"}
    assert not native._QUIESCING
    assert sessions.load_session_chat_state(sessions.PROJECT_ROOT, sid) == before
    sessions._set_session_running(sid, True)
    try:
        assert native.lifecycle_status() == {"schemaVersion": 1, "state": "active"}
        assert sessions._is_session_running(sid)
    finally:
        sessions._set_session_running(sid, False)


def test_lifecycle_status_is_unknown_when_native_observation_fails(assistant_command_session, monkeypatch):
    native, *_ = assistant_command_session
    monkeypatch.setattr(native, "_services", lambda: (_ for _ in ()).throw(OSError("private details")))
    assert native.lifecycle_status() == {"schemaVersion": 1, "state": "unknown"}
    assert not native._QUIESCING


def test_production_facade_transfers_quiescence_to_stopping_without_reopening(assistant_command_session, tmp_path):
    from core.assistant_runtime.host import NativeFacade
    from core.chat.conversation_ledger import load_conversation_events
    native, sessions, sid, *_ = assistant_command_session
    facade = NativeFacade(tmp_path)
    assert facade.lifecycle_status() == {"schemaVersion": 1, "state": "idle"}
    before = load_conversation_events(tmp_path, sid)
    with pytest.raises(native.AssistantSessionError, match="QUIESCENCE_UNAVAILABLE"):
        facade.commit_quiescent_shutdown()
    with facade.session_quiescence():
        facade.commit_quiescent_shutdown()
        assert native._STOP_REQUESTED.is_set()
    assert not native._QUIESCING
    with pytest.raises(native.AssistantSessionError, match="ASSISTANT_STOPPING"):
        native.submit("late user command", "lifecycle-late-user")
    with pytest.raises(native.AssistantSessionError, match="ASSISTANT_STOPPING"):
        with native._source_command():
            pytest.fail("late proactive producer reopened")
    assert load_conversation_events(tmp_path, sid) == before


def test_assistant_quiescence_waits_for_command_already_in_admission(assistant_command_session, monkeypatch):
    import threading

    native, sessions, sid, _, scheduled, _ = assistant_command_session
    admitted, release, observed = threading.Event(), threading.Event(), []
    original_submit = sessions.submit_session_message_lightweight
    def slow_submit(*args, **kwargs):
        receipt = original_submit(*args, **kwargs)
        admitted.set()
        assert release.wait(3)
        return receipt
    monkeypatch.setattr(sessions, "submit_session_message_lightweight", slow_submit)
    def acquire():
        try:
            with native.session_quiescence():
                observed.append("entered")
        except native.AssistantSessionError as exc:
            observed.append(exc.code)
    submitter = threading.Thread(target=lambda: native.submit("已有请求", "already-admitted"))
    submitter.start()
    assert admitted.wait(3)
    barrier = threading.Thread(target=acquire)
    barrier.start()
    try:
        assert not barrier.join(timeout=0.1) and barrier.is_alive()
        release.set()
        submitter.join(timeout=3)
        barrier.join(timeout=3)
        assert not submitter.is_alive() and not barrier.is_alive()
        assert observed == ["ASSISTANT_QUIESCENCE_BUSY"]
        assert len(scheduled) == 1 and sessions._is_session_running(sid)
    finally:
        release.set()
        submitter.join(timeout=3)
        barrier.join(timeout=3)


@pytest.mark.parametrize("field,value", [("turnId", "stale"), ("headId", "stale"),
                                         ("ledgerSeq", 1), ("agentId", "other")])
def test_fixed_session_continue_rejects_stale_snapshot_without_journal_or_queue_writes(assistant_command_session, tmp_path, field, value):
    from core.chat.conversation_ledger import load_conversation_events

    native, sessions, sid, expected, scheduled, _ = assistant_command_session
    before = load_conversation_events(tmp_path, sid)
    state = sessions.load_session_chat_state(tmp_path, sid)
    with pytest.raises(native.AssistantSessionError) as error:
        native.continue_turn("continue-1", {**expected, field: value})
    assert error.value.code == "SESSION_CONFLICT"
    assert load_conversation_events(tmp_path, sid) == before
    assert sessions.load_session_chat_state(tmp_path, sid) == state
    assert not scheduled


def test_fixed_session_continue_companion_uses_distinguishable_owner_code(assistant_command_session, tmp_path):
    import json

    from core.chat.conversation_ledger import load_conversation_events
    from core.web.services import agent_directory_service

    native, sessions, sid, expected, scheduled, _ = assistant_command_session
    with agent_directory_service.scoped_project_root(tmp_path):
        path = agent_directory_service._workspace_path("agents", "agents.json", intent="state", seed=False)
    directory = json.loads(path.read_text(encoding="utf-8"))
    next(a for a in directory["agents"] if a["agentId"] == expected["agentId"]).setdefault("metadata", {})["virtualHumanCompanion"] = True
    path.write_text(json.dumps(directory), encoding="utf-8")
    before = load_conversation_events(tmp_path, sid)
    with pytest.raises(native.AssistantSessionError) as denied:
        native.continue_turn("continue-companion", expected)
    assert denied.value.code == "ASSISTANT_SESSION_OWNER_UNSUPPORTED"
    assert load_conversation_events(tmp_path, sid) == before
    assert not scheduled


def test_fixed_session_stop_validates_turn_then_holds_queue_with_native_user_stop(assistant_command_session, tmp_path, monkeypatch):
    from core.web.services.session import control

    native, sessions, sid, _, _, _ = assistant_command_session
    controller = sessions.SessionTurnControl(session_id=sid, turn_id="running-turn")
    monkeypatch.setattr(sessions, "_is_session_running", lambda _: True)
    monkeypatch.setattr(sessions, "_get_session_turn_control", lambda _: controller)
    monkeypatch.setattr(sessions, "_cancel_queued_session_turn", lambda *_: False)
    monkeypatch.setattr(sessions, "_record_chat_next_state_signal", lambda **_: None)
    cascades = []
    monkeypatch.setattr(control, "_cascade_stop_descendant_runtime_tasks", lambda *args, **kwargs: cascades.append((args, kwargs)))
    state = sessions.load_session_chat_state(tmp_path, sid)
    state["queued_turns"] = [{"id": "held-row", "content": "next task"}]
    sessions.save_session_chat_state(tmp_path, sid, state)
    state = sessions.load_session_chat_state(tmp_path, sid)
    with pytest.raises(native.AssistantSessionError) as error:
        native.stop("stale-turn")
    assert error.value.code == "SESSION_CONFLICT"
    assert not controller.snapshot()["stopRequested"]
    assert sessions.load_session_chat_state(tmp_path, sid) == state
    original_stop = controller.request_stop

    def stop_after_hold(reason):
        held = sessions.load_session_chat_state(tmp_path, sid)
        assert held["queued_turn_hold"]["turnId"] == "running-turn"
        original_stop(reason)

    monkeypatch.setattr(controller, "request_stop", stop_after_hold)
    result = native.stop("running-turn")
    assert result["stopRequested"] is True
    held = sessions.load_session_chat_state(tmp_path, sid)
    assert held["queued_turns"] == state["queued_turns"]
    assert held["queued_turn_hold"]["turnId"] == "running-turn"
    assert held["queued_turn_hold"]["reason"] == "user_stop"
    assert cascades[0][0] == (sid,) and cascades[0][1]["turn_id"] == "running-turn"


def test_fixed_session_direct_send_resumes_hold_but_replay_preserves_new_stop(assistant_command_session):
    from core.web.services.session.queued_turns import set_session_queue_hold, session_queue_hold_active

    native, sessions, sid, _, scheduled, _ = assistant_command_session
    set_session_queue_hold(sid, turn_id="old-turn")
    receipt = native.submit("明确发送一条新消息", "resume-after-empty-stop")
    assert receipt["accepted"] and not receipt.get("queuedTurnId")
    assert len(scheduled) == 1 and not session_queue_hold_active(sid)

    set_session_queue_hold(sid, turn_id=receipt["turnId"])
    replay = native.submit("明确发送一条新消息", "resume-after-empty-stop")
    assert replay["turnId"] == receipt["turnId"]
    assert len(scheduled) == 1 and session_queue_hold_active(sid)


@pytest.mark.parametrize("changed", ["directSessionId", "agentId"])
@pytest.mark.parametrize("operation", ["stop", "continue", "send"])
def test_fixed_session_commands_refuse_identity_rebinding(assistant_command_session, monkeypatch, changed, operation):
    native, sessions, _, expected, scheduled, identity = assistant_command_session
    identity[changed] = "replacement"
    monkeypatch.setattr(sessions, "request_stop_session_turn", lambda *_a, **_k: pytest.fail("rebound stop admitted"))
    monkeypatch.setattr(sessions, "submit_session_message_lightweight", lambda *_a, **_k: pytest.fail("rebound send admitted"))
    with pytest.raises(native.AssistantSessionError) as error:
        if operation == "send":
            native.submit("message", "send-1")
        elif operation == "stop":
            native.stop("old-turn")
        else:
            native.continue_turn("c", expected)
    assert error.value.code == "ASSISTANT_IDENTITY_INVALID"
    assert not scheduled


@pytest.mark.parametrize("operation", ["stop", "continue"])
def test_commands_waiting_for_owner_lock_cannot_enter_after_shutdown_begins(assistant_command_session, monkeypatch, operation):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace

    native, sessions, _, expected, scheduled, _ = assistant_command_session
    lifecycle_stops = []
    monkeypatch.setattr(sessions, "stop_session_service_admission", lambda: None)
    monkeypatch.setattr(sessions, "shutdown_session_service", lambda **_: {"closed": True})
    monkeypatch.setattr(sessions, "request_stop_session_turn", lambda *args, **kwargs: lifecycle_stops.append(kwargs) or {})
    monkeypatch.setattr(native, "_services", lambda: (None, None, sessions, SimpleNamespace(shutdown_session_directory_runtime=lambda **_: None)))
    waiting = threading.Event()

    def command():
        waiting.set()
        with pytest.raises(native.AssistantSessionError) as error:
            native.stop("old-turn") if operation == "stop" else native.continue_turn("c", expected)
        return error.value.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        with native._LOCK:
            pending = pool.submit(command)
            assert waiting.wait(2)
            closing = pool.submit(native.shutdown)
            assert native._STOP_REQUESTED.wait(2)
        assert pending.result(timeout=3) == "ASSISTANT_STOPPING"
        assert closing.result(timeout=3) == {"closed": True}
    assert not scheduled
    assert lifecycle_stops == [{"fast_ack": True, "stop_reason": "launcher_assistant_shutdown"}]


@pytest.mark.parametrize("operation", ["stop", "continue"])
def test_unstarted_commands_do_not_open_native_services(monkeypatch, operation):
    import threading

    from core.assistant_runtime import native

    monkeypatch.setattr(native, "_STARTED", False)
    monkeypatch.setattr(native, "_STOP_REQUESTED", threading.Event())
    monkeypatch.setattr(native, "_services", lambda: pytest.fail("unstarted command opened native services"))
    with pytest.raises(native.AssistantSessionError) as error:
        native.stop("old-turn") if operation == "stop" else native.continue_turn("c", {})
    assert error.value.code == "ASSISTANT_NOT_READY"


@pytest.mark.parametrize("timeout", [0.0, 0.04], ids=["nonblocking", "bounded_wait"])
def test_native_shutdown_lock_admission_is_bounded_without_opening_session(monkeypatch, timeout):
    import threading
    import time

    from core.assistant_runtime import native

    lock = threading.RLock()
    held, release, finished = threading.Event(), threading.Event(), threading.Event()
    stop = threading.Event()
    state = object()
    monkeypatch.setattr(native, "_LOCK", lock)
    monkeypatch.setattr(native, "_STOP_REQUESTED", stop)
    monkeypatch.setattr(native, "_STARTED", state)
    monkeypatch.setattr(native, "_SESSION_ID", "fixed-session")
    monkeypatch.setattr(native, "_AGENT_ID", "fixed-agent")
    monkeypatch.setattr(native, "_services", lambda: pytest.fail("busy shutdown opened native services"))
    outcome = {}

    def holder():
        with lock:
            held.set()
            release.wait(3)

    def closing():
        start = time.monotonic()
        try:
            outcome["result"] = native.shutdown(timeout=timeout)
        except BaseException as error:
            outcome["error"] = error
        finally:
            outcome["elapsed"] = time.monotonic() - start
            finished.set()

    owner = threading.Thread(target=holder, daemon=True)
    caller = threading.Thread(target=closing, daemon=True)
    owner.start()
    assert held.wait(1)
    try:
        caller.start()
        returned_while_held = finished.wait(0.5)
        assert stop.is_set()
        # New operator-source reads fail before attempting the still-owned lock.
        with pytest.raises(native.AssistantSessionError) as denied:
            with native._source_command():
                pytest.fail("source read admitted after shutdown was requested")
        assert denied.value.code == "ASSISTANT_STOPPING"
    finally:
        release.set()
        owner.join(1)
        caller.join(1)
    assert returned_while_held, "shutdown waited for lock release beyond its admission budget"
    assert "error" not in outcome
    assert outcome["result"] == {"closed": False, "code": "NATIVE_SHUTDOWN_ADMISSION_BUSY"}
    assert outcome["elapsed"] <= timeout + 0.25
    assert native._STARTED is state
    assert native._SESSION_ID == "fixed-session" and native._AGENT_ID == "fixed-agent"
    # A later call can close normally once admission is available.
    monkeypatch.setattr(native, "_STARTED", False)
    assert native.shutdown(timeout=0) == {"closed": True}


@pytest.mark.parametrize("closed", [False, True])
def test_native_shutdown_lock_wait_consumes_the_original_drain_deadline(monkeypatch, closed):
    import threading
    from types import SimpleNamespace

    from core.assistant_runtime import native

    clock, acquired, released, deadlines, store_timeouts = [100.0], [], [], [], []
    shutdown_events = []

    class AdmissionLock:
        def acquire(self, blocking=True, timeout=-1):
            acquired.append((blocking, timeout))
            clock[0] += 0.4
            return True

        def release(self):
            released.append(True)

        def __enter__(self):
            self.acquire()

        def __exit__(self, *_):
            self.release()

    expected = {"closed": closed, "pendingExecutors": [] if closed else ["owned-work"]}
    sessions = SimpleNamespace(
        record_restart_resume_pending=lambda: shutdown_events.append("record_resume"),
        stop_session_service_admission=lambda: shutdown_events.append("stop_admission"),
        request_stop_session_turn=lambda *args, **kwargs: None,
        shutdown_session_service=lambda *, deadline: deadlines.append(deadline) or expected,
        SessionNotFoundError=type("MissingSession", (Exception,), {}),
    )
    runtime = SimpleNamespace(shutdown_session_directory_runtime=lambda *, timeout: store_timeouts.append(timeout))
    monkeypatch.setattr(native, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(native, "_LOCK", AdmissionLock())
    monkeypatch.setattr(native, "_STOP_REQUESTED", threading.Event())
    monkeypatch.setattr(native, "_STARTED", True)
    monkeypatch.setattr(native, "_SESSION_ID", "fixed-session")
    monkeypatch.setattr(native, "_AGENT_ID", "fixed-agent")
    monkeypatch.setattr(native, "_services", lambda: (None, None, sessions, runtime))
    assert native.shutdown(timeout=1.0) == expected
    assert shutdown_events == ["record_resume", "stop_admission"]
    assert acquired == [(True, pytest.approx(1.0))]
    assert deadlines == [pytest.approx(101.0)]
    assert store_timeouts == ([pytest.approx(0.6)] if closed else [])
    assert released == [True]
    assert native._STARTED is (not closed)
    assert native._SESSION_ID == ("" if closed else "fixed-session")


def test_native_shutdown_releases_admission_lock_when_the_existing_owner_raises(monkeypatch):
    import threading

    from core.assistant_runtime import native

    lock = threading.Lock()
    monkeypatch.setattr(native, "_LOCK", lock)
    monkeypatch.setattr(native, "_STOP_REQUESTED", threading.Event())
    monkeypatch.setattr(native, "_STARTED", True)
    monkeypatch.setattr(native, "_services", lambda: (_ for _ in ()).throw(RuntimeError("owned shutdown failed")))
    with pytest.raises(RuntimeError, match="owned shutdown failed"):
        native.shutdown(timeout=0)
    assert lock.acquire(blocking=False)
    lock.release()
    assert native._STARTED is True


@pytest.mark.parametrize("expected", [None, {}, {"turnId": "x"},
                                      {"turnId": "x", "headId": "h", "ledgerSeq": True, "agentId": "a"}])
def test_native_continuation_rejects_missing_or_malformed_snapshot(assistant_command_session, expected):
    native, _, _, _, scheduled, _ = assistant_command_session
    with pytest.raises(native.AssistantSessionError) as error:
        native.continue_turn("c", expected)
    assert error.value.code == "SESSION_INVALID"
    assert not scheduled


def test_launcher_assistant_own_session_can_continue_without_a_model_worker(tmp_path):
    _run(tmp_path, """
        import os
        from pathlib import Path
        from core.assistant_runtime import native
        from core.chat.conversation_branches import analyze_conversation_branches
        from core.chat.conversation_ledger import append_conversation_event, load_conversation_events
        from core.web.services import session_service as sessions
        root = Path(os.environ['VIBELUTION_ASSISTANT_NATIVE_ROOT'])
        try:
            assistant = native.bootstrap(root)['assistant']
            sid = assistant['directSessionId']
            scheduled = []
            sessions._SESSION_EXECUTOR.submit = lambda *args, **kwargs: scheduled.append((args, kwargs))
            append_conversation_event(root, sid, 'stopped-turn', 'turn_started', status='running')
            append_conversation_event(root, sid, 'stopped-turn', 'user_message', payload={'content': 'original request'})
            append_conversation_event(root, sid, 'stopped-turn', 'turn_interrupted', status='stopped')
            before = load_conversation_events(root, sid)
            expected = {'turnId': 'stopped-turn', 'headId': analyze_conversation_branches(before).active_leaf_id,
                        'ledgerSeq': before[-1].sequence, 'agentId': assistant['agentId']}
            first = native.continue_turn('own-continue-1', expected)
            again = native.continue_turn('own-continue-1', expected)
            assert first['accepted'] is True and first['sessionId'] == sid
            assert first['turnId'] == again['turnId'] != 'stopped-turn'
            assert len(scheduled) == 1
            assert load_conversation_events(root, sid)[:len(before)] == before
            sessions._set_session_running(sid, False)
        finally:
            native.shutdown()
    """, config_text=TEST_MODEL_CONFIG)


@pytest.fixture
def native_source(tmp_path, monkeypatch):
    import threading
    from types import SimpleNamespace
    from core.assistant_runtime import native
    from core.chat import turn_journal
    real_load = turn_journal.load_turn_events

    runtime = {"agentId": "assistant-a", "sessionId": "own-session", "turnId": "turn-a"}
    def event(kind, sequence, *, turn_id="turn-a", **changes):
        if kind == "turn_started":
            changes.setdefault("payload", {"agentId": "assistant-a", "source": "raw"})
        else:
            changes.setdefault("payload", {"content": "只回复 E3_RECEIPT_3E159D2DFC294ED1",
                                           "source": "raw", "metadata": {"clientSubmissionId": "operator-1"}})
        return SimpleNamespace(event_type=kind, turn_id=turn_id, session_id="own-session", event_id="event-" + str(sequence),
            sequence=sequence, source="submit_session_message", source_kind=changes.pop("source_kind", ""),
            correlation_id="operator-1", visible_in_model=True, **changes)
    events = [event("turn_started", 1), event("user_message", 2)]
    directory = SimpleNamespace(PROJECT_ROOT=tmp_path, current_agent_runtime=lambda: dict(runtime))
    sessions = SimpleNamespace(PROJECT_ROOT=tmp_path, SessionNotFoundError=type("Missing", (Exception,), {}),
        SessionBusyError=type("Busy", (Exception,), {}), SessionValidationError=type("Invalid", (Exception,), {}))
    opened = SimpleNamespace(directory_store_project_root=lambda: tmp_path, get_open_directory_store=lambda: object())
    monkeypatch.setattr(native, "assistant_native_root", lambda: tmp_path)
    monkeypatch.setattr(native, "_STARTED", True)
    monkeypatch.setattr(native, "_STOP_REQUESTED", threading.Event())
    monkeypatch.setattr(native, "_AGENT_ID", "assistant-a")
    monkeypatch.setattr(native, "_SESSION_ID", "own-session")
    monkeypatch.setattr(native, "_services", lambda: (directory, None, sessions, opened))
    monkeypatch.setattr(native, "_projection", lambda: pytest.fail("source read entered projection/repair"))
    reads = []
    monkeypatch.setattr(turn_journal, "load_turn_events", lambda root, session: reads.append((root, session)) or events)
    return SimpleNamespace(native=native, runtime=runtime, directory=directory, sessions=sessions, opened=opened,
        events=events, event=event, reads=reads, root=tmp_path, real_load=real_load)


def test_native_source_reads_only_admitted_fixed_operator_event(native_source):
    env = native_source
    result = env.native.read_task_source(dict(env.runtime))
    assert result == {**env.runtime, "eventId": "event-2", "content": "只回复 E3_RECEIPT_3E159D2DFC294ED1"}
    assert env.reads == [(env.root, "own-session")]


def test_recent_operator_messages_return_newest_first_and_skip_machine_turns(native_source):
    env = native_source
    env.events.append(env.event("turn_started", 4, turn_id="turn-new"))
    env.events.append(env.event("user_message", 5, turn_id="turn-new", timestamp="2026-12-17T01:02:03Z"))
    env.events.append(env.event("turn_started", 6, turn_id="turn-machine"))
    env.events.append(env.event("user_message", 7, turn_id="turn-machine", timestamp="2026-12-17T01:02:04Z",
                                source_kind="proactive"))
    env.events.append(env.event("turn_started", 8, turn_id="turn-patrol"))
    env.events.append(env.event("user_message", 9, turn_id="turn-patrol", timestamp="2026-12-17T01:02:05Z",
                                payload={"content": "巡检唤醒", "source": "proactive",
                                         "metadata": {"clientSubmissionId": "patrol-1", "kind": "proactive",
                                                      "proactive": True}}))
    env.runtime["turnId"] = "turn-patrol"
    messages = env.native.read_recent_operator_messages(dict(env.runtime))
    assert [row["turnId"] for row in messages] == ["turn-new", "turn-a"]
    assert messages[0]["timestampMs"] is not None
    assert messages[0]["content"] == "只回复 E3_RECEIPT_3E159D2DFC294ED1"
    assert messages[0]["eventId"] == "event-5" and messages[0]["agentId"] == "assistant-a"


def test_recent_operator_messages_refuse_a_settled_current_turn(native_source):
    env = native_source
    env.events.append(env.event("turn_completed", 3))
    with pytest.raises(env.native.AssistantSessionError) as error:
        env.native.read_recent_operator_messages(dict(env.runtime))
    assert error.value.code == "TASK_SOURCE_TURN_SETTLED"


@pytest.mark.parametrize("change", ["runtime_agent", "runtime_session", "runtime_turn", "empty_turn", "root", "role", "unstarted"])
def test_native_source_identity_denied_before_journal_access(native_source, monkeypatch, change):
    env = native_source
    supplied = dict(env.runtime)
    if change.startswith("runtime_"):
        supplied[{"runtime_agent": "agentId", "runtime_session": "sessionId", "runtime_turn": "turnId"}[change]] = "other"
    elif change == "empty_turn":
        supplied["turnId"] = ""
    elif change == "root":
        env.directory.PROJECT_ROOT = env.root / "other"
    elif change == "role":
        monkeypatch.setattr(env.native, "assistant_native_root", lambda: (_ for _ in ()).throw(RuntimeError("not assistant")))
    else:
        monkeypatch.setattr(env.native, "_STARTED", False)
    with pytest.raises(env.native.AssistantSessionError):
        env.native.read_task_source(supplied)
    assert not env.reads


@pytest.mark.parametrize("change", ["terminal", "other_turn", "duplicate", "proactive", "actor", "imported", "no_submission", "other_start_agent", "metadata_turn", "start_submission"])
def test_native_source_rejects_nonoperator_or_noncurrent_events(native_source, change):
    env = native_source
    user = env.events[1]
    if change == "terminal":
        env.events.append(env.event("turn_completed", 3))
    elif change == "other_turn":
        user.turn_id = "other"
    elif change == "duplicate":
        env.events.append(env.event("user_message", 3))
    elif change == "proactive":
        user.source_kind = "proactive"
    elif change == "actor":
        user.payload["metadata"]["actor"] = "other-agent"
    elif change == "imported":
        user.source = "legacy_import"
    elif change == "no_submission":
        user.payload["metadata"] = {}
    elif change == "metadata_turn":
        user.payload["metadata"]["turnId"] = "other"
    elif change == "start_submission":
        env.events[0].correlation_id = "other-submission"
    else:
        env.events[0].payload["agentId"] = "other-agent"
    with pytest.raises(env.native.AssistantSessionError):
        env.native.read_task_source(dict(env.runtime))


def test_native_original_source_reference_reads_original_after_new_turn(native_source):
    env = native_source
    original = env.native.read_task_source(dict(env.runtime))
    env.events.append(env.event("turn_completed", 3))
    env.events.extend([env.event("turn_started", 4, turn_id="turn-new"), env.event("user_message", 5, turn_id="turn-new")])
    env.runtime["turnId"] = "turn-new"
    assert env.native.read_task_source(dict(env.runtime), source_ref=original) == original


def test_native_source_real_journal_keeps_exact_bytes_without_hydration(native_source, monkeypatch):
    from core.chat import turn_journal
    env = native_source
    path = env.root / "turn_journal.jsonl"
    monkeypatch.setattr(turn_journal, "turn_journal_path", lambda *_args: path)
    monkeypatch.setattr(turn_journal, "load_turn_events", env.real_load)
    text = "🧭原文 e\u0301：E3_RECEIPT_3E159D2DFC294ED1\r\n只做原任务"
    turn_journal.append_turn_events(env.root, "own-session", "turn-a", [
        {"event_type": "turn_started", "source": "submit_session_message", "correlation_id": "operator-real",
         "payload": {"agentId": "assistant-a", "source": "raw"}},
        {"event_type": "user_message", "source": "submit_session_message", "correlation_id": "operator-real",
         "payload": {"content": text, "source": "raw", "metadata": {"clientSubmissionId": "operator-real", "turnId": "turn-a"}}},
    ])
    before = path.read_bytes()
    result = env.native.read_task_source(dict(env.runtime))
    assert result["content"] == text and path.read_bytes() == before


@pytest.mark.anyio
async def test_native_source_context_survives_worker_to_host_loop_portal(native_source, monkeypatch):
    import asyncio
    from contextvars import ContextVar
    from core.assistant_runtime.actions import bind_actions, execute_action, unbind_actions
    from core.assistant_runtime.dispatch import DispatchService
    from core.chat import turn_journal

    env = native_source
    actor = ContextVar("trusted_source_test_actor", default={})
    observed, starts = [], []
    def current_runtime():
        observed.append(dict(actor.get()))
        return dict(actor.get())
    env.directory.current_agent_runtime = current_runtime
    path = env.root / "portal_journal.jsonl"
    monkeypatch.setattr(turn_journal, "turn_journal_path", lambda *_args: path)
    monkeypatch.setattr(turn_journal, "load_turn_events", env.real_load)
    marker = "E3_RECEIPT_3E159D2DFC294ED1"
    turn_journal.append_turn_events(env.root, "own-session", "turn-a", [
        {"event_type": "turn_started", "source": "submit_session_message", "correlation_id": "operator-portal",
         "payload": {"agentId": "assistant-a", "source": "raw"}},
        {"event_type": "user_message", "source": "submit_session_message", "correlation_id": "operator-portal",
         "payload": {"content": "委派开始：只回复 " + marker + "。委派结束", "source": "raw",
                     "metadata": {"clientSubmissionId": "operator-portal", "turnId": "turn-a"}}},
    ])
    class Client:
        async def diagnostics(self):
            return {}
        async def start_task(self, **kwargs):
            starts.append(kwargs)
            return {"taskId": "native-portal", "status": "running"}
    service = DispatchService(env.root / "profile", {"target": env.root / "project"}, client_factory=lambda *_args, **_kwargs: Client())
    bind_actions(service, asyncio.get_running_loop())
    token = actor.set(dict(env.runtime))
    before = path.read_bytes()
    try:
        result = await asyncio.to_thread(execute_action, "dispatch", {"project_id": "target", "agent_id": "coder",
            "dispatch_id": "portal-source", "task_source": {"start_after": "委派开始：", "end_before": "。委派结束"}},
            runtime=dict(env.runtime))
        assert result["nativeTaskId"] == "native-portal"
        assert observed == [env.runtime] and starts[0]["task"] == "只回复 " + marker
        assert actor.get() == env.runtime and path.read_bytes() == before
    finally:
        actor.reset(token)
        unbind_actions(service)
    with pytest.raises(env.native.AssistantSessionError):
        env.native.read_task_source(dict(env.runtime))


@pytest.mark.anyio
@pytest.mark.parametrize("stopping", [False, True], ids=["busy", "shutdown_waiting_worker"])
async def test_native_source_busy_refuses_without_blocking_host_loop_or_writes(native_source, stopping):
    import asyncio
    import threading
    import time
    from core.assistant_runtime.dispatch import DispatchError, DispatchService

    env = native_source
    held, release = threading.Event(), threading.Event()
    def shutdown_owner():
        with env.native._LOCK:
            if stopping:
                env.native._STOP_REQUESTED.set()
            held.set()
            release.wait(2)
    owner = threading.Thread(target=shutdown_owner)
    owner.start()
    assert held.wait(1)
    # Bounded fail-safe permits the old blocking implementation to finish so
    # RED diagnoses the cycle rather than hanging the test process.
    watchdog = threading.Timer(1, release.set)
    watchdog.start()
    clients = []
    service = DispatchService(env.root / "profile", {"target": env.root / "project"},
        client_factory=lambda *_args, **_kwargs: clients.append(True) or pytest.fail("busy source reached SDK"))
    async def ping():
        await asyncio.sleep(0.01)
        return time.monotonic()
    before = time.monotonic()
    try:
        pending = asyncio.create_task(service.dispatch_from_source("target", agent_id="coder", dispatch_id="busy-source",
            runtime=dict(env.runtime), task_source={}))
        probe = asyncio.create_task(ping())
        with pytest.raises(DispatchError) as denied:
            await pending
        probe_at = await probe
        assert denied.value.code == ("ASSISTANT_STOPPING" if stopping else "TASK_SOURCE_BUSY")
        assert probe_at - before < 0.5 and time.monotonic() - before < 0.5
        assert not clients and not env.reads and not list((env.root / "profile").rglob("*.json"))
    finally:
        release.set()
        watchdog.cancel()
        owner.join(timeout=2)
        assert not owner.is_alive()


def test_native_source_stop_between_precheck_and_acquire_is_refused_and_released(native_source, monkeypatch):
    import threading
    env = native_source
    actual, held = threading.RLock(), []
    class ShutdownRaceLock:
        def acquire(self, *, blocking):
            assert blocking is False
            acquired = actual.acquire(blocking=False)
            held.append(acquired)
            env.native._STOP_REQUESTED.set()
            return acquired
        def release(self):
            actual.release()
            held.pop()
    monkeypatch.setattr(env.native, "_LOCK", ShutdownRaceLock())
    with pytest.raises(env.native.AssistantSessionError) as error:
        env.native.read_task_source(dict(env.runtime))
    assert error.value.code == "ASSISTANT_STOPPING" and not env.reads and held == []


@pytest.mark.anyio
async def test_native_source_journal_io_does_not_block_host_event_loop(native_source, monkeypatch):
    import asyncio
    import threading
    import time
    from core.assistant_runtime.dispatch import DispatchService
    from core.chat import turn_journal
    env = native_source
    entered, release = threading.Event(), threading.Event()
    def slow_journal(*_args):
        entered.set()
        release.wait(2)
        return env.events
    monkeypatch.setattr(turn_journal, "load_turn_events", slow_journal)
    class Client:
        async def diagnostics(self):
            return {}
        async def start_task(self, **_kwargs):
            return {"taskId": "native-source-io", "status": "running"}
    service = DispatchService(env.root / "profile", {"target": env.root / "project"}, client_factory=lambda *_args, **_kwargs: Client())
    watchdog = threading.Timer(1, release.set)
    watchdog.start()
    before = time.monotonic()
    pending = asyncio.create_task(service.dispatch_from_source("target", agent_id="coder", dispatch_id="source-io",
        runtime=dict(env.runtime), task_source={}))
    try:
        assert await asyncio.to_thread(entered.wait, 1)
        await asyncio.sleep(0.01)
        assert time.monotonic() - before < 0.5 and not pending.done()
        release.set()
        assert (await pending)["nativeTaskId"] == "native-source-io"
    finally:
        release.set()
        watchdog.cancel()
        if not pending.done():
            await pending


def test_fixed_assistant_model_bridge_uses_real_owner_whitelist_and_readback(tmp_path):
    config = TEST_MODEL_CONFIG.replace("[llm.profiles.primary]", '''
[llm.providers.local.models.other]
upstream_id = "other"
label = "Other"
enabled = true
context_window = 8192
[llm.providers.local.models.disabled]
upstream_id = "disabled"
label = "Disabled"
enabled = false
context_window = 8192
[llm.profiles.primary]''')
    _run(tmp_path, '''
        import json
        from core.assistant_runtime import native
        from core.infrastructure.native_runtime import assistant_native_root
        from core.web.services import personal_assistant_service as personal, session_service as sessions
        from core.web.services.session import journal_bridge

        assistant = native.bootstrap(assistant_native_root())["assistant"]
        sid = assistant["directSessionId"]
        before = journal_bridge.load_session_conversation_events_snapshot(sid, project_root=sessions.PROJECT_ROOT)
        real_options = sessions.get_session_llm_options
        def options(session_id):
            result = real_options(session_id)
            for choice in result["choices"]:
                choice["apiKey"] = "PRIVATE_MODEL_CREDENTIAL"
            return result
        sessions.get_session_llm_options = options
        settings = native.assistant_settings()
        assert settings["modelId"] == "local/test"
        enabled = {row["modelId"]: row["providerEnabled"] for row in settings["modelChoices"]}
        assert enabled["local/test"] is True
        assert enabled["local/other"] is True
        assert "local/disabled" not in [row["modelId"] for row in settings["modelChoices"]]
        assert "PRIVATE_MODEL_CREDENTIAL" not in json.dumps(settings)

        def rejected(model_id, code):
            try:
                native.set_model(model_id)
            except native.AssistantSessionError as exc:
                assert exc.code == code, exc.code
            else:
                raise AssertionError("model change should have been refused")
            assert native.assistant_settings()["modelId"] == "local/test"

        for model_id in ("", "local/test\\n", "local/unknown", "local/disabled"):
            rejected(model_id, "ASSISTANT_MODEL_INVALID")
        def unavailable(session_id):
            result = options(session_id)
            for choice in result["choices"]:
                if choice["modelId"] == "local/other":
                    choice["missingApiKey"] = True
            return result
        sessions.get_session_llm_options = unavailable
        rejected("local/other", "ASSISTANT_MODEL_INVALID")
        sessions.get_session_llm_options = options
        with sessions._RUNNING_SESSIONS_LOCK:
            sessions._SESSION_ACTIVE_TURN_IDS[sid] = "running-turn"
        rejected("local/other", "ASSISTANT_MODEL_BUSY")
        with sessions._RUNNING_SESSIONS_LOCK:
            sessions._SESSION_ACTIVE_TURN_IDS.pop(sid)

        agent_id = native._AGENT_ID
        native._AGENT_ID = "another-agent"
        try:
            native.set_model("local/other")
        except native.AssistantSessionError as exc:
            assert exc.code == "ASSISTANT_IDENTITY_INVALID"
        else:
            raise AssertionError("identity rebinding was admitted")
        native._AGENT_ID = agent_id
        assert native.set_model("local/other") == {"modelId": "local/other"}
        assert personal.get_personal_assistant_settings()["settings"]["model"]["currentModelId"] == "local/other"
        assert native.identity()["assistant"]["agentId"] == agent_id
        assert native.identity()["assistant"]["directSessionId"] == sid
        assert journal_bridge.load_session_conversation_events_snapshot(sid, project_root=sessions.PROJECT_ROOT) == before
        native.shutdown()
    ''', config_text=config)


def test_lock_hold_observation_warns_only_over_threshold(monkeypatch, caplog):
    import logging
    import time

    from core.assistant_runtime import native

    assert native.LOCK_HOLD_WARN_SECONDS == 1.0
    monkeypatch.setattr(native, "LOCK_HOLD_WARN_SECONDS", 0.02)

    def hold_warnings():
        return [record for record in caplog.records
                if record.levelno == logging.WARNING
                and "assistant_native_lock_hold" in record.getMessage()]

    with caplog.at_level(logging.WARNING, logger="core.assistant_runtime.native"):
        with native._measured_lock("identity"):
            pass  # a fast critical section stays quiet
        assert hold_warnings() == []
        with native._measured_lock("get_detail"):
            time.sleep(0.05)
    warnings = hold_warnings()
    assert len(warnings) == 1
    message = warnings[0].getMessage()
    assert "operation=get_detail" in message
    assert int(message.split("held_ms=")[1]) >= 20


def test_identity_entry_reports_a_slow_critical_section(monkeypatch, caplog):
    import logging
    import time

    from core.assistant_runtime import native

    monkeypatch.setattr(native, "LOCK_HOLD_WARN_SECONDS", 0.02)
    monkeypatch.setattr(native, "_projection", lambda: time.sleep(0.05) or {"assistant": {}})
    with caplog.at_level(logging.WARNING, logger="core.assistant_runtime.native"):
        assert native.identity() == {"assistant": {}}
    messages = [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING]
    assert any("assistant_native_lock_hold" in message and "operation=identity" in message for message in messages)


def test_fixed_session_head_switch_rebases_the_active_path(assistant_command_session, tmp_path, monkeypatch):
    from core.chat.conversation_branches import analyze_conversation_branches
    from core.chat.conversation_ledger import append_conversation_event, load_conversation_events

    native, sessions, sid, _, scheduled, _ = assistant_command_session
    # A real fork first: regenerate old-turn the way the shared service does —
    # an append-only regenerate marker, then the rerun turn events.
    events = load_conversation_events(tmp_path, sid)
    old_start_index = next(index for index, event in enumerate(events) if event.turn_id == "old-turn")
    fork_event_id = events[old_start_index - 1].event_id
    replaced_user_event_id = next(event.event_id for event in events if event.turn_id == "old-turn"
                                  and event.event_type == "user_message")
    append_conversation_event(tmp_path, sid, "new-turn", "branch_rebase", status="recorded",
                              payload={"operation": "regenerate", "branchId": "branch-regen-1",
                                       "fromEventId": fork_event_id, "replacedTurnIds": ["old-turn"],
                                       "baseMessageId": replaced_user_event_id},
                              parent_event_id=fork_event_id, visible_in_model=False,
                              projection_kind="session_branch_rebase")
    for kind, payload in (("turn_started", {}), ("user_message", {"content": "follow-up"}),
                          ("assistant_message", {"content": "second answer"}), ("turn_completed", {})):
        append_conversation_event(tmp_path, sid, "new-turn", kind, payload=payload, status="")
    events = load_conversation_events(tmp_path, sid)
    view = analyze_conversation_branches(events)
    # The head-select target is the superseded answer's node, exactly the node
    # id a version chip carries in the projection.
    superseded_answer = next(event.event_id for event in events if event.turn_id == "old-turn"
                             and event.event_type == "assistant_message")
    superseded_node = view.node_id_by_event[superseded_answer]
    superseded_leaf = view.default_leaf_ids[superseded_node]
    assert view.nodes.get(superseded_leaf) is not None
    assert view.active_leaf_id != superseded_leaf
    result = native.switch_head(superseded_answer)
    assert result["id"] == sid and result["messages"]
    # The rebase truncates the follow-up turn: no projected message may still
    # come from new-turn, while seeded fixture rows keep their own turn ids.
    assert all(message.get("turnId") != "new-turn" for message in result["messages"])
    rebased = analyze_conversation_branches(load_conversation_events(tmp_path, sid))
    assert rebased.active_leaf_id == superseded_leaf
    rebases = [event for event in load_conversation_events(tmp_path, sid)
               if event.event_type == "branch_rebase" and (event.payload or {}).get("operation") == "head_select"]
    assert len(rebases) == 1
    assert not scheduled


def test_fixed_session_regenerate_reruns_the_fixed_user_request(assistant_command_session, tmp_path, monkeypatch):
    from core.chat.conversation_ledger import load_conversation_events

    native, sessions, sid, _, scheduled, _ = assistant_command_session
    detail = native.get_detail(sid)
    # Regenerate reruns only the latest user request, exactly like the chat page.
    user_message_id = [message["id"] for message in detail["messages"] if message["role"] == "user"][-1]
    first = native.regenerate(user_message_id, "regen-1")
    assert first["id"] == sid
    assert len(scheduled) == 1 and scheduled[0]["raw_user_message"] == "original request"
    # Journal idempotency: the same submission id replays the accepted turn
    # snapshot instead of scheduling a second rerun.
    again = native.regenerate(user_message_id, "regen-1")
    assert again["id"] == sid
    assert len(scheduled) == 1
    users = [event for event in load_conversation_events(tmp_path, sid) if event.event_type == "user_message"]
    assert users[-1].correlation_id == "regen-1"


def test_fixed_session_submit_carries_reference_chips_to_the_journal(assistant_command_session, tmp_path):
    from core.chat.conversation_ledger import load_conversation_events

    native, sessions, sid, _, scheduled, _ = assistant_command_session
    # Message references resolve at submit time against the projected message
    # ids, so the chip quotes a real timeline message of the fixed session.
    detail = native.get_detail(sid)
    quoted = next(message for message in detail["messages"] if message["role"] == "assistant")
    reference = {"kind": "message", "referenceId": f"message:{quoted['id']}", "sourceSessionId": sid,
                 "sourceMessageId": quoted["id"], "quote": "partial answer", "title": "quoted"}
    receipt = native.submit("参考这条", "send-refs", None, [reference])
    assert len(scheduled) == 1
    users = [event for event in load_conversation_events(tmp_path, sid) if event.event_type == "user_message"]
    assert users[-1].correlation_id == "send-refs"
    carried = users[-1].payload.get("references")
    assert isinstance(carried, list) and carried and carried[0]["referenceId"] == f"message:{quoted['id']}"


def _seed_assistant_native_queue(sessions, root, session_id):
    state = sessions.load_session_chat_state(root, session_id)
    state["queued_turns"] = [{"id": f"queued-{name}", "content": name, "status": "queued",
                              "attachments": [], "references": []} for name in ("one", "two", "three")]
    sessions.save_session_chat_state(root, session_id, state)


def test_fixed_session_queue_edits_use_the_native_persisted_rows(assistant_command_session, tmp_path, monkeypatch):
    from core.web.services.session.queued_turns import list_session_queued_turns

    native, sessions, sid, _, scheduled, _ = assistant_command_session
    monkeypatch.setattr(sessions, "_schedule_session_queued_turn_drain", lambda _: None)
    _seed_assistant_native_queue(sessions, tmp_path, sid)
    edited = native.update_queued_turn("queued-two", content="updated", position=1)["queuedTurns"]
    assert [row["id"] for row in edited] == ["queued-two", "queued-one", "queued-three"]
    assert edited[0]["content"] == "updated"
    assert edited == list_session_queued_turns(sid)
    paused = native.update_queued_turn("queued-two", status="paused")["queuedTurns"]
    assert paused[0]["status"] == "paused"
    resumed = native.update_queued_turn("queued-two", status="queued")["queuedTurns"]
    assert [row["id"] for row in resumed] == ["queued-one", "queued-three", "queued-two"]
    remaining = native.remove_queued_turn("queued-three")["queuedTurns"]
    assert [row["id"] for row in remaining] == ["queued-one", "queued-two"]
    assert remaining == list_session_queued_turns(sid)
    # The native owner refuses a repeat withdrawal rather than inventing a receipt.
    with pytest.raises(native.AssistantSessionError, match="SESSION_INVALID"):
        native.remove_queued_turn("queued-three")
    assert not scheduled


def test_fixed_session_send_now_preserves_native_idempotency_and_stale_stop_rollback(
        assistant_command_session, tmp_path, monkeypatch):
    from core.web.services.session.queued_turns import list_session_queued_turns

    native, sessions, sid, _, scheduled, _ = assistant_command_session
    monkeypatch.setattr(sessions, "_schedule_session_queued_turn_drain", lambda _: None)
    _seed_assistant_native_queue(sessions, tmp_path, sid)
    stops = []

    def stop(session_id, **kwargs):
        stops.append((session_id, kwargs))
        if kwargs["expected_turn_id"] != "running-turn":
            raise sessions.SessionBusyError("The observed turn changed")
        return {"stopRequested": True}

    monkeypatch.setattr(sessions, "request_stop_session_turn", stop)
    result = native.send_now_queued_turn("queued-two", expected_turn_id="running-turn")
    assert result["stopRequested"] is True
    assert result["queuedTurns"][0]["id"] == "queued-two"
    assert result["queuedTurns"][0]["sendNow"] is True
    repeat = native.send_now_queued_turn("queued-two", expected_turn_id="running-turn")
    assert repeat["stopRequested"] is False
    assert repeat["queuedTurns"] == result["queuedTurns"]
    assert stops == [(sid, {"expected_turn_id": "running-turn", "fast_ack": True})]
    before = list_session_queued_turns(sid)
    with pytest.raises(native.AssistantSessionError, match="SESSION_CONFLICT"):
        native.send_now_queued_turn("queued-three", expected_turn_id="stale-turn")
    after = list_session_queued_turns(sid)
    assert [row["id"] for row in after] == [row["id"] for row in before]
    assert not next(row for row in after if row["id"] == "queued-three").get("sendNow")
    assert not scheduled


@pytest.mark.parametrize("snapshot_running,new_turn_starts", [(True, True), (False, True), (False, False)])
def test_host_send_now_snapshot_fence_preserves_native_queue_transaction(
        assistant_command_session, tmp_path, monkeypatch, snapshot_running, new_turn_starts):
    from fastapi.testclient import TestClient
    from core.assistant_runtime.host import create_app
    from core.web.services.session.queued_turns import list_session_queued_turns

    native, sessions, sid, _, _, identity = assistant_command_session
    monkeypatch.setattr(sessions, "_schedule_session_queued_turn_drain", lambda _: None)
    _seed_assistant_native_queue(sessions, tmp_path, sid)
    observed = sessions.SessionTurnControl(session_id=sid, turn_id="observed-turn")
    newer = sessions.SessionTurnControl(session_id=sid, turn_id="newer-turn")
    current_controller = observed if snapshot_running else None
    expectations = []
    monkeypatch.setattr(sessions, "_is_session_running", lambda _: current_controller is not None)
    monkeypatch.setattr(sessions, "_get_session_turn_control", lambda _: current_controller)
    monkeypatch.setattr(newer, "request_stop", lambda *_: pytest.fail("a stale send-now must not stop the new turn"))

    class Owner:
        def bootstrap(self):
            return {"assistant": identity}

        def get_detail(self):
            nonlocal current_controller
            detail = {"id": sid, "activeTurnId": current_controller.turn_id if current_controller else None}
            if new_turn_starts:
                current_controller = newer
            return detail

        def send_now_queued_turn(self, queued_turn_id, *, expected_turn_id):
            expectations.append(expected_turn_id)
            return native.send_now_queued_turn(queued_turn_id, expected_turn_id=expected_turn_id)

        def shutdown(self):
            pass

    with TestClient(create_app(native=Owner(), token="private-test-token"), base_url="http://127.0.0.1",
                    headers={"Authorization": "Bearer private-test-token"}) as client:
        response = client.post("/api/assistant/queued-turns/send-now", json={"queuedTurnId": "queued-two"})
        if new_turn_starts:
            assert response.status_code == 409 and response.json()["detail"]["code"] == "SESSION_CONFLICT"
        else:
            assert response.status_code == 202 and response.json()["stopRequested"] is True
    assert len(expectations) == 1
    if snapshot_running:
        assert expectations == ["observed-turn"]
    else:
        assert expectations[0].startswith("assistant-idle-")
    assert not newer.snapshot().get("stopRequested")
    rows = list_session_queued_turns(sid)
    if new_turn_starts:
        assert current_controller is newer
        assert [row["id"] for row in rows] == ["queued-one", "queued-two", "queued-three"]
        assert not any(row.get("sendNow") for row in rows)
    else:
        assert current_controller is None
        assert [row["id"] for row in rows] == ["queued-two", "queued-one", "queued-three"]
        assert rows[0]["sendNow"] is True


def test_idle_send_now_keeps_deferred_proactive_scheduler_entry(assistant_command_session, tmp_path, monkeypatch):
    from core.web.services.session_turn_scheduler import SessionTurnScheduler

    native, sessions, sid, _, _, _ = assistant_command_session
    monkeypatch.setattr(sessions, "_schedule_session_queued_turn_drain", lambda _: None)
    _seed_assistant_native_queue(sessions, tmp_path, sid)
    scheduler = SessionTurnScheduler(
        agent_key_for_context=lambda _: "assistant", max_active_per_agent=1, now=lambda: 1.0,
        record_event=lambda *args: None, mark_queued=lambda *args: None, mark_dequeued=lambda *args: None,
        is_session_running=lambda _: False, is_session_turn_current=lambda *_: True,
    )
    monkeypatch.setattr(sessions, "_SESSION_TURN_SCHEDULER", scheduler)
    scheduler.schedule({"session_id": "other-session", "turn_id": "busy-turn"}, submit=lambda _: None, release=lambda _: None)
    deferred = {"session_id": sid, "turn_id": "deferred-patrol", "turn_control": None,
                "_scheduler_deferred_session_admission": True}
    scheduler.schedule(deferred, submit=lambda _: None, release=lambda _: None)

    result = native.send_now_queued_turn("queued-two", expected_turn_id="assistant-idle-" + "a" * 32)
    assert result["stopRequested"] and result["queuedTurns"][0]["id"] == "queued-two"
    assert not deferred.get("_scheduler_cancelled")
    assert scheduler.cancel_session_turn(sid, "deferred-patrol")


@pytest.mark.parametrize("operation", ["update_queued_turn", "remove_queued_turn", "send_now_queued_turn"])
@pytest.mark.parametrize("changed", ["directSessionId", "agentId"])
def test_fixed_session_queue_commands_refuse_rebinding(assistant_command_session, monkeypatch, operation, changed):
    from core.web.services.session import queued_turns

    native, _, _, _, _, identity = assistant_command_session
    identity[changed] = "replacement"
    native_owner = operation.replace("_queued_turn", "_session_queued_turn")
    monkeypatch.setattr(queued_turns, native_owner, lambda *_, **__: pytest.fail("rebound queue command admitted"))
    with pytest.raises(native.AssistantSessionError, match="ASSISTANT_IDENTITY_INVALID"):
        getattr(native, operation)("queued-one")


@pytest.mark.parametrize("operation,kwargs", [
    ("update_queued_turn", {"content": 7}), ("update_queued_turn", {"content": "x" * 64001}),
    ("update_queued_turn", {"position": True}), ("update_queued_turn", {"position": 0}),
    ("update_queued_turn", {"position": 1.5}), ("update_queued_turn", {"position": 2**53}),
    ("update_queued_turn", {"status": "starting"}), ("update_queued_turn", {"status": []}),
    ("send_now_queued_turn", {"expected_turn_id": "../foreign"}),
    ("send_now_queued_turn", {"expected_turn_id": None}),
    ("send_now_queued_turn", {"expected_turn_id": "running-turn\n"}),
])
def test_queue_invalid_fields_never_open_native_services(monkeypatch, operation, kwargs):
    from core.assistant_runtime import native

    monkeypatch.setattr(native, "_services", lambda: pytest.fail("invalid queue request reached native services"))
    with pytest.raises(native.AssistantSessionError, match="SESSION_INVALID"):
        getattr(native, operation)("queued-one", **kwargs)


@pytest.mark.parametrize("operation", ["update_queued_turn", "remove_queued_turn", "send_now_queued_turn"])
@pytest.mark.parametrize("row_id", [None, "", "../foreign", "queued-one\n", "q" * 161])
def test_queue_invalid_ids_never_open_native_services(monkeypatch, operation, row_id):
    from core.assistant_runtime import native

    monkeypatch.setattr(native, "_services", lambda: pytest.fail("invalid queue ID reached native services"))
    with pytest.raises(native.AssistantSessionError, match="SESSION_INVALID"):
        getattr(native, operation)(row_id)


def test_fixed_session_guidance_records_safe_and_interrupt_modes(assistant_command_session, tmp_path, monkeypatch):
    from core.chat.conversation_ledger import load_conversation_events

    native, sessions, sid, _, scheduled, _ = assistant_command_session
    # Guidance steers a running turn, exactly the composer's running state.
    controller = sessions.SessionTurnControl(session_id=sid, turn_id="running-turn")
    monkeypatch.setattr(sessions, "_get_session_turn_control", lambda _: controller)
    monkeypatch.setattr(sessions, "_is_session_running", lambda _: True)
    result = native.guidance("先核对当前结论", "safe")
    assert result["id"] == sid
    interrupt = native.guidance("停下当前步骤", "interrupt")
    assert interrupt["id"] == sid
    events = load_conversation_events(tmp_path, sid)
    guidance_events = [event for event in events if event.event_type == "user_message"
                       and isinstance(event.payload, dict)
                       and isinstance(event.payload.get("metadata"), dict)
                       and event.payload["metadata"].get("kind") in {"user_guidance", "user_interrupt_guidance"}]
    kinds = [event.payload["metadata"]["kind"] for event in guidance_events]
    assert kinds == ["user_guidance", "user_interrupt_guidance"]
    assert [event.payload["content"] for event in guidance_events] == ["先核对当前结论", "停下当前步骤"]
    assert not scheduled


def test_fixed_session_guidance_validates_input_and_mode(assistant_command_session, monkeypatch):
    native, sessions, _, _, scheduled, _ = assistant_command_session
    for content, mode in ((None, "safe"), ("   ", "safe"), ("x" * 64001, "safe"),
                          ("引导", None), ("引导", ""), ("引导", "unsafe"), ("引导", 7)):
        with pytest.raises(native.AssistantSessionError) as error:
            native.guidance(content, mode)
        assert error.value.code == "SESSION_INVALID"
    assert not scheduled


@pytest.mark.parametrize("changed", ["directSessionId", "agentId"])
def test_fixed_session_guidance_refuses_identity_rebinding(assistant_command_session, monkeypatch, changed):
    native, sessions, _, _, scheduled, identity = assistant_command_session
    identity[changed] = "replacement"
    monkeypatch.setattr(sessions, "submit_session_guidance",
                        lambda *_: pytest.fail("rebound guidance admitted"))
    with pytest.raises(native.AssistantSessionError) as error:
        native.guidance("引导", "safe")
    assert error.value.code == "ASSISTANT_IDENTITY_INVALID"
    assert not scheduled


def test_fixed_session_regenerate_validates_input(assistant_command_session, monkeypatch):
    native, sessions, _, _, scheduled, _ = assistant_command_session
    for message_id, request_id in ((None, "r"), ("   ", "r"), ("x" * 161, "r"),
                                   ("m", None), ("m", ""), ("m", "x" * 129), ("m", "has space")):
        with pytest.raises(native.AssistantSessionError) as error:
            native.regenerate(message_id, request_id)
        assert error.value.code == "SESSION_INVALID"
    with pytest.raises(native.AssistantSessionError) as error:
        native.regenerate("missing-message", "regen-x")
    assert error.value.code in {"SESSION_INVALID", "SESSION_NOT_FOUND"}
    assert not scheduled


@pytest.mark.parametrize("changed", ["directSessionId", "agentId"])
def test_fixed_session_regenerate_refuses_identity_rebinding(assistant_command_session, monkeypatch, changed):
    native, sessions, _, _, scheduled, identity = assistant_command_session
    identity[changed] = "replacement"
    monkeypatch.setattr(sessions, "regenerate_session_message",
                        lambda *_: pytest.fail("rebound regenerate admitted"))
    with pytest.raises(native.AssistantSessionError) as error:
        native.regenerate("m", "regen-x")
    assert error.value.code == "ASSISTANT_IDENTITY_INVALID"
    assert not scheduled


def test_fixed_session_head_switch_validates_input_and_busy_state(assistant_command_session, monkeypatch):
    native, sessions, sid, _, scheduled, _ = assistant_command_session
    for bad in ("", "   ", "x" * 201, 7, None):
        with pytest.raises(native.AssistantSessionError) as error:
            native.switch_head(bad)
        assert error.value.code == "SESSION_INVALID"
    monkeypatch.setattr(sessions, "_is_session_running", lambda _: True)
    with pytest.raises(native.AssistantSessionError) as error:
        native.switch_head("missing-node")
    assert error.value.code == "SESSION_CONFLICT"
    assert not scheduled


@pytest.mark.parametrize("changed", ["directSessionId", "agentId"])
def test_fixed_session_head_switch_refuses_identity_rebinding(assistant_command_session, monkeypatch, changed):
    native, sessions, _, _, scheduled, identity = assistant_command_session
    identity[changed] = "replacement"
    monkeypatch.setattr(sessions, "load_session_chat_state",
                        lambda *_: pytest.fail("rebound head switch admitted"))
    with pytest.raises(native.AssistantSessionError) as error:
        native.switch_head("any-node")
    assert error.value.code == "ASSISTANT_IDENTITY_INVALID"
    assert not scheduled


def test_patrol_can_only_rehydrate_its_own_failed_dispatch(native_source, monkeypatch):
    from types import SimpleNamespace
    from core.assistant_runtime import patrol

    env = native_source
    reference = {**env.runtime, "eventId": "event-2"}
    env.runtime["turnId"] = "patrol-turn"
    monkeypatch.setattr(patrol, "owner", lambda: SimpleNamespace(
        current_failed_dispatch=lambda runtime, key: key == "failed-one"))
    # A patrol turn may verify an already-recorded operator basis...
    assert env.native.read_task_source(env.runtime, source_ref=reference)["eventId"] == "event-2"
    # ...but rehydrating a failed dispatch stays limited to its own failures.
    with pytest.raises(env.native.AssistantSessionError):
        env.native.read_task_source(env.runtime, source_ref=reference, failed_dispatch="different")
    assert env.native.read_task_source(env.runtime, source_ref=reference,
        failed_dispatch="failed-one")["eventId"] == "event-2"


def test_dispatch_task_candidates_come_only_from_recorded_tool_call_arguments(native_source):
    import json
    from types import SimpleNamespace

    env = native_source
    started = {"action": "dispatch", "parameters": {
        "project_id": "p", "agent_id": "coder", "dispatch_id": "target", "task": "只读检查任务"}}
    manage_started = {"action": "dispatch_write", "arguments_json": json.dumps(
        {"project_id": "p", "dispatch_id": "target", "task": "写入任务"}, ensure_ascii=False)}

    def tool_event(kind, sequence, name, arguments, *, session_id="own-session", turn_id="turn-a", payload=None):
        return SimpleNamespace(
            event_type=kind, turn_id=turn_id, session_id=session_id,
            event_id=f"event-{sequence}", sequence=sequence, source="session_ui_capture",
            source_kind="", correlation_id="call-1", visible_in_model=True,
            payload=payload if payload is not None else {"toolCall": {"name": name, "arguments": arguments}},
        )

    valid_start = tool_event("tool_call_started", 12, "personal_assistant_action_tool", started)
    valid_start.payload["toolCall"]["result"] = "SECRET_TOOL_OUTPUT"
    env.events[:] = [
        tool_event("tool_call_started", 3, "personal_assistant_action_tool",
                   {"action": "dispatch", "parameters": {"dispatch_id": "target", "task": "其他会话任务"}},
                   session_id="other-session"),
        tool_event("tool_call_started", 4, "personal_assistant_action_tool",
                   {"action": "dispatch", "parameters": {"dispatch_id": "other", "task": "别的编号"}}),
        tool_event("tool_call_started", 5, "personal_assistant_action_tool",
                   {"action": "receipt", "parameters": {"dispatch_id": "target", "task": "别的动作"}}),
        tool_event("tool_call_started", 6, "personal_assistant_action_tool",
                   {"action": "dispatch_write", "parameters": {"dispatch_id": "target", "task": "错误工具形状"}}),
        tool_event("tool_call_started", 7, "personal_assistant_action_tool",
                   {"action": "dispatch", "parameters": {"dispatch_id": "target", "task": "   "}}),
        tool_event("tool_call_started", 8, "personal_assistant_action_tool", None,
                   payload={"toolCall": {"name": "personal_assistant_action_tool", "arguments": "{}"}}),
        tool_event("tool_result", 9, "personal_assistant_action_tool", None, payload={"toolCall": "bad-shape"}),
        tool_event("tool_call_started", 10, "personal_assistant_action_tool", None, payload={"toolCall": None}),
        tool_event("tool_call_started", 11, "personal_assistant_manage_tool",
                   {"action": "dispatch_write", "arguments_json": "{broken"}),
        SimpleNamespace(event_type="user_message", turn_id="turn-a", session_id="own-session",
                        event_id="event-13", sequence=13, source="submit_session_message", source_kind="",
                        correlation_id="operator-1", visible_in_model=True,
                        payload={"content": "SECRET_USER_TEXT"}),
        valid_start,
        tool_event("tool_result", 14, "personal_assistant_action_tool",
                   {"action": "dispatch", "parameters": {
                       "project_id": "p", "agent_id": "coder", "dispatch_id": "target", "task": "只读检查任务"}}),
        tool_event("tool_call_started", 15, "personal_assistant_manage_tool", manage_started),
        tool_event("tool_result", 16, "personal_assistant_manage_tool", manage_started),
    ]
    env.runtime["turnId"] = "turn-new"
    candidates = env.native.read_dispatch_task_from_journal(dict(env.runtime), "target")
    assert candidates == ["只读检查任务", "写入任务"]
    encoded = json.dumps(candidates, ensure_ascii=False)
    assert "SECRET" not in encoded and "其他会话任务" not in encoded and "别的编号" not in encoded


def test_dispatch_task_candidates_reuse_source_identity_and_turn_gates(native_source, monkeypatch):
    from types import SimpleNamespace

    env = native_source
    event = SimpleNamespace(
        event_type="tool_call_started", turn_id="turn-a", session_id="own-session",
        event_id="event-3", sequence=3, source="session_ui_capture", source_kind="",
        correlation_id="call-1", visible_in_model=True,
        payload={"toolCall": {"name": "personal_assistant_action_tool", "arguments": {
            "action": "dispatch", "parameters": {"dispatch_id": "target", "task": "只读检查任务"}}}})
    env.events[:] = [event]
    env.runtime["turnId"] = "turn-new"
    assert env.native.read_dispatch_task_from_journal(dict(env.runtime), "target") == ["只读检查任务"]
    for bad_runtime in ({**env.runtime, "agentId": "other"}, {**env.runtime, "sessionId": "other"},
                        {**env.runtime, "turnId": "other"}):
        with pytest.raises(env.native.AssistantSessionError) as error:
            env.native.read_dispatch_task_from_journal(bad_runtime, "target")
        assert error.value.code == "TASK_SOURCE_IDENTITY_INVALID"
    assert env.native.read_dispatch_task_from_journal(dict(env.runtime), "") == []
    assert env.native.read_dispatch_task_from_journal(dict(env.runtime), "bad id") == []
    monkeypatch.setattr(env.native, "assistant_native_root",
                        lambda: (_ for _ in ()).throw(RuntimeError("not assistant")))
    with pytest.raises(env.native.AssistantSessionError) as error:
        env.native.read_dispatch_task_from_journal(dict(env.runtime), "target")
    assert error.value.code == "TASK_SOURCE_IDENTITY_INVALID"
    monkeypatch.setattr(env.native, "assistant_native_root", lambda: env.root)
    env.events.append(env.event("turn_completed", 20, turn_id="turn-new"))
    with pytest.raises(env.native.AssistantSessionError) as error:
        env.native.read_dispatch_task_from_journal(dict(env.runtime), "target")
    assert error.value.code == "TASK_SOURCE_TURN_SETTLED"


@pytest.mark.anyio
async def test_authored_read_only_recovery_uses_real_fixed_journal_tool_arguments(native_source):
    import json
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from tests.test_assistant_runtime_dispatch import ClientProbe, adapter

    env = native_source
    task = "整理一份只读检查报告"
    env.events[1].timestamp = datetime.now(timezone.utc).isoformat()
    tool_payload = {"toolCall": {"name": "personal_assistant_action_tool", "arguments": {
        "action": "dispatch", "parameters": {
            "project_id": "project-a", "agent_id": "coder", "dispatch_id": "journal-recovery", "task": task}}}}
    for sequence, kind in ((3, "tool_call_started"), (4, "tool_result")):
        env.events.append(SimpleNamespace(
            event_type=kind, turn_id="turn-a", session_id="own-session",
            event_id=f"event-{sequence}", sequence=sequence, source="session_ui_capture",
            source_kind="", correlation_id="call-1", visible_in_model=True,
            payload={**tool_payload, "toolCall": {**tool_payload["toolCall"], "result": "SECRET_RESULT"}}))
    probe = ClientProbe()
    service = adapter(env.root, probe)
    await service.dispatch_from_source("project-a", agent_id="coder", dispatch_id="journal-recovery",
        runtime=dict(env.runtime), title="authored title", task=task)
    assert task not in service._path("journal-recovery").read_text(encoding="utf-8")
    row = service._read("journal-recovery")
    assert row["sourceRef"]["turnId"] == env.runtime["turnId"]
    row["receipt"].update(status="failed", error={"code": "PROVIDER_QUOTA_EXHAUSTED"})
    service._save(row)
    retry = service._public(row)["modelRecovery"]
    assert "task" not in retry["retryParameters"]
    args = dict(retry["retryParameters"], runtime=dict(env.runtime))
    args.pop("wait_for_result_seconds", None)
    restarted = adapter(env.root, probe)
    result = await restarted.dispatch_from_source(**args)
    assert result["retryOf"] == "journal-recovery" and result["nativeTaskId"] == "eat-1"
    starts = [body for name, body in probe.calls if name == "start"]
    assert [body["task"] for body in starts] == [task, task]
    assert task not in json.dumps(result, ensure_ascii=False)
    assert task not in restarted._path("journal-recovery").read_text(encoding="utf-8")
    assert "SECRET_RESULT" not in str(result)


def test_provider_switch_end_to_end_uses_the_idle_owner_and_refreshes_catalogue(tmp_path):
    _run(tmp_path, """
        import secrets
        from fastapi.testclient import TestClient
        from core.assistant_runtime.host import NativeFacade, create_app
        from core.infrastructure.native_runtime import assistant_native_root
        from core.web.services import session_service as sessions

        owner = NativeFacade(assistant_native_root())
        token = secrets.token_hex(32)
        app = create_app(native=owner, token=token)
        with TestClient(app, base_url="http://127.0.0.1", headers={"Authorization": "Bearer " + token}) as client:
            sid = owner.assistant["directSessionId"]
            def enabled():
                response = client.get("/api/assistant/providers")
                assert response.status_code == 200
                return response.json()["providers"][0]["enabled"]

            def update(value):
                return client.post("/api/assistant/provider-enabled", json={"providerId": "local", "enabled": value})

            assert enabled() is True
            assert owner.identity()["settings"]["modelChoices"][0]["providerEnabled"] is True
            with sessions._RUNNING_SESSIONS_LOCK:
                sessions._SESSION_ACTIVE_TURN_IDS[sid] = "busy"
            try:
                assert update(False).status_code == 409
                assert enabled() is True
            finally:
                with sessions._RUNNING_SESSIONS_LOCK:
                    sessions._SESSION_ACTIVE_TURN_IDS.pop(sid)
            assert update(False).status_code == 200 and enabled() is False
            assert not any(item["providerEnabled"] for item in owner.identity()["settings"]["modelChoices"])
            assert update(True).status_code == 200 and enabled() is True
            assert owner.identity()["settings"]["modelChoices"][0]["providerEnabled"] is True
    """, config_text=TEST_MODEL_CONFIG)
