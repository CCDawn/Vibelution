"""Repair unhealthy Agent LLM bindings against verified healthy candidates.

W4 of the personal-assistant autonomous configuration chain. The service scans
active Agents' ``dialogue`` slots (and existing ``vision`` slot bindings) and
replaces only bindings that are provably bad. Healthy bindings are never
re-evaluated for "stronger" models, and unknown capabilities are neither
treated as confirmed support nor as rejection.

Requirement derivation defaults (documented rules, kept in constants below):

* ``dialogue``: required for every Agent (availability is represented by the
  candidate's verified channel plus ``slotCompatibility.dialogue``).
* ``tool_calling``: hard requirement when the effective tool policy's
  ``allowedTools`` is non-empty.
* ``reasoning_effort``: hard requirement when the Agent has a complex role
  (planning/review/audit/judge/code-review role names or Chinese equivalents)
  or a non-default reasoning effort configured for the slot.
* ``image_input``: hard requirement for the ``vision`` slot only. The
  ``dialogue`` slot never forces vision support.
* ``context_window``: the current bound model's known positive
  ``contextWindow`` is the hard lower bound; candidates whose *known* window
  is below it are rejected, while an unknown window is never rejected and is
  only ranked below known windows. Larger windows rank first, then stable
  ``modelRef`` ordering.

Existing bindings with ``verificationStatus == "unverified"`` and no explicit
failure/incompatibility are preserved and reported under
``unverifiedPreserved``. A target candidate must be explicitly healthy and
verified, and every hard capability must be explicitly ``supported``.

Built-in self-evolution and supervised-evolution Agents are handled only when
their actual binding is missing/invalid/unhealthy/stale/explicitly
incompatible with the slot. Inferred ``tool_calling``, ``reasoning_effort``,
``image_input``, and context-window requirements are intentionally disabled
for them so healthy bindings are never replaced for inferred capability
mismatches; explicit slot incompatibility and channel/verification failures
still trigger repair.
"""

from __future__ import annotations

import copy
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from config import public_config as public_config_module
from config.llm_identity import split_model_ref
from config.model_catalog import load_model_catalog_state
from config.paths import resolve_model_catalog_state_path
from config.public_config import load_public_config, public_config_hash
from core.llm.agent_runtime import normalize_agent_llm_bindings
from core.llm.reasoning_effort import normalize_reasoning_effort

from .agent_directory_service import (
    get_agent,
    get_agent_parameter_snapshot,
    list_agents,
    replace_agent_llm_bindings_if_current,
)
from .agent_model_candidate_service import project_agent_model_candidates
from .agent_model_promotion_service import promote_agent_model
from .personal_assistant_service import update_personal_assistant_model


_DIALOGUE_SLOT = "dialogue"
_VISION_SLOT = "vision"
_PERSONAL_ASSISTANT_ROLE_KEY = "personal_assistant"
_PERSONAL_ASSISTANT_PROFILE_KEY = "personalAssistantProfile"
_EVOLUTION_BUILTIN_MODES = frozenset({"self_evolution", "supervised_evolution"})
_EVOLUTION_BUILTIN_CREATED_BY_MARKERS = (
    "self_evolution",
    "self-evolution",
    "supervised_evolution",
)

# Role cues that imply the Agent performs complex planning/review work and
# therefore needs a reasoning-capable model when one is available.
_COMPLEX_ROLE_ZH_KEYWORDS = ("规划", "评审", "裁决", "审计", "审查")
_COMPLEX_ROLE_EN_TOKENS = frozenset(
    {
        "planner",
        "planning",
        "reviewer",
        "review",
        "judge",
        "auditor",
        "audit",
        "architect",
        "adjudicator",
        "code_review",
        "code_delivery_audit",
    }
)
_DEFAULT_REASONING_EFFORTS = frozenset({"", "default", "auto", "none"})
_CAPABILITY_VALUES = frozenset({"supported", "unsupported", "unknown"})
_FAILED_VERIFICATION_STATUSES = frozenset({"failed", "stale"})

_URL_PATTERN = re.compile(r"https?://[^\s'\"<>]+", re.IGNORECASE)
_SECRET_HINT_PATTERN = re.compile(
    r"(?i)(api[_-]?key|token|secret|password)\s*[:=]\s*\S+"
)


