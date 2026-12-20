"""Pre-write checks for personal-assistant ``team_update`` requests.

The checks are deliberately narrow: they inspect only the incoming update
arguments and this turn's fixed Journal.  They never read the user-specified
file themselves and never create a management association/receipt.
"""

from __future__ import annotations

import json
import posixpath
import re
from pathlib import Path
from typing import Any


_APPROVAL_DUTY_RE = re.compile(
    r"独立审批.{0,32}?(?:提案|申请|方案|计划|请求|事项).{0,20}?(?:给出|决定|裁定|作出)?(?:通过|批准)"
    r".{0,8}?(?:或|或者|/|、).{0,8}?(?:退回|驳回)"
)
_DECISION_EXCLUSION_RE = re.compile(
    r"不参与(?:[^,，。；;]{0,16}?(?:写入|写作|修改|编辑)[^,，。；;]{0,8}?(?:与|和|及|、|以及)[^,，。；;]{0,8}?(?:决策|决定)"
    r"|[^,，。；;]{0,16}?(?:决策|决定))(?!(?:无关|无涉))"
)
_RESEARCH_DOMAIN_RE = re.compile(r"科研|研究|学术|实验|论文|课题")
_INTAKE_DOMAIN_RE = re.compile(r"入库|收录|建档|归档|入馆|录入|准入")
_COMPACT_RE = re.compile(r"[\s`*_\"'“”‘’「」『』]+")

_REREAD_CUE_RE = re.compile(
    r"(?:重新读取|重新阅读|重新读|再次读取|再次阅读|再次读|重读|再读取|再读|重新查看|重新看|re-?read)",
    re.IGNORECASE,
)
_NEGATED_CUE_RE = re.compile(
    r"(?:不要|不用|无需|无须|不必|不需要|别再|别|勿|请勿|禁止|暂不|先不|不是|不)"
    r"(?:先|再|去|着急|急着|必)?$"
)
_SENTENCE_SPLIT_RE = re.compile(r"[。；;！!\n]+")

_FILE_EXTENSIONS = (
    "markdown|md|txt|text|py|pyi|jsonl|json|yaml|yml|toml|ini|cfg|conf|env|csv|tsv|log|xml|"
    "html|htm|css|scss|jsx|tsx|mjs|cjs|js|ts|vue|svelte|sh|bash|zsh|ps1|bat|cmd|go|rs|java|kt|"
    "swift|c|cc|cpp|h|hpp|rb|php|sql|rst|adoc|tex|pdf|docx|doc|xlsx|xls|pptx|ppt|lock"
)
_FILE_WITH_EXT_RE = re.compile(
    r"(?<![A-Za-z0-9_\\/])"
    r"(?:[A-Za-z]:[\\/]|\.{1,2}[\\/]|~/|/)?"
    r"(?:[A-Za-z0-9_.\-\u4e00-\u9fff]+[\\/])*"
    r"[A-Za-z0-9_.\-\u4e00-\u9fff]+\.(?:" + _FILE_EXTENSIONS + r")(?![A-Za-z0-9_])",
    re.IGNORECASE,
)
_PATH_WITHOUT_EXT_RE = re.compile(
    r"(?:"
    r"(?<![A-Za-z0-9_:/\\])(?:[A-Za-z]:[\\/]|\.{1,2}[\\/]|~/)"
    r"|(?<![A-Za-z0-9_:\u4e00-\u9fff:/\\])/"
    r")"
    r"(?:[A-Za-z0-9_.\-\u4e00-\u9fff]+[\\/])*"
    r"[A-Za-z0-9_.\-\u4e00-\u9fff]+"
    r"(?=$|[\s，。；;、！？!?\"'“”‘’「」『』《》()（）])"
)
_QUOTED_RE = re.compile(r"`([^`\n]{1,500})`|\"([^\"\n]{1,500})\"|“([^”\n]{1,500})”|‘([^’\n]{1,500})’|「([^」\n]{1,500})」|『([^』\n]{1,500})』|'([^'\n]{1,500})'")
_TRAILING_PUNCT = ".。,，;；:：!！?？)]}）】》」』"
_COMMON_EXT_RE = re.compile(r"\.[A-Za-z0-9][A-Za-z0-9_-]{0,11}$")
_URL_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]{0,15}://[^\s，。；;、！？!?\"'“”‘’「」『』《》]+")


