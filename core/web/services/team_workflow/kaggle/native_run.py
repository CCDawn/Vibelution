"""Kaggle decisions on the native Session admission and journal."""

from __future__ import annotations

import json
import time

from core.infrastructure.canonical_json import sha256_hex
from core.research.autonomy import quality
from core.research.autonomy.decisions import Decision
from core.research.kaggle import proposals
from core.web.services.team.kaggle_research import LEAD_ROLE, TEAM_ID, TEAM_SOURCE
from core.web.services.team_workflow.generic import native

from . import results, trials

PROVIDER = "native-session"
_SUCCESS = {"ready", "completed", "done", "success", "succeeded"}


class NativeDecisionError(ValueError):
    """Bounded reason safe for the competition timeline."""


ROLES = {
    "method": "kaggle_method_researcher",
    "engineer": "kaggle_experiment_engineer",
    "critic": "kaggle_critic",
    "reviewer": "kaggle_reviewer",
    "lead": LEAD_ROLE,
}


def lead_agent(team_id):
    return role_agent(team_id, "lead")


def role_agent(team_id, role):
    from core.web.services import team_service

    team = team_service.get_team(team_id)
    if (
        team_id != TEAM_ID
        or team.get("teamSource") != TEAM_SOURCE
        or team.get("status") != "active"
    ):
        raise NativeDecisionError("native_team_mismatch")
    lead = [
        row["agentId"]
        for row in team["members"]
        if row.get("memberId") == ROLES[role] and row.get("status") != "archived"
    ]
    if len(lead) != 1 or not lead[0]:
        raise NativeDecisionError("native_lead_missing")
    return lead[0]


def bind(team_id, agent_id, role="lead", *, mode=None):
    from core.web.services import session_service as sessions
    from core.web.services.agent_config_authority import canonical_agent_config_payload
    from core.web.services.external_management.native import NativeAgentGateway
    from core.web.services.external_management.store import digest

    if agent_id != role_agent(team_id, role):
        raise NativeDecisionError("native_lead_mismatch")
    native.validate_owner(team_id, agent_id)
    gateway = NativeAgentGateway(sessions.PROJECT_ROOT)
    directory = gateway._owners()
    with directory._STATE_LOCK:
        agent = directory._find_agent(directory.load_state(), agent_id)
        if not agent:
            raise NativeDecisionError("native_config_missing")
        config = canonical_agent_config_payload(agent)
        config["toolPolicy"] = directory._effective_agent_tool_policy(
            config["toolPolicy"],
            config["delegationPolicy"],
        )
    policy = config.get("toolPolicy") or {}
    if policy.get("allowedTools") != [] or (config.get("delegationPolicy") or {}).get(
        "allowSubagents"
    ):
        raise NativeDecisionError("native_requires_text_only")
    # Santa follows the member’s configured model and effort. The resolver
    # reads model parameters from Agent metadata, while the pin hashes config.
    route = sessions.resolve_agent_llm(
        agent if mode == "santa" else config,
        config=sessions.get_config(),
        fallback_to_dialogue=False,
    )
    if not route.config.llm.get_provider(route.provider_id).enabled:
        raise NativeDecisionError("native_provider_disabled")
    if route.config.llm.get_profile(profile_id="primary").fallback:
        raise NativeDecisionError("native_model_fallback_enabled")
    if mode == "santa":
        # Do not silently inherit a profile default for an unbound team member.
        requested = (config["llmBindings"].get("dialogue") or {}).get("modelId")
        if not requested or route.model_id != requested:
            raise NativeDecisionError("native_binding_changed")
    return {
        "agentId": agent_id,
        "configHash": digest(config),
        "modelId": route.model_id,
        "modelName": route.model,
        "providerId": route.provider_id,
    }


def intent(state, evidence):
    key = (
        "gw-"
        + sha256_hex([state["runId"], state["budget"]["calls"], evidence["id"]])[:48]
    )
    role = evidence.get("role")
    binding = state["roleBindings"][role] if role else state["nativeBinding"]
    return {
        **binding,
        **({"role": role} if role else {}),
        **({"mode": "code"} if evidence.get("mode") == "code" else {}),
        "key": key,
        "taskId": key,
        "evidenceId": evidence["id"],
        "round": evidence["round"],
        "sessionId": "",
        "turnId": "",
        "status": "reserved",
        "deadline": min(
            state["budget"]["deadline"],
            time.time()
            + proposals.TIMEOUT * (2 if evidence.get("mode") == "code" else 1),
        ),
        "promptHash": sha256_hex(prompt(evidence)),
    }