def repair_agent_bindings(
    *,
    apply: bool = True,
    config_path: Path | str | None = None,
    catalog_path: Path | str | None = None,
    now: datetime | None = None,
    cancel_checker: Any = None,
) -> dict[str, Any]:
    """Scan active Agents and repair provably bad model bindings.

    ``apply=False`` only plans; it writes no config, Agent, catalog, or PA
    state. Per-Agent failures are isolated and recorded in ``unresolved``;
    the scan continues with the remaining Agents. ``ok`` reports whether the
    scan completed (configuration/catalog/directory reads succeeded), not
    whether every binding could be repaired. Results never include secrets,
    full URLs, prompts, or large text bodies.

    ``scannedAgents`` counts active Agents; ``healthyUnchanged`` counts
    healthy Agent/slot bindings left untouched. ``changed`` holds before/after
    comparisons, reasons, requirements, and rollback pointers (marked
    ``planned`` when ``apply=False``); ``unresolved`` holds no-candidate and
    failed-write/verification-rollback records; ``unverifiedPreserved``,
    ``skipped`` explain retained unverified bindings and skipped Agents.

    ``cancel_checker`` accepts a callable (returning truthy or a reason
    string) or a token carrying a ``_vibelution_stop_event`` Event, matching
    the existing runtime cancellation checks. Once cancelled, the scan stops
    promptly, records a ``skipped`` entry with ``reason="cancelled"``, sets
    ``cancelled=True``, and performs no further forward writes for pending
    Agent slots. Once a forward write has happened, verification and rollback
    recovery always complete regardless of cancellation.
    """

    result: dict[str, Any] = {
        "ok": True,
        "checkedAt": _iso_utc(now),
        "applied": bool(apply),
        "mode": "apply" if apply else "plan",
        "scannedAgents": 0,
        "healthyUnchanged": 0,
        "changed": [],
        "unresolved": [],
        "unverifiedPreserved": [],
        "skipped": [],
        "error": None,
        "cancelled": False,
        "cancelReason": "",
    }
    if _check_cancelled(result, cancel_checker):
        return result
    resolved_config_path = _resolve_config_path(config_path)
    try:
        public_config = load_public_config(resolved_config_path)
    except Exception as exc:
        return _fatal_result(result, "public_config_unavailable", exc)

    if _check_cancelled(result, cancel_checker):
        return result
    if catalog_path is not None:
        resolved_catalog_path = Path(catalog_path).expanduser().resolve()
    else:
        try:
            resolved_catalog_path = resolve_model_catalog_state_path(resolved_config_path)
        except Exception as exc:
            return _fatal_result(result, "model_catalog_path_unavailable", exc)
    try:
        catalog_state = load_model_catalog_state(resolved_catalog_path)
    except Exception as exc:
        return _fatal_result(result, "model_catalog_unavailable", exc)
    try:
        projected_candidates = project_agent_model_candidates(public_config, catalog_state)
    except Exception as exc:
        return _fatal_result(result, "candidate_projection_failed", exc)

    candidate_list: list[dict[str, Any]] = []
    candidates_by_ref: dict[str, dict[str, Any]] = {}
    for item in projected_candidates or []:
        if not isinstance(item, dict):
            continue
        raw_ref = str(item.get("modelRef") or item.get("modelId") or "").strip()
        canonical_ref = _canonical_model_ref(raw_ref)
        if not canonical_ref or canonical_ref in candidates_by_ref:
            continue
        candidates_by_ref[canonical_ref] = item
        candidate_list.append(item)

    if _check_cancelled(result, cancel_checker):
        return result
    try:
        raw_agents = list_agents(include_archived=False, detail="full")
    except Exception as exc:
        return _fatal_result(result, "agent_directory_unavailable", exc)

    active_agents: list[dict[str, Any]] = []
    for agent in raw_agents or []:
        if not isinstance(agent, dict):
            continue
        agent_id = str(agent.get("agentId") or "").strip()
        if not agent_id:
            result["skipped"].append({"agentId": "", "reason": "missing_agent_id"})
            continue
        if str(agent.get("status") or "active").strip() == "archived":
            result["skipped"].append({"agentId": agent_id, "reason": "archived"})
            continue
        active_agents.append(agent)
    result["scannedAgents"] = len(active_agents)

    for agent in active_agents:
        agent_id = str(agent.get("agentId") or "").strip()
        if _check_cancelled(result, cancel_checker, agent_id=agent_id):
            return result
        raw_agent = _read_parameter_snapshot(agent_id)
        bindings = normalize_agent_llm_bindings(agent.get("llmBindings"))
        slots = [_DIALOGUE_SLOT]
        if _VISION_SLOT in bindings:
            slots.append(_VISION_SLOT)
        for slot in slots:
            if _check_cancelled(
                result, cancel_checker, agent_id=agent_id, slot=slot
            ):
                return result
            try:
                _process_slot(
                    result=result,
                    agent=agent,
                    raw_agent=raw_agent,
                    bindings=bindings,
                    slot=slot,
                    is_personal_assistant=_is_personal_assistant(agent),
                    apply=bool(apply),
                    config_path=resolved_config_path,
                    candidate_list=candidate_list,
                    candidates_by_ref=candidates_by_ref,
                    cancel_checker=cancel_checker,
                )
            except Exception as exc:
                result["unresolved"].append(
                    {
                        "agentId": agent_id,
                        "slot": slot,
                        "status": "processing_failed",
                        "reasons": ["unexpected_error"],
                        "currentModelRef": _binding_ref(bindings, slot),
                        "error": _safe_error_message(exc),
                        "applied": False,
                    }
                )
    _check_cancelled(result, cancel_checker)
    return result