def _compact(text: str) -> str:
    return _COMPACT_RE.sub("", str(text or ""))


def _domains(text: str) -> set[str]:
    domains: set[str] = set()
    if _RESEARCH_DOMAIN_RE.search(text):
        domains.add("research")
    if _INTAKE_DOMAIN_RE.search(text):
        domains.add("intake")
    return domains


def _member_duties_conflict(purpose: str, responsibilities: list[str]) -> bool:
    fields = [_compact(purpose), *map(_compact, responsibilities)]
    approvals = [_domains(m[0]) for text in fields for m in _APPROVAL_DUTY_RE.finditer(text)]
    if not approvals:
        return False
    for field in fields:
        for denial in _DECISION_EXCLUSION_RE.finditer(field):
            domains = _domains(denial[0])
            # A specifically excluded field, e.g. research decisions, does
            # not contradict an unrelated or otherwise unqualified review.
            if not domains or any(domains & grant for grant in approvals):
                return True
        if not _domains(field) and re.search(
            r"(?:只能|仅能|只做|仅做|仅限)(?:独立)?(?:核验|复核|核查)(?:及|与|和|、|或)退回"
            r"|(?:不能|不得|不允许|禁止|无权)(?:独立)?审批", field
        ):
            return True
    return False


def _conflicting_team_members(args: dict[str, Any]) -> list[dict[str, Any]]:
    updates = args.get("updates")
    if not isinstance(updates, dict):
        return []
    members = updates.get("members")
    if not isinstance(members, list):
        return []
    conflicts: list[dict[str, Any]] = []
    for index, member in enumerate(members):
        if not isinstance(member, dict):
            continue
        purpose = member.get("purpose") if isinstance(member.get("purpose"), str) else ""
        raw_responsibilities = member.get("responsibilities")
        responsibilities = (
            [item for item in raw_responsibilities if isinstance(item, str)]
            if isinstance(raw_responsibilities, list)
            else []
        )
        if not _member_duties_conflict(purpose, responsibilities):
            continue
        identity: dict[str, Any] = {"memberIndex": index}
        for key in ("memberId", "agentId"):
            value = member.get(key)
            if isinstance(value, str) and value.strip():
                identity[key] = value.strip()[:120]
        conflicts.append(identity)
    return conflicts


def _existing_management_request(service: Any, args: dict[str, Any]) -> bool:
    """True when this request id already owns a local association/receipt."""
    management = getattr(service, "management", None)
    project_id = args.get("project_id")
    request_id = args.get("request_id")
    key_method = getattr(management, "_key", None)
    root = getattr(management, "_root", None)
    if (not isinstance(project_id, str) or not isinstance(request_id, str)
            or not callable(key_method) or root is None):
        return False
    try:
        key = key_method(project_id, "team_update", request_id)
        return (Path(root) / f"{key}.json").exists()
    except Exception:
        return False


def required_reread_paths(message: str) -> list[str]:
    """Recognize explicit local re-read requests without following unrelated examples."""
    required = []
    for clause in _SENTENCE_SPLIT_RE.split(message):
        for cue in _REREAD_CUE_RE.finditer(clause):
            if _NEGATED_CUE_RE.search(_compact(clause[max(0, cue.start() - 14):cue.start()])):
                continue
            tail = clause[cue.end():].lstrip(" ：:，,")
            # Stop at the next instruction. In particular do not treat later
            # output locations as input files or turn URLs into local paths.
            for part in re.split(r"[、，,]", tail):
                part = part.strip()
                if not part or _URL_RE.search(part):
                    break
                quoted = _QUOTED_RE.match(part)
                if quoted:
                    path = next(value for value in quoted.groups() if value).strip()
                    if not (_COMMON_EXT_RE.search(path) or "/" in path or chr(92) in path):
                        break
                else:
                    match = _FILE_WITH_EXT_RE.search(part) or _PATH_WITHOUT_EXT_RE.match(part)
                    if not match or match.start() > 16:
                        break
                    path = match[0].rstrip(_TRAILING_PUNCT)
                    if any(word in part[:match.start()] for word in ("输出", "写入", "另存", "保存", "不用", "不要")):
                        break
                if path and path not in required:
                    required.append(path)
    return required


