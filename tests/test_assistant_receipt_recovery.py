"""Historical observation recovers facts without grants, execution or charges."""
from __future__ import annotations

import asyncio
import copy
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.assistant_runtime import migration_io
from core.assistant_runtime.dispatch import DispatchError
from core.assistant_runtime.management import ManagementAdapter
from core.assistant_runtime.receipt_recovery import parameter_fingerprint
from core.assistant_runtime.team_task_cards import read_team_task_cards
from core.chat.conversation_store import ConversationStore
from scripts import recover_assistant_receipts
from tests.test_assistant_flow_result import flow_env
from tests.test_external_management_team import env
from tests.test_external_management_team_result import result_env
from tests.test_conversation_store import _create_agent
from tests.test_assistant_management_watch import dispatch_setup, watch, refresh, install_context
from tests.test_assistant_runtime_patrol import isolated_target_directory

# The recovery tool writes through the Windows-only pinned-target primitives.
pytestmark = pytest.mark.skipif(os.name != "nt", reason="native pinned target writes require Windows")


@pytest.fixture
def recovery(flow_env, monkeypatch, tmp_path_factory):
    import config.public_config as config
    c = flow_env
    from core.web.services.team_workflow.generic.service import digest
    c.run["attempts"][-1]["promptHash"] = digest(c.events[0]["payload"]["content"])
    c.save_run()
    root = c.env.root
    monkeypatch.setattr(config, "CONFIG_PATH", root / "config.toml")
    profile = root / "profile"
    calls = []

    async def forbidden(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("Recovery must not contact or start a backend")

    binding = lambda _: (1, root)
    authorize = lambda _, scope: ("current-grant", scope)
    adapter = ManagementAdapter(profile, {"p": root}, forbidden, read_binding=binding, read_authorization=authorize)
    path = adapter._root / (adapter._key("p", "flow_start", c.request_id) + ".json")
    path.parent.mkdir(parents=True)
    association = {"schemaVersion": 1, "fingerprint": parameter_fingerprint(c.parameters),
                   "reference": {"projectId": "p", "action": "flow_start", "requestId": c.request_id}}
    path.write_text(json.dumps(association), encoding="utf-8")
    args = {"action": "flow_start", "arguments_json": json.dumps({"project_id": "p",
            "request_id": c.request_id, **c.parameters})}
    ack = {"projectId": "p", "status": "completed", "action": "flow_start", "requestId": c.request_id,
           "verified": True, "flow": {"source": "native-flow-definition", "action": "flow_start",
           "verified": True, "teamId": c.query["team_id"], "flowId": c.query["flow_id"],
           "runId": c.query["run_id"], "revision": 1, "status": "running"}}
    events = [
        {"eventId": "e1", "sessionId": "source-session", "turnId": "source-turn", "sequence": 1,
         "eventType": "assistant_message", "payload": {"text": c.env.args[0]}},
        {"eventId": "e2", "sessionId": "source-session", "turnId": "source-turn", "sequence": 2,
         "eventType": "tool_call_started", "payload": {"toolCall": {"name": "personal_assistant_manage_tool",
         "callId": "call-1", "arguments": args, "status": "running"}}},
        {"eventId": "e3", "sessionId": "source-session", "turnId": "source-turn", "sequence": 3,
         "eventType": "tool_result", "payload": {"toolCall": {"name": "personal_assistant_manage_tool",
         "callId": "call-1", "arguments": args, "status": "done", "result": json.dumps(ack)}}},
    ]
    journal = profile / "data/workspace/sessions/source-session/turn_journal.jsonl"
    journal.parent.mkdir(parents=True)
    def save_events():
        journal.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
    save_events()
    database = root / "chat/conversations.sqlite3"
    store = ConversationStore(database)
    store.open()
    try:
        revision = _create_agent(store, c.runtime["agentId"])
        store.repository.create_session(session_id=c.runtime["id"], agent_id=c.runtime["agentId"],
            agent_config_revision_id=revision, title="Existing result").result(timeout=5)
        store.repository.upsert_session_runtime_state(c.runtime["id"], c.runtime).result(timeout=5)
    finally:
        store.close()
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path_factory.getbasetemp()))
    backup = (tmp_path_factory.getbasetemp() / "Vibelution/assistant-receipt-recovery"
              / tmp_path_factory.mktemp("backup-id").name)
    backup.mkdir(parents=True)
    if os.name != "nt":
        monkeypatch.setattr(recover_assistant_receipts, "pinned_target_directory", isolated_target_directory(backup))
        monkeypatch.setattr(migration_io, "pinned_target_directory", isolated_target_directory(profile))

    def run(**kwargs):
        return recover_assistant_receipts.reconcile(profile, root, "p", "source-session", backup_dir=backup, **kwargs)
    return SimpleNamespace(c=c, adapter=adapter, path=path, profile=profile, calls=calls, run=run,
                           events=events, save_events=save_events, backup=backup, binding=binding)


