"""The public desktop entry must go through the native per-call authorization path."""
import json
from types import SimpleNamespace

import pytest

from core.authorization import tool_authorization_service as auth
from core.infrastructure.tool_executor import ToolExecutor
from core.web.services import agent_directory_service as directory, personal_assistant_service as assistant
from core.web.services import personal_assistant_computer_service as computer, tool_catalog
from core.web.services.session import tool_approvals

TOOL = "desktop_control_tool"


@pytest.fixture
def desktop(monkeypatch):
    policy = dict(allowedTools=[TOOL], blockedTools=[], mutationAccess="controlled", networkAccess="restricted")
    agent = dict(agentId="worker", status="active", roleKey="general", primaryMode="chat",
                 directSessionId="session", configRevision=4, configHash="hash", toolPolicy=policy)
    runtime = dict(agentId="worker", sessionId="session", turnId="turn", toolPolicy=policy,
                   permissionPreset="full_access", agentConfigSnapshot=agent.copy())
    monkeypatch.setattr(directory, "current_agent_runtime", lambda **kwargs: runtime)
    monkeypatch.setattr(directory, "get_agent", lambda *args, **kwargs: agent)
    monkeypatch.setattr(assistant, "_session_row", lambda _: {"agentId": "worker"})
    decision = SimpleNamespace(agent_id="worker", turn_id="turn", executable_tools=(TOOL,),
                               decision_fingerprint="decision")
    token = auth._EXECUTION_AUTHORIZATION.set(None)
    auth.install_execution_authorization(SimpleNamespace(decision=decision))
    real_execute = computer.execute
    real_approval = tool_approvals.authorize_or_wait
    events = []
    monkeypatch.setattr(computer, "execute", lambda owner, **kw: events.append((owner, kw)) or {"ok": True})
    approvals = []
    def approve(**kwargs):
        approvals.append(kwargs)
        return tool_approvals.ToolApprovalOutcome(True, "approved")
    monkeypatch.setattr(tool_approvals, "authorize_or_wait", approve)
    try:
        yield SimpleNamespace(runtime=runtime, agent=agent, policy=policy, events=events,
                              approvals=approvals, executor=ToolExecutor(), real_execute=real_execute, real_approval=real_approval)
    finally:
        auth._EXECUTION_AUTHORIZATION.reset(token)


def test_ordinary_desktop_requires_explicit_assignment_and_one_approval_even_in_full_access(desktop):
    descriptor = tool_catalog.build_tool_descriptor(TOOL, args_schema={})
    assert descriptor.approval == "always" and descriptor.risk == "execute"
    assert TOOL in tool_catalog.explicit_allow_tool_names()
    assert tool_catalog.permission_tier_for_tool(TOOL) == "high"
    assert descriptor.availability.platforms == ("linux", "windows")
    assert TOOL not in desktop.executor._retryable_tools
    for call in ("a", "b"):
        result, _ = desktop.executor.execute(TOOL, {"action": "observe", "window": "Editor"}, tool_call_id=call)
        assert json.loads(result)["ok"]
    assert len(desktop.approvals) == len(desktop.events) == 2
    assert all(r["approval"] == "always" and r["permission_preset"] == "request_approval" for r in desktop.approvals)
    owner, options = desktop.events[0]
    assert owner == ("worker", "session", "turn") and options["window"] == "Editor"
    desktop.agent["configRevision"] += 1
    with pytest.raises(ValueError):
        options["access"].validate(owner)


def test_declined_or_unbound_desktop_never_dispatches(desktop, monkeypatch):
    monkeypatch.setattr(tool_approvals, "authorize_or_wait", lambda **kw:
                        tool_approvals.ToolApprovalOutcome(False, "declined", "拒绝"))
    desktop.executor.execute(TOOL, {"action": "observe"}, tool_call_id="declined")
    assert not json.loads(desktop.executor._tool_map[TOOL](action="observe"))["ok"]
    monkeypatch.setenv("VIBELUTION_SUBAGENT_MODE", "readonly")
    assert desktop.executor._check_readonly_subagent_block(TOOL)
    assert not desktop.events


@pytest.mark.parametrize("change", ["archived", "removed", "readonly", "foreign", "group", "revoked"])
def test_live_policy_and_session_are_rechecked_even_after_approval(desktop, change):
    if change == "archived":
        desktop.agent["status"] = "archived"
    if change == "removed":
        desktop.policy["allowedTools"] = []
    if change == "readonly":
        desktop.policy["mutationAccess"] = "none"
    if change == "foreign":
        desktop.runtime["sessionId"] = "other"
    if change == "group":
        desktop.runtime["roomId"] = "shared"
    if change == "revoked":
        desktop.agent["configHash"] = "changed"
    desktop.executor.execute(TOOL, {"action": "observe"}, tool_call_id="test")
    assert not desktop.events