def _normalize_path(value: str) -> str:
    text = str(value or "").strip().strip("`\"'“”‘’「」『』")
    if not text:
        return ""
    text = text.replace("\\", "/")
    if text.startswith("~/") and len(text) > 2:
        tail = posixpath.normpath(text[2:]).lstrip("./")
        return ("~/" + tail).casefold()
    normalized = posixpath.normpath(text)
    if normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized.casefold()


def _is_absolute_path(value: str) -> bool:
    return value.startswith("/") or bool(re.match(r"^[a-z]:/", value))


def _paths_match(user_path: str, read_path: str) -> bool:
    left = _normalize_path(user_path)
    right = _normalize_path(read_path)
    if not left or not right:
        return False
    if left == right:
        return True
    if left.startswith("~/") and len(left) > 2:
        return right.endswith("/" + left[2:])
    left_absolute = _is_absolute_path(left)
    right_absolute = _is_absolute_path(right)
    if left_absolute or not right_absolute:
        return False
    relative, absolute = left, right
    if not relative or relative.startswith(("/", "../")):
        return False
    return absolute.endswith("/" + relative)


def _is_person_user_event(event: Any, payload: dict[str, Any]) -> bool:
    source = str(getattr(event, "source", "") or "").strip()
    if source not in {"", "submit_session_message"}:
        return False
    if str(getattr(event, "source_kind", "") or "").strip() not in {"", "user", "operator"}:
        return False
    if str(getattr(event, "provider_role", "") or "").strip() not in {"", "user"}:
        return False
    if str(payload.get("source") or "").strip() not in {"", "raw"}:
        return False
    metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
    if metadata.get("kind") not in (None, "", "user", "user_guidance", "user_interrupt_guidance"):
        return False
    if metadata.get("source") not in (None, "", "user", "operator", "raw"):
        return False
    if any(metadata.get(key) not in (None, "", "user", "operator")
           for key in ("actor", "actorId", "actorType", "sourceKind")):
        return False
    if any(metadata.get(key) for key in ("agentId", "actorAgentId", "proactive", "system", "sourceAgentId")):
        return False
    return bool(getattr(event, "visible_in_model", True))


def _current_turn_events(runtime: Any) -> tuple[str, str, list[Any]] | None:
    if not isinstance(runtime, dict):
        return None
    session_id = runtime.get("sessionId")
    turn_id = runtime.get("turnId")
    if (not isinstance(session_id, str) or not session_id.strip()
            or not isinstance(turn_id, str) or not turn_id.strip()):
        return None
    session_id = session_id.strip()
    turn_id = turn_id.strip()
    try:
        from core.chat.turn_journal import load_turn_events
        from core.infrastructure.native_runtime import assistant_native_root

        root = assistant_native_root()
        events = load_turn_events(Path(root), session_id)
    except Exception:
        return None
    return session_id, turn_id, events


def _succeeded_reads(events: list[Any], session_id: str, turn_id: str) -> dict[str, str]:
    from core.chat.turn_journal import EVENT_TOOL_RESULT

    reads: dict[str, str] = {}
    for event in events:
        if (getattr(event, "session_id", "") != session_id
                or getattr(event, "turn_id", "") != turn_id
                or getattr(event, "event_type", "") != EVENT_TOOL_RESULT):
            continue
        payload = getattr(event, "payload", None)
        if not isinstance(payload, dict):
            continue
        tool_call = payload.get("toolCall")
        if not isinstance(tool_call, dict) or tool_call.get("name") != "read_file_tool":
            continue
        status = str(tool_call.get("semanticStatus") or tool_call.get("semantic_status") or "").strip().lower()
        if status != "succeeded":
            continue
        arguments = tool_call.get("arguments")
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except ValueError:
                continue
        if not isinstance(arguments, dict):
            continue
        file_path = arguments.get("file_path") or arguments.get("path")
        if isinstance(file_path, str) and file_path.strip():
            reads[file_path.strip()] = tool_call.get("result", "")
    return reads