def _process_slot(
    *,
    result: dict[str, Any],
    agent: dict[str, Any],
    raw_agent: dict[str, Any] | None,
    bindings: dict[str, dict[str, str]],
    slot: str,
    is_personal_assistant: bool,
    apply: bool,
    config_path: Path,
    candidate_list: list[dict[str, Any]],
    candidates_by_ref: dict[str, dict[str, Any]],
    cancel_checker: Any = None,
) -> None:
    agent_id = str(agent.get("agentId") or "").strip()
    current_ref = _binding_ref(bindings, slot)
    current_candidate: dict[str, Any] | None = None
    bad_reasons: list[str] = []

    if not current_ref:
        bad_reasons.append("missing_binding")
    else:
        canonical_ref = _canonical_model_ref(current_ref)
        if not canonical_ref:
            bad_reasons.append("invalid_model_ref")
        else:
            current_candidate = candidates_by_ref.get(canonical_ref)
            if current_candidate is None:
                bad_reasons.append("model_not_found")

    evolution_builtin = _is_evolution_builtin_agent(agent, raw_agent)
    requirements = _derive_requirements(
        agent=agent,
        raw_agent=raw_agent,
        slot=slot,
        current_candidate=current_candidate,
        evolution_builtin=evolution_builtin,
    )

    if current_candidate is not None:
        bad_reasons = _existing_binding_failures(
            current_candidate,
            slot=slot,
            requirements=requirements,
        )

    verification_status = _verification_status(current_candidate) if current_candidate else ""
    if not bad_reasons and current_candidate is not None:
        if verification_status == "verified":
            result["healthyUnchanged"] += 1
            return
        result["unverifiedPreserved"].append(
            {
                "agentId": agent_id,
                "slot": slot,
                "modelRef": current_ref,
                "verificationStatus": verification_status or "unverified",
                "reason": "unverified_preserved",
                "detail": (
                    "Existing binding is unverified without an explicit failure or "
                    "incompatibility; preserved without replacement."
                ),
            }
        )
        return

    target = _select_target(
        slot=slot,
        requirements=requirements,
        candidate_list=candidate_list,
        banned_refs={
            ref
            for ref in (
                current_ref,
                _canonical_model_ref(current_ref) if current_ref else "",
            )
            if ref
        },
    )
    if target is None:
        result["unresolved"].append(
            {
                "agentId": agent_id,
                "slot": slot,
                "status": "unresolved_no_candidate",
                "reasons": list(bad_reasons),
                "currentModelRef": current_ref,
                "requirements": requirements,
                "writePath": (
                    "update_personal_assistant_model"
                    if is_personal_assistant and slot == _DIALOGUE_SLOT
                    else "promote_agent_model"
                ),
                "eligibleCandidateCount": 0,
                "applied": False,
                "detail": (
                    "No healthy, verified candidate satisfies the Agent slot "
                    "requirements."
                ),
            }
        )
        return

    target_ref = _target_model_ref(target)
    target_snapshot = _candidate_snapshot(target)

    if is_personal_assistant and slot != _DIALOGUE_SLOT:
        result["unresolved"].append(
            {
                "agentId": agent_id,
                "slot": slot,
                "status": "unresolved_unsupported_write_path",
                "reasons": [*bad_reasons, "personal_assistant_non_dialogue_slot"],
                "currentModelRef": current_ref,
                "target": target_snapshot,
                "requirements": requirements,
                "writePath": "update_personal_assistant_model",
                "applied": False,
                "detail": (
                    "The personal assistant model action only updates the dialogue "
                    "slot; the existing vision binding was left untouched."
                ),
            }
        )
        return

    if not apply:
        result["changed"].append(
            {
                "agentId": agent_id,
                "slot": slot,
                "status": "planned",
                "applied": False,
                "writePath": (
                    "update_personal_assistant_model"
                    if is_personal_assistant
                    else "promote_agent_model"
                ),
                "before": _candidate_snapshot(current_candidate, ref=current_ref),
                "after": target_snapshot,
                "reasons": list(bad_reasons),
                "requirements": requirements,
                "selection": {
                    "eligibleCandidateCount": _eligible_candidate_count(
                        slot=slot,
                        requirements=requirements,
                        candidate_list=candidate_list,
                        banned_refs={
                            ref
                            for ref in (
                                current_ref,
                                _canonical_model_ref(current_ref) if current_ref else "",
                            )
                            if ref
                        },
                    ),
                    "contextWindow": _positive_int(target.get("contextWindow")),
                },
                "verified": False,
                "rollback": {
                    "originalModelRef": current_ref,
                    "originalBindings": copy.deepcopy(bindings),
                    "bindingRestoreMethod": (
                        "update_personal_assistant_model"
                        if is_personal_assistant
                        else "replace_agent_llm_bindings_if_current"
                    ),
                    "expectedUpdatedAtBefore": str(agent.get("updatedAt") or "").strip(),
                    "previousOperatorConfigHash": "",
                    "operatorConfigHashAfter": "",
                },
            }
        )
        return

    _apply_binding_change(
        result=result,
        agent_id=agent_id,
        slot=slot,
        current_ref=current_ref,
        current_candidate=current_candidate,
        target=target,
        target_ref=target_ref,
        bad_reasons=bad_reasons,
        requirements=requirements,
        is_personal_assistant=is_personal_assistant,
        config_path=config_path,
        candidate_list=candidate_list,
        cancel_checker=cancel_checker,
    )


