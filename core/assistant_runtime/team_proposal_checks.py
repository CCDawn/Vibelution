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

_ID_CLAUSE_BREAK_RE = re.compile(r"[，,；;]")
_CENTRAL_ID_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:centralSourceIds?|中央来源(?:的)?(?:记录)?\s*(?:ID|标识|编号))(?![A-Za-z0-9_])",
    re.IGNORECASE,
)
_LOCAL_REF_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:sourceArtifactIds?)(?![A-Za-z0-9_])"
    r"|(?<!中央)来源记录(?:\s*(?:ID|标识|编号))?"
    r"|(?:本库|本地|库内)(?:来源)?记录",
    re.IGNORECASE,
)
_PROPOSAL_WORKFLOW_RE = re.compile(
    r"提案|待入库|拟入库|入库(?:审批|审核|结论)|"
    r"(?:审批|审核|评审|复核|审查)[^，,。；;！!\n]{0,20}(?:可追溯引用|重查|复现|入库)"
)
_NON_KNOWLEDGE_RE = re.compile(
    r"(?:(?:非|不是|并非|不属于|不涉及|不进入|无需进入|不入库)[^，,。；;！!\n]{0,8}(?:知识(?:库|提案|条目)?|入库))"
    r"|(?:(?:论文|产品|备份|营销|销售|采购|预算|招聘|旅行|活动|普通)提案)"
)
_KNOWLEDGE_SIGNAL_RE = re.compile(r"知识库|知识提案|待入库|拟入库|可追溯引用|重查|复现")
_USE_VERB_RE = re.compile(
    r"引用|使用|采用|填写|填入|填|写|列|提供|附上|附|注明|标注|提交|依赖|依靠|"
    r"依据|根据|凭|按照|通过|用|(?<!中央)来源\s*(?:为|是|用|写|填|选|[:：=])"
)
_REGISTRATION_STEP_RE = re.compile(
    r"(?<!已)(?<!已经)(?:登记|注册|创建|建立|采集|收录|取得|获取|返回|生成|保存|留存|补齐|绑定|关联|填写|填入|写入)"
    r"[^，,。；;！!？?\n的]{0,12}?"
    r"(?:centralSourceIds?|中央来源(?:记录)?\s*(?:ID|标识|编号)|中央来源|(?:本库|本地|库内)?(?:来源)?记录)"
    r"|中央来源(?:登记|注册|创建|建立|收录|采集)",
    re.IGNORECASE,
)
_PROPOSAL_BEFORE_VERB_RE = re.compile(
    r"(?:(?:知识)?提案\s*|"
    r"(?:知识)?提案[^，,。；;！!？?\n]{0,6}?(?:须|需|需要|应|应当|必须|要|可|可以|只|仅)\s*)$"
)
_RELATION_RE = re.compile(r"(?:关联|绑定|对应|映射|指向|关系)")
_NEGATED_RELATION_BEFORE_RE = re.compile(
    r"(?:不|非|未|无|没有|无法|不能|不存在|并无)(?:直接|实际|必然|自动|显式|形成)?\s*$"
)
_POSITIVE_AUX = (
    r"(?:(?:也|还|同时|并|均|可|可以|能|能够|需|需要|须|应|应当|必须|只|仅|"
    r"直接|一并|用于|用来|拿来|后|再|然后|随后|\s)*)"
)
_CENTRAL_SUFFIX_SOURCE_RE = re.compile(
    rf"^\s*{_POSITIVE_AUX}"
    r"(?:作为|当作|用作|作|当|充当|为|填入|填写|填作|填为|写入|写为|写成|列为|列入|提交|提供|附上|注明|标注|用于|用来)"
    r"(?P<bridge>[^，,。；;！!？?\n]{0,14}?)"
    r"(?:知识提案|提案(?:的)?(?:来源|引用|依据|字段)|引用字段|引用依据|来源记录\s*(?:ID|标识|编号)|"
    r"来源(?=\s*(?:$|[，,。；;！!]|即可|就行|提交|提案|依据|引用|字段))|"
    r"提案(?=\s*(?:$|[，,。；;！!]|来源|引用|依据)))"
)
_CENTRAL_SUFFIX_REVIEW_RE = re.compile(
    rf"^\s*{_POSITIVE_AUX}(?:重查|复现|核对|核验|校验|追溯|审批|审核|评审|复核|审查)"
)
_CENTRAL_SUFFIX_FIELD_RE = re.compile(
    rf"^\s*{_POSITIVE_AUX}"
    r"(?:填写|填|填入|写入|写进|列出|列为|列入|提交|提供|附上|注明|标注|引用|使用)"
    r"(?:\s*(?:即可|就行))?\s*$"
)
_CENTRAL_ALIAS_RE = re.compile(
    r"^\s*[（(]\s*(?:centralSourceIds?|中央来源(?:的)?(?:记录)?\s*(?:ID|标识|编号))\s*[）)]",
    re.IGNORECASE,
)
_BRIDGE_NEGATED_RE = re.compile(
    r"(?:不|非|未|无|没有|并非|不是|无需|不得|不能|不可|不应|不必|不用)"
    r"(?![^，,；;]*(?:而|但|却|不过|改为|改用|转为|转用|反而))"
)
_ID_NEGATED_BEFORE_RE = re.compile(
    r"(?:(?:不得|不能|不可|禁止|严禁|不要|勿|不应|不宜|不允许|不支持|不接受|不建议|不推荐|"
    r"无法|并非|不是|而非|而不是|不必|无需|无须|不用|避免|拒绝|没有)"
    r"(?![^，,；;]*(?:而|但|却|不过|改为|改用|转为|转用|反而))"
    r"|(?:(?:未|无|没|别|不)(?:再|先|事先|直接|自行|单独|仅|只|以|把|将|拿|对|会|能|可|要|\s)*))\s*$"
)
_POST_NEGATED_RE = re.compile(
    r"^\s*(?:(?:也|还|并|均|应|应当|须|必须|仅|只|\s)*)"
    r"(?:不得|不能|不可|不应|不宜|无需|无须|不必|不用|禁止|严禁|勿|不是|并非|非|不)"
)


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