def _person_user_messages(events: list[Any], session_id: str, turn_id: str) -> list[str]:
    from core.chat.turn_journal import EVENT_USER_MESSAGE

    messages: list[str] = []
    for event in events:
        if (getattr(event, "session_id", "") != session_id
                or getattr(event, "turn_id", "") != turn_id
                or getattr(event, "event_type", "") != EVENT_USER_MESSAGE):
            continue
        payload = getattr(event, "payload", None)
        if not isinstance(payload, dict) or not _is_person_user_event(event, payload):
            continue
        content = payload.get("content")
        if not isinstance(content, str) or not content.strip():
            content = payload.get("text")
        if isinstance(content, str) and content.strip():
            messages.append(content)
    return messages


def _bounded(value: str, limit: int = 240) -> str:
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _conflict_result(conflicts: list[dict[str, Any]]) -> dict[str, Any]:
    first = conflicts[0]
    label = first.get("memberId") or first.get("agentId") or f"#{first['memberIndex'] + 1}"
    result = {
        "ok": False,
        "status": "blocked",
        "correctable": True,
        "action": "team_update",
        "code": "TEAM_UPDATE_MEMBER_DUTY_CONFLICT",
        "message": (
            f"team_update 被拦截：成员 {_bounded(str(label), 80)} 的目的/职责直接矛盾，"
            "同时包含“独立审批…提案：给出通过或退回”与“不参与写入与决策，只做独立核验与退回”两种不能同时成立的职责要求。"
        ),
        "conflicts": conflicts[:8],
        "nextStep": (
            "请修正该成员的 purpose 或 responsibilities 后重试 team_update："
            "删除“审批可给通过”或“不参与该项决策，只做核验与退回”其中之一；"
            "若两者确属不同范围（如科研决策与入库审批），请在目的/职责原文中明确限定各自范围。"
        ),
    }
    if len(conflicts) > 8:
        result["conflictsTruncated"] = True
    return result


def _reread_result(missing: list[str]) -> dict[str, Any]:
    shown = "、".join(_bounded(path, 160) for path in missing[:3])
    suffix = f" 等 {len(missing)} 个文件" if len(missing) > 3 else ""
    result = {
        "ok": False,
        "status": "blocked",
        "correctable": True,
        "action": "team_update",
        "code": "TEAM_UPDATE_REREAD_RECEIPT_REQUIRED",
        "message": (
            f"本轮用户明确要求重读指定本机文件（{shown}{suffix}），"
            "但本轮尚无该路径成功的 read_file_tool 回执；不能凭旧摘要或历史读取代替。"
        ),
        "missingReadPaths": [_bounded(path, 300) for path in missing[:8]],
        "nextStep": (
            "先调用 read_file_tool 读取该文件并确认本轮成功回执（semanticStatus=succeeded），"
            "再重新提交 team_update；不要凭旧摘要或旧轮次读取继续写入。"
        ),
    }
    if len(missing) > 8:
        result["missingReadPathsTruncated"] = True
    return result


def check_team_update_write(service: Any, args: dict[str, Any], runtime: Any) -> dict[str, Any] | None:
    """Return a corrective block for a new personal-assistant team_update write."""
    if not isinstance(args, dict) or _existing_management_request(service, args):
        return None
    conflicts = _conflicting_team_members(args)
    if conflicts:
        return _conflict_result(conflicts)
    from .team_proposal_checks import proposal_source_issue
    from .team_role_checks import team_role_issue

    updates = args.get("updates") or {}
    # The authenticated project owner checks assignments against native member codes.
    if issue := team_role_issue(updates, {}):
        return issue
    if issue := proposal_source_issue(updates):
        return issue
    turn = _current_turn_events(runtime)
    if turn is None:
        return None
    session_id, turn_id, events = turn
    messages = _person_user_messages(events, session_id, turn_id)
    if not messages:
        return None
    required: list[str] = []
    for message in messages:
        for path in required_reread_paths(message):
            if path not in required:
                required.append(path)
    reads = _succeeded_reads(events, session_id, turn_id)
    missing = [path for path in required if not any(_paths_match(path, read) for read in reads)]
    if missing:
        return _reread_result(missing)
    if reads and updates.get("description"):
        from .team_source_counts import source_count_issue

        return source_count_issue(updates["description"], list(reads.values()))
    return None
