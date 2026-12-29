# -*- coding: utf-8 -*-
"""Canonical model-visible chat messages.

This module is the boundary between persisted/UI conversation shapes and the
LLM-facing message chain. UI projections may keep camelCase fields such as
``toolCalls``.

Mature-agent alignment: keep protocol-faithful ``assistant.tool_calls`` +
``tool`` result chains for both live turns and history seed. Do not rewrite
completed tools into truncated "历史工具结果" prose.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Iterable


MODEL_MESSAGE_SCHEMA_VERSION = 1

# Bound historical tool evidence so prior-turn large outputs do not dominate the next request.
HISTORY_TOOL_RESULT_CHAR_LIMIT = 2_000

# A tool_result with an empty body still closes its assistant tool_call at
# replay: dropping it leaves the call dangling, the provider chain repair then
# degrades it silently and the fail-closed send invariant permanently rejects
# every later send for that session. Both replay layers synthesize this exact
# placeholder so calls and results stay one-to-one.
EMPTY_TOOL_RESULT_PLACEHOLDER_TEXT = "（空结果）工具已执行但未返回可见输出。"


@dataclass(frozen=True)
class ProviderMessageChain:
    """Canonical provider-facing message chain for one live turn."""

    messages: tuple[Any, ...]
    repaired: bool = False

    @classmethod
    def from_messages(cls, messages: Iterable[Any]) -> "ProviderMessageChain":
        materialized = list(messages or [])
        before = _provider_chain_fingerprint(materialized)
        normalized = _normalize_provider_turn_messages_impl(materialized)
        after = _provider_chain_fingerprint(normalized)
        return cls(messages=tuple(normalized), repaired=before != after)

    def to_provider_payload(self) -> list[Any]:
        return [dict(item) if isinstance(item, dict) else item for item in self.messages]


def normalize_model_messages(messages: Iterable[Any]) -> list[Any]:
    """Return history-safe model messages from mixed persisted message shapes."""

    return normalize_model_history_messages(messages)


def normalize_model_history_messages(messages: Iterable[Any]) -> list[Any]:
    """Return protocol-faithful history for the next model request.

    Tool call / tool result pairs stay structured (same as the live provider
    chain). Orphan or illegal fragments are repaired by
    ``ProviderMessageChain`` without prose splicing or char truncation.
    """

    return normalize_provider_turn_messages(messages)


def normalize_provider_turn_messages(messages: Iterable[Any]) -> list[Any]:
    """Return provider-facing messages with illegal historical tool chains repaired."""

    return ProviderMessageChain.from_messages(messages).to_provider_payload()


class _LogSet:
    """A set with a position-tagged undo log for resumable projections.

    Set-valued carry state that grows with the stream (tool-call id spaces,
    identity keys) cannot be copied per commit without O(n) cost per turn, so
    additions are logged under the window position that produced them. A
    commit at position ``p`` simply rolls the log back to ``p``'s mark; the
    rolled-back state is exactly the committed prefix's state. Not
    thread-safe by itself: callers fork (copy) before mutating.
    """

    __slots__ = ("_values", "_log", "_position")

    def __init__(self, values: Iterable[Any] = (), *, position: int = 0) -> None:
        self._values: set[Any] = set(values)
        self._log: list[tuple[int, Any, bool]] = []
        self._position = int(position)

    def set_position(self, position: int) -> None:
        self._position = int(position)

    def add(self, value: Any) -> None:
        if value in self._values:
            return
        self._values.add(value)
        self._log.append((self._position, value, True))

    def discard(self, value: Any) -> None:
        if value not in self._values:
            return
        self._values.discard(value)
        self._log.append((self._position, value, False))

    def update(self, values: Iterable[Any]) -> None:
        for value in values:
            self.add(value)

    def mark(self) -> int:
        return len(self._log)

    def rollback_to(self, mark: int) -> None:
        while len(self._log) > mark:
            _position, value, added = self._log.pop()
            if added:
                self._values.discard(value)
            else:
                self._values.add(value)

    def snapshot(self) -> "_LogSet":
        """Fork: same contents, fresh empty log, safe to diverge."""

        return _LogSet(self._values)

    def __contains__(self, value: Any) -> bool:
        return value in self._values

    def __iter__(self):
        return iter(self._values)

    def __len__(self) -> int:
        return len(self._values)

    def __repr__(self) -> str:  # pragma: no cover - debug aid
        return f"_LogSet({sorted(self._values, key=repr)!r})"


def _copy_id_set(value: Any) -> Any:
    """Copy a carry id set, preserving :class:`_LogSet` capability."""

    if isinstance(value, _LogSet):
        return value.snapshot()
    return set(value)


@dataclass
class ProviderNormalizeCarry:
    """Resumable carry for the provider-chain normalize pipeline.

    Every field is plain, restorable data (ints, strings, dicts of strings) —
    no external object references — so a carried state can be forked/persisted
    and an appended message tail replayed from it with byte-identical output.
    The repair-stage pending chain is intentionally absent: each feed window
    ends with the deterministic tail demote, so the chain is always closed at
    the carry boundary (an open chain crossing into a later window can only
    happen for same-turn message appends, which the assembler memo guard
    already rejects back to a full replay).
    """

    # Stage 1 (coalesce): pending assistant tool-call envelope awaiting results,
    # plus the running position in the coalesce *input* list (embedded result
    # messages carry it as their sourceIndex).
    coalesce_pending_ids: set[str] = field(default_factory=set)
    coalesce_pending_turn: str = ""
    coalesce_input_seen: int = 0
    # Stage 2 (per-message projection): running position in the coalesced list;
    # this is the provenance baseline every emitted message's sourceIndex
    # continues from.
    message_input_seen: int = 0
    # Stage 3 (adjacent tool-result dedupe): previous key.
    adjacent_prev_key: tuple[str, str, str, str] | None = None
    # Stage 4/5 (chain repair + semantic dedupe): absolute output offset of the
    # current window inside the cumulative repaired list (drives source_index),
    # and the previous semantic-dedupe key.
    repair_output_base: int = 0
    semantic_prev_key: tuple[str, str, str, str] | None = None
    # Stage 6 (chain-wide tool-call-id dedupe): known/used id spaces, the
    # per-turn rename tables, and whether any rename ever fired (a committed
    # rename pins the id space; later appends carrying tool-call ids must fall
    # back to a full replay because the original pass sees future ids in
    # ``known_ids`` that an incremental window cannot).
    chain_known_ids: set[str] = field(default_factory=set)
    chain_used_ids: set[str] = field(default_factory=set)
    chain_turn_final_ids: dict[str, list[str]] = field(default_factory=dict)
    chain_turn_result_seen: dict[str, int] = field(default_factory=dict)
    chain_renamed: bool = False

    def fork(self) -> "ProviderNormalizeCarry":
        """Deep-ish copy: safe to mutate for one append window."""

        return ProviderNormalizeCarry(
            coalesce_pending_ids=set(self.coalesce_pending_ids),
            coalesce_pending_turn=self.coalesce_pending_turn,
            coalesce_input_seen=self.coalesce_input_seen,
            message_input_seen=self.message_input_seen,
            adjacent_prev_key=self.adjacent_prev_key,
            repair_output_base=self.repair_output_base,
            semantic_prev_key=self.semantic_prev_key,
            chain_known_ids=_copy_id_set(self.chain_known_ids),
            chain_used_ids=_copy_id_set(self.chain_used_ids),
            chain_turn_final_ids={
                key: list(value) for key, value in self.chain_turn_final_ids.items()
            },
            chain_turn_result_seen=dict(self.chain_turn_result_seen),
            chain_renamed=self.chain_renamed,
        )

    def snapshot_light(self) -> "ProviderNormalizeCarry":
        """Commit-point copy: small fields copied, log-sets shared by reference.

        The shared :class:`_LogSet` objects are rolled back to the matching
        marks by the caller, so the snapshot must not copy them.
        """

        clone = ProviderNormalizeCarry.__new__(ProviderNormalizeCarry)
        clone.coalesce_pending_ids = set(self.coalesce_pending_ids)
        clone.coalesce_pending_turn = self.coalesce_pending_turn
        clone.coalesce_input_seen = self.coalesce_input_seen
        clone.message_input_seen = self.message_input_seen
        clone.adjacent_prev_key = self.adjacent_prev_key
        clone.repair_output_base = self.repair_output_base
        clone.semantic_prev_key = self.semantic_prev_key
        clone.chain_known_ids = self.chain_known_ids
        clone.chain_used_ids = self.chain_used_ids
        clone.chain_turn_final_ids = {
            key: list(value) for key, value in self.chain_turn_final_ids.items()
        }
        clone.chain_turn_result_seen = dict(self.chain_turn_result_seen)
        clone.chain_renamed = self.chain_renamed
        return clone


class ProviderChainNormalizer:
    """Resumable form of :func:`_normalize_provider_turn_messages_impl`.

    The original is a strict left-to-right pipeline of stream transforms, each
    with finite carry state (coalesce window, per-message sourceIndex counter,
    adjacent-dedupe key, repair pending chain, chain-wide id tables). Feeding
    appended message tails with the carried state therefore produces exactly
    the messages a full replay produces, provided the tail starts at a message
    boundary the carry was taken at and no committed rename pins the id space.
    Each :meth:`feed` window runs the deterministic repair tail-demote at its
    end, so the demote outcome — identical whether it fires at a window
    boundary or at the list end — is always folded in before the carry is
    taken.
    """

    def __init__(self, carry: ProviderNormalizeCarry | None = None) -> None:
        self._carry = carry.fork() if carry is not None else ProviderNormalizeCarry()

    @property
    def carry(self) -> ProviderNormalizeCarry:
        return self._carry

    def feed(self, messages: list[Any]) -> list[Any]:
        carry = self._carry

        # Stage 1: coalesce ledger result bundles into their call envelopes.
        raw_messages = _coalesce_ledger_tool_result_messages_resumable(
            list(messages or []), carry
        )

        # Stage 2: per-message provider projection; sourceIndex continues from
        # the carried position in the coalesced list.
        normalized: list[Any] = []
        message_base = carry.message_input_seen
        for offset, raw in enumerate(raw_messages):
            index = message_base + offset
            carry.message_input_seen = index + 1
            if not isinstance(raw, dict):
                if hasattr(raw, "content") and hasattr(raw, "type"):
                    normalized.append(raw)
                    continue
                text = str(raw or "").strip()
                if text:
                    normalized.append(_base_message("user", text, source_index=index))
                continue
            role = _normalize_role(raw.get("role"))
            if role == "assistant":
                normalized.extend(_assistant_provider_messages(raw, source_index=index))
                continue
            if role == "tool":
                tool_message = _tool_role_message(raw, source_index=index)
                if tool_message:
                    normalized.append(tool_message)
                continue
            message = _base_message(role, _content_value(raw.get("content")), source_index=index)
            _copy_optional(raw, message, ("attachments", "metadata", "references", "reasoning_content"))
            if role == "assistant" and not message.get("content"):
                continue
            if role == "user" and not message.get("content") and not message.get("attachments") and not message.get("references"):
                continue
            normalized.append(message)

        # Stage 3: adjacent tool-result dedupe with the carried previous key.
        deduped: list[Any] = []
        previous_key = carry.adjacent_prev_key
        for message in normalized:
            if not isinstance(message, dict):
                deduped.append(message)
                previous_key = None
                continue
            stable_identity = _message_turn_identity(message)
            key = (
                str(message.get("role") or ""),
                str(message.get("tool_call_id") or ""),
                str(message.get("content") or ""),
                stable_identity,
            )
            if stable_identity and message.get("role") == "tool" and key == previous_key:
                continue
            deduped.append(message)
            previous_key = key if stable_identity else None
        carry.adjacent_prev_key = previous_key

        # Stage 2 has already normalized all tool aliases. Plain dialogue has
        # no chain to repair or rename. Keep semantic dedupe and its carry.
        plain = all(
            isinstance(row, dict) and row.get("role") in ("user", "assistant") and not row.get("tool_calls")
            for row in deduped
        )
        repaired = deduped if plain else _repair_provider_tool_chain_resumable(
            deduped, index_base=carry.repair_output_base
        )
        # Stage 5: semantic adjacent dedupe with the carried previous key.
        semantically_deduped: list[Any] = []
        previous_key = carry.semantic_prev_key
        for message in repaired:
            if not isinstance(message, dict):
                semantically_deduped.append(message)
                previous_key = None
                continue
            role = str(message.get("role") or "")
            identity = ""
            if role == "tool":
                identity = str(message.get("tool_call_id") or message.get("toolCallId") or "")
            stable_identity = _message_turn_identity(message)
            key = (role, str(message.get("content") or ""), identity, stable_identity)
            if stable_identity and key == previous_key:
                continue
            semantically_deduped.append(message)
            previous_key = key if stable_identity else None
        carry.semantic_prev_key = previous_key

        # Stage 6: chain-wide tool-call-id dedupe with the carried id tables.
        if plain:
            output = semantically_deduped
            if output:
                # As in the full walk, a non-tool row ends the previous
                # result mapping but does not free globally used call ids.
                carry.chain_turn_final_ids = {}
                carry.chain_turn_result_seen = {}
        else:
            carry.chain_known_ids.update(_collect_chain_tool_call_ids(semantically_deduped))
            output = _dedupe_chain_tool_call_ids_resumable(semantically_deduped, carry)
        carry.repair_output_base += len(output)
        return output


def _coalesce_ledger_tool_result_messages_resumable(
    messages: list[Any], carry: ProviderNormalizeCarry
) -> list[Any]:
    """Stream form of :func:`_coalesce_ledger_tool_result_messages`.

    Identical walk; the pending envelope state and the input position counter
    live on the carry so appended tails continue exactly where the previous
    window stopped (embedded result messages keep their absolute sourceIndex).
    """

    coalesced: list[Any] = []
    pending_ids = carry.coalesce_pending_ids
    pending_turn_identity = carry.coalesce_pending_turn
    input_base = carry.coalesce_input_seen
    for offset, raw in enumerate(messages):
        source_index = input_base + offset
        carry.coalesce_input_seen = source_index + 1
        if not isinstance(raw, dict):
            coalesced.append(raw)
            pending_ids = set()
            pending_turn_identity = ""
            carry.coalesce_pending_ids = pending_ids
            carry.coalesce_pending_turn = pending_turn_identity
            continue
        role = _normalize_role(raw.get("role"))
        entries = _tool_entries(raw) if role == "assistant" else []
        if not entries and role != "tool":
            coalesced.append(raw)
            pending_ids = set()
            pending_turn_identity = ""
            carry.coalesce_pending_ids = pending_ids
            carry.coalesce_pending_turn = pending_turn_identity
            continue
        result_entries = [
            entry
            for entry in entries
            if _tool_entry_has_result(entry) or _tool_entry_has_empty_result_container(entry)
        ]
        result_ids = [_explicit_tool_call_id(entry) for entry in result_entries]
        result_turn_identity = _message_turn_identity(raw)
        same_pending_turn = (
            not pending_turn_identity
            or not result_turn_identity
            or pending_turn_identity == result_turn_identity
        )
        if (
            pending_ids
            and result_entries
            and len(result_entries) == len(entries)
            and all(result_ids)
            and set(result_ids).issubset(pending_ids)
            and same_pending_turn
        ):
            for tool_index, entry in enumerate(result_entries, start=1):
                normalized = _normalize_tool_call(
                    entry,
                    source_index=source_index,
                    tool_index=tool_index,
                )
                result_content = _tool_result_content(normalized["name"], entry)
                if not result_content and _tool_entry_has_empty_result_container(entry):
                    # An empty result container (journal ``result: []``) still
                    # closes the envelope call: emit the explicit placeholder
                    # instead of dropping the bundle and orphaning the call.
                    result_content = EMPTY_TOOL_RESULT_PLACEHOLDER_TEXT
                if result_content:
                    coalesced.append(
                        _embedded_tool_result_message(
                            raw,
                            normalized,
                            result_content=result_content,
                            source_index=source_index,
                        )
                    )
                pending_ids.discard(normalized["id"])
            if not pending_ids:
                pending_turn_identity = ""
            carry.coalesce_pending_ids = pending_ids
            carry.coalesce_pending_turn = pending_turn_identity
            continue

        coalesced.append(raw)
        if role == "assistant" and entries and not result_entries:
            pending_ids = {
                normalized["id"]
                for tool_index, entry in enumerate(entries, start=1)
                for normalized in [_normalize_tool_call(entry, source_index=source_index, tool_index=tool_index)]
                if normalized
            }
            pending_turn_identity = _message_turn_identity(raw)
            carry.coalesce_pending_ids = pending_ids
            carry.coalesce_pending_turn = pending_turn_identity
            continue
        if role == "tool" and pending_ids:
            pending_ids.discard(_tool_call_id_from_message(raw))
            if not pending_ids:
                pending_turn_identity = ""
            carry.coalesce_pending_ids = pending_ids
            carry.coalesce_pending_turn = pending_turn_identity
            continue
        pending_ids = set()
        pending_turn_identity = ""
        carry.coalesce_pending_ids = pending_ids
        carry.coalesce_pending_turn = pending_turn_identity
    return coalesced


def _repair_provider_tool_chain_resumable(
    messages: list[Any], *, index_base: int = 0
) -> list[Any]:
    """Window form of :func:`_repair_provider_tool_chain`.

    Identical walk over the window with the deterministic tail demote folded
    in at the end. ``index_base`` shifts every source_index into cumulative
    list coordinates so renamed/rewritten messages keep the sourceIndex a full
    replay would assign. The pending chain is always closed when this returns.
    """

    repaired: list[Any] = []
    pending_ids: list[str] = []
    pending_assistant_index = -1
    pending_result_indices: list[int] = []
    pending_tool_names: dict[str, str] = {}
    pending_interrupted_ids: set[str] = set()

    def clear_pending_chain() -> None:
        nonlocal pending_ids, pending_assistant_index, pending_result_indices, pending_tool_names, pending_interrupted_ids
        pending_ids = []
        pending_assistant_index = -1
        pending_result_indices = []
        pending_tool_names = {}
        pending_interrupted_ids = set()

    def demote_pending_chain() -> None:
        nonlocal pending_ids, pending_assistant_index, pending_result_indices, pending_tool_names
        if pending_ids and set(pending_ids).issubset(pending_interrupted_ids):
            for tool_call_id in pending_ids:
                repaired.append(
                    {
                        "role": "tool",
                        "content": "aborted",
                        "tool_call_id": tool_call_id,
                        "metadata": {
                            "schemaVersion": MODEL_MESSAGE_SCHEMA_VERSION,
                            "kind": "interrupted_tool_result",
                            "status": "aborted",
                            "toolName": pending_tool_names.get(tool_call_id, "unknown_tool"),
                        },
                    }
                )
            clear_pending_chain()
            return
        if 0 <= pending_assistant_index < len(repaired):
            assistant = repaired[pending_assistant_index]
            if _provider_message_role(assistant) == "assistant":
                tool_calls = _provider_message_tool_calls(assistant)
                if tool_calls:
                    content_parts = [_visible_text(_provider_message_content(assistant))]
                    for call in tool_calls:
                        name = _provider_tool_call_name(call)
                        content_parts.append(f"历史工具调用未返回结果: {name}")
                    demoted = {
                        "role": "assistant",
                        "content": _join_text_blocks(content_parts),
                    }
                    metadata = _provider_message_metadata(assistant)
                    metadata["kind"] = "historical_unresolved_tool_call"
                    metadata["repairedProviderToolChain"] = True
                    demoted["metadata"] = metadata
                    repaired[pending_assistant_index] = demoted
        for result_index in pending_result_indices:
            if 0 <= result_index < len(repaired):
                result_message = repaired[result_index]
                if _provider_message_role(result_message) == "tool":
                    result_message = _provider_tool_message_dict(
                        result_message, source_index=result_index + index_base
                    )
                    tool_call_id = _provider_message_tool_call_id(result_message)
                    tool_name = pending_tool_names.get(tool_call_id, "")
                    if tool_name:
                        metadata = dict(result_message.get("metadata") or {})
                        metadata.setdefault("toolName", tool_name)
                        result_message["metadata"] = metadata
                    repaired[result_index] = _tool_role_history_message(
                        result_message, source_index=result_index + index_base
                    )
        clear_pending_chain()

    for raw in list(messages or []):
        message = dict(raw) if isinstance(raw, dict) else raw
        role = _provider_message_role(message)
        if role == "assistant":
            if pending_ids:
                demote_pending_chain()
            repaired.append(message)
            tool_call_ids = _message_tool_call_ids(message)
            if tool_call_ids:
                pending_ids = list(tool_call_ids)
                pending_assistant_index = len(repaired) - 1
                pending_result_indices = []
                pending_tool_names = _message_tool_call_names(message)
                metadata = _provider_message_metadata(message)
                interrupted_ids = metadata.get("interruptedToolCallIds") or metadata.get(
                    "interrupted_tool_call_ids"
                ) or []
                pending_interrupted_ids = {
                    str(item or "").strip()
                    for item in list(interrupted_ids or [])
                    if str(item or "").strip()
                }
            continue
        if role == "tool":
            tool_call_id = _provider_message_tool_call_id(message)
            if tool_call_id and tool_call_id in pending_ids:
                repaired.append(message)
                pending_result_indices.append(len(repaired) - 1)
                pending_ids = [item for item in pending_ids if item != tool_call_id]
                if not pending_ids:
                    clear_pending_chain()
                continue
            if pending_ids:
                demote_pending_chain()
            orphan_history = _tool_role_history_message(
                _provider_tool_message_dict(message, source_index=len(repaired) + index_base),
                source_index=len(repaired) + index_base,
            )
            metadata = dict(orphan_history.get("metadata") or {})
            metadata["repairedProviderToolChain"] = True
            orphan_history["metadata"] = metadata
            repaired.append(orphan_history)
            continue
        if pending_ids:
            demote_pending_chain()
        repaired.append(message)
    if pending_ids:
        demote_pending_chain()
    return repaired


def _dedupe_chain_tool_call_ids_resumable(
    messages: list[Any], carry: ProviderNormalizeCarry
) -> list[Any]:
    """Stream form of :func:`_dedupe_chain_tool_call_ids`.

    Identical walk; the known/used id spaces and the per-turn rename tables
    live on the carry. Any rename marks ``chain_renamed`` so the caller can
    refuse later incremental windows (the original pass consults future ids
    through its whole-list ``known_ids`` pre-scan).
    """

    known_ids = carry.chain_known_ids
    used_ids = carry.chain_used_ids
    turn_final_ids = carry.chain_turn_final_ids
    turn_result_seen = carry.chain_turn_result_seen
    deduped: list[Any] = []
    for message in messages:
        role = _provider_message_role(message)
        if role == "assistant":
            turn_final_ids = {}
            turn_result_seen = {}
            tool_calls = _provider_message_tool_calls(message)
            if not tool_calls:
                deduped.append(message)
                continue
            finals_by_id: dict[str, list[str]] = {}
            renamed_calls: list[dict[Any, Any]] = []
            renamed_any = False
            for call in tool_calls:
                call = dict(call)
                call_id = str(call.get("id") or "").strip()
                if call_id:
                    finals = finals_by_id.setdefault(call_id, [])
                    if not finals and call_id not in used_ids:
                        finals.append(call_id)
                        used_ids.add(call_id)
                    else:
                        new_id = _next_deduped_tool_call_id(call_id, known_ids, used_ids)
                        known_ids.add(new_id)
                        used_ids.add(new_id)
                        finals.append(new_id)
                        call["id"] = new_id
                        renamed_any = True
                        carry.chain_renamed = True
                renamed_calls.append(call)
            if renamed_any:
                message = _replace_message_tool_calls(message, renamed_calls)
                _rewrite_assistant_tool_call_id_metadata(message, finals_by_id)
            turn_final_ids = finals_by_id
            deduped.append(message)
            continue
        if role == "tool":
            tool_call_id = _provider_message_tool_call_id(message)
            finals = turn_final_ids.get(tool_call_id) if tool_call_id else None
            if finals:
                position = turn_result_seen.get(tool_call_id, 0)
                turn_result_seen[tool_call_id] = position + 1
                if position < len(finals):
                    new_id = finals[position]
                    if new_id != tool_call_id:
                        message = _replace_message_tool_call_id(message, new_id)
                        _rewrite_tool_message_call_id_metadata(message, tool_call_id, new_id)
            deduped.append(message)
            continue
        turn_final_ids = {}
        turn_result_seen = {}
        deduped.append(message)
    carry.chain_turn_final_ids = turn_final_ids
    carry.chain_turn_result_seen = turn_result_seen
    return deduped


def _normalize_provider_turn_messages_impl(messages: Iterable[Any]) -> list[Any]:
    """Internal implementation owned by :class:`ProviderChainNormalizer`."""

    normalizer = ProviderChainNormalizer()
    return normalizer.feed(list(messages or []))


def _assistant_history_messages(
    message: dict[str, Any],
    *,
    source_index: int,
    suppress_empty_tool_summaries: bool = False,
) -> list[dict[str, Any]]:
    content = _content_value(message.get("content"))
    tool_entries = _tool_entries(message)
    tool_summaries: list[str] = []
    tool_call_ids: list[str] = []
    tool_names: list[str] = []
    for tool_index, entry in enumerate(tool_entries, start=1):
        normalized = _normalize_tool_call(entry, source_index=source_index, tool_index=tool_index)
        if not normalized:
            continue
        if suppress_empty_tool_summaries and not _tool_entry_has_result(entry):
            continue
        summary = _history_tool_summary(normalized["name"], entry)
        if summary:
            tool_summaries.append(summary)
            tool_call_ids.append(str(normalized.get("id") or "").strip())
            tool_names.append(str(normalized.get("name") or "").strip())
    if not tool_summaries:
        if not _visible_text(content) and not _visible_text(message.get("reasoning_content")):
            return []
        assistant = _base_message("assistant", content, source_index=source_index)
        _copy_optional(message, assistant, ("metadata", "reasoning_content", "mental_snapshot", "mentalSnapshot"))
        return [assistant]

    history_content = _join_text_blocks([_visible_text(content), *tool_summaries])
    assistant = _base_message("assistant", history_content, source_index=source_index)
    _copy_optional(message, assistant, ("metadata", "reasoning_content", "mental_snapshot", "mentalSnapshot"))
    metadata = dict(assistant.get("metadata") or {})
    metadata["kind"] = "historical_tool_context"
    metadata["toolSummaryCount"] = len(tool_summaries)
    if len(tool_call_ids) == 1 and tool_call_ids[0]:
        metadata["toolCallId"] = tool_call_ids[0]
    if len(tool_names) == 1 and tool_names[0]:
        metadata["toolName"] = tool_names[0]
    assistant["metadata"] = metadata
    return [assistant]


def _assistant_provider_messages(message: dict[str, Any], *, source_index: int) -> list[dict[str, Any]]:
    content = _content_value(message.get("content"))
    tool_entries = _tool_entries(message)
    if not tool_entries:
        if not _visible_text(content) and not _visible_text(message.get("reasoning_content")):
            return []
        assistant = _base_message("assistant", content, source_index=source_index)
        _copy_optional(message, assistant, ("metadata", "reasoning_content", "mental_snapshot", "mentalSnapshot"))
        return [assistant]

    interrupted_tool_call_ids = _interrupted_tool_call_ids(
        message, tool_entries, source_index=source_index,
    )
    # Keep completed and incomplete tools as provider tool_calls + tool messages.
    # Do not collapse them into truncated "历史工具结果" assistant prose.
    tool_calls: list[dict[str, Any]] = []
    tool_messages: list[dict[str, Any]] = []
    for tool_index, entry in enumerate(tool_entries, start=1):
        normalized = _normalize_tool_call(entry, source_index=source_index, tool_index=tool_index)
        if not normalized:
            continue
        tool_calls.append(normalized)
        result_content = _raw_tool_result_body(entry)
        if not result_content:
            # An embedded tool_call that recorded an empty result container
            # (journal ``result: []``) still needs a matching tool message:
            # dropping it orphans the call and trips the fail-closed provider
            # send invariant. Entries without a result container keep their
            # results in the paired standalone tool bundles, and interrupted
            # calls keep the existing behavior (no synthesized result).
            if (
                not _explicit_tool_call_id(entry)
                or not _tool_entry_has_empty_result_container(entry)
                or str(normalized.get("id") or "").strip() in interrupted_tool_call_ids
            ):
                continue
            result_content = EMPTY_TOOL_RESULT_PLACEHOLDER_TEXT
        tool_messages.append(
            _embedded_tool_result_message(
                message,
                normalized,
                result_content=result_content,
                source_index=source_index,
            )
        )
    if not tool_calls and not _visible_text(content):
        return []
    assistant = _base_message("assistant", content, source_index=source_index)
    if tool_calls:
        assistant["tool_calls"] = [_provider_tool_call(item) for item in tool_calls]
    _copy_optional(message, assistant, ("metadata", "reasoning_content", "mental_snapshot", "mentalSnapshot"))
    if interrupted_tool_call_ids:
        metadata = dict(assistant.get("metadata") or {})
        metadata["interrupted"] = True
        metadata["interruptedToolCallIds"] = sorted(interrupted_tool_call_ids)
        assistant["metadata"] = metadata
    return [assistant, *tool_messages]


def _raw_tool_result_body(entry: dict[str, Any]) -> str:
    """Return the tool payload body without history framing or char truncation."""

    result = _first_non_empty(
        entry.get("result"),
        entry.get("error"),
        entry.get("resultSegments"),
        entry.get("stdoutPreview"),
        entry.get("stderrPreview"),
        entry.get("resultPreview"),
        entry.get("result_preview"),
        entry.get("summary"),
    )
    if result in (None, ""):
        return ""
    if isinstance(result, (list, dict)):
        return json.dumps(result, ensure_ascii=False, sort_keys=True)
    return str(result)


_INTERRUPTED_TOOL_STATUSES = frozenset(
    {"aborted", "cancelled", "canceled", "interrupted", "stopped", "stopped_by_user"}
)


def _normalized_interruption_status(value: Any) -> str:
    return str(value or "").strip().lower().replace("-", "_")


def _message_is_explicitly_interrupted(message: dict[str, Any]) -> bool:
    metadata = message.get("metadata") if isinstance(message.get("metadata"), dict) else {}
    if message.get("interrupted") is True or metadata.get("interrupted") is True:
        return True
    for source in (message, metadata):
        for key in ("status", "turnStatus", "turn_status", "stopReason", "stop_reason"):
            if _normalized_interruption_status(source.get(key)) in _INTERRUPTED_TOOL_STATUSES:
                return True
    return False


def _interrupted_tool_call_ids(
    message: dict[str, Any],
    tool_entries: list[dict[str, Any]],
    *,
    source_index: int,
) -> set[str]:
    interrupted_ids: set[str] = set()
    all_ids: set[str] = set()
    for tool_index, entry in enumerate(tool_entries, start=1):
        normalized = _normalize_tool_call(entry, source_index=source_index, tool_index=tool_index)
        tool_call_id = str(normalized.get("id") or "").strip() if normalized else ""
        if not tool_call_id:
            continue
        all_ids.add(tool_call_id)
        status = _normalized_interruption_status(
            entry.get("status")
            or entry.get("semanticStatus")
            or entry.get("semantic_status")
            or entry.get("transportStatus")
            or entry.get("transport_status")
        )
        if status in _INTERRUPTED_TOOL_STATUSES:
            interrupted_ids.add(tool_call_id)
    metadata = message.get("metadata") if isinstance(message.get("metadata"), dict) else {}
    declared_ids = metadata.get("interruptedToolCallIds") or metadata.get("interrupted_tool_call_ids") or []
    interrupted_ids.update(str(item or "").strip() for item in list(declared_ids or []) if str(item or "").strip())
    if _message_is_explicitly_interrupted(message):
        interrupted_ids.update(all_ids)
    return interrupted_ids


def _tool_entry_has_material_result(entry: dict[str, Any]) -> bool:
    return any(
        key in entry and entry.get(key) not in (None, "", [], {})
        for key in (
            "result",
            "error",
            "resultSegments",
            "stdoutPreview",
            "stderrPreview",
            "summary",
            "resultPreview",
            "result_preview",
        )
    )


def _tool_role_history_message(
    message: dict[str, Any],
    *,
    source_index: int,
    tool_name: str = "",
) -> dict[str, Any]:
    content = _content_value(message.get("content"))
    if not _visible_text(content):
        return {}
    name = (
        str(tool_name or "").strip()
        or _tool_name_from_text(content)
        or _tool_name_from_metadata(message)
        or "unknown_tool"
    )
    normalized = _base_message("assistant", _history_tool_result_text(name, content), source_index=source_index)
    _copy_optional(message, normalized, ("metadata",))
    metadata = dict(normalized.get("metadata") or {})
    metadata["kind"] = "historical_orphan_tool_result"
    metadata["toolName"] = name
    tool_call_id = _tool_call_id_from_message(message)
    if tool_call_id:
        metadata["toolCallId"] = tool_call_id
    normalized["metadata"] = metadata
    return normalized


def _tool_role_message(message: dict[str, Any], *, source_index: int) -> dict[str, Any]:
    tool_call_id = _tool_call_id_from_message(message)
    content = _content_value(message.get("content"))
    if not tool_call_id or not _visible_text(content):
        return {}
    normalized = _base_message("tool", content, source_index=source_index)
    normalized["tool_call_id"] = tool_call_id
    _copy_optional(message, normalized, ("metadata",))
    return normalized


def _base_message(role: str, content: Any, *, source_index: int) -> dict[str, Any]:
    return {
        "role": _normalize_role(role),
        "content": content,
        "metadata": {
            "schemaVersion": MODEL_MESSAGE_SCHEMA_VERSION,
            "sourceIndex": source_index,
        },
    }


def _copy_optional(source: dict[str, Any], target: dict[str, Any], keys: tuple[str, ...]) -> None:
    for key in keys:
        if key not in source:
            continue
        value = source.get(key)
        if key == "metadata" and isinstance(value, dict):
            metadata = dict(target.get("metadata") or {})
            metadata.update(value)
            metadata.setdefault("schemaVersion", MODEL_MESSAGE_SCHEMA_VERSION)
            target["metadata"] = metadata
        elif value not in (None, "", [], {}):
            target["mental_snapshot" if key == "mentalSnapshot" else key] = value


def _normalize_role(value: Any) -> str:
    role = str(value or "user").strip().lower() or "user"
    if role == "human":
        return "user"
    if role == "ai":
        return "assistant"
    if role in {"system", "user", "assistant", "tool", "runtime_context", "runtime"}:
        return role
    return "user"


def _content_value(value: Any) -> Any:
    if isinstance(value, list):
        return [dict(item) if isinstance(item, dict) else item for item in value]
    return str(value or "").strip()


def _visible_text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        parts: list[str] = []
        for item in value:
            if isinstance(item, dict):
                parts.append(str(item.get("text") or item.get("content") or ""))
            else:
                parts.append(str(item or ""))
        return "".join(parts).strip()
    return str(value or "").strip()


def _tool_entries(message: dict[str, Any]) -> list[dict[str, Any]]:
    raw = message.get("tool_calls") or message.get("toolCalls") or message.get("tools") or []
    return [dict(item) for item in list(raw or []) if isinstance(item, dict)]


def _assistant_tool_call_names(message: dict[str, Any], *, source_index: int) -> dict[str, str]:
    names: dict[str, str] = {}
    for tool_index, entry in enumerate(_tool_entries(message), start=1):
        normalized = _normalize_tool_call(entry, source_index=source_index, tool_index=tool_index)
        tool_call_id = str(normalized.get("id") or "").strip() if normalized else ""
        tool_name = str(normalized.get("name") or "").strip() if normalized else ""
        if tool_call_id and tool_name:
            names[tool_call_id] = tool_name
    return names


def _assistant_tool_calls_have_following_results(
    messages: list[Any],
    assistant_index: int,
    assistant_message: dict[str, Any],
) -> bool:
    tool_entries = _tool_entries(assistant_message)
    if not tool_entries or any(_tool_entry_has_result(entry) for entry in tool_entries):
        return False
    expected_ids: set[str] = set()
    for tool_index, entry in enumerate(tool_entries, start=1):
        normalized = _normalize_tool_call(entry, source_index=assistant_index, tool_index=tool_index)
        tool_call_id = str(normalized.get("id") or "").strip() if normalized else ""
        if tool_call_id:
            expected_ids.add(tool_call_id)
    if not expected_ids:
        return False
    seen_ids: set[str] = set()
    for raw in list(messages or [])[assistant_index + 1:]:
        if not isinstance(raw, dict) or _normalize_role(raw.get("role")) != "tool":
            break
        tool_call_id = str(raw.get("tool_call_id") or raw.get("toolCallId") or raw.get("id") or "").strip()
        content = _visible_text(raw.get("content"))
        if tool_call_id in expected_ids and content:
            seen_ids.add(tool_call_id)
    return expected_ids.issubset(seen_ids)


def _tool_entry_has_result(entry: dict[str, Any]) -> bool:
    for key in (
        "result",
        "error",
        "resultSegments",
        "stdoutPreview",
        "stderrPreview",
        "summary",
        "resultPreview",
        "result_preview",
        "status",
    ):
        if key in entry and entry.get(key) not in (None, "", [], {}):
            return True
    return False


def _normalize_tool_call(entry: dict[str, Any], *, source_index: int, tool_index: int) -> dict[str, Any]:
    function = entry.get("function") if isinstance(entry.get("function"), dict) else {}
    name = str(
        entry.get("name")
        or entry.get("tool_name")
        or entry.get("toolName")
        or function.get("name")
        or ""
    ).strip()
    if not name:
        return {}
    tool_call_id = str(
        entry.get("id")
        or entry.get("tool_call_id")
        or entry.get("toolCallId")
        or entry.get("taskId")
        or f"history_tool_{source_index}_{tool_index}"
    ).strip()
    arguments = _tool_arguments(entry)
    return {
        "id": tool_call_id,
        "name": name,
        "args": arguments,
    }


def _explicit_tool_call_id(entry: dict[str, Any]) -> str:
    return str(
        entry.get("id")
        or entry.get("tool_call_id")
        or entry.get("toolCallId")
        or entry.get("taskId")
        or ""
    ).strip()


def _tool_entry_has_empty_result_container(entry: dict[str, Any]) -> bool:
    """True when the entry recorded a result container whose body is empty.

    This separates "the tool executed and returned nothing visible" (an
    explicit empty ``result``/``resultSegments``/... was journaled, so the
    assistant tool_call must still be closed with a placeholder) from "no
    result recorded on this entry at all" (results live in the paired
    standalone tool bundle or the call is genuinely unresolved).
    """

    for key in (
        "result",
        "error",
        "resultSegments",
        "stdoutPreview",
        "stderrPreview",
        "resultPreview",
        "result_preview",
        "summary",
    ):
        if key in entry and entry.get(key) in (None, "", [], {}):
            return True
    return False


def _embedded_tool_result_message(
    source_message: dict[str, Any],
    normalized_call: dict[str, Any],
    *,
    result_content: str,
    source_index: int,
) -> dict[str, Any]:
    metadata = {
        "schemaVersion": MODEL_MESSAGE_SCHEMA_VERSION,
        "kind": "canonical_tool_result",
        "sourceIndex": source_index,
        "toolName": str(normalized_call.get("name") or ""),
    }
    source_metadata = source_message.get("metadata")
    if isinstance(source_metadata, dict):
        metadata.update(source_metadata)
        metadata.setdefault("schemaVersion", MODEL_MESSAGE_SCHEMA_VERSION)
    return {
        "role": "tool",
        "content": result_content,
        "tool_call_id": str(normalized_call.get("id") or ""),
        "metadata": metadata,
    }
def _tool_call_id_from_message(message: dict[str, Any]) -> str:
    return str(message.get("tool_call_id") or message.get("toolCallId") or message.get("id") or "").strip()


def _tool_arguments(entry: dict[str, Any]) -> dict[str, Any]:
    function = entry.get("function") if isinstance(entry.get("function"), dict) else {}
    raw = entry.get("arguments") if "arguments" in entry else entry.get("args")
    if raw is None:
        raw = function.get("arguments")
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return {"raw": raw}
        return parsed if isinstance(parsed, dict) else {"raw": raw}
    return {}


def _provider_tool_call(tool_call: dict[str, Any]) -> dict[str, Any]:
    arguments = tool_call.get("args") if isinstance(tool_call.get("args"), dict) else {}
    return {
        "id": str(tool_call.get("id") or ""),
        "type": "function",
        "function": {
            "name": str(tool_call.get("name") or ""),
            "arguments": json.dumps(arguments, ensure_ascii=False),
        },
        "name": str(tool_call.get("name") or ""),
        "args": dict(arguments),
    }


def _bound_history_tool_result_text(text: str, *, char_limit: int = HISTORY_TOOL_RESULT_CHAR_LIMIT) -> str:
    """Keep historical tool bodies short enough for the next model request."""

    content = str(text or "")
    limit = max(400, int(char_limit or HISTORY_TOOL_RESULT_CHAR_LIMIT))
    if len(content) <= limit:
        return content
    marker = (
        f"\n\n[历史工具结果已截断: 原始 {len(content)} 字符，仅保留头尾摘要；"
        "完整结果仍在会话历史/工具日志中。]\n\n"
    )
    head = max(200, (limit - len(marker)) // 2)
    tail = max(200, limit - len(marker) - head)
    return f"{content[:head]}{marker}{content[-tail:]}"


def _tool_result_content(name: str, entry: dict[str, Any]) -> str:
    result = _first_non_empty(
        entry.get("result"),
        entry.get("error"),
        entry.get("resultSegments"),
        entry.get("stdoutPreview"),
        entry.get("stderrPreview"),
        entry.get("resultPreview"),
        entry.get("result_preview"),
        entry.get("summary"),
    )
    if result in (None, ""):
        return ""
    if isinstance(result, (list, dict)):
        result_text = json.dumps(result, ensure_ascii=False, sort_keys=True)
    else:
        result_text = str(result)
    status = str(entry.get("status") or "").strip()
    lines = [f"历史工具调用: {name}"]
    if status:
        lines.append(f"status: {status}")
    for key in (
        "transportStatus",
        "semanticStatus",
        "exitCode",
        "timedOut",
        "failureClass",
        "resultKind",
        "truncated",
        "originalLength",
    ):
        if key in entry and entry.get(key) not in (None, ""):
            lines.append(f"{key}: {entry.get(key)}")
    lines.extend(["结果:", _bound_history_tool_result_text(result_text)])
    return "\n".join(lines)


def _history_tool_summary(name: str, entry: dict[str, Any]) -> str:
    result = _first_non_empty(
        entry.get("result"),
        entry.get("error"),
        entry.get("resultSegments"),
        entry.get("stdoutPreview"),
        entry.get("stderrPreview"),
        entry.get("resultPreview"),
        entry.get("result_preview"),
        entry.get("summary"),
    )
    status = str(entry.get("status") or "").strip()
    lines = [f"历史工具结果: {name}" if result not in (None, "") else f"历史工具调用未返回结果: {name}"]
    if status:
        lines.append(f"status: {status}")
    for key in (
        "transportStatus",
        "semanticStatus",
        "exitCode",
        "timedOut",
        "failureClass",
        "resultKind",
        "truncated",
        "originalLength",
    ):
        if key in entry and entry.get(key) not in (None, ""):
            lines.append(f"{key}: {entry.get(key)}")
    if result not in (None, ""):
        if isinstance(result, (list, dict)):
            result_text = json.dumps(result, ensure_ascii=False, sort_keys=True)
        else:
            result_text = str(result)
        if result_text.strip():
            lines.extend(["结果:", _bound_history_tool_result_text(result_text)])
    return "\n".join(lines)


def _history_tool_result_text(name: str, content: Any) -> str:
    text = _visible_text(content)
    if text.startswith("历史工具结果:"):
        return _bound_history_tool_result_text(text)
    return _bound_history_tool_result_text(f"历史工具结果: {name}\n{text}".strip())


def _tool_name_from_text(content: Any) -> str:
    text = _visible_text(content)
    first_line = text.splitlines()[0].strip() if text.splitlines() else ""
    for marker in ("历史工具调用:", "历史工具调用：", "历史工具结果:", "历史工具结果："):
        if first_line.startswith(marker):
            return first_line[len(marker):].strip().split()[0] if first_line[len(marker):].strip() else ""
    return ""


def _tool_name_from_metadata(message: dict[str, Any]) -> str:
    metadata = message.get("metadata") if isinstance(message.get("metadata"), dict) else {}
    return str(metadata.get("toolName") or metadata.get("tool_name") or "").strip()


def _join_text_blocks(parts: Iterable[Any]) -> str:
    return "\n\n".join(str(part or "").strip() for part in parts if str(part or "").strip())


def _first_non_empty(*values: Any) -> Any:
    for value in values:
        if value in (None, ""):
            continue
        if isinstance(value, (list, dict)) and not value:
            continue
        text = value if isinstance(value, (list, dict)) else str(value)
        if isinstance(text, str) and not text.strip():
            continue
        return value
    return ""
def _dedupe_adjacent_semantic_messages(messages: list[Any]) -> list[Any]:
    deduped: list[Any] = []
    previous_key: tuple[str, str, str, str] | None = None
    for message in messages:
        if not isinstance(message, dict):
            deduped.append(message)
            previous_key = None
            continue
        role = str(message.get("role") or "")
        identity = ""
        if role == "tool":
            identity = str(message.get("tool_call_id") or message.get("toolCallId") or "")
        stable_identity = _message_turn_identity(message)
        key = (role, str(message.get("content") or ""), identity, stable_identity)
        if stable_identity and key == previous_key:
            continue
        deduped.append(message)
        previous_key = key if stable_identity else None
    return deduped


def _message_turn_identity(message: dict[str, Any]) -> str:
    metadata = message.get("metadata") if isinstance(message.get("metadata"), dict) else {}
    turn_id = str(metadata.get("turnId") or metadata.get("turn_id") or "").strip()
    if turn_id:
        return f"turn:{turn_id}"
    event_id = str(metadata.get("eventId") or metadata.get("event_id") or "").strip()
    return f"event:{event_id}" if event_id else ""
def _replace_message_tool_calls(message: Any, renamed_calls: list[dict[str, Any]]) -> Any:
    """Return ``message`` with ``tool_calls`` replaced, copy-on-write."""

    if isinstance(message, dict):
        copied = dict(message)
        copied["tool_calls"] = [dict(call) for call in renamed_calls]
        return copied
    model_copy = getattr(message, "model_copy", None)
    if not callable(model_copy):
        return message
    raw_calls = getattr(message, "tool_calls", None)
    pending = list(renamed_calls)
    merged: list[Any] = []
    replaced = False
    for raw_call in list(raw_calls or []):
        if isinstance(raw_call, dict) and pending:
            merged.append(dict(pending.pop(0)))
            replaced = True
        else:
            merged.append(raw_call)
    if not replaced:
        return message
    try:
        return model_copy(update={"tool_calls": merged})
    except Exception:
        return message


def _replace_message_tool_call_id(message: Any, new_id: str) -> Any:
    """Return ``message`` with ``tool_call_id`` replaced, copy-on-write."""

    if isinstance(message, dict):
        copied = dict(message)
        copied["tool_call_id"] = new_id
        return copied
    model_copy = getattr(message, "model_copy", None)
    if not callable(model_copy):
        return message
    try:
        return model_copy(update={"tool_call_id": new_id})
    except Exception:
        return message


def _collect_chain_tool_call_ids(messages: list[Any]) -> set[str]:
    """Return every assistant tool call id and tool result id in the chain.

    Accepts both dict messages and non-dict LangChain-style messages; the
    ``_provider_message_*`` helpers read tool data from either shape.
    """

    ids: set[str] = set()
    for message in messages:
        role = _provider_message_role(message)
        if role == "assistant":
            ids.update(_message_tool_call_ids(message))
            continue
        if role == "tool":
            tool_call_id = _provider_message_tool_call_id(message)
            if tool_call_id:
                ids.add(tool_call_id)
    return ids


def collect_chain_tool_call_ids(messages: Iterable[Any]) -> set[str]:
    """Return every tool call id the given chain already uses.

    This is the collision space for response-side dedupe: a new model
    response whose tool call id lands in this set would be rejected by the
    projector/validator as ``duplicate_tool_call_id`` once it enters the
    chain, so callers rename it before the id is journaled or replayed.

    The result is the union of ids visible in the raw input shapes (journal
    ``toolCalls`` bundles, LangChain objects, ``additional_kwargs``) and ids
    visible in the provider-normalized projection (including synthesized
    ``history_tool_*`` ids and ``-dedup-`` renames), so callers never miss a
    collision regardless of which shape history arrives in.
    """

    materialized = list(messages or [])
    raw_ids = _scan_raw_chain_tool_call_ids(materialized)
    normalized_ids = _collect_chain_tool_call_ids(
        ProviderMessageChain.from_messages(materialized).messages
    )
    return raw_ids | normalized_ids


def _scan_raw_chain_tool_call_ids(messages: list[Any]) -> set[str]:
    """Scan raw message shapes for tool call ids without normalizing them."""

    ids: set[str] = set()

    def _collect_call_entry_ids(entries: Any) -> None:
        for entry in list(entries or []):
            if isinstance(entry, dict):
                tool_call_id = _explicit_tool_call_id(entry)
            else:
                tool_call_id = str(getattr(entry, "id", "") or "").strip()
            if tool_call_id:
                ids.add(tool_call_id)

    for message in messages:
        additional_kwargs = (
            message.get("additional_kwargs")
            if isinstance(message, dict)
            else getattr(message, "additional_kwargs", None)
        )
        if isinstance(additional_kwargs, dict):
            _collect_call_entry_ids(additional_kwargs.get("tool_calls"))
        if isinstance(message, dict):
            role = _normalize_role(message.get("role"))
            if role == "assistant":
                _collect_call_entry_ids(_tool_entries(message))
            elif role == "tool":
                for key in ("tool_call_id", "toolCallId", "id"):
                    value = str(message.get(key) or "").strip()
                    if value:
                        ids.add(value)
            continue
        role = _provider_message_role(message)
        if role == "assistant":
            _collect_call_entry_ids(getattr(message, "tool_calls", None))
        elif role == "tool":
            tool_call_id = str(getattr(message, "tool_call_id", "") or "").strip()
            if tool_call_id:
                ids.add(tool_call_id)
    return ids


def _next_deduped_tool_call_id(original_id: str, known_ids: set[str], used_ids: set[str]) -> str:
    counter = 1
    while True:
        candidate = f"{original_id}-dedup-{counter}"
        if candidate not in known_ids and candidate not in used_ids:
            return candidate
        counter += 1


def _rewrite_assistant_tool_call_id_metadata(
    message: dict[str, Any],
    finals_by_id: dict[str, list[str]],
) -> None:
    metadata = message.get("metadata") if isinstance(message, dict) else None
    if not isinstance(metadata, dict) or not metadata:
        return
    updated = dict(metadata)
    counters: dict[str, int] = {}
    changed = False
    for key in ("interruptedToolCallIds", "interrupted_tool_call_ids"):
        values = updated.get(key)
        if not isinstance(values, list):
            continue
        rewritten: list[Any] = []
        for item in values:
            item_id = str(item or "").strip()
            finals = finals_by_id.get(item_id)
            if finals:
                position = counters.get(item_id, 0)
                counters[item_id] = position + 1
                rewritten.append(finals[position] if position < len(finals) else item)
            else:
                rewritten.append(item)
        if rewritten != list(values):
            changed = True
        updated[key] = rewritten
    for key in ("toolCallId", "tool_call_id"):
        value = str(updated.get(key) or "").strip()
        finals = finals_by_id.get(value)
        if finals and finals[0] != value:
            updated[key] = finals[0]
            changed = True
    if changed:
        message["metadata"] = updated


def _rewrite_tool_message_call_id_metadata(message: dict[str, Any], old_id: str, new_id: str) -> None:
    metadata = message.get("metadata") if isinstance(message, dict) else None
    if not isinstance(metadata, dict) or not metadata:
        return
    updated = dict(metadata)
    changed = False
    for key in ("toolCallId", "tool_call_id"):
        if str(updated.get(key) or "").strip() == old_id:
            updated[key] = new_id
            changed = True
    if changed:
        message["metadata"] = updated
def _provider_chain_to_semantic_history(messages: list[Any]) -> list[Any]:
    semantic: list[Any] = []
    pending_tool_names: dict[str, str] = {}
    for source_index, message in enumerate(list(messages or [])):
        role = _provider_message_role(message)
        if role == "assistant":
            tool_calls = _provider_message_tool_calls(message)
            if tool_calls:
                pending_tool_names = _message_tool_call_names(message)
                content = _visible_text(_provider_message_content(message))
                if content:
                    semantic.append(
                        {
                            "role": "assistant",
                            "content": content,
                            "metadata": _provider_message_metadata(message),
                        }
                    )
                continue
            pending_tool_names = {}
            semantic.append(message)
            continue
        if role == "tool":
            tool_message = _provider_tool_message_dict(message, source_index=source_index)
            tool_call_id = _provider_message_tool_call_id(tool_message)
            semantic.append(
                _tool_role_history_message(
                    tool_message,
                    source_index=source_index,
                    tool_name=pending_tool_names.get(tool_call_id, ""),
                )
            )
            pending_tool_names.pop(tool_call_id, None)
            continue
        pending_tool_names = {}
        semantic.append(message)
    return _dedupe_adjacent_semantic_messages(semantic)


def _provider_message_role(message: Any) -> str:
    if isinstance(message, dict):
        raw_role = message.get("role")
    else:
        raw_role = getattr(message, "role", None) or getattr(message, "type", None)
    if not str(raw_role or "").strip():
        return ""
    return _normalize_role(raw_role)


def _provider_message_content(message: Any) -> Any:
    if isinstance(message, dict):
        return message.get("content")
    return getattr(message, "content", "")


def _provider_message_tool_calls(message: Any) -> list[dict[str, Any]]:
    if isinstance(message, dict):
        raw_calls = message.get("tool_calls") or message.get("toolCalls") or []
    else:
        raw_calls = getattr(message, "tool_calls", None) or []
    return [call for call in list(raw_calls or []) if isinstance(call, dict)]


def _provider_message_tool_call_id(message: Any) -> str:
    if isinstance(message, dict):
        value = message.get("tool_call_id") or message.get("toolCallId") or message.get("id")
    else:
        value = getattr(message, "tool_call_id", None)
    return str(value or "").strip()


def _provider_message_metadata(message: Any) -> dict[str, Any]:
    if not isinstance(message, dict):
        return {}
    metadata = message.get("metadata")
    return dict(metadata) if isinstance(metadata, dict) else {}


def _provider_tool_message_dict(message: Any, *, source_index: int) -> dict[str, Any]:
    return {
        "role": "tool",
        "content": _provider_message_content(message),
        "tool_call_id": _provider_message_tool_call_id(message),
        "metadata": _provider_message_metadata(message) or {
            "schemaVersion": MODEL_MESSAGE_SCHEMA_VERSION,
            "sourceIndex": source_index,
        },
    }


def _message_tool_call_ids(message: Any) -> list[str]:
    ids: list[str] = []
    for index, call in enumerate(_provider_message_tool_calls(message)):
        tool_call_id = str(call.get("id") or "").strip() or f"tool_{index}"
        ids.append(tool_call_id)
    return ids


def _message_tool_call_names(message: Any) -> dict[str, str]:
    names: dict[str, str] = {}
    for index, call in enumerate(_provider_message_tool_calls(message)):
        tool_call_id = str(call.get("id") or "").strip() or f"tool_{index}"
        names[tool_call_id] = _provider_tool_call_name(call)
    return names


def _provider_tool_call_name(call: Any) -> str:
    if not isinstance(call, dict):
        return "unknown_tool"
    function = call.get("function") if isinstance(call.get("function"), dict) else {}
    return str(function.get("name") or call.get("name") or "").strip() or "unknown_tool"


def _provider_chain_fingerprint(messages: Iterable[Any]) -> tuple[Any, ...]:
    parts: list[Any] = []
    for raw in list(messages or []):
        if isinstance(raw, dict):
            parts.append(
                (
                    str(raw.get("role") or ""),
                    _visible_text(raw.get("content")),
                    str(raw.get("tool_call_id") or raw.get("toolCallId") or ""),
                    tuple(
                        (
                            str(call.get("id") or call.get("tool_call_id") or call.get("toolCallId") or ""),
                            _provider_tool_call_name(call),
                        )
                        for call in list(raw.get("tool_calls") or raw.get("toolCalls") or [])
                        if isinstance(call, dict)
                    ),
                )
            )
            continue
        parts.append((type(raw).__name__, str(raw)))
    return tuple(parts)


__all__ = [
    "MODEL_MESSAGE_SCHEMA_VERSION",
    "ProviderMessageChain",
    "normalize_model_history_messages",
    "normalize_model_messages",
    "normalize_provider_turn_messages",
]