def test_ordinary_agent_observes_without_screen_and_writes_through_real_executor(desktop, monkeypatch):
    monkeypatch.setattr(computer, "execute", desktop.real_execute)
    for attr, value in {"_grant": None, "_status": "idle", "_observations": {}, "_model_windows": {},
                        "_active": None, "_quarantine": None, "_event": lambda *a, **k: None}.items():
        monkeypatch.setattr(computer, attr, value)
    monkeypatch.setattr(computer, "_canonical", lambda: pytest.fail("must not impersonate assistant"))
    monkeypatch.setattr(computer.adapter, "process_identity", lambda pid: (1, "editor.exe"))
    monkeypatch.setattr(computer.adapter, "last_input_tick", lambda: 12)
    writes = []

    class Driver:
        def __init__(self, check, *, allow_installed):
            assert allow_installed and not check()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def windows(self):
            return [{"pid": 12, "window_id": 25, "title": "Editor", "is_on_screen": True}]

        def snapshot(self, window, images=False):
            assert not images
            return dict(fingerprint=str(len(writes)), incomplete=False, images=[],
                        elements=[dict(role="Edit", label="test", element_token="fresh",
                                       value=writes[-1] if writes else "", actions=["set_value"])])

        def act(self, window, action, element, text):
            assert action == "set_value" and element["element_token"] == "fresh"
            writes.append(text)
            return text

    monkeypatch.setattr(computer, "_use_linux_desktop", lambda access: False)
    monkeypatch.setattr(computer.adapter, "Connection", Driver)
    desktop.policy["networkAccess"] = "none"
    def invoke(**args):
        result, _ = desktop.executor.execute(TOOL, args, tool_call_id="live-" + str(len(desktop.approvals)))
        assert result.startswith("{"), result[:240]
        return json.loads(result)
    assert not invoke(action="observe", screenshot=True)["ok"]
    observed = invoke(action="observe", window="Editor")
    assert observed["modality"] == "uia"
    step = dict(action="set_value", text="123", element_id="0")
    result = invoke(action="sequence", steps=[step], observation_id=observed["observationId"])
    assert result["verified"] and writes == ["123"]
    assert not invoke(**step, observation_id=observed["observationId"])["ok"]
    assert writes == ["123"]


def test_model_cannot_supply_an_approval_or_owner(desktop):
    for key in ("access", "owner", "_desktop_approval", "_cancel_checker"):
        desktop.executor.execute(TOOL, {"action": "observe", key: {}}, tool_call_id=key)
    assert not desktop.approvals and not desktop.events


def test_agent_and_assistant_llm_schemas_expose_only_user_parameters():
    from tools.Key_Tools import create_llm_facing_tools
    from core.infrastructure.llm_utils import parse_tool_args
    tools = {t.name: t for t in create_llm_facing_tools()}
    for name in (TOOL, "personal_assistant_computer_action_tool"):
        schema = tools[name].args_schema.model_json_schema()
        assert not any(field.startswith("_") for field in schema["properties"])
        assert {"sequence", "right_click", "drag", "skydive_observe"} <= set(schema["properties"]["action"]["enum"])
        for literal in ("0", "false", "null", " 1.00 "):
            raw = dict(action="sequence", steps=[dict(action="set_value", element_id="0", text=literal)])
            assert parse_tool_args(json.dumps(raw), tool_name=name) == raw
            if name == TOOL:
                web = {"action": "browser", "window": "Page", "steps": [{"action": "set_value", "label": "0", "text": literal}]}
                assert parse_tool_args(json.dumps(web), tool_name=name) == web


def test_open_skydive_agent_bridge_only_returns_model_description(desktop, monkeypatch):
    from core.web.services import personal_assistant_computer_vision as vision
    monkeypatch.setattr(computer, "execute", desktop.real_execute)
    monkeypatch.setattr(computer, "_grant", None)
    monkeypatch.setattr(computer, "_event", lambda *a, **kw: None)
    seen = []
    class Connection:
        def __init__(self, checker):
            assert not checker()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            seen.append("closed")

        def perform(self, action, *args):
            seen.append(action)
            return [{"type": "image", "data": "test-frame"}]

    def describe(images, owner, check, access, *, shared_area):
        assert seen == ["skydive_observe", "closed"] and not check()
        assert access.validate(owner) is desktop.agent and access.vision and shared_area
        return "界面说明"

    monkeypatch.setattr(computer.open_skydive, "SkydiveConnection", Connection)
    monkeypatch.setattr(vision, "describe_window", describe)
    result, _ = desktop.executor.execute(TOOL, {"action": "skydive_observe"}, tool_call_id="skydive")
    assert "test-frame" not in result and "observationId" not in result
    assert json.loads(result)["visualDescription"] == "界面说明"