def _apply_binding_change(
    *,
    result: dict[str, Any],
    agent_id: str,
    slot: str,
    current_ref: str,
    current_candidate: dict[str, Any] | None,
    target: dict[str, Any],
    target_ref: str,
    bad_reasons: list[str],
    requirements: dict[str, Any],
    is_personal_assistant: bool,
    config_path: Path,
    candidate_list: list[dict[str, Any]],
    cancel_checker: Any = None,
) -> None:
    write_path = (
        "update_personal_assistant_model"
        if is_personal_assistant
        else "promote_agent_model"
    )
    if _check_cancelled(result, cancel_checker, agent_id=agent_id, slot=slot):
        return
    try:
        latest_agent = get_agent(agent_id, include_archived=False)
    except Exception as exc:
        latest_agent = None
        fetch_error = _safe_error_message(exc)
    else:
        fetch_error = ""
    if not isinstance(latest_agent, dict):
        result["unresolved"].append(
            {
                "agentId": agent_id,
                "slot": slot,
                "status": "write_failed",
                "reasons": [*bad_reasons, "agent_unavailable"],
                "currentModelRef": current_ref,
                "target": _candidate_snapshot(target),
                "requirements": requirements,
                "writePath": write_path,
                "applied": False,
                "error": fetch_error or "Agent state is unavailable.",
            }
        )
        return

    latest_bindings = normalize_agent_llm_bindings(latest_agent.get("llmBindings"))
    latest_ref = _binding_ref(latest_bindings, slot)
    if _comparable_ref(latest_ref) != _comparable_ref(current_ref):
        result["unresolved"].append(
            {
                "agentId": agent_id,
                "slot": slot,
                "status": "unresolved_conflict",
                "reasons": [*bad_reasons, "agent_changed_during_scan"],
                "currentModelRef": current_ref,
                "observedModelRef": latest_ref,
                "target": _candidate_snapshot(target),
                "requirements": requirements,
                "writePath": write_path,
                "applied": False,
                "detail": (
                    "Agent binding changed after the scan started; left untouched "
                    "for the next scan."
                ),
            }
        )
        return

    original_bindings = latest_bindings
    before_updated_at = str(latest_agent.get("updatedAt") or "").strip()
    base_hash = ""
    if not is_personal_assistant:
        try:
            fresh_public_config = load_public_config(config_path)
            base_hash = public_config_hash(fresh_public_config)
        except Exception as exc:
            result["unresolved"].append(
                {
                    "agentId": agent_id,
                    "slot": slot,
                    "status": "write_failed",
                    "reasons": [*bad_reasons, "operator_config_unavailable"],
                    "currentModelRef": current_ref,
                    "target": _candidate_snapshot(target),
                    "requirements": requirements,
                    "writePath": write_path,
                    "applied": False,
                    "error": _safe_error_message(exc),
                }
            )
            return

    if _check_cancelled(result, cancel_checker, agent_id=agent_id, slot=slot):
        return
    write_error: Exception | None = None
    write_result: Any = None
    try:
        if is_personal_assistant:
            write_result = update_personal_assistant_model(target_ref)
        else:
            write_result = promote_agent_model(
                agent_id,
                slot=slot,
                model_ref=target_ref,
                expected_base_hash=base_hash,
                expected_agent_updated_at=before_updated_at,
                confirmed=True,
                config_path=config_path,
            )
    except Exception as exc:
        write_error = exc

    try:
        current_after = get_agent(agent_id, include_archived=False)
    except Exception as exc:
        current_after = None
        verify_fetch_error = _safe_error_message(exc)
    else:
        verify_fetch_error = ""

    actual_ref = (
        _binding_ref(normalize_agent_llm_bindings(current_after.get("llmBindings")), slot)
        if isinstance(current_after, dict)
        else None
    )
    if write_error is None and verify_fetch_error == "" and actual_ref == target_ref:
        after_hash = ""
        if isinstance(write_result, dict):
            after_hash = str(write_result.get("operatorConfigHash") or "").strip()
        result["changed"].append(
            {
                "agentId": agent_id,
                "slot": slot,
                "status": "changed",
                "applied": True,
                "writePath": write_path,
                "before": _candidate_snapshot(current_candidate, ref=current_ref),
                "after": _candidate_snapshot(target),
                "reasons": list(bad_reasons),
                "requirements": requirements,
                "selection": {
                    "eligibleCandidateCount": _eligible_candidate_count(
                        slot=slot,
                        requirements=requirements,
                        candidate_list=candidate_list,
                        banned_refs={
                            ref
                            for ref in (
                                current_ref,
                                _canonical_model_ref(current_ref) if current_ref else "",
                            )
                            if ref
                        },
                    ),
                    "contextWindow": _positive_int(target.get("contextWindow")),
                },
                "verified": True,
                "rollback": {
                    "originalModelRef": current_ref,
                    "originalBindings": copy.deepcopy(original_bindings),
                    "bindingRestoreMethod": (
                        "update_personal_assistant_model"
                        if is_personal_assistant
                        else "replace_agent_llm_bindings_if_current"
                    ),
                    "expectedUpdatedAtBefore": before_updated_at,
                    "previousOperatorConfigHash": base_hash,
                    "operatorConfigHashAfter": after_hash,
                },
            }
        )
        return

    rollback = _rollback_binding_change(
        agent_id=agent_id,
        slot=slot,
        original_ref=current_ref,
        original_bindings=original_bindings,
        is_personal_assistant=is_personal_assistant,
        current_agent=current_after,
    )
    if write_error is not None:
        status = "write_failed"
        error_message = _safe_error_message(write_error)
    elif verify_fetch_error:
        status = "verification_failed"
        error_message = verify_fetch_error
    else:
        status = "verification_failed"
        error_message = (
            "Binding verification after write did not match the target model."
        )
    result["unresolved"].append(
        {
            "agentId": agent_id,
            "slot": slot,
            "status": status,
            "reasons": list(bad_reasons),
            "currentModelRef": current_ref,
            "target": _candidate_snapshot(target),
            "observedModelRef": actual_ref if actual_ref is not None else "",
            "requirements": requirements,
            "writePath": write_path,
            "applied": False,
            "error": error_message,
            "rollback": rollback,
        }
    )


