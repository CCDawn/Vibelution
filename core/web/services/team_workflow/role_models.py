"""Opt-in model choices for text-only team decisions. Never edit Agent defaults."""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class RoleModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    modelRef: str = Field(min_length=1, max_length=256)
    escalateTo: str | None = Field(default=None, min_length=1, max_length=256)


def resolve(ref: str) -> dict:
    from core.web.services import session_service as sessions
    from core.web.services.session.submit import _normalize_turn_model_selection

    try:
        selection = _normalize_turn_model_selection({"modelId": ref}, "zh")
        route = sessions.resolve_agent_llm(
            {"llmBindings": {"dialogue": {"modelId": ref}}},
            config=sessions.get_config(), fallback_to_dialogue=False,
        )
        llm = route.config.llm
        if (not selection or selection["modelId"] != ref or selection["modelRef"] != ref
                or selection["providerId"] != route.provider_id or route.model_id != ref
                or not route.model.strip() or not llm.get_provider(route.provider_id).enabled
                or llm.get_profile(profile_id="primary").fallback):
            raise ValueError
    except (KeyError, ValueError, RuntimeError) as exc:
        raise ValueError("角色模型不可用或启用了自动回退，请重新选择。") from exc
    return {"modelId": ref, "providerId": route.provider_id, "modelName": route.model}


def _models(routes: dict) -> set[str]:
    # Different library IDs or gateways for the same upstream are not independent.
    return {r["modelName"].strip().casefold().rsplit("/", 1)[-1] for r in routes.values()}


def freeze(policy: RoleModel | dict) -> dict:
    choice = RoleModel.model_validate(policy)
    routes = {"base": resolve(choice.modelRef)}
    if choice.escalateTo:
        routes["upgrade"] = resolve(choice.escalateTo)
        if len(_models(routes)) != 2:
            raise ValueError("升级目标与基础模型实际相同。")
    return routes


def require_independent(reviewer: dict, authors: list[dict]) -> None:
    if any(_models(reviewer) & _models(author) for author in authors):
        raise ValueError("独立复核须使用与执行方及其升级目标不同的模型。")


def choose(routes: dict, reason: str = "") -> dict:
    upgraded = bool(reason and "upgrade" in routes)
    route = routes["upgrade" if upgraded else "base"]
    return {"modelSelection": route, "escalationReason": reason if upgraded else ""}


def usage(attempt: dict, model_id: str) -> dict:
    """Read terminal events for every native recovery turn; fail closed on gaps."""
    from core.web.services import session_service as sessions

    events = sessions._load_session_conversation_events_cached(attempt["sessionId"])
    turns = [attempt["originTurnId"], *attempt.get("recoveryTurnIds", [])]
    receipt_ids = []
    input_tokens = output_tokens = 0
    unknown = tools = model_changed = False
    terminal_types = {
        sessions.EVENT_TURN_COMPLETED, sessions.EVENT_TURN_FAILED, sessions.EVENT_TURN_INTERRUPTED,
    }
    terminals = {e.turn_id: e for e in events if e.event_type in terminal_types}
    for turn_id in turns:
        terminal = terminals.get(turn_id)
        if terminal is None:
            unknown = True
            continue
        receipt_ids.append(terminal.event_id)
        payload = terminal.payload or {}
        tools |= bool(payload.get("toolReceipt"))
        stats = payload.get("llmUsage") or {}
        if stats.get("source") == "not_called":
            unknown |= turn_id == turns[-1] and terminal.event_type == sessions.EVENT_TURN_COMPLETED
            continue
        counts = (stats.get("inputTokens"), stats.get("outputTokens"))
        if stats.get("source") != "provider_usage" or any(type(n) is not int or n < 0 for n in counts):
            unknown = True
            continue
        model_changed |= stats.get("llmModelId") != model_id
        input_tokens += counts[0]
        output_tokens += counts[1]
    last = terminals.get(turns[-1])
    return dict(terminalEventIds=receipt_ids, inputTokens=input_tokens, outputTokens=output_tokens,
                usageKnown=not unknown, tools=tools, modelChanged=model_changed,
                failed=bool(last and last.event_type == sessions.EVENT_TURN_FAILED))