def test_real_approval_queue_requires_a_single_choice_and_hides_content(desktop, monkeypatch):
    import contextvars
    import threading
    import time
    monkeypatch.setattr(tool_approvals, "authorize_or_wait", desktop.real_approval)
    result = []
    ctx = contextvars.copy_context()
    original = {"action": "sequence", "observation_id": "example-id",
                "steps": [{"action": "set_value", "element_id": "0", "text": "private-input"}]}
    def dispatch():
        result.append(desktop.executor.execute(TOOL, original, tool_call_id="queue-test"))
    thread = threading.Thread(target=ctx.run, args=(dispatch,), daemon=True)
    thread.start()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        pending = tool_approvals.list_tool_approval_requests("session", status="pending")
        if pending or not thread.is_alive():
            break
        time.sleep(.02)
    assert pending and not desktop.events
    request = pending[0]
    try:
        assert not set(request["availableDecisions"]) & {"acceptAlways", "acceptForSession"}
        assert "private-input" not in str(request) and "example-id" not in str(request)
        assert request["argumentSummary"]["desktop"]["steps"] == [
            {"action": "set_value", "element": "0", "chars": 13}]
        original["steps"][0]["text"] = "edited"
        tool_approvals.resolve_tool_approval_request("session", request["requestId"], decision="accept")
    finally:
        if tool_approvals.get_tool_approval_request("session", request["requestId"])["status"] == "pending":
            tool_approvals.resolve_tool_approval_request("session", request["requestId"], decision="cancel")
        thread.join(timeout=5)
    assert not thread.is_alive() and json.loads(result[0][0])["ok"]
    assert desktop.events[0][1]["steps"][0]["text"] == "private-input"


def test_encoded_sequence_is_normalized_before_approval_and_stays_strict(desktop):
    steps = [{"action": "set_value", "element_id": "3", "text": " 001 "}, {"action": "click", "element_id": "4", "expect": "通过"}]
    args = {"action": "sequence", "observation_id": "once", "steps": json.dumps(steps, ensure_ascii=False)}
    desktop.executor.execute(TOOL, args, tool_call_id="encoded")
    assert len(desktop.approvals) == len(desktop.events) == 1
    assert desktop.approvals[0]["tool_args"]["steps"] == steps
    assert desktop.events[0][1]["steps"][0]["text"] == " 001 "
    for invalid in ["null", "[]", "{}", '["x"]', json.dumps(steps * 4), json.dumps([dict(steps[0], extra=True)]),
                    json.dumps([dict(steps[0], element_id=3)]), json.dumps(json.dumps(steps)), "[" * 50000]:
        desktop.executor.execute(TOOL, dict(args, steps=invalid), tool_call_id="bad")
    assert len(desktop.approvals) == len(desktop.events) == 1


