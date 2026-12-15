"""Contract tests for the cache-prefix context block prefetch optimization.

The optimization must be invisible: packet bytes, stage ordering, interrupt
checkpoints and exception types stay identical to the serial path, while the
four disjoint cache-prefix blocks actually run concurrently.
"""

import threading
import time

import pytest

from core.orchestration import context_engine
from core.web.services import agent_directory_service, prompt_template_service
from core.web.services.agent_directory import episodic_memory


def _use_tmp_project_root(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(prompt_template_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(
        agent_directory_service,
        "_configured_model_library_ids",
        lambda: {"model-primary", "model-research-broad"},
    )
    with context_engine._RESEARCH_ORG_CONTEXT_CACHE_LOCK:
        context_engine._RESEARCH_ORG_CONTEXT_CACHE.clear()
    with context_engine._PROJECT_AGENT_REGISTRY_CACHE_LOCK:
        context_engine._PROJECT_AGENT_REGISTRY_CACHE.clear()
    with context_engine._ACTIVE_AGENT_DIRECTORY_CACHE_LOCK:
        context_engine._ACTIVE_AGENT_DIRECTORY_CACHE.clear()
    context_engine.reset_session_context_freeze_cache()


def _make_agent(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    return agent_directory_service.create_agent_instance(
        display_name="并行上下文 Agent",
        llm_bindings={"dialogue": {"modelId": "model-primary"}},
        primary_mode="chat",
        direct_session_id="session-parallel",
    )


def test_stage_submission_overlaps_on_separate_threads(monkeypatch):
    """A barrier proves both stages are live at the same time."""
    monkeypatch.setenv("VIBELUTION_CONTEXT_PARALLEL_STAGES", "1")
    barrier = threading.Barrier(3)

    def stage():
        barrier.wait(timeout=5)
        return "ok"

    first = context_engine._submit_context_stage(stage)
    second = context_engine._submit_context_stage(stage)
    barrier.wait(timeout=5)  # only reachable when both stages run concurrently

    assert first.result()[0] == "ok"
    assert second.result()[0] == "ok"


def test_static_header_overlaps_live_events_in_caller_context(tmp_path, monkeypatch):
    from contextvars import ContextVar

    monkeypatch.setenv("VIBELUTION_CONTEXT_PARALLEL_STAGES", "1")
    agent = _make_agent(tmp_path, monkeypatch)
    monkeypatch.setattr("core.web.services.agent_perception.access.allows_personal_prefetch", lambda _: False)
    scope = ContextVar("scope", default=None)
    scope.set("current-workspace")
    barrier = threading.Barrier(2)

    def render(*args, **kwargs):
        barrier.wait(timeout=8)
        assert scope.get() == "current-workspace"
        return ["static-sentinel"]

    def read_events(*args, **kwargs):
        barrier.wait(timeout=8)
        return []

    monkeypatch.setattr(agent_directory_service, "build_agent_runtime_static_lines", render)
    monkeypatch.setattr(agent_directory_service, "list_group_context_events_for_agent", read_events)
    packet = context_engine.build_agent_context(agent["agentId"], agent_snapshot=agent)
    assert "static-sentinel" in packet.static_context_block
    assert packet.timings["runtimeStaticWaitMs"] >= 0


def test_serial_fallback_creates_no_threads(monkeypatch):
    monkeypatch.setenv("VIBELUTION_CONTEXT_PARALLEL_STAGES", "0")
    before = threading.active_count()
    holder = context_engine._submit_context_stage(lambda: "value")
    assert holder.result()[0] == "value"
    assert threading.active_count() == before


def test_stage_exception_is_reraised_on_collecting_thread(monkeypatch):
    monkeypatch.setenv("VIBELUTION_CONTEXT_PARALLEL_STAGES", "1")

    def boom():
        raise ValueError("stage boom")

    holder = context_engine._submit_context_stage(boom)
    with pytest.raises(ValueError, match="stage boom"):
        holder.result()


def test_stage_elapsed_is_measured_inside_stage(monkeypatch):
    monkeypatch.setenv("VIBELUTION_CONTEXT_PARALLEL_STAGES", "1")

    def slow():
        time.sleep(0.03)
        return "done"

    value, elapsed_ms = context_engine._submit_context_stage(slow).result()
    assert value == "done"
    assert elapsed_ms >= 15


def test_build_agent_context_parallel_matches_serial(tmp_path, monkeypatch):
    agent = _make_agent(tmp_path, monkeypatch)

    monkeypatch.setenv("VIBELUTION_CONTEXT_PARALLEL_STAGES", "0")
    serial = context_engine.build_agent_context(
        agent["agentId"],
        session_id="session-parallel",
        run_id="turn-1",
        agent_snapshot=agent,
    )

    monkeypatch.setenv("VIBELUTION_CONTEXT_PARALLEL_STAGES", "1")
    context_engine.reset_session_context_freeze_cache()
    parallel = context_engine.build_agent_context(
        agent["agentId"],
        session_id="session-parallel",
        run_id="turn-1",
        agent_snapshot=agent,
    )

    for field in (
        "context_block",
        "static_context_block",
        "dynamic_context_block",
        "context_segments",
        "memory_policy",
        "tool_policy",
        "group_context_events",
        "inbox_messages",
        "episodic_events",
    ):
        assert getattr(parallel, field) == getattr(serial, field), field

    for key in (
        "episodicEventsMs",
        "runtimeContextBlockMs",
        "promptTemplateContextMs",
        "publicStructureContextMs",
        "totalDurationMs",
    ):
        assert key in parallel.timings


def test_interrupt_checkpoint_is_unchanged_under_parallel(tmp_path, monkeypatch):
    """The prefetch must not move the stop checkpoints around data stages."""
    agent = _make_agent(tmp_path, monkeypatch)
    monkeypatch.setenv("VIBELUTION_CONTEXT_PARALLEL_STAGES", "1")
    stages = []
    original = episodic_memory.list_episodic_events

    def tracked(*args, **kwargs):
        stages.append("episodic")
        return original(*args, **kwargs)

    monkeypatch.setattr(episodic_memory, "list_episodic_events", tracked)

    def interrupt_checker():
        return "operator requested stop" if "episodic" in stages else ""

    with pytest.raises(context_engine.AgentContextInterrupted) as exc_info:
        context_engine.build_agent_context(
            agent["agentId"],
            session_id="session-parallel",
            run_id="turn-1",
            agent_snapshot=agent,
            interrupt_checker=interrupt_checker,
        )

    assert stages == ["episodic"]
    assert exc_info.value.stage == "prepare_agent_context.group_context_events"
    assert exc_info.value.reason == "operator requested stop"


@pytest.mark.parametrize(
    ("slow_method", "expected_stage", "timing_key"),
    [
        ("resolve_tool_policy_for_agent", "runtime_static", "toolPolicyMs"),
        ("build_agent_runtime_static_lines", "runtime_dynamic", "runtimeStaticMs"),
        ("build_agent_runtime_dynamic_lines", "context_segments", "runtimeDynamicMs"),
        ("plugin_context", "context_assembly", "pluginContextMs"),
    ],
)
def test_stop_during_late_context_stage_does_not_publish_packet(
    tmp_path, monkeypatch, slow_method, expected_stage, timing_key
):
    from core.agent_plugins import runtime_extensions

    agent = _make_agent(tmp_path, monkeypatch)
    stopped = threading.Event()
    events = []
    owner = runtime_extensions if slow_method == "plugin_context" else agent_directory_service
    name = "build_agent_plugin_prompt_segments" if slow_method == "plugin_context" else slow_method
    original = getattr(owner, name)

    def stop_at_return(*args, **kwargs):
        result = original(*args, **kwargs)
        stopped.set()
        return result

    monkeypatch.setattr(owner, name, stop_at_return)
    monkeypatch.setattr(context_engine, "_record_context_event", lambda code, **kwargs: events.append((code, kwargs)))

    with pytest.raises(context_engine.AgentContextInterrupted) as caught:
        context_engine.build_agent_context(
            agent["agentId"], session_id="session-late-stop", run_id="turn-late-stop",
            agent_snapshot=agent, include_prompt_template_context=False,
            interrupt_checker=lambda: "operator requested stop" if stopped.is_set() else "",
        )

    assert caught.value.stage == f"prepare_agent_context.{expected_stage}"
    assert not any(code == "agent_runtime.resolved" for code, _ in events)
    interrupted = next(fields["fields"] for code, fields in events if code == "agent_runtime.context_interrupted")
    assert interrupted["timings"][timing_key] >= 0
    assert interrupted["timings"]["totalDurationMs"] >= 0


@pytest.mark.parametrize("parallel", ["0", "1"])
def test_stop_during_memory_policy_does_not_start_prefetch(tmp_path, monkeypatch, parallel):
    agent = _make_agent(tmp_path, monkeypatch)
    stopped = threading.Event()
    entered = []
    monkeypatch.setenv("VIBELUTION_CONTEXT_PARALLEL_STAGES", parallel)

    def request_stop(*args, **kwargs):
        stopped.set()
        return {}

    def submit(produce):
        entered.append(produce)
        raise AssertionError("stopped context must not start prefetch")

    monkeypatch.setattr(agent_directory_service, "resolve_memory_policy_for_agent", request_stop)
    monkeypatch.setattr(context_engine, "_submit_context_stage", submit)
    with pytest.raises(context_engine.AgentContextInterrupted) as caught:
        context_engine.build_agent_context(
            agent["agentId"], agent_snapshot=agent,
            interrupt_checker=lambda: "operator requested stop" if stopped.is_set() else "",
        )
    assert caught.value.stage == "prepare_agent_context.context_prefetch"
    assert entered == []


def test_serial_prefetch_stop_does_not_start_remaining_producers(tmp_path, monkeypatch):
    agent = _make_agent(tmp_path, monkeypatch)
    agent["primaryMode"] = "research"
    stopped = threading.Event()
    entered = []
    monkeypatch.setenv("VIBELUTION_CONTEXT_PARALLEL_STAGES", "0")

    def stop_at_first(*args, **kwargs):
        entered.append("research")
        stopped.set()
        return {"contextBlock": ""}

    def unexpected(*args, **kwargs):
        entered.append("unexpected")
        raise AssertionError("stopped context must not start remaining producers")

    monkeypatch.setattr(context_engine, "_build_research_organization_context_block", stop_at_first)
    monkeypatch.setattr(context_engine, "_build_prompt_template_context_block", unexpected)
    monkeypatch.setattr(context_engine, "_build_project_agent_registry_context_block", unexpected)
    monkeypatch.setattr(context_engine, "_build_public_structure_context_block", unexpected)
    with pytest.raises(context_engine.AgentContextInterrupted) as caught:
        context_engine.build_agent_context(
            agent["agentId"], agent_snapshot=agent,
            interrupt_checker=lambda: "operator requested stop" if stopped.is_set() else "",
        )
    assert caught.value.stage == "prepare_agent_context.context_prefetch"
    assert entered == ["research"]


@pytest.mark.parametrize("prefetch_fails", [False, True])
def test_stopped_build_waits_for_owned_prefetch_to_finish(tmp_path, monkeypatch, prefetch_fails):
    agent = _make_agent(tmp_path, monkeypatch)
    agent["primaryMode"] = "research"
    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    stopped = threading.Event()
    completed = threading.Event()
    errors = []
    observed_stop = []

    def prefetch(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        finished.set()
        if prefetch_fails:
            raise ValueError("prefetch failed during stop")
        return {"contextBlock": ""}

    def request_stop(*args, **kwargs):
        assert entered.wait(5)
        stopped.set()
        return {}

    monkeypatch.setattr(context_engine, "_build_research_organization_context_block", prefetch)
    monkeypatch.setattr(agent_directory_service, "resolve_tool_policy_for_agent", request_stop)
    monkeypatch.setattr(context_engine, "_record_context_event", lambda *args, **kwargs: None)

    def build():
        try:
            context_engine.build_agent_context(
                agent["agentId"], agent_snapshot=agent, session_id="session-prefetch-stop",
                include_prompt_template_context=False,
                interrupt_checker=lambda: "operator requested stop" if stopped.is_set() else "",
            )
        except context_engine.AgentContextInterrupted:
            observed_stop.append(finished.is_set())
        except BaseException as exc:
            errors.append(exc)
        finally:
            completed.set()

    thread = threading.Thread(target=build)
    thread.start()
    try:
        assert stopped.wait(5)
        assert not completed.wait(.05)
    finally:
        release.set()
        thread.join(5)
    assert not thread.is_alive()
    assert not errors
    assert observed_stop == [True]


@pytest.mark.parametrize("failure_stage", ["tool_policy", "prompt_template"])
@pytest.mark.parametrize("request_stop", [False, True, "during_drain"])
def test_context_failure_drains_owned_prefetch_and_preserves_stop(
    tmp_path, monkeypatch, failure_stage, request_stop
):
    agent = _make_agent(tmp_path, monkeypatch)
    agent["primaryMode"] = "research"
    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    failing = threading.Event()
    stopped = threading.Event()
    completed = threading.Event()
    outcomes = []
    events = []
    collecting = threading.Event()

    def blocked(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        finished.set()
        return {"contextBlock": ""}

    def fail(*args, **kwargs):
        assert entered.wait(5)
        if failure_stage == "prompt_template":
            assert collecting.wait(5)
        if request_stop is True:
            stopped.set()
        failing.set()
        raise ValueError("context stage failed")

    monkeypatch.setattr(context_engine, "_record_context_event", lambda code, **kwargs: events.append((code, kwargs)))
    if failure_stage == "tool_policy":
        monkeypatch.setattr(context_engine, "_build_research_organization_context_block", blocked)
        monkeypatch.setattr(agent_directory_service, "resolve_tool_policy_for_agent", fail)
        monkeypatch.setattr(context_engine, "_build_prompt_template_context_block", lambda *args, **kwargs: "")
    else:
        monkeypatch.setattr(context_engine, "_build_research_organization_context_block", lambda *args, **kwargs: {"contextBlock": ""})
        monkeypatch.setattr(context_engine, "_build_prompt_template_context_block", fail)
        monkeypatch.setattr(context_engine, "_agent_allows_public_structure_context", lambda agent: True)
        monkeypatch.setattr(context_engine, "_build_public_structure_context_block", blocked)
        original_submit = context_engine._submit_context_stage

        def submit(produce):
            holder = original_submit(produce)
            if produce.__name__ != "_produce_prompt_template_context":
                return holder

            class CollectingResult:
                def result(self):
                    collecting.set()
                    return holder.result()

            return CollectingResult()

        monkeypatch.setattr(context_engine, "_submit_context_stage", submit)

    def build():
        try:
            context_engine.build_agent_context(
                agent["agentId"], agent_snapshot=agent, session_id="session-context-failure",
                interrupt_checker=lambda: "operator requested stop" if stopped.is_set() else "",
            )
        except Exception as exc:
            outcomes.append((exc, finished.is_set()))
        finally:
            completed.set()

    thread = threading.Thread(target=build)
    thread.start()
    try:
        assert failing.wait(5)
        assert not completed.wait(.05)
        if request_stop == "during_drain":
            stopped.set()
    finally:
        release.set()
        thread.join(5)
    assert not thread.is_alive()
    assert len(outcomes) == 1
    error, drained = outcomes[0]
    assert drained
    assert not any(code == "agent_runtime.resolved" for code, _ in events)
    if request_stop:
        assert isinstance(error, context_engine.AgentContextInterrupted)
        interrupted = next(fields["fields"] for code, fields in events if code == "agent_runtime.context_interrupted")
        assert interrupted["failureType"] == "ValueError"
        assert interrupted["timings"]["interruptedPrefetchDrainMs"] >= 40
    else:
        assert isinstance(error, ValueError)
        assert str(error) == "context stage failed"