def _rollback_binding_change(
    *,
    agent_id: str,
    slot: str,
    original_ref: str,
    original_bindings: dict[str, dict[str, str]],
    is_personal_assistant: bool,
    current_agent: dict[str, Any] | None,
) -> dict[str, Any]:
    if not isinstance(current_agent, dict):
        try:
            current_agent = get_agent(agent_id, include_archived=False)
        except Exception as exc:
            current_agent = None
            read_error = _safe_error_message(exc)
        else:
            read_error = ""
    else:
        read_error = ""

    if isinstance(current_agent, dict):
        actual_ref = _binding_ref(
            normalize_agent_llm_bindings(current_agent.get("llmBindings")),
            slot,
        )
        if actual_ref == original_ref:
            return {
                "attempted": False,
                "status": "not_needed",
                "originalModelRef": original_ref,
            }
    else:
        actual_ref = None

    if is_personal_assistant:
        if slot != _DIALOGUE_SLOT or not original_ref:
            return {
                "attempted": False,
                "status": "unavailable",
                "reason": (
                    "personal_assistant_non_dialogue_slot"
                    if slot != _DIALOGUE_SLOT
                    else "original_binding_missing"
                ),
                "originalModelRef": original_ref,
            }
        try:
            update_personal_assistant_model(original_ref)
        except Exception as exc:
            return {
                "attempted": True,
                "status": "restore_failed",
                "originalModelRef": original_ref,
                "error": _safe_error_message(exc),
            }
        return _verify_rollback_result(
            agent_id=agent_id,
            slot=slot,
            original_ref=original_ref,
        )

    if not isinstance(current_agent, dict):
        # One retry to obtain the current revision for the CAS restore.
        try:
            current_agent = get_agent(agent_id, include_archived=False)
        except Exception as exc:
            return {
                "attempted": False,
                "status": "restore_failed",
                "originalModelRef": original_ref,
                "error": _safe_error_message(exc) or read_error or "Agent state unavailable.",
            }
        if not isinstance(current_agent, dict):
            return {
                "attempted": False,
                "status": "restore_failed",
                "originalModelRef": original_ref,
                "error": read_error or "Agent state unavailable.",
            }
        actual_ref = _binding_ref(
            normalize_agent_llm_bindings(current_agent.get("llmBindings")),
            slot,
        )
        if actual_ref == original_ref:
            return {
                "attempted": False,
                "status": "not_needed",
                "originalModelRef": original_ref,
            }

    try:
        replace_agent_llm_bindings_if_current(
            agent_id,
            expected_updated_at=str(current_agent.get("updatedAt") or "").strip(),
            llm_bindings=copy.deepcopy(original_bindings),
        )
    except Exception as exc:
        return {
            "attempted": True,
            "status": "restore_failed",
            "originalModelRef": original_ref,
            "error": _safe_error_message(exc),
        }
    return _verify_rollback_result(
        agent_id=agent_id,
        slot=slot,
        original_ref=original_ref,
    )


def _verify_rollback_result(
    *, agent_id: str, slot: str, original_ref: str
) -> dict[str, Any]:
    try:
        after = get_agent(agent_id, include_archived=False)
    except Exception as exc:
        return {
            "attempted": True,
            "status": "restore_unverified",
            "originalModelRef": original_ref,
            "error": _safe_error_message(exc),
        }
    if not isinstance(after, dict):
        return {
            "attempted": True,
            "status": "restore_unverified",
            "originalModelRef": original_ref,
            "error": "Agent state unavailable after restore.",
        }
    restored_ref = _binding_ref(
        normalize_agent_llm_bindings(after.get("llmBindings")),
        slot,
    )
    return {
        "attempted": True,
        "status": "restored" if restored_ref == original_ref else "restore_failed",
        "originalModelRef": original_ref,
        "observedModelRef": restored_ref,
    }