def test_linux_agent_calls_bind_to_a_fresh_window_and_never_fall_back(desktop, monkeypatch):
    monkeypatch.setattr(computer, "execute", desktop.real_execute)
    monkeypatch.setattr(computer, "_use_linux_desktop", lambda access: access is not None)
    for attr, value in {"_grant": None, "_observations": {}, "_model_windows": {}, "_active": None,
                        "_status": "idle", "_quarantine": None, "_event": lambda *a, **kw: None}.items():
        monkeypatch.setattr(computer, attr, value)
    monkeypatch.setattr(computer.adapter, "last_input_tick", lambda: pytest.fail("Windows input"))
    monkeypatch.setattr(computer.adapter, "Connection", lambda *a, **kw: pytest.fail("Windows driver"))
    identity = lambda pid: (1, "/usr/bin/editor")
    monkeypatch.setattr(computer.adapter, "process_identity", identity)
    monkeypatch.setattr(computer.linux_desktop, "process_identity", identity)
    state = {"text": "", "submit": False, "version": 1}
    sent = []

    def call(self, name, args):
        assert not self.checker()
        if name == "windows":
            return {"status": "ok", "windows": [{"pid": 25, "window_id": 42, "title": "Form", "is_on_screen": True}]}
        assert (args["pid"], args["xid"], args["title"]) == (25, 42, "Form")
        if name == "snapshot":
            rows = [{"control_id": "entry", "element_token": "entry", "label": "Name", "role": "text",
                         "value": state["text"], "actions": ["set_value"]},
                    {"control_id": "save", "element_token": "save", "label": "Save", "role": "push-button", "actions": ["click"]},
                    {"control_id": "label", "element_token": "label", "label": "Saved" if state["submit"] else "Ready"}]
            return {"status": "ok", "snapshot": {"fingerprint": str(state), "elements": rows, "incomplete": False}}
        assert name == "act"
        sent.append(args["control"])
        if args["control"] == "entry":
            state["text"] = args["value"]
        else:
            state["submit"] = True
        return {"status": "ok"}

    monkeypatch.setattr(computer.linux_desktop.LinuxConnection, "_call", call)

    def invoke(**args):
        result, _ = desktop.executor.execute(TOOL, args, tool_call_id=f"linux-{len(desktop.approvals)}")
        return json.loads(result)

    assert not invoke(action="hotkey", window="Form", text="ctrl+v")["ok"]
    desktop.policy["networkAccess"] = "none"
    assert not invoke(action="observe", window="Form", screenshot=True)["ok"]
    before = invoke(action="observe", window="Form")
    assert before["modality"] == "atspi" and before["elements"][0]["value"] == ""
    steps = [{"action": "set_value", "element_id": "0", "text": "中文"}, {"action": "click", "element_id": "1", "expect": "Saved"}]
    state["version"] += 1
    assert not invoke(action="sequence", observation_id=before["observationId"], steps=steps)["ok"]
    assert not sent
    fresh = invoke(action="observe", window="Form")
    ticket = fresh["observationId"]
    result = invoke(action="sequence", observation_id=ticket, steps=json.dumps(steps))
    assert result["verified"] and result["executed"] == 2 and state["text"] == "中文"
    assert not invoke(action="sequence", observation_id=ticket, steps=steps)["ok"]
    assert sent == ["entry", "save"]


def test_linux_pixels_require_an_approved_unchanged_image_for_each_gesture(desktop, monkeypatch):
    from core.web.services import personal_assistant_computer_vision as vision

    monkeypatch.setattr(computer, "execute", desktop.real_execute)
    monkeypatch.setattr(computer, "_use_linux_desktop", lambda access: access is not None)
    for attr, value in {"_grant": None, "_observations": {}, "_model_windows": {}, "_active": None,
                        "_status": "idle", "_quarantine": None, "_event": lambda *a, **kw: None}.items():
        monkeypatch.setattr(computer, attr, value)
    for module in (computer.adapter, computer.linux_desktop):
        monkeypatch.setattr(module, "process_identity", lambda pid: (1, "/usr/bin/browser"))
    state = {"fingerprint": "original", "data": "private-frame"}
    sent = []

    def call(self, name, args):
        if name == "pixel_windows":
            return {"status": "ok", "windows": [{"pid": 25, "window_id": 42, "title": "Canvas", "is_on_screen": True}]}
        assert (args["pid"], args["xid"], args["title"]) == (25, 42, "Canvas")
        if name == "pixel_snapshot":
            return {"status": "ok", "snapshot": {
                "fingerprint": state["fingerprint"], "capture_id": "local", "size": [120, 80],
                "incomplete": False, "elements": [], "modality": "x11_window_screenshot",
                "images": [{"data": state["data"]}]}}
        assert name == "pixel_action" and args["capture"] == "local"
        sent.append(args)
        return {"status": "ok"}

    def describe(images, owner, check, access, *, size, window_pixels):
        assert window_pixels
        assert access.vision and not check() and size == [120, 80]
        assert images == [{"data": state["data"]}]
        return "Canvas"

    monkeypatch.setattr(vision, "describe_window", describe)
    monkeypatch.setattr(computer.linux_desktop.LinuxConnection, "_call", call)

    def invoke(**args):
        result, _ = desktop.executor.execute(TOOL, args, tool_call_id=f"pixel-{len(desktop.approvals)}")
        assert "private-frame" not in result
        return json.loads(result)

    def observe():
        result = invoke(action="observe", window="Canvas", screenshot=True)
        assert result["modality"] == "x11_window_screenshot" and result["elements"] == []
        assert result["screenshotSize"] == {"width": 120, "height": 80}
        return result["observationId"]

    monkeypatch.setattr(computer.sys, "platform", "linux")
    for ticket in ["", "missing"]:
        blocked = invoke(action="scroll", text="down", observation_id=ticket)
        assert not blocked["ok"] and "observation_id" in blocked["message"]
    assert not desktop.approvals
    old = observe()
    state["data"] = "changed"
    assert not invoke(action="click_at", x=0, y=0, observation_id=old)["ok"]
    old = observe()
    state["fingerprint"] = "moved"
    assert not invoke(action="click_at", x=0, y=0, observation_id=old)["ok"]
    assert not invoke(action="drag", x=0, y=0, to_x=120, to_y=79, observation_id=observe())["ok"]
    assert not invoke(action="click", element_id="0", observation_id=observe())["ok"]
    assert not sent
    assert not invoke(action="scroll", x=1, text="down", observation_id=observe())["ok"]
    assert not invoke(action="scroll", x=120, y=5, text="up", observation_id=observe())["ok"]
    for action, coords in [("click_at", {}), ("drag", {"to_x": 119, "to_y": 79}), ("scroll", {"text":"down"})]:
        args = dict(action=action, x=0, y=0, observation_id=observe(), **coords)
        result = invoke(**args)
        assert result["ok"] and result["needsObservation"] and not result["verified"]
        assert result["executed"] == 1 and "observationId" not in result
        assert not invoke(**args)["ok"]
    assert [a["action"] for a in sent] == ["click_at", "drag", "scroll"]
    assert sent[-1]["direction"] == "down"