def prompt(evidence):
    if evidence.get("mode") == "santa":
        from core.research.kaggle import santa_protocol

        role = (
            "lead"
            if evidence["role"] == "reviewer" and "disputed" in evidence["context"]
            else evidence["role"]
        )
        return santa_protocol.prompt(role, evidence["context"])
    if evidence.get("mode") == "code":
        from core.research.kaggle import algorithm_protocol

        return algorithm_protocol.prompt(evidence["role"], evidence)
    if "role" in evidence:
        from core.research.kaggle.squares_council import prompt as council_prompt

        return council_prompt(evidence["role"], evidence)
    return (
        proposals._INSTRUCTIONS
        + "\nReturn one raw JSON object without a Markdown fence. JSON schema:\n"
        + json.dumps(Decision.model_json_schema(), ensure_ascii=False, sort_keys=True)
        + "\nObservations:\n"
        + json.dumps(evidence, ensure_ascii=False, sort_keys=True, allow_nan=False)
    )


def _sync_code_parameters(attempt):
    """Advance a stale parameter snapshot before creating a new pinned session."""
    from core.web.services import session_service as sessions
    from core.web.services.agent_config_authority import canonical_agent_config_payload
    from core.web.services.external_management.native import NativeAgentGateway
    from core.web.services.external_management.store import digest

    agent_id = attempt["agentId"]
    gateway = NativeAgentGateway(sessions.PROJECT_ROOT)
    directory = gateway._owners()
    with directory.agent_session_lifecycle_transaction(), directory._STATE_LOCK:
        store = gateway._control_store()
        if store is None:
            raise NativeDecisionError("native_config_missing")
        current = store.repository.get_current_agent_config(agent_id)
        if not current or digest(current["config"]) == attempt["configHash"]:
            return  # The directory initializes missing snapshots on first use.
        raw = directory._find_agent(directory.load_state(), agent_id)
        if (
            not raw
            or raw.get("status") != "active"
            or raw.get("createdBy") != "kaggle_research"
        ):
            raise NativeDecisionError("native_binding_changed")
        live = canonical_agent_config_payload(raw)
        live["toolPolicy"] = directory._effective_agent_tool_policy(
            live["toolPolicy"], live["delegationPolicy"]
        )
        expected = dict(current["config"])
        for key in ("reasoningEffortBySlot", "modelParametersByRef"):
            expected[key] = live[key]
        # Agent edits update the directory first. Only the new Santa session
        # may adopt the exact member binding pinned when this run began.
        if attempt.get("mode") == "santa":
            expected["llmBindings"] = live["llmBindings"]
        if live != expected or digest(live) != attempt["configHash"]:
            raise NativeDecisionError("native_binding_changed")
        store.repository.compare_and_swap_agent_config(
            agent_id=agent_id,
            expected_config_revision_id=current["configRevisionId"],
            display_name=raw["displayName"],
            kind=raw["kind"],
            status=raw["status"],
            config=live,
            source="kaggle_code_parameters",
        ).result(timeout=3)


def create(attempt):
    mode = attempt.get("mode")
    if mode in {"code", "santa"}:
        _sync_code_parameters(attempt)
    return native.create(
        attempt,
        {"flow": {"name": "Santa 2026" if mode == "santa" else "Squares in Squares"}},
        {"label": f"科研决策 · {attempt['round']}"},
    )


def lookup(attempt, evidence):
    # Use the native admission fingerprint, also in the lost-ACK window.
    return native._accepted_pinned_turn(attempt, _checked_prompt(attempt, evidence))


def submit(team_id, attempt, evidence):
    options = {"mode": "santa"} if attempt.get("mode") == "santa" else {}
    current = bind(team_id, attempt["agentId"], attempt.get("role", "lead"), **options)
    if any(attempt[key] != value for key, value in current.items()):
        raise NativeDecisionError("native_binding_changed")
    return native.submit_pinned(
        attempt, _checked_prompt(attempt, evidence), attempt["configHash"]
    )


def _checked_prompt(attempt, evidence):
    content = prompt(evidence)
    if attempt["evidenceId"] != evidence["id"] or attempt["promptHash"] != sha256_hex(
        content
    ):
        raise NativeDecisionError("native_prompt_changed")
    return content


def snapshot(attempt):
    result = native.snapshot(attempt)
    if result.get("completionSource") != "turn_journal":
        result["terminal"] = False
    return result


def address(attempt, result):
    origin = result["originTurnId"]
    recovered = result["recoveryTurnIds"]
    return {
        "originTurnId": origin,
        "recoveryTurnIds": recovered,
        "turnId": recovered[-1] if recovered else origin,
    }


def stop(attempt):
    native.stop(attempt)