def snapshot(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_recovered_native_run_is_observation_only_in_both_patrol_lanes(recovery):
    from core.assistant_runtime.runtime_watch import RuntimeWatchObserver, _reference
    r = recovery
    assert r.run(apply=True)["requests"][0]["state"] == "recovered"
    run = r.c.run
    identity = ("p", "team_run", run["id"], run["teamId"], run["flow"]["id"])
    assert r.adapter.runtime_observation_only(*identity)
    for field in (2, 3, 4):
        different = list(identity)
        different[field] = "unrelated"
        assert not r.adapter.runtime_observation_only(*different)
    assert not r.adapter.runtime_observation_only("p", "research_run", *identity[2:])
    r.adapter._read_authorization = lambda *args: (_ for _ in ()).throw(ValueError("revoked"))
    assert r.adapter.runtime_observation_only(*identity)
    dispatch = SimpleNamespace(management=r.adapter, _project_read_binding=r.binding)
    observer = RuntimeWatchObserver(dispatch, r.profile)
    row = {"kind": "team_run", "resourceId": identity[2], "teamId": identity[3], "flowId": identity[4],
           "status": "failed", "revision": "1"}
    assert observer._observe("p", row, "binding", 10000) == []
    observer._pass_guards["p"] = observer._guard("p")
    old = observer._event(_reference("p", row), "terminal", "failed", ["old"], "binding")
    assert not observer.current(old)
    assert not r.calls


def test_unrelated_bad_or_removed_associations_do_not_suppress_new_runs(recovery, monkeypatch):
    r = recovery
    r.run(apply=True)
    broken = r.adapter._root / ("a" * 64 + ".json")
    broken.write_text("{broken", encoding="utf-8")
    vanished = r.adapter._root / ("b" * 64 + ".json")
    vanished.write_text("{}", encoding="utf-8")
    read = r.adapter._read
    def during_cleanup(path):
        if path == vanished:
            path.unlink(missing_ok=True)
        return read(path)
    monkeypatch.setattr(r.adapter, "_read", during_cleanup)
    run = r.c.run
    assert not r.adapter.runtime_observation_only("p", "team_run", "new-run", run["teamId"], run["flow"]["id"])
    assert r.adapter.runtime_observation_only("p", "team_run", run["id"], run["teamId"], run["flow"]["id"])


def test_explicit_backfill_covers_old_links_and_cleaned_tombstones_without_source(recovery, monkeypatch):
    from scripts.recover_assistant_receipts import backfill_observations
    from core.assistant_runtime.dispatch import DispatchService
    r = recovery
    r.run(apply=True)
    run = r.c.run
    args = ("p", run["id"], run["teamId"], run["flow"]["id"])
    marker, _ = r.adapter._runtime_observation_path(*args)
    marker.unlink()
    before = r.path.read_bytes()
    monkeypatch.setattr("scripts.recover_assistant_receipts.read_flow_observation", lambda *a, **kw: pytest.fail("source read"))
    assert backfill_observations(r.profile, r.c.env.root, "p")["observations"] == 1
    assert not marker.exists()
    assert backfill_observations(r.profile, r.c.env.root, "p", apply=True)["complete"]
    assert r.path.read_bytes() == before and r.adapter.runtime_observation_only("p", "team_run", *args[1:])
    marker.unlink()
    tombstone = r.adapter._root / "cleanup_tombstones" / r.path.name
    tombstone.parent.mkdir()
    tombstone.write_text(json.dumps({"schemaVersion": 1, "kind": "team_run", "projectId": "p",
        "projectBinding": DispatchService._binding(r.c.env.root), "originAction": "flow_start",
        "requestId": r.c.request_id, "runId": args[1], "teamId": args[2], "flowId": args[3]}))
    r.path.unlink()
    assert backfill_observations(r.profile, r.c.env.root, "p", apply=True)["observations"] == 1
    marker.write_text("broken", encoding="utf-8")
    assert r.adapter.runtime_observation_only("p", "team_run", *args[1:])
    assert not r.adapter.runtime_observation_only("p", "team_run", "new-run", *args[2:])
    assert not ManagementAdapter(r.profile, {"p": r.c.env.root / "moved"}, None).runtime_observation_only("p", "team_run", *args[1:])
    assert not r.calls


def test_backfill_refuses_bad_old_state_without_publishing_markers(recovery):
    from scripts.recover_assistant_receipts import backfill_observations
    r = recovery
    r.run(apply=True)
    for path in (r.adapter._root / "runtime_observations").glob("*.json"):
        path.unlink()
    (r.adapter._root / ("a" * 64 + ".json")).write_text("broken", encoding="utf-8")
    with pytest.raises(ValueError):
        backfill_observations(r.profile, r.c.env.root, "p", apply=True)
    assert not list((r.adapter._root / "runtime_observations").glob("*.json"))


@pytest.mark.parametrize("fault", ["file", "enumeration", "binding", "action"])
def test_backfill_does_not_claim_complete_for_unreadable_or_invalid_tombstones(recovery, monkeypatch, fault):
    from scripts.recover_assistant_receipts import backfill_observations
    r = recovery
    r.run(apply=True)
    folder = r.adapter._root / "cleanup_tombstones"
    if fault == "file":
        folder.write_text("not a directory", encoding="utf-8")
    else:
        folder.mkdir()
        if fault == "enumeration":
            iterdir = Path.iterdir
            def denied(path):
                if path == folder:
                    raise PermissionError("cannot enumerate")
                return iterdir(path)
            monkeypatch.setattr(Path, "iterdir", denied)
        else:
            record = {"schemaVersion": 1, "kind": "team_run", "projectId": "p",
                      "projectBinding": "0" * 64, "originAction": "flow_start", "requestId": "old"}
            record.pop("projectBinding" if fault == "binding" else "originAction")
            (folder / ("a" * 64 + ".json")).write_text(json.dumps(record))
    stable = snapshot(r.profile)
    with pytest.raises((OSError, ValueError)):
        backfill_observations(r.profile, r.c.env.root, "p", apply=True)
    assert snapshot(r.profile) == stable


def test_backfill_includes_uppercase_extension_and_refuses_unidentified_history(recovery):
    from scripts.recover_assistant_receipts import backfill_observations
    from core.assistant_runtime.dispatch import DispatchService
    r = recovery
    r.run(apply=True)
    r.path.rename(r.path.with_suffix(".JSON"))
    assert backfill_observations(r.profile, r.c.env.root, "p")["observations"] == 1
    folder = r.adapter._root / "cleanup_tombstones"
    folder.mkdir()
    (folder / r.path.with_suffix(".JSON").name).write_text(json.dumps({"schemaVersion": 1,
        "kind": "team_run", "projectId": "p", "projectBinding": DispatchService._binding(r.c.env.root),
        "originAction": "flow_start", "requestId": r.c.request_id, "runId": None, "teamId": None, "flowId": None}))
    with pytest.raises(ValueError, match="observation_backfill_unconfirmed"):
        backfill_observations(r.profile, r.c.env.root, "p", apply=True)


@pytest.mark.parametrize("status", ["stopped", "failed", "running"])
def test_explicit_stopped_run_acknowledgment_never_recovers_an_association(recovery, status):
    from scripts.recover_assistant_receipts import acknowledge_stopped_run
    r = recovery
    r.c.run.update(status=status, stopRequested=status == "stopped")
    r.c.save_run()
    args = (r.profile, r.c.env.root, "p", r.c.run["teamId"], r.c.run["flow"]["id"], r.c.run["id"])
    native = r.c.run_path.read_bytes(), r.c.journal.read_bytes(), r.path.read_bytes()
    if status != "stopped":
        with pytest.raises(ValueError, match="stopped_run_unconfirmed"):
            acknowledge_stopped_run(*args, apply=True)
        assert not list((r.adapter._root / "runtime_observations").glob("*.json"))
    else:
        assert not acknowledge_stopped_run(*args)["associationRecovered"]
        assert not list((r.adapter._root / "runtime_observations").glob("*.json"))
        assert acknowledge_stopped_run(*args, apply=True)["applied"]
        assert r.adapter.runtime_observation_only("p", "team_run", args[-1], args[-3], args[-2])
        assert not r.adapter.runtime_observation_only("p", "team_run", "new-run", args[-3], args[-2])
    assert native == (r.c.run_path.read_bytes(), r.c.journal.read_bytes(), r.path.read_bytes())
    assert not r.calls


def test_stopped_acknowledgment_rechecks_source_before_publishing(recovery, monkeypatch):
    from scripts.recover_assistant_receipts import acknowledge_stopped_run
    from core.web.services.external_management.state_snapshot import ExistingStateSnapshot
    r = recovery
    r.c.run.update(status="stopped", stopRequested=True)
    r.c.save_run()
    read = ExistingStateSnapshot.read_json
    calls = []
    def changed(path, **kwargs):
        raw = read(path, **kwargs)
        if path == r.c.run_path:
            calls.append(path)
            if len(calls) > 1:
                raw["revision"] += 1
        return raw
    monkeypatch.setattr(ExistingStateSnapshot, "read_json", staticmethod(changed))
    with pytest.raises(ValueError, match="stopped_run_changed"):
        acknowledge_stopped_run(r.profile, r.c.env.root, "p", r.c.run["teamId"], r.c.run["flow"]["id"], r.c.run["id"], apply=True)
    assert not list((r.adapter._root / "runtime_observations").glob("*.json"))


def test_marker_precedes_link_and_failed_link_can_resume(recovery, monkeypatch):
    import scripts.recover_assistant_receipts as repair
    from core.assistant_runtime.migration_io import MigrationIOError
    r = recovery
    write = repair.atomic_write_json
    def interrupted(path, *args, **kwargs):
        if path == r.path:
            raise OSError("interrupted link publish")
        return write(path, *args, **kwargs)
    monkeypatch.setattr(repair, "atomic_write_json", interrupted)
    with pytest.raises(MigrationIOError, match="target_namespace_unavailable"):
        r.run(apply=True)
    run = r.c.run
    assert "flowObservation" not in json.loads(r.path.read_text())
    assert r.adapter.runtime_observation_only("p", "team_run", run["id"], run["teamId"], run["flow"]["id"])
    monkeypatch.setattr(repair, "atomic_write_json", write)
    assert r.run(apply=True)["requests"][0]["state"] == "recovered"
    stable = snapshot(r.profile)
    assert r.run(apply=True)["requests"][0]["state"] == "reused"
    assert snapshot(r.profile) == stable


def test_preview_and_repeated_refresh_use_original_result_without_any_backend(recovery):
    r = recovery
    from core.web.services.external_management.team_result import read_existing_attempt_result
    from core.web.services.external_management.state_snapshot import ExistingStateSnapshot
    state = ExistingStateSnapshot(r.c.env.root, SimpleNamespace(CONFIG_PATH=r.c.env.root / "config.toml"), pin_workspace=True)
    assert read_existing_attempt_result(state, r.c.env.root, r.c.run["attempts"][-1],
                                        verify_source=lambda: None)["text"] == "Verified result"
    before = snapshot(r.c.env.root)
    preview = r.run()
    assert preview["requests"][0]["resultState"] == "available"
    assert snapshot(r.c.env.root) == before
    assert r.run(apply=True)["requests"][0]["state"] == "recovered"
    stable = snapshot(r.c.env.root)
    for _ in range(2):
        # A new adapter models a fresh host; no source credentials are restored.
        adapter = ManagementAdapter(r.profile, {"p": r.c.env.root}, r.adapter._call, read_binding=r.binding,
                                    read_authorization=r.adapter._read_authorization)
        receipt = asyncio.run(adapter.receipt("p", action="flow_start", request_id=r.c.request_id))
        assert receipt["verified"] and receipt["flow"]["runId"] == r.c.run["id"]
        assert receipt["flow"]["status"] == "completed"
        result = asyncio.run(adapter.flow_result("p", request_id=r.c.request_id, **r.c.query))
        assert result["status"] == "available" and result["text"] == "Verified result"
        dispatch = SimpleNamespace(management=adapter, _project_read_binding=r.binding)
        cards = asyncio.run(read_team_task_cards(dispatch, {"agentId": "pa", "directSessionId": "s"}))
        assert cards["teamRuns"][0]["readState"] == "ready"
        assert cards["teamRuns"][0]["current"] == 2
        from core.assistant_runtime.team_patrol import TeamPatrolObserver
        assert asyncio.run(TeamPatrolObserver(dispatch).refresh()) == []
    assert r.run(apply=True)["requests"][0]["state"] == "reused"
    assert snapshot(r.c.env.root) == stable
    assert not r.calls
    assert len(list(r.backup.glob("*.json"))) == 1


@pytest.mark.parametrize("mutation", ["wrong_run", "wrong_parameters", "no_start", "wrong_project"])
def test_journal_claim_without_matching_native_cause_cannot_be_adopted(recovery, mutation):
    r = recovery
    tool = r.events[-1]["payload"]["toolCall"]
    if mutation == "wrong_run":
        result = json.loads(tool["result"])
        result["flow"]["runId"] = "run-" + "0" * 40
        tool["result"] = json.dumps(result)
    elif mutation == "wrong_parameters":
        args = copy.deepcopy(tool["arguments"])
        parameters = json.loads(args["arguments_json"])
        parameters["values"] = {"subject": "another task"}
        args["arguments_json"] = json.dumps(parameters)
        tool["arguments"] = args
        r.events[-2]["payload"]["toolCall"]["arguments"] = args
    elif mutation == "no_start":
        r.events.pop(-2)
    else:
        result = json.loads(tool["result"])
        result["projectId"] = "other"
        tool["result"] = json.dumps(result)
    r.save_events()
    before = r.path.read_bytes()
    assert r.run(apply=True)["planned"] == 0
    assert r.path.read_bytes() == before and not list(r.backup.iterdir()) and not r.calls


def test_retained_legacy_reference_can_be_recovered_but_no_new_id_is_created(recovery):
    r = recovery
    original = json.loads(r.path.read_text())
    original.pop("reference")
    r.path.write_text(json.dumps(original))
    assert r.run(apply=True)["planned"] == 1
    assert json.loads(r.path.read_text())["reference"]["requestId"] == r.c.request_id
    r.path.unlink()
    assert r.run(apply=True)["planned"] == 0 and not r.path.exists()


def test_cleanup_and_registry_change_fence_recovery_reads(recovery):
    r = recovery
    r.run(apply=True)
    count = 0
    def changed(_):
        nonlocal count
        count += 1
        return (count, r.c.env.root)
    r.adapter._read_binding = changed
    with pytest.raises(DispatchError, match="原始运行证据"):
        asyncio.run(r.adapter.receipt("p", action="flow_start", request_id=r.c.request_id))
    r.adapter._read_binding = r.binding
    marker = r.adapter._root / "cleanup_tombstones" / r.path.name
    marker.parent.mkdir()
    marker.write_text("{}")
    with pytest.raises(DispatchError):
        asyncio.run(r.adapter.flow_result("p", request_id=r.c.request_id, **r.c.query))
    assert not r.calls


def test_observation_does_not_bypass_original_write_identity(recovery):
    r = recovery
    r.run(apply=True)
    writes = []
    class Client:
        management_epoch = "rotated"
        async def management_action(self, **kw):
            writes.append(kw)
    async def call(_, method, **kwargs):
        return await method(Client())
    r.adapter._call = call
    with pytest.raises(DispatchError) as failure:
        asyncio.run(r.adapter.invoke("p", action="flow_start", request_id=r.c.request_id, parameters=r.c.parameters))
    assert failure.value.code == "ORIGINAL_MANAGEMENT_IDENTITY_UNAVAILABLE" and not writes


def test_current_native_read_scope_and_revocation_are_not_bypassed(recovery, monkeypatch):
    from core.assistant_runtime.receipt_recovery import authorize_read
    from core.web.services.external_management import service
    r = recovery
    credential = r.profile / "credential.json"
    credential.write_text(json.dumps({"projectRoot": str(r.c.env.root), "management": {
        "subjectId": r.c.env.args[0], "capability": r.c.env.args[1], "binding": r.c.env.payload["expected_binding"]}}))
    monkeypatch.setattr(service, "build_default_service", lambda _: r.c.env.service)
    assert authorize_read(r.c.env.root, credential, "teams:read")
    assert authorize_read(r.c.env.root, credential, "teams:results:read")
    native = r.c.env.service.store
    path = native.path("subjects", r.c.env.args[0])
    grant = native.read(path)
    grant["scopes"].remove("teams:results:read")
    native.write(path, grant)
    before = snapshot(r.c.env.root)
    with pytest.raises(DispatchError) as denied:
        authorize_read(r.c.env.root, credential, "teams:results:read")
    assert denied.value.code == "SCOPE_DENIED"
    assert authorize_read(r.c.env.root, credential, "teams:read")
    assert snapshot(r.c.env.root) == before
    grant["revoked"] = True
    native.write(path, grant)
    with pytest.raises(DispatchError) as revoked:
        authorize_read(r.c.env.root, credential, "teams:read")
    assert revoked.value.code == "SUBJECT_REVOKED"


@pytest.mark.parametrize("route", ["canonical", "migrated", "legacy"])
def test_launcher_profile_override_cannot_replace_source_authority(tmp_path, monkeypatch, route):
    import os
    import subprocess
    import sys
    from core.assistant_runtime.receipt_recovery import authorize_read
    from core.web.services.external_management.service import build_default_service
    from vibelution_storage import resolve_project_storage_paths, storage_migration_state_path
    import config.public_config as config

    root = tmp_path / "project"
    (root / ".vibelution").mkdir(parents=True)
    (root / ".git").mkdir()
    (root / ".vibelution/project.json").write_text(json.dumps({"schemaVersion": 1, "projectId": "test-project"}))
    source = tmp_path / "source-data"
    own = tmp_path / "assistant/data"
    config_path = tmp_path / "operator.toml"
    config_path.write_text("[storage]\ndata_home = " + json.dumps(source.as_posix()) + "\n")
    monkeypatch.setattr(config, "CONFIG_PATH", config_path)
    monkeypatch.setenv("VIBELUTION_CONFIG_PATH", str(config_path))
    monkeypatch.setenv("VIBELUTION_PROJECTS_HOME", str(tmp_path / "projects"))
    monkeypatch.delenv("VIBELUTION_DATA_HOME", raising=False)
    paths = resolve_project_storage_paths(root)
    if route == "migrated":
        marker = storage_migration_state_path(paths)
        marker.parent.mkdir(parents=True)
        marker.write_text(json.dumps({"schemaVersion": 1, "status": "completed",
            "projectId": paths.project_id, "instanceId": paths.instance_id}))
    elif route == "legacy":
        (root / ".runtime").mkdir()
        (root / ".runtime/existing.json").write_text("{}")
    service = build_default_service(root)
    binding = service.binding()["binding"]
    grant = service.bind({"client_id": "source-reader", "expected_binding": binding, "scopes": ["teams:read"]})
    credential = tmp_path / "credential.json"
    credential.write_text(json.dumps({"projectRoot": str(root), "management": {
        "subjectId": grant["subject_id"], "capability": grant["subject_capability"], "binding": binding}}))
    own.mkdir(parents=True)
    (own / "host-state.json").write_text("{}")
    monkeypatch.setenv("VIBELUTION_PROCESS_ROLE", "launcher_assistant")
    monkeypatch.setenv("VIBELUTION_ASSISTANT_NATIVE_ROOT", str(own.parent))
    monkeypatch.setenv("VIBELUTION_DATA_HOME", str(own))
    monkeypatch.setattr("core.infrastructure.native_runtime.is_launcher_assistant_process", lambda: True)
    monkeypatch.setattr("core.infrastructure.native_runtime.assistant_native_root", lambda: own.parent)
    before = snapshot(tmp_path)
    assert authorize_read(root, credential, "teams:read")
    # Freeze the actual Launcher identity before any module imports, unlike a
    # pytest-process environment patch made after native_runtime was imported.
    probe = subprocess.run([sys.executable, "-c", """
import sys
from pathlib import Path
from core.infrastructure.native_runtime import is_launcher_assistant_process
from core.assistant_runtime.receipt_recovery import authorize_read, _source_read_context
from core.infrastructure.developer_sandbox import formal_workspace_path
root, credential, source = map(Path, sys.argv[1:])
assert is_launcher_assistant_process()
assert authorize_read(root, credential, 'teams:read')
with _source_read_context(root):
    assert formal_workspace_path(root) == source / 'workspace'
""", str(root), str(credential), str(source)], capture_output=True, text=True,
        timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert probe.returncode == 0, probe.stderr
    assert snapshot(tmp_path) == before
    assert os.environ["VIBELUTION_DATA_HOME"] == str(own)
    with pytest.raises(DispatchError) as denied:
        authorize_read(root, credential, "teams:results:read")
    assert denied.value.code == "SCOPE_DENIED"
    config_path.write_text("[storage]\ndata_home = " + json.dumps((tmp_path / "changed").as_posix()) + "\n")
    with pytest.raises(DispatchError) as changed:
        authorize_read(root, credential, "teams:read")
    assert changed.value.code == "TARGET_BINDING_CHANGED"
    config_path.write_text("[storage]\ndata_home = " + json.dumps(source.as_posix()) + "\n")
    from config.paths import resolve_configured_data_home
    assert resolve_configured_data_home(config_path=config_path) == source
    stamp = config_path.stat()
    text = config_path.read_bytes().replace(b"source-data", b"other--data")
    assert len(text) == stamp.st_size
    config_path.write_bytes(text)
    os.utime(config_path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    # Even when the existing generic resolver has a cached old value, this
    # read must authorize the exact bytes in its new pinned config snapshot.
    assert resolve_configured_data_home(config_path=config_path) == source
    with pytest.raises(DispatchError) as cached:
        authorize_read(root, credential, "teams:read")
    assert cached.value.code == "TARGET_BINDING_CHANGED"
    config_path.write_text("[storage]\ndata_home = " + json.dumps(own.as_posix()) + "\n")
    with pytest.raises(DispatchError) as overlap:
        authorize_read(root, credential, "teams:read")
    assert overlap.value.code == "SUBJECT_DENIED"
    config_path.write_text("[storage]\ndata_home = " + json.dumps(source.as_posix()) + "\n")
    native_grant_path = service.store.path("subjects", grant["subject_id"])
    native_grant = service.store.read(native_grant_path)
    native_grant["revoked"] = True
    service.store.write(native_grant_path, native_grant)
    with pytest.raises(DispatchError) as revoked:
        authorize_read(root, credential, "teams:read")
    assert revoked.value.code == "SUBJECT_REVOKED"


def test_launcher_source_context_rejects_inconsistent_sandbox_runtime(recovery, monkeypatch):
    from core.assistant_runtime.receipt_recovery import _source_read_context
    from dataclasses import replace
    from vibelution_storage import ProjectStoragePaths
    r = recovery
    root = r.c.env.root
    own = root / "profile/data"
    paths = ProjectStoragePaths(project_root=root, project_id="project", instance_id="test",
        projects_home=root, project_home=root, instance_home=root, data=root / "source",
        runtime=root / "native-runtime", logs=root / "logs", memory=root / "memory", cache=root / "cache")
    monkeypatch.setattr("core.infrastructure.native_runtime.is_launcher_assistant_process", lambda: True)
    monkeypatch.setattr("core.infrastructure.native_runtime.assistant_native_root", lambda: own.parent)
    routes = [paths]
    monkeypatch.setattr("core.assistant_runtime.history_preview._project_source_paths", lambda *a, **kw: routes[0])
    (root / "config.toml").write_text("[launcher.developer_mode]\nenabled = true\n")
    monkeypatch.setattr("core.infrastructure.developer_sandbox._formal_runtime_root", lambda _: root / "wrong-runtime")
    with pytest.raises(ValueError, match="sandbox runtime"):
        with _source_read_context(root):
            pytest.fail("Ambiguous runtime must not admit a source read")
    monkeypatch.setattr("core.infrastructure.developer_sandbox._formal_runtime_root", lambda _: paths.runtime)
    monkeypatch.setattr("core.infrastructure.developer_sandbox.existing_sandboxed_workspace_path",
                        lambda *a, **kw: root / "safe-sandbox/workspace")
    with _source_read_context(root) as resolver:
        assert resolver(root) == paths
        routes[0] = replace(paths, data=root / "changed")
        with pytest.raises(ValueError, match="route changed"):
            resolver(root)
        routes[0] = paths


@pytest.mark.parametrize("mutation", ["root_alias", "workspace_link", "sandbox_link"])
def test_launcher_source_context_rejects_root_alias_and_workspace_link(recovery, monkeypatch, mutation):
    import stat
    from core.assistant_runtime.receipt_recovery import _source_read_context
    from vibelution_storage import ProjectStoragePaths
    r = recovery
    root = r.c.env.root
    data = root / "source-data"
    data.mkdir()
    paths = ProjectStoragePaths(project_root=root, project_id="project", instance_id="test",
        projects_home=root, project_home=root, instance_home=root, data=data,
        runtime=root / "native-runtime", logs=root / "logs", memory=root / "memory", cache=root / "cache")
    monkeypatch.setattr("core.infrastructure.native_runtime.is_launcher_assistant_process", lambda: True)
    monkeypatch.setattr("core.infrastructure.native_runtime.assistant_native_root", lambda: r.profile)
    monkeypatch.setattr("core.assistant_runtime.history_preview._project_source_paths", lambda *a, **kw: paths)
    if mutation == "root_alias":
        monkeypatch.setattr("core.infrastructure.developer_sandbox._project_root", lambda _: root.parent)
        expected = "root is ambiguous"
    else:
        if mutation == "sandbox_link":
            (root / "config.toml").write_text("[launcher.developer_mode]\nenabled = true\n")
            monkeypatch.setattr("core.infrastructure.developer_sandbox._formal_runtime_root", lambda _: paths.runtime)
            (paths.runtime / "developer-mode").mkdir(parents=True)
            linked = paths.runtime / "developer-mode"
            monkeypatch.setattr("core.infrastructure.developer_sandbox._active_state_path", lambda _: linked / "active.json")
        else:
            linked = data / "workspace"
        original = Path.lstat
        def lstat(path, *args, **kwargs):
            if path == linked:
                return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0x400)
            return original(path, *args, **kwargs)
        monkeypatch.setattr(Path, "lstat", lstat)
        expected = "linked_source"
    with pytest.raises(ValueError, match=expected):
        with _source_read_context(root):
            pytest.fail("Ambiguous or linked source must not be admitted")


def test_old_workspace_attempt_requires_unchanged_pin_and_native_journal(recovery):
    r = recovery
    # Simulate an old path-derived key while retaining its exact Session cause.
    old_key = "gw-" + "a" * 48
    r.c.run["attempts"][-1]["key"] = old_key
    r.c.runtime["metadata"]["externalTaskId"] = old_key
    r.c.events[0]["correlationId"] = old_key
    r.c.save_run()
    r.c.save_events()
    from core.chat.conversation_store import runtime
    connection = runtime.connect(str(r.c.env.root / "chat/conversations.sqlite3"))
    connection.execute("UPDATE session_runtime_state SET payload_json=? WHERE session_id=?",
                       (json.dumps(r.c.runtime), r.c.runtime["id"]))
    connection.close()
    assert r.run(apply=True)["requests"][0]["resultState"] == "available"
    r.c.events[0]["correlationId"] = "another-task"
    r.c.save_events()
    with pytest.raises(DispatchError):
        asyncio.run(r.adapter.flow_result("p", request_id=r.c.request_id, **r.c.query))
    assert not r.calls


def test_changed_original_prompt_cannot_supply_a_historical_result(recovery):
    r = recovery
    r.run(apply=True)
    r.c.events[0]["payload"]["content"] = "Unrelated original task"
    r.c.save_events()
    with pytest.raises(DispatchError):
        asyncio.run(r.adapter.flow_result("p", request_id=r.c.request_id, **r.c.query))
    assert not r.calls


def test_backup_outside_explicit_task_namespace_is_rejected(recovery):
    r = recovery
    with pytest.raises(ValueError, match="backup_directory_not_task_owned"):
        recover_assistant_receipts.reconcile(r.profile, r.c.env.root, "p", "source-session", apply=True,
                                             backup_dir=r.c.env.root / "native-runtime/backups")
    assert "flowObservation" not in json.loads(r.path.read_text())


def test_missing_native_record_does_not_block_an_independent_receipt(recovery):
    from core.web.services.external_management.store import digest
    from core.web.services.team_workflow.generic import service as workflows
    r = recovery
    other = "another-original-request"
    association = r.adapter._root / (r.adapter._key("p", "flow_start", other) + ".json")
    association.write_bytes(r.path.read_bytes())
    started, result = copy.deepcopy(r.events[-2:])
    for event, sequence in ((started, 4), (result, 5)):
        event.update(eventId=f"e{sequence}", sequence=sequence)
        tool = event["payload"]["toolCall"]
        tool["callId"] = "call-other"
        args = json.loads(tool["arguments"]["arguments_json"])
        args["request_id"] = other
        tool["arguments"]["arguments_json"] = json.dumps(args)
    ack = json.loads(result["payload"]["toolCall"]["result"])
    request_key = digest([r.c.env.args[0], "flow_start", other])
    native = "ops-flow-" + digest([str(r.c.env.root), "flow_start", request_key])
    ack["requestId"] = other
    ack["flow"]["runId"] = "run-" + workflows.digest([r.c.query["flow_id"], native])[:40]
    result["payload"]["toolCall"]["result"] = json.dumps(ack)
    r.events.extend([started, result])
    r.save_events()
    report = r.run(apply=True)
    rows = {row["requestId"]: row for row in report["requests"]}
    assert rows[r.c.request_id]["state"] == "recovered"
    assert rows[other]["state"] == "unconfirmed"
    assert rows[other]["sourceError"] == "NATIVE_SOURCE_UNAVAILABLE"
    assert "flowObservation" not in json.loads(association.read_text())


@pytest.mark.parametrize("local_only", [False, True])
def test_recovered_terminal_reference_can_still_be_cleaned_without_touching_native(recovery, local_only):
    from core.assistant_runtime.task_cleanup import CleanupExecute, CleanupPreview, TaskCleanup
    r = recovery
    r.run(apply=True)
    before = r.c.run_path.read_bytes(), r.c.journal.read_bytes()
    identity = {"agentId": "pa", "directSessionId": "s"}
    dispatch = SimpleNamespace(management=r.adapter, _project_read_binding=r.binding,
                               _admitted_projects=lambda: {"p": r.c.env.root}, _binding=lambda _: "pinned-root")
    service = TaskCleanup(dispatch, lambda: identity)
    payload = CleanupPreview(**identity, targets=[{"kind": "team_run", "projectId": "p",
        "originAction": "flow_start", "requestId": r.c.request_id, "localOnly": local_only}])
    preview = asyncio.run(service.preview(payload))
    assert preview["items"][0]["status"] == "ready"
    result = asyncio.run(service.execute(CleanupExecute(**payload.model_dump(), fingerprint=preview["fingerprint"])))
    assert result["items"][0]["status"] == "deleted" and not r.path.exists(), json.dumps(result)
    assert r.run(apply=True)["planned"] == 0
    assert not r.path.exists() and before == (r.c.run_path.read_bytes(), r.c.journal.read_bytes())
    restarted = ManagementAdapter(r.profile, {"p": r.c.env.root}, None)
    run = r.c.run
    assert restarted.runtime_observation_only("p", "team_run", run["id"], run["teamId"], run["flow"]["id"])
    assert not restarted.runtime_observation_only("p", "team_run", "new-run", run["teamId"], run["flow"]["id"])
    assert not r.calls


def test_recovery_respects_the_same_per_association_lock_as_cleanup(recovery):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from core.infrastructure.file_lock import cross_process_file_lock
    r = recovery
    held, release = Event(), Event()
    def cleanup_critical_section():
        with cross_process_file_lock(r.path):
            held.set()
            assert release.wait(10)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(cleanup_critical_section)
        assert held.wait(5)
        try:
            with pytest.raises(TimeoutError):
                r.run(apply=True)
            assert "flowObservation" not in json.loads(r.path.read_text())
        finally:
            release.set()
        future.result(timeout=5)
    assert r.run(apply=True)["requests"][0]["state"] == "recovered"


@pytest.mark.parametrize("conflict", [False, True])
@pytest.mark.parametrize("local_only", [False, True])
def test_interrupted_cleanup_unlink_can_resume_only_with_matching_tombstone(recovery, monkeypatch, conflict, local_only):
    from core.assistant_runtime.task_cleanup import CleanupExecute, CleanupPreview, TaskCleanup
    r = recovery
    r.run(apply=True)
    identity = {"agentId": "pa", "directSessionId": "s"}
    dispatch = SimpleNamespace(management=r.adapter, _project_read_binding=r.binding,
        _admitted_projects=lambda: {"p": r.c.env.root}, _binding=lambda _: "pinned-root")
    service = TaskCleanup(dispatch, lambda: identity)
    payload = CleanupPreview(**identity, targets=[{"kind": "team_run", "projectId": "p",
        "originAction": "flow_start", "requestId": r.c.request_id, "localOnly": local_only,
        "teamId": r.c.query["team_id"], "flowId": r.c.query["flow_id"], "runId": r.c.query["run_id"]}])
    unlink = Path.unlink
    def interrupted(path, *args, **kwargs):
        if path == r.path:
            raise PermissionError("file still open")
        return unlink(path, *args, **kwargs)
    monkeypatch.setattr(Path, "unlink", interrupted)
    first = asyncio.run(service.preview(payload))
    result = asyncio.run(service.execute(CleanupExecute(**payload.model_dump(), fingerprint=first["fingerprint"])))
    assert result["items"][0]["status"] == "blocked" and r.path.exists()
    marker = r.adapter._root / "cleanup_tombstones" / r.path.name
    assert marker.exists()
    monkeypatch.setattr(Path, "unlink", unlink)
    if conflict:
        data = json.loads(marker.read_text())
        data["projectId"] = "someone-else"
        marker.write_text(json.dumps(data))
    second = asyncio.run(service.preview(payload))
    if conflict:
        assert second["items"][0]["status"] == "blocked" and r.path.exists()
    else:
        assert second["items"][0]["status"] == "ready"
        result = asyncio.run(service.execute(CleanupExecute(**payload.model_dump(), fingerprint=second["fingerprint"])))
        assert result["items"][0]["status"] == "deleted" and not r.path.exists()
    assert not r.calls


def test_unreadable_result_database_does_not_block_verified_progress(recovery, monkeypatch):
    import sqlite3
    from core.web.services.external_management import team_result
    monkeypatch.setattr(team_result, "read_existing_attempt_result",
        lambda *a, **kw: (_ for _ in ()).throw(sqlite3.DatabaseError("old schema")))
    row = recovery.run(apply=True)["requests"][0]
    assert row["state"] == "recovered" and row["status"] == "completed" and row["resultState"] == "unavailable"


def test_opened_snapshot_source_must_match_the_original_path_identity(recovery, monkeypatch):
    from core.web.services.external_management.team_result import read_existing_attempt_result
    from core.web.services.external_management.state_snapshot import ExistingStateSnapshot
    r = recovery
    source = r.c.env.root / "chat/conversations.sqlite3"
    other = r.c.env.root / "chat/replacement.sqlite3"
    other.write_bytes(source.read_bytes())
    original_open = Path.open
    def swapped(path, *args, **kwargs):
        return original_open(other if path == source else path, *args, **kwargs)
    monkeypatch.setattr(Path, "open", swapped)
    state = ExistingStateSnapshot(r.c.env.root, SimpleNamespace(CONFIG_PATH=r.c.env.root / "config.toml"), pin_workspace=True)
    with pytest.raises(ValueError, match="database changed"):
        read_existing_attempt_result(state, r.c.env.root, r.c.run["attempts"][-1], verify_source=lambda: None)


def test_sqlite_closing_during_snapshot_never_recreates_native_sidecars(recovery, monkeypatch):
    from core.chat.conversation_store import runtime
    from core.web.services.external_management.team_result import read_existing_attempt_result
    from core.web.services.external_management.state_snapshot import ExistingStateSnapshot
    r = recovery
    database = r.c.env.root / "chat/conversations.sqlite3"
    owner = runtime.connect(str(database))
    owner.execute("PRAGMA journal_mode=WAL")
    owner.execute("CREATE TABLE snapshot_race(value TEXT)")
    assert Path(str(database) + "-wal").exists()
    connect = runtime.connect
    def closing(path, **kwargs):
        assert Path(path).resolve() != database.resolve()
        owner.close()
        return connect(path, **kwargs)
    monkeypatch.setattr(runtime, "connect", closing)
    state = ExistingStateSnapshot(r.c.env.root, SimpleNamespace(CONFIG_PATH=r.c.env.root / "config.toml"), pin_workspace=True)
    with pytest.raises(ValueError, match="database changed"):
        read_existing_attempt_result(state, r.c.env.root, r.c.run["attempts"][-1], verify_source=lambda: None)
    assert not Path(str(database) + "-wal").exists()
    assert not Path(str(database) + "-shm").exists()


def test_historical_receipt_never_wakes_paid_reporting_even_after_revocation_or_restart(watch, monkeypatch):
    from core.assistant_runtime.patrol import LauncherPatrol
    from core.assistant_runtime.team_patrol import TeamPatrolObserver
    root, dispatch, remote, runtime, add = watch
    ref = add("flow_start", "historical-original")
    old = refresh(runtime, 10000)[0]
    path = dispatch.management._root / (dispatch.management._key("project-a", "flow_start", ref["requestId"]) + ".json")
    record = json.loads(path.read_text())
    record["flowObservation"] = {"deliberately": "unavailable"}
    path.write_text(json.dumps(record))
    dispatch.management._read_authorization = lambda *args: (_ for _ in ()).throw(DispatchError("revoked", code="SUBJECT_REVOKED"))
    calls = install_context(runtime, monkeypatch)
    original_receipt_calls = [call for call in remote.calls if call[0] == "receipt"]
    for now in (10201, 10402, 10803):
        assert refresh(runtime, now) == []
        assert runtime.inspect([old], now=now)["wake"] == "none"
        observer = TeamPatrolObserver(dispatch)
        assert asyncio.run(observer.refresh()) == []
        assert observer.status["state"] == "ready"
    runtime.close()
    restarted = LauncherPatrol(root, "pa", "session", dispatch)
    assert refresh(restarted, 12000) == []
    assert restarted.inspect([old], now=12000)["wake"] == "none"
    assert [call for call in remote.calls if call[0] == "receipt"] == original_receipt_calls
    assert not calls


def test_one_association_disappearing_during_classification_keeps_other_patrol_reads(watch, monkeypatch):
    from core.assistant_runtime.team_patrol import TeamPatrolObserver
    _, dispatch, remote, _, add = watch
    add("flow_start", "a-cleaned")
    add("flow_start", "b-healthy")
    original = dispatch.management.observation_only
    def classify(project, action, request):
        if request == "a-cleaned":
            path = dispatch.management._root / (dispatch.management._key(project, action, request) + ".json")
            path.unlink()
        return original(project, action, request)
    monkeypatch.setattr(dispatch.management, "observation_only", classify)
    observer = TeamPatrolObserver(dispatch)
    asyncio.run(observer.refresh())
    assert ("receipt", "flow_start", "b-healthy") in remote.calls
    assert ("receipt", "flow_start", "a-cleaned") not in remote.calls