def test_browser_approval_prefers_controls_and_only_falls_back_on_an_empty_page(desktop, monkeypatch):
    from core.web.services import personal_assistant_computer_vision as vision

    for attr, value in {"execute": desktop.real_execute, "_grant": None, "_observations": {}, "_model_windows": {},
                        "_status": "idle", "_quarantine": None, "_event": lambda *a, **kw: None}.items():
        monkeypatch.setattr(computer, attr, value)
    monkeypatch.setattr(computer.sys, "platform", "linux")
    identity = lambda pid: (1, "/usr/bin/chromium")
    monkeypatch.setattr(computer.adapter, "process_identity", identity)
    monkeypatch.setattr(computer.linux_desktop, "process_identity", identity)
    rows = [{"control_id": "field", "element_token": "field", "name": "Search", "label": "Search", "group": "",
                 "role": "entry", "actions": ["set_value"], "value": ""}]
    calls = []

    def call(self, name, args):
        assert not self.checker()
        calls.append(name)
        if name == "windows":
            return {"status": "ok", "windows": [{"pid": 25, "window_id": 42, "title": "Page", "is_on_screen": True}]}
        assert (args["pid"], args["xid"], args["title"]) == (25, 42, "Page")
        if name == "snapshot":
            return {"status": "ok", "snapshot": {"modality": "chromium_document", "document": "doc",
                    "fingerprint": "f", "elements": rows, "incomplete": False}}
        if name == "act":
            assert args["control"] == "field"
            rows[0]["value"] = args["value"]
            return {"status": "ok"}
        assert name == "pixel_snapshot"
        return {"status": "ok", "snapshot": {"fingerprint": "f", "capture_id": "local", "size": [120, 80],
                "incomplete": False, "elements": [], "images": [{"data": "private-frame"}]}}

    monkeypatch.setattr(computer.linux_desktop.LinuxConnection, "_call", call)
    monkeypatch.setattr(vision, "describe_window", lambda *a, **kw: "Canvas")

    def invoke(**args):
        result, _ = desktop.executor.execute(TOOL, dict(action="browser", window="Page", **args),
                                             tool_call_id=f"web-{len(desktop.approvals)}")
        assert "private-frame" not in result
        return json.loads(result)

    assert invoke(screenshot=True)["modality"] == "chromium_document"
    assert "pixel_snapshot" not in calls
    result = invoke(steps=[{"action": "set_value", "label": "Search", "text": "query"}])
    assert result["verified"] and result["elements"][0]["value"] == "query"
    assert len(desktop.approvals) == 2
    calls.clear()
    missing = invoke(steps=[{"action": "set_value", "label": "Missing", "text": "unused"}])
    assert not missing["ok"] and missing["status"] == "blocked"
    assert not missing["needsObservation"] and missing["executed"] == 0
    assert missing["elements"][0]["label"] == "Search"
    assert calls.count("snapshot") == 1 and "act" not in calls
    rows.clear()
    assert invoke()["visualFallbackNeeded"]
    assert "pixel_snapshot" not in calls
    assert invoke(screenshot=True)["visualDescription"] == "Canvas"
    assert calls.count("pixel_snapshot") == 1
    desktop.policy["networkAccess"] = "none"
    assert not invoke(screenshot=True)["ok"]
    assert calls.count("pixel_snapshot") == 1