def _derive_requirements(
    *,
    agent: dict[str, Any],
    raw_agent: dict[str, Any] | None,
    slot: str,
    current_candidate: dict[str, Any] | None,
    evolution_builtin: bool = False,
) -> dict[str, Any]:
    if evolution_builtin:
        # Built-in evolution Agents are only repaired for actual binding
        # failures. Inferred capability needs and context floors are ignored;
        # slot compatibility and channel/verification health still apply.
        return {
            "dialogue": True,
            "tool_calling": False,
            "reasoning_effort": False,
            "image_input": False,
            "context_window_min": 0,
        }
    tool_policy = agent.get("toolPolicy")
    if not isinstance(tool_policy, dict) and isinstance(raw_agent, dict):
        tool_policy = raw_agent.get("toolPolicy")
    allowed_tools = _allowed_tools(tool_policy)
    reasoning_map = _reasoning_effort_by_slot(agent, raw_agent)
    slot_effort = reasoning_map.get(slot)
    normalized_effort = normalize_reasoning_effort(slot_effort)
    non_default_effort = normalized_effort not in _DEFAULT_REASONING_EFFORTS
    complex_role = _is_complex_role(agent)
    context_window_min = (
        _positive_int(current_candidate.get("contextWindow"))
        if isinstance(current_candidate, dict)
        else 0
    )
    return {
        "dialogue": True,
        "tool_calling": bool(allowed_tools),
        "reasoning_effort": bool(complex_role or non_default_effort),
        "image_input": slot == _VISION_SLOT,
        "context_window_min": context_window_min,
    }


def _existing_binding_failures(
    candidate: dict[str, Any],
    *,
    slot: str,
    requirements: dict[str, Any],
) -> list[str]:
    reasons: list[str] = []
    if candidate.get("providerEnabled") is not True:
        reasons.append("provider_disabled")
    if candidate.get("providerHealthy") is not True:
        reasons.append("provider_unhealthy")
    if candidate.get("runtimeSelectable") is not True:
        reasons.append("runtime_not_selectable")
    verification_status = _verification_status(candidate)
    if verification_status in _FAILED_VERIFICATION_STATUSES:
        reasons.append(f"verification_{verification_status}")

    compatibility = _slot_compatibility(candidate, slot)
    if isinstance(compatibility, dict):
        allowed = compatibility.get("allowed") is True
        reason_code = str(compatibility.get("reasonCode") or "").strip().lower()
        if not allowed and reason_code != "" and not reason_code.endswith("_unknown"):
            if slot == _VISION_SLOT and reason_code == "image_input_unsupported":
                reasons.append("image_input_unsupported")
            else:
                reasons.append("slot_incompatible")
        elif not allowed and reason_code == "":
            reasons.append("slot_incompatible")

    if requirements.get("tool_calling"):
        if _tool_calling_status(candidate) == "unsupported":
            reasons.append("tool_calling_unsupported")
    if requirements.get("reasoning_effort"):
        if _capability_status(candidate, "reasoning_effort") == "unsupported":
            reasons.append("reasoning_unsupported")
    if (
        slot == _VISION_SLOT
        and requirements.get("image_input")
        and _image_input_explicitly_unsupported(candidate)
    ):
        reasons.append("image_input_unsupported")
    return _dedupe(reasons)


def _select_target(
    *,
    slot: str,
    requirements: dict[str, Any],
    candidate_list: list[dict[str, Any]],
    banned_refs: set[str],
) -> dict[str, Any] | None:
    eligible = _eligible_candidates(
        slot=slot,
        requirements=requirements,
        candidate_list=candidate_list,
        banned_refs=banned_refs,
    )
    if not eligible:
        return None
    eligible.sort(
        key=lambda item: (
            -_positive_int(item.get("contextWindow")),
            _target_model_ref(item).casefold(),
            _target_model_ref(item),
        )
    )
    return eligible[0]


def _eligible_candidates(
    *,
    slot: str,
    requirements: dict[str, Any],
    candidate_list: list[dict[str, Any]],
    banned_refs: set[str],
) -> list[dict[str, Any]]:
    eligible: list[dict[str, Any]] = []
    context_floor = _positive_int(requirements.get("context_window_min"))
    for candidate in candidate_list:
        if not isinstance(candidate, dict):
            continue
        canonical_ref = _canonical_model_ref(_target_model_ref(candidate))
        if not canonical_ref or canonical_ref in banned_refs:
            continue
        raw_ref = str(candidate.get("modelRef") or candidate.get("modelId") or "").strip()
        if raw_ref in banned_refs:
            continue
        if candidate.get("providerEnabled") is not True:
            continue
        if candidate.get("providerHealthy") is not True:
            continue
        if candidate.get("runtimeSelectable") is not True:
            continue
        if _verification_status(candidate) != "verified":
            continue
        if candidate.get("catalogStale") is True:
            continue
        compatibility = _slot_compatibility(candidate, slot)
        if not isinstance(compatibility, dict) or compatibility.get("allowed") is not True:
            continue
        if requirements.get("tool_calling"):
            if _tool_calling_status(candidate) != "supported":
                continue
        if requirements.get("reasoning_effort"):
            effort_values = candidate.get("reasoningEffortValues")
            if candidate.get("supportsReasoningEffort") is not True or not isinstance(
                effort_values, (list, tuple)
            ) or not any(str(value).strip() for value in effort_values):
                continue
        if (
            slot == _VISION_SLOT
            and requirements.get("image_input")
            and not _image_input_supported(candidate)
        ):
            continue
        context_window = _positive_int(candidate.get("contextWindow"))
        if context_floor > 0 and context_window > 0 and context_window < context_floor:
            continue
        eligible.append(candidate)
    return eligible


