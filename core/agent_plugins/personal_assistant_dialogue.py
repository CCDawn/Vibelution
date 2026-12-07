"""Prompt-only dialogue preferences for the canonical personal assistant."""

from __future__ import annotations

from typing import Any


_SPEAKING = {
    "restrained": "表达克制，简短回应，避免不必要的展开。",
    "natural": "表达自然，按任务需要给出适量说明。",
    "talkative": "表达更充分，可适度补充相关解释，避免无关扩展。",
}
_QUESTIONS = {
    "few": "少提问题；仅在缺少会阻止完成任务的必要信息时询问。信息足够就直接完成；不要在末尾追加‘要不要我……’、‘需要我继续吗’等可选邀约或无必要的追问。",
    "natural": "按需要自然提问，不强求追问。",
    "proactive": "可主动提出与当前任务相关的澄清问题，避免连续追问。",
}
_PROPOSALS = {
    "ask_first": "可先征求用户同意再建议调整偏好；不得自动修改偏好、记忆或权限。",
    "manual_only": "偏好仅由用户在设置面板调整；不要主动建议修改偏好，也不得自动写入。",
}


class PersonalAssistantDialogueRuntimeExtension:
    plugin_id = "personal-assistant-dialogue"
    source_kind = plugin_id

    def build_prompt_segments(
        self, agent_id: str, *, session_id: str = "", run_id: str = ""
    ) -> list[dict[str, Any]]:
        segments = self._dialogue_segments(agent_id, session_id=session_id, run_id=run_id)
        from core.infrastructure.native_runtime import is_launcher_assistant_process
        if is_launcher_assistant_process():
            from core.assistant_runtime.patrol import owner
            patrol = owner()
            if patrol is not None:
                block = patrol.prompt(agent_id, session_id, run_id)
                if block:
                    segments.append({"key": "launcher_dispatch_receipt", "block": block,
                                     "placement": "volatile_turn", "stability": "turn_dynamic",
                                     "trust": "operator_controlled"})
        return segments

    def _dialogue_segments(
        self, agent_id: str, *, session_id: str = "", run_id: str = ""
    ) -> list[dict[str, Any]]:
        normalized_agent_id = str(agent_id or "").strip()
        normalized_session_id = str(session_id or "").strip()
        if not normalized_agent_id or not normalized_session_id:
            return []
        from core.infrastructure.native_runtime import is_launcher_assistant_process
        from core.web.services import personal_assistant_service as personal
        from core.web.services import virtual_human_life_service as facade

        try:
            candidate = facade._default_agent_loader(normalized_agent_id) or {}
            if (candidate.get("metadata") or {}).get("personalAssistantProfile") != personal.PROFILE:
                return []
            service = facade.get_virtual_human_life_service()
            binding = service.binding_for(normalized_agent_id)
            if binding and binding.get("enabled"):
                # An enabled Companion already owns its dialogue prompt.
                return []
            assistant = personal.profile_agent()
            if (
                not assistant
                or assistant.get("agentId") != normalized_agent_id
                or assistant.get("status") != "active"
                or str(assistant.get("directSessionId") or "").strip() != normalized_session_id
                or not personal._owns_session(assistant, personal._session_row(assistant))
            ):
                return []
            settings = service.dialogue_settings(normalized_agent_id)
            # Only closed-enum instructions enter the prompt, never stored text.
            instructions = [
                _SPEAKING[settings["speakingInitiative"]],
                _QUESTIONS[settings["questionInitiative"]],
                *personal.PLATFORM_OPERATION_GUIDANCE,
                _PROPOSALS[settings["preferenceProposalMode"]],
            ]
            if is_launcher_assistant_process():
                instructions.append(
                    "用户指定会话并要求持续跟进时，用 conversation_subscribe 把用户给出的验收条件逐项写入 "
                    "acceptance_criteria，以原意设置稳定 ID。派单或组队时，把同一组条件交给执行者。"
                    "收到交付后逐项查原始记录或产物；回报每项证据和缺口。已有授权可补的缺项继续在原会话跟进；"
                    "涉及取舍、审批或扩大范围时，说明受影响的条件、可选方案和需要用户决定的问题。"
                )
        except Exception:  # noqa: BLE001 - optional prompt provider fails closed
            return []
        segments = [{
            "key": "personal_assistant_dialogue",
            "block": "## 个人助理对话偏好\n" + "\n".join(instructions),
            "placement": "volatile_turn",
            "stability": "turn_dynamic",
            "trust": "operator_controlled",
        }]
        try:
            from core.web.services.personal_assistant_session_rotation import (
                build_handoff_prompt_segment,
            )

            handoff_segment = build_handoff_prompt_segment(
                normalized_agent_id,
                session_id=normalized_session_id,
                run_id=run_id,
            )
            if handoff_segment is not None:
                segments.append(handoff_segment)
        except Exception:  # noqa: BLE001 - handoff injection fails closed without breaking dialogue
            pass
        return segments

    def filter_tool_names(
        self, agent_id: str, tool_names: list[str], *,
        runtime_context: dict[str, Any] | None = None,
    ) -> list[str]:
        return tool_names

    def blocked_tool_names(self, agent_id: str) -> list[str]:
        return []

    def tool_execution_denial(self, runtime: dict[str, Any], tool_name: str) -> str | None:
        return None

    def prepare_agent_archive(self, agent_id: str, *, stage_workspace: bool = False) -> Any:
        return None

    def rollback_agent_archive(self, token: Any) -> None:
        return None

    def commit_agent_purge(self, token: Any) -> None:
        return None

    def proactive_turn_is_current(
        self, *, agent_id: str, binding_revision: int, delivery_token: str,
    ) -> bool:
        from core.infrastructure.native_runtime import is_launcher_assistant_process
        if not is_launcher_assistant_process():
            return False
        from core.assistant_runtime.patrol import owner
        patrol = owner()
        return bool(patrol and patrol.current(agent_id, binding_revision, delivery_token))

    def cancel_proactive_attempt(
        self, *, agent_id: str, delivery_token: str, reason: str,
    ) -> None:
        from core.infrastructure.native_runtime import is_launcher_assistant_process
        if is_launcher_assistant_process():
            from core.assistant_runtime.patrol import owner
            patrol = owner()
            if patrol is not None:
                patrol.cancel(agent_id, delivery_token)

    def finalize_proactive_delivery(self, context: dict[str, Any]) -> dict[str, Any] | None:
        from core.infrastructure.native_runtime import is_launcher_assistant_process
        if not is_launcher_assistant_process():
            return None
        from core.assistant_runtime.patrol import owner
        patrol = owner()
        return patrol.finish(context) if patrol is not None else None

    def proactive_runtime_metadata(self, context: dict[str, Any]) -> dict[str, Any]:
        return {}


PERSONAL_ASSISTANT_DIALOGUE_RUNTIME_EXTENSION = PersonalAssistantDialogueRuntimeExtension()