def settle(attempt, result):
    """Read exact terminal event receipts and aggregate every recovered Turn's usage."""
    from core.web.services import session_service as sessions

    events = sessions._load_session_conversation_events_cached(attempt["sessionId"])
    turns = [attempt["originTurnId"], *attempt["recoveryTurnIds"]]
    receipt_ids = []
    input_tokens = output_tokens = 0
    unknown = tools = model_changed = False
    terminal_types = {
        sessions.EVENT_TURN_COMPLETED,
        sessions.EVENT_TURN_FAILED,
        sessions.EVENT_TURN_INTERRUPTED,
    }
    for turn_id in turns:
        terminal = next(
            (
                e
                for e in reversed(events)
                if e.turn_id == turn_id and e.event_type in terminal_types
            ),
            None,
        )
        if terminal is None:
            unknown = True
            continue
        receipt_ids.append(terminal.event_id)
        payload = terminal.payload or {}
        tools |= bool(payload.get("toolReceipt"))
        usage = payload.get("llmUsage") or {}
        if usage.get("source") == "not_called":
            continue
        counts = (usage.get("inputTokens"), usage.get("outputTokens"))
        if usage.get("source") != "provider_usage" or any(
            type(n) is not int or n < 0 for n in counts
        ):
            unknown = True
            continue
        model_changed |= usage.get("llmModelId") != attempt["modelId"]
        input_tokens += counts[0]
        output_tokens += counts[1]
    receipt = {
        **project(attempt),
        "terminalEventIds": receipt_ids,
        "inputTokens": input_tokens,
        "outputTokens": output_tokens,
        "usageKnown": not unknown,
    }
    text = result.get("assistantText", "")
    decision = None
    if (
        result.get("terminalStatus") not in _SUCCESS
        or result.get("assistantTurnId") != attempt["turnId"]
    ):
        reason = "native_turn_failed"
        if (
            attempt.get("mode") == "santa"
            and result.get("completionSource") == "turn_journal"
            and result.get("terminalStatus")
            in {"failed", "failed_runtime", "failed_provider"}
            and result.get("turnId") == attempt["turnId"]
            and len(receipt_ids) == len(turns)
            and terminal.event_type == sessions.EVENT_TURN_FAILED
            and not tools
            and not model_changed
        ):
            error = native._detail(attempt, read_only=True).get("lastTurnError") or {}
            if quality.truncated(error, attempt["turnId"]):
                reason = "native_output_truncated"
    elif tools:
        reason = "native_tool_activity"
    elif model_changed:
        reason = "native_model_mismatch"
    elif unknown or not output_tokens:
        reason = "native_usage_unknown"
    elif not text or len(text.encode()) > 128 * 1024:
        reason = "native_invalid_decision"
    else:
        try:
            if attempt.get("mode") == "santa":
                from core.research.kaggle import santa_protocol

                decision = santa_protocol.parse(
                    "lead" if attempt.get("recheck") else attempt["role"], text
                )
            elif attempt.get("mode") == "code":
                from core.research.kaggle import algorithm_protocol

                decision = algorithm_protocol.parse(attempt["role"], text)
            elif role := attempt.get("role"):
                from core.research.kaggle.squares_council import parse

                decision = parse(role, text)
            else:
                decision = Decision.model_validate_json(text)
            reason = ""
        except ValueError:
            reason = "native_invalid_decision"
    return decision, receipt, reason


def find_dispatched_job(queue, state):
    """Find a committed solver launch when the controller missed its ACK."""
    trial = state["pending"]
    title = trials.trial_key(state, trial)
    cursor = None
    found = None
    while True:
        jobs = queue.batch.list_jobs(team_id=queue.team, after_job_id=cursor, limit=100)
        for job in jobs:
            spec = job["spec"]["config"]
            if (
                spec.get("snapshotId") != state["snapshotId"]
                or spec.get("codeSha256") != trial["codeSha256"]
                or spec.get("initialLayoutSha256") != trial["input"]
                or spec.get("seed") != trial["seed"]
            ):
                continue
            experiment = queue._experiment(job["experimentId"])
            if experiment["title"] == title:
                results.validate_spec(job, experiment)
                if found is not None:
                    raise NativeDecisionError("native_solver_identity_ambiguous")
                found = job
        if len(jobs) < 100:
            return found
        cursor = jobs[-1]["jobId"]


def project(attempt):
    return {
        key: attempt[key]
        for key in (
            "taskId",
            "role",
            "agentId",
            "sessionId",
            "turnId",
            "originTurnId",
            "recoveryTurnIds",
            "evidenceId",
            "round",
            "modelId",
            "providerId",
            "status",
            "failure",
        )
        if key in attempt
    }