def _eligible_candidate_count(
    *,
    slot: str,
    requirements: dict[str, Any],
    candidate_list: list[dict[str, Any]],
    banned_refs: set[str],
) -> int:
    return len(
        _eligible_candidates(
            slot=slot,
            requirements=requirements,
            candidate_list=candidate_list,
            banned_refs=banned_refs,
        )
    )


def _allowed_tools(tool_policy: Any) -> list[str]:
    if not isinstance(tool_policy, dict):
        return []
    raw = tool_policy.get("allowedTools")
    if not isinstance(raw, (list, tuple)):
        return []
    return [str(item).strip() for item in raw if str(item or "").strip()]


def _reasoning_effort_by_slot(
    agent: dict[str, Any], raw_agent: dict[str, Any] | None
) -> dict[str, Any]:
    for source in (raw_agent, agent):
        if not isinstance(source, dict):
            continue
        metadata = source.get("metadata")
        if isinstance(metadata, dict):
            for key in ("llmReasoningEffort", "reasoningEffortBySlot"):
                value = metadata.get(key)
                if isinstance(value, dict):
                    return value
        value = source.get("reasoningEffortBySlot")
        if isinstance(value, dict):
            return value
    return {}


def _is_complex_role(agent: dict[str, Any]) -> bool:
    for field in ("roleKey", "displayName", "primaryMode"):
        text = str(agent.get(field) or "").strip()
        if not text:
            continue
        if any(keyword in text for keyword in _COMPLEX_ROLE_ZH_KEYWORDS):
            return True
        lowered = text.lower()
        tokens = [token for token in re.split(r"[^a-z0-9]+", lowered) if token]
        if any(token in _COMPLEX_ROLE_EN_TOKENS for token in tokens):
            return True
        if "code_review" in lowered or "code_delivery_audit" in lowered:
            return True
    return False


def _is_personal_assistant(agent: dict[str, Any]) -> bool:
    metadata = agent.get("metadata") if isinstance(agent.get("metadata"), dict) else {}
    if str(metadata.get(_PERSONAL_ASSISTANT_PROFILE_KEY) or "").strip():
        return True
    return str(agent.get("roleKey") or "").strip() == _PERSONAL_ASSISTANT_ROLE_KEY


def _is_evolution_builtin_agent(
    agent: dict[str, Any], raw_agent: dict[str, Any] | None = None
) -> bool:
    for source in (agent, raw_agent):
        if not isinstance(source, dict):
            continue
        metadata = source.get("metadata") if isinstance(source.get("metadata"), dict) else {}
        for value in (
            source.get("primaryMode"),
            metadata.get("agentMode"),
            metadata.get("primaryMode"),
        ):
            if str(value or "").strip().lower() in _EVOLUTION_BUILTIN_MODES:
                return True
        if (
            str(metadata.get("selfEvolutionRole") or "").strip()
            or str(metadata.get("supervisedRole") or "").strip()
        ):
            return True
        role_key = str(source.get("roleKey") or "").strip().lower()
        if role_key.startswith(("self_evolution", "supervised_evolution")):
            return True
        created_by = str(
            source.get("createdBy") or metadata.get("createdBy") or ""
        ).strip().lower()
        if any(
            marker in created_by for marker in _EVOLUTION_BUILTIN_CREATED_BY_MARKERS
        ):
            return True
    return False


def _read_parameter_snapshot(agent_id: str) -> dict[str, Any] | None:
    try:
        snapshot = get_agent_parameter_snapshot(agent_id)
    except Exception:
        return None
    return snapshot if isinstance(snapshot, dict) else None


def _slot_compatibility(candidate: dict[str, Any], slot: str) -> dict[str, Any] | None:
    compatibility = candidate.get("slotCompatibility")
    if not isinstance(compatibility, dict):
        return None
    row = compatibility.get(slot)
    return row if isinstance(row, dict) else None


def _capability_status(candidate: dict[str, Any], field: str) -> str:
    capabilities = candidate.get("capabilities")
    if not isinstance(capabilities, dict):
        return "unknown"
    raw = capabilities.get(field)
    if isinstance(raw, dict):
        raw = raw.get("value") or raw.get("capability_status")
    if isinstance(raw, bool):
        return "supported" if raw else "unsupported"
    value = str(raw or "unknown").strip().lower()
    return value if value in _CAPABILITY_VALUES else "unknown"


def _tool_calling_status(candidate: dict[str, Any]) -> str:
    status = _capability_status(candidate, "tool_calling")
    if status == "unknown":
        top_level = candidate.get("supportsToolCalling")
        if isinstance(top_level, bool):
            return "supported" if top_level else "unsupported"
    return status


def _image_input_supported(candidate: dict[str, Any]) -> bool:
    if candidate.get("supportsImageInput") is True:
        return True
    return _capability_status(candidate, "image_input") == "supported"


