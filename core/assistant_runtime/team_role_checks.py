"""Conservative semantic checks for personal-assistant team role updates."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any


_RESEARCH_DOMAIN = r"(?:科研|研究|学术)(?:判断|决策)"
_DOMAIN_RE = re.compile(_RESEARCH_DOMAIN)
_FORWARD_ASSIGN_RE = re.compile(
    rf"{_RESEARCH_DOMAIN}(?:[（(][^）)]{{0,120}}[）)])?\s*"
    r"(?:归属(?:于)?|归|交由|交给|由)\s*(?P<targets>[^，,。；;！!\n]{1,70})"
)
_REVERSE_ASSIGN_RE = re.compile(
    r"(?<![不非未无])(?:交由|交给|由)\s*(?P<targets>[^，,。；;！!\n]{1,60}?)"
    rf"\s*(?:负责|承担|主导|把关|裁决|决定)\s*(?:[（(][^）)]{{0,120}}[）)])?\s*{_RESEARCH_DOMAIN}"
)
_EXCLUDED_BEFORE_RE = re.compile(r"(?:不含|不包括|不包含|排除|除去?|而非|不是|非)\s*$")
_EXCLUDED_AFTER_RE = re.compile(r"^\s*(?:除外|之外|以外)")
_SELF_TARGET_RE = re.compile(r"^(?:我|本人|本成员|该成员|此成员|本角色|自己|自身)")
_NEGATED_DOMAIN_BEFORE_RE = re.compile(
    r"(?:不做|不负责|不参与|不承担|不介入|不进行|不从事|不主导|不决定|不涉及|"
    r"不|无权|不能|不得|禁止|勿|无需|不用)(?:任何|相关|独立|具体)?(?:的)?\s*$"
)
_NEGATED_DOMAIN_AFTER_RE = re.compile(
    r"^[^，,。；;！!\n]{0,10}?(?:不再由|不再归|并非由|不是由|不由|不归|不属于|"
    r"不负责|不参与|不承担|与我无关|与本人无关)"
)
_BACKWARD_NEGATION_RE = re.compile(r"(?:不|并非|并不是|不是|未|没有|无|而非)\s*$")
_TARGET_VERB_RE = re.compile(r"(?:负责|承担|主导|把关|裁决|决定)\s*$")

_APPROVED_WRITEBACK_RE = re.compile(
    r"(?:经过?|已由|已经由|由|已经?|获得|获)"
    r"[^，,。；;！!\n]{0,36}?"
    r"(?:审批|审核|批准|核准|审定|评审|复核)\s*(?:已)?通过(?:后的|的)\s*"
    r"(?P<object>[^，,。；;！!\n]{1,48}?)"
    r"(?P<action>写入|写进|录入|存入|保存到|保存至|上传到|上传至|归档到|归档至|编入|入库)"
    r"(?P<after>[^，,。；;！!\n]{0,12})"
)
_NEGATED_APPROVAL_BEFORE_RE = re.compile(r"(?:未|没有|没|无|尚未|不曾|并非|不是)\s*$")
_NEGATED_WRITE_BEFORE_RE = re.compile(
    r"(?:严禁|不要|不得|不能|不会|不应|不准|不许|无需|无须|不用|不必|不再|不予|"
    r"禁止|勿|别|避免|拒绝|不愿|没有安排|未安排|未计划|未要求|没有|未|并非|不是由|并非由|不由|"
    r"不负责|不参与|不执行|不做|不进行|不是我|并非我|非本人|非我|不)"
    r"(?:再|重复|二次|自行|手动|人工|直接|另行|额外|负责|参与|执行|进行|做|"
    r"把|将|由|我|本人|本成员|该成员|他人|\s)*$"
)
_AUTOMATION_RE = re.compile(
    r"(?:自动|由系统|系统(?:会|将|负责|自动)?|平台(?:会|将|自动)?)"
    r"(?:负责|完成|执行|进行|处理|\s)*$"
)
_VERIFY_BEFORE_RE = re.compile(
    r"(?:只|仅|负责|主要)?(?:核对|核验|核查|检查|确认|查看|校验|验收|审计|追踪)"
    r"(?:是否|一下|相关|入库|的|\s)*$"
)
_NON_WRITE_SUFFIX_RE = re.compile(
    r"^\s*(?:的|与|及|或)?\s*(?:回执|结果|状态|记录|清单|批次|日志|情况|是否|进度|信息|"
    r"申请|提案|请求|流程|手续|审批|审核|标准|规范|规则|要求|条件|前|之前|核验|核对|核查|检查|"
    r"确认|校验|验收)"
)
_KB_TARGET_RE = re.compile(r"^\s*(?:团队|项目|共享|本地|本)?知识库")
_SENTENCE_SPLIT_RE = re.compile(r"[。；;！!\n]+")


def _blocked(code: str, message: str) -> dict[str, Any]:
    return {
        "ok": False,
        "status": "blocked",
        "correctable": True,
        "action": "team_update",
        "code": code,
        "message": message,
    }


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _plain(text: str) -> str:
    return re.sub(r"[`*]+", "", text)


def _string_items(value: Any) -> list[str]:
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def _code_pattern(code: str) -> re.Pattern[str]:
    return re.compile(
        rf"(?<![A-Za-z0-9_.:-]){re.escape(code)}(?![A-Za-z0-9_.:-])",
        re.IGNORECASE,
    )


def _target_mentions_code(targets: str, code: str) -> bool:
    if not code:
        return False
    for match in _code_pattern(code).finditer(targets):
        before = targets[max(0, match.start() - 12):match.start()]
        after = targets[match.end():match.end() + 8]
        if not _EXCLUDED_BEFORE_RE.search(before) and not _EXCLUDED_AFTER_RE.match(after):
            return True
    return False


def _assigned_codes(texts: list[str], codes: list[str]) -> set[str]:
    found: set[str] = set()
    for raw in texts:
        text = _plain(raw)
        for pattern in (_FORWARD_ASSIGN_RE, _REVERSE_ASSIGN_RE):
            for match in pattern.finditer(text):
                if pattern is _REVERSE_ASSIGN_RE and _BACKWARD_NEGATION_RE.search(
                    text[max(0, match.start() - 8):match.start()]
                ):
                    continue
                targets = match.group("targets")
                found.update(code for code in codes if _target_mentions_code(targets, code))
    return found


def _is_self_target(targets: str, own_code: str, role: str) -> bool:
    if _target_mentions_code(targets, own_code):
        return True
    cleaned = targets.strip(" ：:，,。；;")
    if _SELF_TARGET_RE.match(cleaned):
        return True
    normalized_role = _plain(role).strip().casefold()
    cleaned = _TARGET_VERB_RE.sub("", cleaned).strip().casefold()
    return bool(normalized_role and cleaned == normalized_role)


def _denies_research_judgment(fields: list[str], own_code: str, role: str) -> bool:
    for raw in fields:
        text = _plain(raw)
        for match in _FORWARD_ASSIGN_RE.finditer(text):
            if not _is_self_target(match.group("targets"), own_code, role):
                return True
        for match in _DOMAIN_RE.finditer(text):
            before = text[max(0, match.start() - 18):match.start()]
            after = text[match.end():match.end() + 28]
            if _NEGATED_DOMAIN_BEFORE_RE.search(before) or _NEGATED_DOMAIN_AFTER_RE.match(after):
                return True
    return False


def _research_judgment_conflict(
    updates: Mapping[str, Any], agent_codes: Mapping[str, Any], codes: set[str]
) -> str | None:
    if not codes:
        return None
    team_texts = [_text(updates.get("purpose")), _text(updates.get("description"))]
    assigned = _assigned_codes(team_texts, sorted(codes, key=len, reverse=True))
    if not assigned:
        return None
    raw_members = updates.get("members")
    if not isinstance(raw_members, list):
        return None
    for member in raw_members:
        if not isinstance(member, Mapping):
            continue
        agent_id = member.get("agentId")
        raw_code = agent_codes.get(agent_id) if isinstance(agent_id, str) else None
        code = raw_code.strip() if isinstance(raw_code, str) else ""
        if code not in assigned:
            continue
        items = _string_items(member.get("responsibilities"))
        role = _text(member.get("role"))
        fields = [role, _text(member.get("purpose")), *items]
        if _denies_research_judgment(fields, code, role):
            return code
    return None


def _manual_writeback(sentence: str) -> bool:
    for match in _APPROVED_WRITEBACK_RE.finditer(sentence):
        approval_start = match.start()
        action_start = match.start("action")
        before_approval = sentence[max(0, approval_start - 18):approval_start]
        before_action = sentence[approval_start:action_start]
        if _NEGATED_APPROVAL_BEFORE_RE.search(sentence[max(0, approval_start - 6):approval_start]):
            continue
        if _NEGATED_WRITE_BEFORE_RE.search(before_approval) or _NEGATED_WRITE_BEFORE_RE.search(before_action):
            continue
        if "自动" in sentence[max(0, approval_start - 4):match.end()]:
            continue
        if _AUTOMATION_RE.search(sentence[max(0, action_start - 24):action_start]):
            continue
        if _VERIFY_BEFORE_RE.search(before_approval):
            continue
        action = match.group("action")
        after = match.group("after")
        if action == "入库":
            if not re.search(r"知识|证据|提案|结论|记忆|文献", sentence):
                continue  # Physical inventory and unrelated delivery approvals.
            if _NON_WRITE_SUFFIX_RE.match(after):
                continue
        else:
            target = _KB_TARGET_RE.match(after)
            if not target or _NON_WRITE_SUFFIX_RE.match(after[target.end():]):
                continue
        return True
    return False


def _approved_knowledge_writeback(updates: Mapping[str, Any]) -> bool:
    raw_members = updates.get("members")
    if not isinstance(raw_members, list):
        return False
    for member in raw_members:
        if not isinstance(member, Mapping):
            continue
        items = _string_items(member.get("responsibilities"))
        fields = [_text(member.get("role")), _text(member.get("purpose")), *items]
        for raw in fields:
            for sentence in _SENTENCE_SPLIT_RE.split(_plain(raw)):
                if sentence.strip() and _manual_writeback(sentence):
                    return True
    return False


def team_role_issue(updates: Any, agent_codes: Any) -> dict[str, Any] | None:
    """Return a correctable block for an obvious team-role contradiction."""
    if not isinstance(updates, Mapping) or not isinstance(agent_codes, Mapping):
        return None
    codes = {
        code.strip() for code in agent_codes.values()
        if isinstance(code, str) and code.strip()
    }
    code = _research_judgment_conflict(updates, agent_codes, codes)
    if code:
        return _blocked(
            "TEAM_ROLE_RESEARCH_JUDGMENT_CONFLICT",
            f"团队文案把科研判断分给成员 {code}，但该成员职责又写明科研判断不归其负责。"
            "请统一团队与成员的科研判断分工后重试 team_update。",
        )
    if _approved_knowledge_writeback(updates):
        return _blocked(
            "TEAM_ROLE_APPROVED_KNOWLEDGE_WRITEBACK",
            "成员职责要求把已审批通过的内容写入知识库或入库，但审批通过后系统会自动入库。"
            "请改为提交提案并核对入库回执，不要安排二次写入。",
        )
    return None
