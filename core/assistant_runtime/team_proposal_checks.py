"""Conservative source-registration checks for personal-assistant team updates."""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

_SENTENCE_SPLIT_RE = re.compile(r"[。；;！!？?\n]+")
_PROPOSAL_CONTEXT_RE = re.compile(
    r"(?:(?:团队|共享|本地|项目)?知识库(?:中|里|内)?(?:目前|当前|暂)?(?:为|是|是为)?(?:空(?:的)?(?:时|下)?[，,]?)?"
    r"(?:的)?(?:现有|已有|正式|新增|首条|第一条|第一项|首个|首篇)?(?:的)?(?:正式)?(?:知识)?提案"
    r"|知识提案|空库(?:中|里|内|的)?(?:首条|第一条|第一项|首个|首篇)?(?:的)?(?:正式)?(?:知识(?:库)?)?提案)"
)
_RAW_TARGET = (
    r"(?:原始\s*(?:资料|文件|文本|数据|素材|内容|来源|文档|PDF)(?:路径|链接)?|原文(?:路径|文件|内容|资料|链接)?"
    r"|原文件(?:路径)?|(?:本地|文件|文档|资料|原文)?路径|PDF(?:文件|路径)?|(?:外部|网页|原始)?链接|网址|URL)"
)
_CITE_VERB = r"(?:引用|使用|采用|以|用|凭|依据|填|写|提供|把|将|拿)"
_RAW_CITE_RE = re.compile(
    rf"(?:直接\s*{_CITE_VERB}?\s*{_RAW_TARGET}|(?:仅需|只需|仅凭)\s*{_CITE_VERB}?\s*{_RAW_TARGET}"
    rf"|(?:可(?:以)?|允许|支持|能)\s*{_CITE_VERB}?\s*{_RAW_TARGET}\s*(?:即可|就行|就(?:能|可)?(?:提案|提交)?|作为(?:来源|依据)|当作?来源|提交提案|提案)"
    rf"|(?:可(?:以)?)?(?:只|仅)(?:能)?(?:需|用|写|列|留|提供|填|凭)\s*{_RAW_TARGET}"
    rf"|{_RAW_TARGET}\s*(?:即可|就行|就(?:能|可)(?:提案|提交)?|可(?:直接)?作为(?:来源|依据)|作为(?:来源|依据)|当作?来源|为准|直接(?:作为|提交|提案|引用)?))",
    re.IGNORECASE,
)
_SOURCE_WAIVER_RE = re.compile(
    r"(?:无需|无须|不必|不用|不需(?:要)?|免于|免去|跳过|绕过|不(?:需要|必|用)?|不要求|未要求)\s*(?:先|事先|再|做|走|进行)?"
    r"\s*(?:来源登记|中央来源|来源记录(?:\s*ID)?|(?:登记|建立|创建|生成|使用|关联|补齐)[^，,。；;！!\n]{0,18}?来源(?:记录)?)"
    r"|(?:来源登记|来源记录(?:\s*ID)?)\s*(?:可|可以|均)?\s*(?:省略|跳过|免去|非必需|不需要|不用)",
    re.IGNORECASE,
)
_REGISTERED_RE = re.compile(
    r"(?:(?:登记|建立|创建|生成|关联|补齐|绑定)[^，,。；;！!\n]{0,18}?来源(?:记录|登记)?(?:\s*ID)?"
    r"|(?:同步|随提案|一并)\s*(?:同步)?\s*(?:建|建立|创建|登记)\s*来源"
    r"|来源(?:记录|登记)(?:\s*ID)?\s*(?:必须|须|应|需先|先|另行|随后|再|一并|已经?|将)?\s*(?:先)?(?:登记|建立|创建|生成|关联|补齐|填写|提供|提交|标明|注明|附上)"
    r"|(?:使用|引用|以|用|提供|凭|带|提交|填写|填|登记|建立|创建|关联|绑定|标明|注明|附上)\s*(?:已登记|已关联中央来源的?)?\s*(?:来源记录(?:\s*ID)?|中央来源(?:\s*ID)?))",
    re.IGNORECASE,
)
_NEGATED_BEFORE_RE = re.compile(
    r"(?:(?:不得|不能|不可|禁止|严禁|不要|勿|不应|不宜|不允许|不支持|不接受|不建议|不推荐|并非|不是)[^，,。；;！!\n]{0,22}"
    r"|(?:不必|无需|无须|不用|不需(?:要)?|避免|拒绝|没有|没|跳过|绕过|绕开|免于|免去|不要求|未要求|未|不|无|别)(?:再|先|事先|直接)?)\s*$"
)
_REJECTED_AFTER_RE = re.compile(
    r"^[^，,。；;！!\n]{0,16}?(?:不允许|不支持|不接受|不被允许|不可行|不可|不能|不得|禁止|严禁|不行|不成立|不够|不足|错误|不对|是错的|会被拦截|吗)"
)
_UNCERTAIN_RE = re.compile(r"(?:是否|能否|可否|取决于|待确认|待定)")


def _blocked() -> dict[str, Any]:
    return {
        "ok": False, "status": "blocked", "correctable": True, "action": "team_update",
        "code": "TEAM_PROPOSAL_SOURCE_REGISTRATION_REQUIRED",
        "message": (
            "团队文案把知识库首条提案写成可直接引用原始资料或跳过来源登记。"
            "正式知识提案（含首条）必须使用已关联中央来源的来源记录 ID；"
            "请先登记来源记录，或走同步建来源的入口，单列原文路径不够。请修正后重试 team_update。"
        ),
    }


def _effective_matches(sentence: str, pattern: re.Pattern[str], before_width: int) -> bool:
    for match in pattern.finditer(sentence):
        if _NEGATED_BEFORE_RE.search(sentence[max(0, match.start() - before_width):match.start()]):
            continue
        if _REJECTED_AFTER_RE.match(sentence[match.end():match.end() + 18]):
            continue
        if not _UNCERTAIN_RE.search(sentence[max(0, match.start() - 10):match.end() + 12]):
            return True
    return False


def _sentence_bypasses_registration(sentence: str) -> bool:
    if not _PROPOSAL_CONTEXT_RE.search(sentence):
        return False
    if not (_effective_matches(sentence, _RAW_CITE_RE, 24)
            or _effective_matches(sentence, _SOURCE_WAIVER_RE, 8)):
        return False
    return not any(
        not _NEGATED_BEFORE_RE.search(sentence[max(0, match.start() - 8):match.start()])
        for match in _REGISTERED_RE.finditer(sentence)
    )


def proposal_source_issue(updates: Any) -> dict[str, Any] | None:
    """Return a correctable block for an explicit unregistered-source proposal."""
    if not isinstance(updates, Mapping):
        return None
    texts = [updates.get("purpose"), updates.get("description")]
    members = updates.get("members")
    if isinstance(members, list):
        for member in members:
            if isinstance(member, Mapping):
                texts.append(member.get("purpose"))
                responsibilities = member.get("responsibilities")
                if isinstance(responsibilities, list):
                    texts.extend(responsibilities)
    for raw in texts:
        if isinstance(raw, str):
            for sentence in _SENTENCE_SPLIT_RE.split(raw.replace("`", "").replace("*", "")):
                if sentence.strip() and _sentence_bypasses_registration(sentence):
                    return _blocked()
    return None