def _image_input_explicitly_unsupported(candidate: dict[str, Any]) -> bool:
    if candidate.get("supportsImageInput") is False:
        return True
    return _capability_status(candidate, "image_input") == "unsupported"


def _verification_status(candidate: dict[str, Any] | None) -> str:
    if not isinstance(candidate, dict):
        return ""
    return str(candidate.get("verificationStatus") or "unverified").strip().lower() or "unverified"


def _candidate_snapshot(
    candidate: dict[str, Any] | None, *, ref: str = ""
) -> dict[str, Any]:
    if not isinstance(candidate, dict):
        return {
            "modelRef": ref,
            "verificationStatus": "",
            "providerEnabled": None,
            "providerHealthy": None,
            "runtimeSelectable": None,
            "contextWindow": 0,
        }
    return {
        "modelRef": ref or str(candidate.get("modelRef") or candidate.get("modelId") or "").strip(),
        "verificationStatus": _verification_status(candidate),
        "providerEnabled": candidate.get("providerEnabled"),
        "providerHealthy": candidate.get("providerHealthy"),
        "runtimeSelectable": candidate.get("runtimeSelectable"),
        "contextWindow": _positive_int(candidate.get("contextWindow")),
    }


def _binding_ref(bindings: Any, slot: str) -> str:
    normalized = normalize_agent_llm_bindings(bindings)
    return str(normalized.get(slot, {}).get("modelId") or "").strip()


def _canonical_model_ref(ref: Any) -> str:
    raw = str(ref or "").strip()
    if not raw:
        return ""
    try:
        provider_id, model_key = split_model_ref(raw)
    except ValueError:
        return ""
    return f"{provider_id}/{model_key}"


def _comparable_ref(ref: Any) -> str:
    raw = str(ref or "").strip()
    return _canonical_model_ref(raw) or raw


def _target_model_ref(candidate: dict[str, Any]) -> str:
    raw = str(candidate.get("modelRef") or candidate.get("modelId") or "").strip()
    return _canonical_model_ref(raw) or raw


def _resolve_config_path(config_path: Path | str | None) -> Path:
    if config_path is not None:
        return Path(config_path).expanduser().resolve()
    return Path(str(public_config_module.CONFIG_PATH)).expanduser().resolve()


def _positive_int(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    try:
        parsed = int(value or 0)
    except (TypeError, ValueError):
        return 0
    return parsed if parsed > 0 else 0


def _dedupe(values: list[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for value in values:
        if value not in seen:
            seen.add(value)
            ordered.append(value)
    return ordered


def _iso_utc(now: datetime | None) -> str:
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    else:
        current = current.astimezone(timezone.utc)
    return current.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _safe_error_message(exc: BaseException) -> str:
    message = " ".join(str(exc or type(exc).__name__).split())
    if not message:
        message = type(exc).__name__
    message = _URL_PATTERN.sub("[redacted-url]", message)
    message = _SECRET_HINT_PATTERN.sub(r"\1=[redacted]", message)
    return message[:200]


def _cancel_reason(cancel_checker: Any) -> str:
    """Fail-closed runtime cancellation check.

    A broken checker must stop the scan instead of silently allowing writes.
    String reasons are stripped and must be non-empty; every other return value
    is interpreted through ``bool(value)``. A ``_vibelution_stop_event`` Event
    on the checker/token (or a raw Event) is still supported.
    """

    if cancel_checker is None:
        return ""
    if callable(cancel_checker):
        try:
            value = cancel_checker()
        except Exception:
            return "cancel_checker_error"
        if isinstance(value, str):
            reason = value.strip()
            if reason:
                return reason[:120]
        else:
            try:
                if bool(value):
                    return "cancelled"
            except Exception:
                return "cancel_checker_error"
    event = getattr(cancel_checker, "_vibelution_stop_event", None)
    if not isinstance(event, threading.Event) and isinstance(
        cancel_checker, threading.Event
    ):
        event = cancel_checker
    if isinstance(event, threading.Event) and event.is_set():
        return "stop_requested"
    return ""


def _set_cancelled_state(result: dict[str, Any], reason: str) -> None:
    result["cancelled"] = True
    result["cancelReason"] = str(reason or "cancelled")[:120]


def _check_cancelled(
    result: dict[str, Any],
    cancel_checker: Any,
    *,
    agent_id: str = "",
    slot: str = "",
) -> bool:
    reason = _cancel_reason(cancel_checker)
    if not reason:
        return False
    if result.get("cancelled"):
        # Cancellation is sticky and recorded once (with the actual Agent/slot
        # that first observed it); later checkpoints must not duplicate rows.
        return True
    _set_cancelled_state(result, reason)
    result["skipped"].append(
        {
            "agentId": agent_id,
            "slot": slot,
            "reason": "cancelled",
            "cancelReason": reason,
        }
    )
    return True


def _fatal_result(
    result: dict[str, Any], error_code: str, exc: BaseException
) -> dict[str, Any]:
    result["ok"] = False
    result["error"] = error_code
    result["detail"] = _safe_error_message(exc)
    return result


__all__ = ["repair_agent_bindings"]