def _ambiguous_blocked() -> dict[str, Any]:
    return {
        "ok": False, "status": "blocked", "correctable": True, "action": "team_update",
        "code": "TEAM_PROPOSAL_SOURCE_ID_AMBIGUOUS",
        "message": (
            "团队文案把知识提案的来源写成或混同于中央来源记录 ID。"
            "正式知识提案应引用本库来源记录 ID（sourceArtifactId），"
            "该记录关联的中央来源记录 ID 是 centralSourceId；两者关系须写清，不能混用。"
            "请修正后重试 team_update。"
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


def _clause_bounds(sentence: str, start: int, end: int) -> tuple[int, int]:
    left = 0
    for match in _ID_CLAUSE_BREAK_RE.finditer(sentence, 0, start):
        left = match.end()
    right = _ID_CLAUSE_BREAK_RE.search(sentence, end)
    return left, right.start() if right else len(sentence)


def _negated_before(text: str) -> bool:
    return bool(_ID_NEGATED_BEFORE_RE.search(text[-30:]))


def _positive_relation(text: str) -> bool:
    for match in _RELATION_RE.finditer(text):
        before = text[max(0, match.start() - 7):match.start()]
        if not _NEGATED_RELATION_BEFORE_RE.search(before):
            return True
    return False


def _normalized_suffix(suffix: str) -> str:
    stripped = _CENTRAL_ALIAS_RE.sub(" ", suffix, count=1)
    return stripped.lstrip(" \t（()）")


def _source_suffix(suffix: str) -> bool:
    match = _CENTRAL_SUFFIX_SOURCE_RE.match(suffix)
    return bool(match and not _BRIDGE_NEGATED_RE.search(match.group("bridge")))


def _registration_scoped_use(
    prefix: str, through_central: str, verb: re.Match[str], middle: str, suffix: str
) -> bool:
    before_verb = prefix[:verb.start()]
    if _PROPOSAL_BEFORE_VERB_RE.search(before_verb):
        return False
    if _REGISTRATION_STEP_RE.search(suffix) or _REGISTRATION_STEP_RE.search(before_verb):
        return True
    if verb.group(0) in {"依据", "根据", "凭", "按照", "通过", "用"}:
        return bool(_REGISTRATION_STEP_RE.search(through_central))
    if verb.group(0) in {"使用", "采用", "填写", "填入", "填", "写"}:
        return bool(_REGISTRATION_STEP_RE.search(middle))
    return False


def _central_rejected(prefix: str, suffix: str, verb: re.Match[str] | None) -> bool:
    if verb is not None:
        if _negated_before(prefix[:verb.start()]) or _negated_before(prefix[verb.end():]):
            return True
    elif _negated_before(prefix):
        return True
    return bool(_REJECTED_AFTER_RE.match(suffix[:24]) or _POST_NEGATED_RE.match(suffix))


def _sentence_confuses_source_ids(sentence: str) -> bool:
    if not _PROPOSAL_WORKFLOW_RE.search(sentence) or _UNCERTAIN_RE.search(sentence):
        return False
    if _NON_KNOWLEDGE_RE.search(sentence) and not _KNOWLEDGE_SIGNAL_RE.search(sentence):
        return False
    sentence_has_local = bool(_LOCAL_REF_RE.search(sentence))
    for central in _CENTRAL_ID_RE.finditer(sentence):
        clause_start, clause_end = _clause_bounds(sentence, central.start(), central.end())
        prefix = sentence[clause_start:central.start()]
        suffix = sentence[central.end():clause_end]
        post_suffix = _normalized_suffix(suffix)
        source_after = _source_suffix(post_suffix)
        review_after = bool(_CENTRAL_SUFFIX_REVIEW_RE.match(post_suffix))
        field_after = bool(_CENTRAL_SUFFIX_FIELD_RE.match(post_suffix))
        verbs = list(_USE_VERB_RE.finditer(prefix))
        verb = verbs[-1] if verbs else None
        if _central_rejected(prefix, suffix, verb):
            continue
        if verb is not None:
            if source_after:
                return True
            middle = prefix[verb.end():]
            through_central = sentence[clause_start:central.end()]
            if not (review_after or field_after) and _registration_scoped_use(
                prefix, through_central, verb, middle, suffix
            ):
                continue
            if sentence_has_local and (
                _positive_relation(middle)
                or (bool(_LOCAL_REF_RE.search(middle)) and _positive_relation(suffix))
            ):
                continue
            return True
        if source_after:
            return True
        relation_in_clause = _positive_relation(prefix) or _positive_relation(suffix)
        if (review_after or field_after) and not (sentence_has_local and relation_in_clause):
            return True
    return False


def proposal_source_issue(updates: Any) -> dict[str, Any] | None:
    """Return a correctable block for explicit source-registration or ID misuse."""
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
                if not sentence.strip():
                    continue
                if _sentence_confuses_source_ids(sentence):
                    return _ambiguous_blocked()
                if _sentence_bypasses_registration(sentence):
                    return _blocked()
    return None
