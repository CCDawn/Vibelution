"""Step-scoped model policy, frozen with the workflow and checked at handoff."""
from .. import role_models
from . import native, store


def freeze(flow: dict) -> dict:
    from core.web.services.external_management.store import digest

    routes = {}
    for step in flow["steps"]:
        if not step.get("modelPolicy"):
            continue
        config = native.live_config(step["owner"])
        if (not config or config["toolPolicy"].get("allowedTools") != []
                or config["delegationPolicy"].get("allowSubagents")):
            raise store.WorkflowError("按步骤指定模型仅限无工具、无派生的成员。")
        pin = digest(config)
        if step.get("expectedAgentConfigHash") not in (None, pin):
            raise store.Conflict("角色配置已变化。")
        step["expectedAgentConfigHash"] = pin
        try:
            routes[step["id"]] = role_models.freeze(step["modelPolicy"])
            if source := step.get("independentReviewOf"):
                role_models.require_independent(routes[step["id"]], [routes[source]])
        except ValueError as exc:
            raise store.WorkflowError(str(exc)) from exc
    return routes


def reserve(record: dict, step: dict, attempt: dict) -> None:
    routes = record["_roleModels"][step["id"]]
    if source := step.get("independentReviewOf"):
        prior = next((a for a in reversed(record["attempts"]) if a["nodeId"] == source), None)
        if not prior or prior["status"] != "completed" or not prior.get("verifiedModelId"):
            raise store.WorkflowError("缺少执行方的真实模型回执，无法复核。")
    reason = record.pop("_escalate", "")
    attempt.update(role_models.choose(routes, reason))


def verify(attempt: dict, snapshot: dict) -> None:
    ref = attempt["modelSelection"]["modelId"]
    stats = role_models.usage(attempt, ref)
    if (snapshot.get("completionSource") != "turn_journal" or not stats["usageKnown"]
            or stats["tools"] or stats["modelChanged"] or not stats["outputTokens"] or stats["failed"]):
        attempt.update(status="failed", failureCode="unverified_role_model")
        raise store.WorkflowError("无法核实本步实际使用的模型，已停止交接。")
    attempt["verifiedModelId"] = ref


def escalate(record: dict, step: dict, result: dict) -> bool:
    if (result["failureCode"] != "no_progress" or not result["evidenceRefs"]
            or not (step.get("modelPolicy") or {}).get("escalateTo")
            or record["stopRequested"]
            or any(a.get("escalationReason") and a["nodeId"] == step["id"] for a in record["attempts"])):
        return False
    record.update(_repeat=True, _escalate="no_progress")
    return True
