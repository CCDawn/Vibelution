"""Tool registry service for the local web workbench."""

from __future__ import annotations

import copy
import json
import os
import queue
import re
import time
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from config.public_config import (
    CONFIG_PATH,
    build_effective_config,
    list_llm_model_options,
    load_public_config,
    save_public_config,
)
from config.settings import reload_config
from core.infrastructure import developer_sandbox
from core.infrastructure.native_runtime import resolve_native_project_root
from core.infrastructure.image_model_discovery import resolve_image_model, should_discover_image_model
from core.infrastructure.llm_utils import parse_tool_args
from core.orchestration.tool_lifecycle import ToolLifecycleBridge
from core.logging import debug as _debug_logger
from core.web.services.tool_catalog import (
    TOOL_DESCRIPTOR_SCHEMA_VERSION,
    TOOL_REGISTRY_VERSION,
    ToolDescriptor,
    ToolDescriptorError,
    build_tool_descriptor,
    explicit_allow_tool_names,
    list_tool_bundles,
    metadata_for_tool,
    registry_descriptor_fingerprint,
    validate_tool_descriptors,
)
from core.infrastructure.tool_result import (
    infer_tool_business_success,
    package_tool_result_facts,
    tool_result_facts_payload,
)


SOURCE_ROOT = Path(__file__).resolve().parents[3]
PROJECT_ROOT = resolve_native_project_root(SOURCE_ROOT)
GENERATED_TOOLS_PATH = developer_sandbox.formal_workspace_path(PROJECT_ROOT, "tool_registry", "generated_tools.json")
_DEFAULT_GENERATED_TOOLS_PATH = GENERATED_TOOLS_PATH
TOOL_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]{2,63}$")
SCHEMA_BLOCKED_KEYS = {"$ref", "oneOf", "anyOf", "allOf", "not", "patternProperties"}
MAX_DESCRIPTION_CHARS = 600
MAX_RESPONSE_TEMPLATE_CHARS = 2_000
TOOL_TEST_TIMEOUT_SECONDS = 3.0
MAIN_AGENT_SCOPE_ID = "main_agent"
SUBAGENT_SCOPE_IDS = ("subagent_default", "subagent_explorer", "subagent_worker")
AGENT_SCOPE_DEFINITIONS: tuple[dict[str, Any], ...] = (
    {
        "id": MAIN_AGENT_SCOPE_ID,
        "label": "Main agent",
        "kind": "main",
        "isSubagent": False,
        "mode": "runtime",
        "description": "Primary agent runtime and management view.",
    },
    {
        "id": "subagent_default",
        "label": "Subagent default",
        "kind": "subagent",
        "isSubagent": True,
        "mode": "readonly",
        "description": "Default read-only subagent role.",
    },
    {
        "id": "subagent_explorer",
        "label": "Subagent explorer",
        "kind": "subagent",
        "isSubagent": True,
        "mode": "readonly",
        "description": "Explorer subagent role for bounded codebase inspection.",
    },
    {
        "id": "subagent_worker",
        "label": "Subagent worker",
        "kind": "subagent",
        "isSubagent": True,
        "mode": "readonly",
        "description": "Worker subagent role running under the current read-only subagent guard.",
    },
)
SAFE_BUILTIN_TEST_ARGS: dict[str, dict[str, Any]] = {
    "get_current_goal_tool": {},
    "get_core_context_tool": {},
    "get_evolution_fitness_tool": {"recent_limit": 3},
    "get_git_status_summary_tool": {"limit": 3},
    "get_recent_changes_tool": {"limit": 3},
    "conversation_log_inspect_tool": {"limit": 1, "max_events": 200},
    "user_action_telemetry_query_tool": {"scene_limit": 2},
    "get_self_model_tool": {},
    "task_list_tool": {},
}
SAFE_BUILTIN_TEST_REASONS: dict[str, str] = {
    "get_current_goal_tool": "Reads the current goal with no caller-supplied arguments.",
    "get_core_context_tool": "Reads the compact core context with no caller-supplied arguments.",
    "get_evolution_fitness_tool": "Reads a short self-evolution fitness summary with a fixed recent_limit.",
    "get_git_status_summary_tool": "Reads a short Git status summary with a fixed limit.",
    "get_recent_changes_tool": "Reads recent Git change summaries with a fixed limit.",
    "conversation_log_inspect_tool": "Reads a compact summary of recent conversation logs with fixed limits.",
    "user_action_telemetry_query_tool": "Reads a compact user-action telemetry aggregation with a fixed scene limit.",
    "get_self_model_tool": "Reads the persisted self model with no caller-supplied arguments.",
    "task_list_tool": "Reads the current task list with no caller-supplied arguments.",
}
IMAGE2_TOOL_NAME = "image2_generate_tool"
IMAGE2_FALLBACK_MODEL = "gpt-image-1.5"
IMAGE2_MODEL_DISCOVERY_TIMEOUT_SECONDS = 5
DEFAULT_PERMISSION_POLICY = {
    "requiresExplicitAllow": False,
    "reason": "",
}


class ToolRegistryError(ValueError):
    """Base error for tool registry operations."""


class ToolRegistryConflictError(ToolRegistryError):
    """Raised when a generated tool conflicts with an existing tool."""


class ToolRegistryPermissionError(ToolRegistryError):
    """Raised when an operation is blocked by registry policy."""


# ---------------------------------------------------------------------------
# Registry signature cache (TTFT batch 5 task C)
#
# ``get_tool_registry`` 在会话热态每 turn 被授权解析调用一次，全量重建 142 个
# 工具描述符实测 264-339ms。registry 内容只由以下输入决定：
#   1. ``tools`` 包源码（create_key_tools / 探测函数所在模块）；
#   2. ``core/web/services/tool_catalog.py``（metadata/bundles/allow 名单）；
#   3. ``core/infrastructure/tool_executor.py``（只读子代理封禁名单）；
#   4. generated_tools.json（生成工具清单）；
#   5. 两个可用性探测的紧凑结果（autoglm / financial_report，均已有各自的
#      TTL/配置缓存，取值便宜且真实影响 llmVisible 与 dependencyStatus）；
#   6. 本模块内可被测试 monkeypatch 的内容入口函数身份
#      （``_builtin_tool_items`` / ``_load_generated_tools``）。
# 对这些输入做签名，签名未变时返回缓存 payload 的深拷贝——与全量重建一样，
# 每次调用都拿到独立可突变的对象，语义完全等价。
# ---------------------------------------------------------------------------
_REGISTRY_CACHE_LOCK = threading.Lock()
_REGISTRY_CACHE: dict[str, Any] = {"signature": None, "payload": None}
# 线程内最近一次 registry 调用遥测：runtime_glue 的 prepareTimings 白名单在同
# 一 worker 线程上读取，把 toolRegistryMs 挂进 agentCreateMs 所在时间线。
_REGISTRY_TIMING = threading.local()

_REGISTRY_SIGNATURE_SOURCE_FILES: tuple[Path, ...] = (
    SOURCE_ROOT / "core" / "web" / "services" / "tool_catalog.py",
    SOURCE_ROOT / "core" / "infrastructure" / "tool_executor.py",
)


def _registry_dependency_probe_signature() -> tuple[tuple[str, Any], ...]:
    """Compact availability-probe projection included in the registry signature.

    两个探测均已自带缓存（autoglm 15s TTL + 后台刷新；financial_report 仅读
    配置），取值便宜；探测结果真实影响 registry 的行为面（llmVisible、
    executable、unavailableDescriptors 计数只随 ``available`` 布尔翻转），
    因此签名只投影该布尔。诊断性 status 字符串（如 autoglm 的
    "checking"/"available" 在 TTL 到期与后台刷新之间会交替）不纳入签名：
    纳入会在热会话中反复触发整表重建（实测每其他一轮 235ms），而它变化
    时 registry 行为并无差异。布尔翻转仍立即重建；重建产物内的
    dependencyStatus 诊断字符串保持「最近一次重建时」的新鲜度。
    """

    probes: list[tuple[str, Any]] = []
    try:
        from tools.web_search_tool import autoglm_search_tool_availability

        status = autoglm_search_tool_availability()
        probes.append(("web_search_tool_available", bool(status.get("available"))))
    except Exception:
        probes.append(("web_search_tool_available", "probe_error"))
    try:
        from tools.financial_report_tools import financial_report_availability

        status = financial_report_availability()
        probes.append(("financial_report_available", bool(status.get("available"))))
    except Exception:
        probes.append(("financial_report_available", "probe_error"))
    return tuple(probes)


def _registry_file_stat(path: Path) -> tuple[str, int, int]:
    try:
        stat = path.stat()
        return (str(path), int(stat.st_mtime_ns), int(stat.st_size))
    except OSError:
        return (str(path), -1, -1)


def _registry_package_stat() -> tuple[tuple[str, int, int], ...]:
    package_dir = SOURCE_ROOT / "tools"
    try:
        entries = sorted(path for path in package_dir.iterdir() if path.suffix == ".py")
    except OSError:
        return ((_registry_file_stat(package_dir),),)
    if not entries:
        return ((_registry_file_stat(package_dir),),)
    return tuple(_registry_file_stat(path) for path in entries)


def _registry_content_callable_token(name: str, fn: Any) -> tuple[str, str, int]:
    """Identity token for an in-module content entry point (monkeypatch aware)."""

    code = getattr(fn, "__code__", None)
    return (name, str(getattr(fn, "__qualname__", "") or ""), id(code) if code is not None else 0)


def _registry_content_signature() -> tuple[Any, ...]:
    return (
        ("package", _registry_package_stat()),
        *(_registry_file_stat(path) for path in _REGISTRY_SIGNATURE_SOURCE_FILES),
        ("generated_tools", _registry_file_stat(_generated_tools_path())),
        ("probes", _registry_dependency_probe_signature()),
        (
            "entry_points",
            _registry_content_callable_token("_builtin_tool_items", _builtin_tool_items),
            _registry_content_callable_token("_load_generated_tools", _load_generated_tools),
        ),
    )


def _record_registry_timing(started_at: float, *, cache_hit: bool) -> None:
    _REGISTRY_TIMING.durationMs = max(0, int((time.monotonic() - started_at) * 1000))
    _REGISTRY_TIMING.cacheHit = bool(cache_hit)
    _REGISTRY_TIMING.recordedAtMonotonic = time.monotonic()


def last_tool_registry_timing() -> dict[str, Any] | None:
    """Return the current thread's most recent registry-call telemetry, if any."""

    duration_ms = getattr(_REGISTRY_TIMING, "durationMs", None)
    if not isinstance(duration_ms, (int, float)):
        return None
    return {
        "toolRegistryMs": int(duration_ms),
        "toolRegistryCacheHit": bool(getattr(_REGISTRY_TIMING, "cacheHit", False)),
        "recordedAtMonotonic": float(getattr(_REGISTRY_TIMING, "recordedAtMonotonic", 0.0) or 0.0),
    }


def invalidate_tool_registry_cache() -> None:
    """Drop the signature cache; the next call rebuilds from current inputs."""

    with _REGISTRY_CACHE_LOCK:
        _REGISTRY_CACHE["signature"] = None
        _REGISTRY_CACHE["payload"] = None


def peek_cached_tool_registry() -> dict[str, Any] | None:
    """Return the signature-validated cached payload without copying.

    仅供只读消费者（授权解析）避免每 turn 深拷贝整个 payload：先重算内容
    签名，未变时直接返回共享缓存对象；签名变化或缓存为空返回 None，调用方
    回落 ``get_tool_registry()`` 重建。返回对象不得突变。
    """

    signature = _registry_content_signature()
    with _REGISTRY_CACHE_LOCK:
        if _REGISTRY_CACHE.get("signature") is not None and _REGISTRY_CACHE["signature"] == signature:
            payload = _REGISTRY_CACHE.get("payload")
            return payload if isinstance(payload, dict) else None
    return None


def get_tool_registry() -> dict[str, Any]:
    """Return built-in and generated tool registry state.

    内容签名（源文件 stat + 生成工具清单 stat + 探测紧凑结果 + 内容入口函数
    身份）未变时返回缓存 payload 的深拷贝：与全量重建语义等价（每次独立对
    象），但跳过 142 工具描述符重建。生成工具变更路径（``_save_generated_tools``
    及 image2 配置 reload）已接显式失效。
    """

    started_at = time.monotonic()
    signature = _registry_content_signature()
    with _REGISTRY_CACHE_LOCK:
        cached_signature = _REGISTRY_CACHE.get("signature")
        cached_payload = _REGISTRY_CACHE.get("payload")
        cache_hit = cached_signature is not None and cached_payload is not None and cached_signature == signature
        if cache_hit:
            payload = copy.deepcopy(cached_payload)
    if cache_hit:
        _record_registry_timing(started_at, cache_hit=True)
        return payload

    payload = _build_tool_registry()
    with _REGISTRY_CACHE_LOCK:
        _REGISTRY_CACHE["signature"] = signature
        _REGISTRY_CACHE["payload"] = payload
    _record_registry_timing(started_at, cache_hit=False)
    return copy.deepcopy(payload)


def get_existing_tool_registry(snapshot) -> dict[str, Any]:
    """Build native descriptors from pinned existing authorities, without seeding.

    No cache-signature paths, Agent hydration or dependency refresh is entered.
    A missing optional generated-tool file means no generated tools, matching
    the native loader. Malformed or ambiguous existing authority stays closed.
    """
    from core.assistant_runtime.migration_io import check_path, path_identity

    try:
        if Path(PROJECT_ROOT).resolve() != Path(snapshot.project_root).resolve():
            raise ValueError("Registry project binding changed")
        # Preserve lexical components until link checks; snapshot.path(parts)
        # resolves them, which could otherwise hide a dangling leaf or parent.
        path = snapshot.path() / "tool_registry" / "generated_tools.json"
        configured = Path(GENERATED_TOOLS_PATH).resolve()
        formal_path = developer_sandbox.formal_workspace_path(PROJECT_ROOT, "tool_registry", "generated_tools.json")
        formal = formal_path.resolve()
        if configured not in {_DEFAULT_GENERATED_TOOLS_PATH.resolve(), formal, path.resolve()}:
            raise ValueError("Existing registry authority differs from the configured native source")
        absent = []
        try:
            initial = path.lstat()
        except FileNotFoundError:
            # _load_generated_tools defines absence as an empty custom catalog.
            # An unseeded sandbox may have an existing formal source instead;
            # do not invent its effective contents or initialize either path.
            for candidate in (path,) if path.resolve() == formal else (path, formal_path):
                try:
                    candidate.lstat()
                except FileNotFoundError:
                    parent = candidate.parent
                    while True:
                        try:
                            parent.lstat()
                            break
                        except FileNotFoundError:
                            if parent.parent == parent:
                                raise ValueError("Generated catalog source root is unavailable") from None
                            parent = parent.parent
                    check_path(parent)
                    absent.append((candidate, parent, path_identity(parent)))
                else:
                    raise ValueError("Missing catalog has a linked or existing formal source") from None
            payload = {"schemaVersion": 1, "tools": []}
        else:
            check_path(path)
            if initial.st_nlink != 1:
                raise ValueError("Linked generated tool authority")
            # Once observed present, a lost read is unavailable, never empty.
            payload = snapshot.read_json(path, strict=True, max_bytes=8_000_000)
        records = payload.get("tools")
        if (type(payload.get("schemaVersion")) is not int or payload["schemaVersion"] != 1
                or not isinstance(records, list) or len(records) > 10000
                or any(not isinstance(row, dict) for row in records)):
            raise ValueError("Invalid existing registry authority")
        names = []
        for row in records:
            if (not isinstance(row.get("name", row.get("id")), str)
                    or not row.get("name", row.get("id"))
                    or any(key in row and type(row[key]) is not bool for key in ("enabled", "validated"))):
                raise ValueError("Invalid existing generated tool")
            names.append(row.get("name", row.get("id")))
        if len(names) != len(set(names)):
            raise ValueError("Ambiguous existing generated tool authority")
        result = _build_tool_registry(existing_snapshot=snapshot, generated_records=records)
        for candidate, parent, identity in absent:
            try:
                candidate.lstat()
            except FileNotFoundError:
                check_path(parent)
                if path_identity(parent) != identity:
                    raise ValueError("Missing catalog authority changed during read") from None
            else:
                raise ValueError("Generated catalog appeared during read") from None
        snapshot.verify_workspace()
        return result
    except (OSError, ValueError, TypeError) as exc:
        raise ToolRegistryError("EXISTING_REGISTRY_UNAVAILABLE") from exc


def _build_tool_registry(*, existing_snapshot=None, generated_records=None) -> dict[str, Any]:
    """Assemble the registry payload from current inputs (uncached)."""

    builtins = _builtin_tool_items() if existing_snapshot is None else _builtin_tool_items(existing_only=True)
    generated = _generated_tool_items(_load_generated_tools() if generated_records is None else generated_records,
                                     builtin_names={item["name"] for item in builtins})
    tools = [*builtins, *generated]
    descriptors = _canonical_registry_descriptors(tools)
    descriptor_names = {descriptor.name for descriptor in descriptors}
    if existing_snapshot is None:
        tools = [_with_agent_scope_states(item) for item in tools]
    counts = {
        "total": len(tools),
        "builtIn": len(builtins),
        "generated": len(generated),
        "llmVisible": sum(1 for item in tools if item.get("llmVisible")),
        "runtimeActive": sum(1 for item in tools if item.get("runtimeActive")),
        "enabledGenerated": sum(1 for item in generated if item.get("enabled")),
        "invalidGenerated": sum(1 for item in generated if item.get("status") == "invalid"),
        "descriptors": len(descriptors),
        "invalidDescriptors": sum(1 for item in tools if item.get("status") == "invalid"),
        "unavailableDescriptors": sum(
            1
            for item in tools
            if item.get("name") in descriptor_names
            and (
                not item.get("enabled")
                or not item.get("runtimeActive")
                or (
                    isinstance(item.get("dependencyStatus"), dict)
                    and not item["dependencyStatus"].get("available")
                )
            )
        ),
    }
    return {
        "schemaVersion": 1,
        "descriptorSchemaVersion": TOOL_DESCRIPTOR_SCHEMA_VERSION,
        "registryVersion": TOOL_REGISTRY_VERSION,
        "registryFingerprint": registry_descriptor_fingerprint(descriptors),
        "mode": "safe_manifest_registry",
        "storagePath": (_relative_project_path(_generated_tools_path()) if existing_snapshot is None
                        else "existing-workspace/tool_registry/generated_tools.json"),
        "counts": counts,
        "agentScopes": _agent_scope_summaries(tools) if existing_snapshot is None else [],
        **({"catalogState": "available", "agentScopeState": "not_evaluated"} if existing_snapshot is not None else {}),
        "toolBundles": list_tool_bundles(available_tool_names={str(item.get("name") or "") for item in tools}),
        "descriptors": [descriptor.public_projection() for descriptor in descriptors],
        "tools": tools,
    }


def get_image2_model_config() -> dict[str, Any]:
    """Return the image2 tool's model selector state without exposing secrets."""

    public_config = load_public_config()
    return _image2_model_config_payload(public_config)


def set_image2_default_model(model_ref: str) -> dict[str, Any]:
    """Persist the model library entry used by image2_generate_tool."""

    normalized_ref = str(model_ref or "").strip()
    public_config = load_public_config()
    available_model_refs = {
        str(item.get("model_id") or "").strip()
        for item in list_llm_model_options(public_config)
        if str(item.get("source") or "") in _IMAGE2_MODEL_OPTION_SOURCES and str(item.get("model_id") or "").strip()
    }
    if normalized_ref and normalized_ref not in available_model_refs:
        raise ToolRegistryError(f"Unknown image2 model reference: {normalized_ref}")

    updated = copy.deepcopy(public_config)
    tools_config = updated.setdefault("tools", {})
    if not isinstance(tools_config, dict):
        raise ToolRegistryError("tools config must be an object")
    image2_config = tools_config.setdefault("image2", {})
    if not isinstance(image2_config, dict):
        raise ToolRegistryError("tools.image2 config must be an object")
    previous_ref = str(image2_config.get("default_model_ref") or "").strip()
    image2_config["default_model_ref"] = normalized_ref

    build_effective_config(updated)
    save_public_config(updated)
    reload_config(str(CONFIG_PATH))
    _record_registry_event(
        "tool_registry.image2_model.updated",
        "image2 tool default model changed.",
        tool_id=IMAGE2_TOOL_NAME,
        status="configured" if normalized_ref else "fallback",
        outcome="succeeded",
        fields={
            "source": "tool_config",
            "previousModelRef": previous_ref,
            "modelRef": normalized_ref,
            "runtimeConfigReloaded": True,
        },
    )
    return _image2_model_config_payload(load_public_config())


def create_generated_tool(payload: dict[str, Any]) -> dict[str, Any]:
    """Create a generated tool manifest after validation."""

    records = _load_generated_tools()
    builtin_names = _builtin_tool_names()
    candidate = _normalize_generated_payload(payload)
    _validate_generated_tool(candidate, records, builtin_names=builtin_names)

    now = _now()
    candidate.update(
        {
            "id": candidate["name"],
            "source": "generated",
            "status": "validated",
            "enabled": False,
            "validated": True,
            "validationError": "",
            "createdAt": now,
            "updatedAt": now,
        }
    )
    records.append(candidate)
    _save_generated_tools(records)
    _record_registry_event(
        "tool_registry.generated.created",
        "Generated tool manifest created.",
        tool_id=candidate["id"],
        status=candidate["status"],
        outcome="succeeded",
    )
    return _generated_tool_item(candidate, builtin_names=builtin_names)


def validate_generated_tool(tool_id: str) -> dict[str, Any]:
    """Revalidate one generated tool manifest."""

    records = _load_generated_tools()
    index, record = _find_generated_record(records, tool_id)
    builtin_names = _builtin_tool_names()
    try:
        _validate_generated_tool(record, records, builtin_names=builtin_names, current_index=index)
    except ToolRegistryError as exc:
        record["status"] = "invalid"
        record["validated"] = False
        record["enabled"] = False
        record["validationError"] = str(exc)
        record["updatedAt"] = _now()
        _save_generated_tools(records)
        _record_registry_event(
            "tool_registry.generated.validation_failed",
            "Generated tool validation failed.",
            tool_id=record["id"],
            status=record["status"],
            outcome="failed",
            level="warning",
            fields={"error": str(exc)},
        )
        return _generated_tool_item(record, builtin_names=builtin_names)

    record["status"] = "validated"
    record["validated"] = True
    record["validationError"] = ""
    record["updatedAt"] = _now()
    _save_generated_tools(records)
    _record_registry_event(
        "tool_registry.generated.validated",
        "Generated tool manifest validated.",
        tool_id=record["id"],
        status=record["status"],
        outcome="succeeded",
    )
    return _generated_tool_item(record, builtin_names=builtin_names)


def set_generated_tool_enabled(tool_id: str, enabled: bool) -> dict[str, Any]:
    """Enable or disable a generated tool manifest."""

    records = _load_generated_tools()
    _, record = _find_generated_record(records, tool_id)
    if not bool(record.get("validated")) or str(record.get("status") or "") != "validated":
        raise ToolRegistryError("Generated tool must pass validation before it can be enabled")
    record["enabled"] = bool(enabled)
    record["updatedAt"] = _now()
    _save_generated_tools(records)
    _record_registry_event(
        "tool_registry.generated.enabled_changed",
        "Generated tool enabled state changed.",
        tool_id=record["id"],
        status=record["status"],
        outcome="succeeded",
        fields={"enabled": bool(enabled)},
    )
    return _generated_tool_item(record, builtin_names=_builtin_tool_names())


def set_generated_tools_enabled_bulk(tool_ids: list[str], enabled: bool) -> dict[str, Any]:
    """Enable or disable multiple generated tool manifests with one load/save pass."""

    records = _load_generated_tools()
    builtin_names = _builtin_tool_names()
    normalized_ids = _unique_normalized_tool_ids(tool_ids)
    results: list[dict[str, Any]] = []
    changed = False
    for tool_id in normalized_ids:
        if tool_id in builtin_names:
            results.append({"toolId": tool_id, "status": "skipped", "reason": "built_in_protected"})
            continue
        try:
            _, record = _find_generated_record(records, tool_id)
        except FileNotFoundError:
            results.append({"toolId": tool_id, "status": "failed", "reason": "not_found"})
            continue
        if not bool(record.get("validated")) or str(record.get("status") or "") != "validated":
            results.append({"toolId": tool_id, "status": "skipped", "reason": "not_validated"})
            continue
        record["enabled"] = bool(enabled)
        record["updatedAt"] = _now()
        changed = True
        results.append(
            {
                "toolId": _normalize_tool_id(record.get("id") or record.get("name") or tool_id),
                "status": "updated",
                "enabled": bool(enabled),
            }
        )
    if changed:
        _save_generated_tools(records)
        _record_registry_event(
            "tool_registry.generated.bulk_enabled_changed",
            "Generated tool enabled state changed in bulk.",
            tool_id="bulk",
            status="bulk",
            outcome="succeeded",
            fields={"enabled": bool(enabled), **_bulk_result_counts(results)},
        )
    return {
        "action": "bulk_enabled",
        "enabled": bool(enabled),
        **_bulk_result_counts(results),
        "results": results,
    }


def delete_generated_tool(tool_id: str) -> dict[str, Any]:
    """Delete one generated tool manifest."""

    records = _load_generated_tools()
    index, record = _find_generated_record(records, tool_id)
    deleted = records.pop(index)
    _save_generated_tools(records)
    _record_registry_event(
        "tool_registry.generated.deleted",
        "Generated tool manifest deleted.",
        tool_id=deleted["id"],
        status=str(deleted.get("status") or ""),
        outcome="succeeded",
    )
    return {
        "deleted": True,
        "toolId": deleted["id"],
        "summary": f"Deleted generated tool {deleted['id']}",
    }


def delete_tool(tool_id: str) -> dict[str, Any]:
    """Delete a tool by id, refusing protected built-ins."""

    normalized = _normalize_tool_id(tool_id)
    if normalized in _builtin_tool_names():
        raise ToolRegistryPermissionError("Built-in tools are protected and cannot be deleted")
    return delete_generated_tool(normalized)


def delete_tools_bulk(tool_ids: list[str]) -> dict[str, Any]:
    """Delete multiple tools, skipping protected built-ins and saving once."""

    records = _load_generated_tools()
    builtin_names = _builtin_tool_names()
    normalized_ids = _unique_normalized_tool_ids(tool_ids)
    results: list[dict[str, Any]] = []
    deleted_any = False
    for tool_id in normalized_ids:
        if tool_id in builtin_names:
            results.append({"toolId": tool_id, "status": "skipped", "reason": "built_in_protected"})
            continue
        try:
            index, record = _find_generated_record(records, tool_id)
        except FileNotFoundError:
            results.append({"toolId": tool_id, "status": "failed", "reason": "not_found"})
            continue
        deleted = records.pop(index)
        deleted_any = True
        results.append(
            {
                "toolId": _normalize_tool_id(deleted.get("id") or deleted.get("name") or tool_id),
                "status": "deleted",
            }
        )
    if deleted_any:
        _save_generated_tools(records)
        _record_registry_event(
            "tool_registry.generated.bulk_deleted",
            "Generated tool manifests deleted in bulk.",
            tool_id="bulk",
            status="bulk",
            outcome="succeeded",
            fields=_bulk_result_counts(results),
        )
    return {
        "action": "bulk_delete",
        **_bulk_result_counts(results),
        "results": results,
    }


def test_tool(
    tool_id: str,
    args: dict[str, Any] | None = None,
    agent_scope: str | None = None,
    agent_id: str | None = None,
) -> dict[str, Any]:
    """Run a controlled test call for one tool.

    Generated tools use their manifest response template. Built-ins only run when
    they are explicitly allow-listed with fixed safe arguments.
    """

    normalized = _normalize_tool_id(tool_id)
    scope_id = _normalize_agent_scope_id(agent_scope)
    scope_summary = _agent_scope_summary(scope_id)
    agent_summary = _tool_test_agent_summary(agent_id)
    builtin_names = _builtin_tool_names()
    if normalized in builtin_names:
        item = _with_agent_scope_states(next(tool for tool in _builtin_tool_items() if tool["name"] == normalized))
        scope_block = _agent_scope_test_block(item, scope_id)
        if scope_block:
            compatibility = _agent_compatibility_result(
                status="blocked",
                callable=False,
                message=scope_block,
                tool_name=normalized,
                args={},
            )
            _record_registry_event(
                "tool_registry.test.blocked",
                "Tool test was blocked by agent scope policy.",
                tool_id=normalized,
                status="blocked",
                outcome="blocked",
                level="warning",
                fields={
                    "source": "built_in",
                    "agentScope": scope_id,
                    "agentId": str(agent_summary.get("agentId") or ""),
                },
            )
            return {
                "toolId": normalized,
                "source": "built_in",
                "status": "blocked",
                "called": False,
                "callable": False,
                "message": scope_block,
                "resultPreview": "",
                "resultFacts": _tool_result_facts_for_status(
                    normalized,
                    scope_block,
                    status="blocked",
                    failure_class="agent_scope_block",
                ),
                "argsUsed": {},
                "testPolicy": item["testPolicy"],
                "agentCompatibility": compatibility,
                "agentScope": scope_summary,
                "agent": agent_summary,
                "timeout": _timeout_metadata(False, TOOL_TEST_TIMEOUT_SECONDS, 0),
            }
        test_args = dict(SAFE_BUILTIN_TEST_ARGS.get(normalized) or {})
        agent_policy_block = _agent_policy_test_block(normalized, test_args, agent_summary)
        if agent_policy_block:
            return _blocked_tool_test_response(
                normalized,
                source="built_in",
                message=agent_policy_block,
                args_used=test_args,
                test_policy=item["testPolicy"],
                agent_scope=scope_summary,
                agent=agent_summary,
                event_reason="agent_tool_policy",
            )
        if normalized not in SAFE_BUILTIN_TEST_ARGS:
            test_policy = _builtin_test_policy(normalized)
            compatibility = _agent_compatibility_result(
                status="blocked",
                callable=False,
                message="Built-in tool is not in the safe browser test allow-list.",
                tool_name=normalized,
                args={},
            )
            _record_registry_event(
                "tool_registry.test.blocked",
                "Built-in tool test was blocked by safe test policy.",
                tool_id=normalized,
                status="blocked",
                outcome="blocked",
                level="warning",
                fields={"source": "built_in", "testPolicy": test_policy["mode"]},
            )
            return {
                "toolId": normalized,
                "source": "built_in",
                "status": "blocked",
                "called": False,
                "callable": False,
                "message": "This built-in tool is not in the safe browser test allow-list.",
                "resultPreview": "",
                "resultFacts": _tool_result_facts_for_status(
                    normalized,
                    "This built-in tool is not in the safe browser test allow-list.",
                    status="blocked",
                    failure_class="safe_test_policy",
                ),
                "argsUsed": {},
                "testPolicy": test_policy,
                "agentCompatibility": compatibility,
                "agentScope": scope_summary,
                "agent": agent_summary,
                "timeout": _timeout_metadata(False, TOOL_TEST_TIMEOUT_SECONDS, 0),
            }

        test_policy = _builtin_test_policy(normalized)
        return _run_tool_test_with_timeout(
            normalized,
            source="built_in",
            test_policy=test_policy,
            args_used=test_args,
            agent_scope=scope_summary,
            agent=agent_summary,
            run=lambda: _test_safe_builtin_tool(normalized, test_args, test_policy, agent_summary),
        )

    records = _load_generated_tools()
    _, record = _find_generated_record(records, normalized)
    item = _generated_tool_item(record, builtin_names=builtin_names)
    scoped_item = _with_agent_scope_states(item)
    scope_block = _agent_scope_test_block(scoped_item, scope_id)
    if scope_block:
        compatibility = _agent_compatibility_result(
            status="blocked",
            callable=False,
            message=scope_block,
            tool_name=normalized,
            args={},
        )
        return {
            "toolId": normalized,
            "source": "generated",
            "status": "blocked",
            "called": False,
            "callable": False,
            "message": scope_block,
            "resultPreview": "",
            "resultFacts": _tool_result_facts_for_status(
                normalized,
                scope_block,
                status="blocked",
                failure_class="agent_scope_block",
            ),
            "argsUsed": {},
            "testPolicy": scoped_item["testPolicy"],
            "agentCompatibility": compatibility,
            "agentScope": scope_summary,
            "agent": agent_summary,
            "timeout": _timeout_metadata(False, TOOL_TEST_TIMEOUT_SECONDS, 0),
        }
    if not item["validated"]:
        raise ToolRegistryError("Generated tool must be validated before testing")
    supplied_args = args if isinstance(args, dict) else {}
    agent_policy_block = _agent_policy_test_block(normalized, supplied_args, agent_summary)
    if agent_policy_block:
        return _blocked_tool_test_response(
            normalized,
            source="generated",
            message=agent_policy_block,
            args_used=supplied_args,
            test_policy=scoped_item["testPolicy"],
            agent_scope=scope_summary,
            agent=agent_summary,
            event_reason="agent_tool_policy",
        )
    response_template = str(item.get("responseTemplate") or "").strip()
    result_text = response_template or f"Generated tool `{normalized}` test completed."
    return _run_tool_test_with_timeout(
        normalized,
        source="generated",
        test_policy=item["testPolicy"],
        args_used=supplied_args,
        agent_scope=scope_summary,
        agent=agent_summary,
        run=lambda: _test_generated_tool_manifest(normalized, item, supplied_args, result_text),
    )


def _test_safe_builtin_tool(
    tool_name: str,
    test_args: dict[str, Any],
    test_policy: dict[str, Any],
    agent: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from core.infrastructure.tool_executor import ToolExecutor
    from contextlib import nullcontext

    active_agent = agent if isinstance(agent, dict) else {}
    agent_id = str(active_agent.get("agentId") or "").strip()
    runtime_context: Any
    if agent_id:
        from core.web.services.agent_directory_service import active_agent_runtime

        runtime_context = active_agent_runtime(agent_id)
    else:
        runtime_context = nullcontext()

    executor = ToolExecutor()
    parsed_args = _agent_parse_tool_args(tool_name, test_args)
    with runtime_context:
        result, action = executor.execute(tool_name, parsed_args)
    if isinstance(result, (bytes, bytearray)):
        try:
            result_text = result.decode("utf-8", errors="replace")
        except Exception:
            _debug_logger.warning(
                f"[工具注册] 安全内置工具结果解码失败: tool={tool_name}, resultType={type(result).__name__}",
                tag="TOOL_REGISTRY",
            )
            result_text = str(result)
    else:
        result_text = str(result if result is not None else "")
    status = "failed" if _is_tool_failure_result(result) else "succeeded"
    result_facts = _tool_result_facts_for_status(tool_name, result, status=status)
    compatibility = _build_tool_message_compatibility(
        tool_name,
        parsed_args,
        result_text,
        status=status,
        message="Agent-style tool call parsed and returned a tool message.",
    )
    return {
        "toolId": tool_name,
        "source": "built_in",
        "status": status,
        "called": True,
        "callable": True,
        "message": "Safe built-in tool test executed.",
        "resultPreview": result_text[:800],
        "resultFacts": result_facts,
        "argsUsed": parsed_args,
        "testPolicy": test_policy,
        "agentCompatibility": compatibility,
        "_eventFields": {
            "action": str(action or ""),
            "resultLength": len(result_text),
        },
    }


def _test_generated_tool_manifest(
    tool_name: str,
    item: dict[str, Any],
    supplied_args: dict[str, Any],
    result_text: str,
) -> dict[str, Any]:
    parsed_args = _agent_parse_tool_args(tool_name, supplied_args)
    args_error = _validate_args_for_schema(parsed_args, item.get("argsSchema") or {})
    if args_error:
        compatibility = _agent_compatibility_result(
            status="failed",
            callable=False,
            message=args_error,
            tool_name=tool_name,
            args=parsed_args,
            result_facts=_tool_result_facts_for_status(
                tool_name,
                args_error,
                status="failed",
                failure_class="schema_validation",
            ),
        )
        return {
            "toolId": tool_name,
            "source": "generated",
            "status": "failed",
            "called": False,
            "callable": False,
            "message": args_error,
            "resultPreview": "",
            "resultFacts": _tool_result_facts_for_status(
                tool_name,
                args_error,
                status="failed",
                failure_class="schema_validation",
            ),
            "argsUsed": parsed_args,
            "testPolicy": item["testPolicy"],
            "agentCompatibility": compatibility,
            "_eventFields": {
                "argCount": len(parsed_args),
                "error": args_error,
            },
        }

    status = "failed" if _is_tool_failure_result(result_text) else "succeeded"
    result_facts = _tool_result_facts_for_status(tool_name, result_text, status=status)
    compatibility = _build_tool_message_compatibility(
        tool_name,
        parsed_args,
        result_text,
        status=status,
        message="Generated manifest is compatible with an agent-style tool call.",
    )
    return {
        "toolId": tool_name,
        "source": "generated",
        "status": status,
        "called": True,
        "callable": status == "succeeded",
        "message": "Generated tool manifest test executed without runtime code execution.",
        "resultPreview": result_text[:800],
        "resultFacts": result_facts,
        "argsUsed": parsed_args,
        "testPolicy": item["testPolicy"],
        "agentCompatibility": compatibility,
        "_eventFields": {
            "argCount": len(parsed_args),
        },
    }


def _tool_test_agent_summary(agent_id: str | None) -> dict[str, Any]:
    normalized = str(agent_id or "").strip()
    if not normalized:
        return {}
    try:
        from core.web.services.agent_directory_service import get_agent, resolve_tool_policy_for_agent

        agent = get_agent(normalized, include_archived=False)
        if not agent:
            raise ToolRegistryError(f"Agent not found: {normalized}")
        policy = resolve_tool_policy_for_agent(normalized)
        return {
            "agentId": str(agent.get("agentId") or normalized).strip(),
            "agentCode": str(agent.get("agentCode") or "").strip(),
            "displayName": str(agent.get("displayName") or "").strip(),
            "primaryMode": str(agent.get("primaryMode") or "").strip(),
            "roleKey": str(agent.get("roleKey") or "").strip(),
            "toolPolicyId": str(policy.get("policyId") or agent.get("toolPolicyId") or "").strip(),
        }
    except ToolRegistryError:
        raise
    except Exception as exc:
        _debug_logger.warning(
            f"[工具注册] Agent 汇总失败: agentId={normalized}, {type(exc).__name__}: {exc}",
            tag="TOOL_REGISTRY",
        )
        raise ToolRegistryError(f"Unable to resolve Agent for tool test: {type(exc).__name__}") from exc


def _agent_policy_test_block(tool_name: str, args: dict[str, Any], agent: dict[str, Any] | None) -> str:
    active_agent = agent if isinstance(agent, dict) else {}
    agent_id = str(active_agent.get("agentId") or "").strip()
    if not agent_id:
        return ""
    try:
        from core.web.services.agent_directory_service import evaluate_tool_policy, resolve_tool_policy_for_agent

        decision = evaluate_tool_policy(
            tool_name,
            args if isinstance(args, dict) else {},
            policy=resolve_tool_policy_for_agent(agent_id),
            agent_id=agent_id,
        )
    except Exception as exc:
        _debug_logger.warning(
            f"[工具注册] ToolPolicy 检查失败: tool={tool_name}, agent={agent_id}, {type(exc).__name__}: {exc}",
            tag="TOOL_REGISTRY",
        )
        return f"[工具策略提示] 当前工具测试无法验证该 Agent 的 ToolPolicy: {type(exc).__name__}。"
    if getattr(decision, "allowed", True):
        return ""
    return str(getattr(decision, "message", "") or "[工具策略提示] 当前工具测试被该 Agent 的 ToolPolicy 拦截。")


def _tool_result_facts_for_status(
    tool_name: str,
    result: Any,
    *,
    status: str = "",
    timed_out: bool = False,
    failure_class: str = "",
) -> dict[str, Any]:
    if isinstance(result, dict):
        payload = dict(result)
        if status and not payload.get("status"):
            payload["status"] = status
        if timed_out:
            payload["timedOut"] = True
        if failure_class and not payload.get("failureClass"):
            payload["failureClass"] = failure_class
        source: Any = payload
    elif status and not (isinstance(result, str) and result.lstrip("\ufeff").strip().startswith("{")):
        source = {
            "status": status,
            "message": str(result or ""),
            "timedOut": bool(timed_out),
        }
        if failure_class:
            source["failureClass"] = failure_class
    else:
        source = result
    facts = tool_result_facts_payload(package_tool_result_facts(source, tool_name=tool_name))
    if status and facts.get("semanticStatus") in {"", None, "succeeded"} and status not in {"succeeded", "success", "ok"}:
        facts["semanticStatus"] = status
    if timed_out:
        facts["timedOut"] = True
        facts["failureClass"] = facts.get("failureClass") or "timeout"
    if failure_class:
        facts["failureClass"] = failure_class
    if timed_out:
        facts["transportStatus"] = "timeout"
    elif status in {"blocked"} or failure_class in {"agent_scope_block", "safe_test_policy", "agent_tool_policy", "schema_validation"}:
        facts["transportStatus"] = "not_called"
    elif failure_class in {"test_exception", "message_conversion"}:
        facts["transportStatus"] = "raised"
    return facts


def _blocked_tool_test_response(
    tool_name: str,
    *,
    source: str,
    message: str,
    args_used: dict[str, Any],
    test_policy: dict[str, Any],
    agent_scope: dict[str, Any],
    agent: dict[str, Any],
    event_reason: str,
) -> dict[str, Any]:
    parsed_args = args_used if isinstance(args_used, dict) else {}
    compatibility = _agent_compatibility_result(
        status="blocked",
        callable=False,
        message=message,
        tool_name=tool_name,
        args=parsed_args,
    )
    _record_registry_event(
        "tool_registry.test.blocked",
        "Tool test was blocked before execution.",
        tool_id=tool_name,
        status="blocked",
        outcome="blocked",
        level="warning",
        fields={
            "source": source,
            "testPolicy": str(test_policy.get("mode") or ""),
            "agentScope": str(agent_scope.get("id") or MAIN_AGENT_SCOPE_ID),
            "agentId": str(agent.get("agentId") or ""),
            "reason": event_reason,
        },
    )
    return {
        "toolId": tool_name,
        "source": source,
        "status": "blocked",
        "called": False,
        "callable": False,
        "message": message,
        "resultPreview": "",
        "resultFacts": _tool_result_facts_for_status(
            tool_name,
            message,
            status="blocked",
            failure_class=event_reason or "blocked",
        ),
        "argsUsed": parsed_args,
        "testPolicy": test_policy,
        "agentCompatibility": compatibility,
        "agentScope": agent_scope,
        "agent": agent,
        "timeout": _timeout_metadata(False, TOOL_TEST_TIMEOUT_SECONDS, 0),
    }


def _run_tool_test_with_timeout(
    tool_name: str,
    *,
    source: str,
    test_policy: dict[str, Any],
    args_used: dict[str, Any],
    agent_scope: dict[str, Any],
    agent: dict[str, Any] | None = None,
    run: Any,
) -> dict[str, Any]:
    timeout_seconds = _effective_tool_test_timeout()
    started_at = time.monotonic()
    result_queue: queue.Queue[tuple[str, Any]] = queue.Queue(maxsize=1)

    def _run() -> None:
        try:
            result_queue.put_nowait(("payload", run()))
        except Exception as exc:
            result_queue.put_nowait(("error", exc))

    worker = threading.Thread(target=_run, name=f"tool-registry-test-{tool_name}", daemon=True)
    worker.start()
    worker.join(timeout=timeout_seconds)

    if worker.is_alive():
        duration_ms = int((time.monotonic() - started_at) * 1000)
        compatibility = _agent_compatibility_result(
            status="timeout",
            callable=False,
            message=f"Tool test exceeded the {timeout_seconds:g}s hard timeout.",
            tool_name=tool_name,
            args=args_used,
        )
        _record_registry_event(
            "tool_registry.test.timeout",
            "Tool registry test hit the hard timeout.",
            tool_id=tool_name,
            status="timeout",
            outcome="timeout",
            level="error",
            fields={
                "source": source,
                "testPolicy": str(test_policy.get("mode") or ""),
                "durationMs": duration_ms,
                "timeoutSeconds": timeout_seconds,
                "agentId": str((agent or {}).get("agentId") or "") if isinstance(agent, dict) else "",
            },
        )
        return {
            "toolId": tool_name,
            "source": source,
            "status": "timeout",
            "called": False,
            "callable": False,
            "message": compatibility["message"],
            "resultPreview": "",
            "resultFacts": _tool_result_facts_for_status(
                tool_name,
                compatibility["message"],
                status="timeout",
                timed_out=True,
                failure_class="timeout",
            ),
            "argsUsed": args_used,
            "testPolicy": test_policy,
            "agentCompatibility": compatibility,
            "agentScope": agent_scope,
            "agent": agent if isinstance(agent, dict) else {},
            "timeout": _timeout_metadata(True, timeout_seconds, duration_ms),
        }

    kind, value = result_queue.get_nowait()
    if kind == "error":
        exc = value
        duration_ms = int((time.monotonic() - started_at) * 1000)
        message = f"Tool test failed before completion: {type(exc).__name__}: {exc}"
        compatibility = _agent_compatibility_result(
            status="failed",
            callable=False,
            message=message,
            tool_name=tool_name,
            args=args_used,
        )
        _record_registry_event(
            "tool_registry.test.executed",
            "Tool registry test failed before completion.",
            tool_id=tool_name,
            status="failed",
            outcome="failed",
            level="error",
            fields={
                "source": source,
                "testPolicy": str(test_policy.get("mode") or ""),
                "durationMs": duration_ms,
                "errorType": type(exc).__name__,
                "agentId": str((agent or {}).get("agentId") or "") if isinstance(agent, dict) else "",
            },
        )
        return {
            "toolId": tool_name,
            "source": source,
            "status": "failed",
            "called": False,
            "callable": False,
            "message": message,
            "resultPreview": "",
            "resultFacts": _tool_result_facts_for_status(
                tool_name,
                message,
                status="failed",
                failure_class="test_exception",
            ),
            "argsUsed": args_used,
            "testPolicy": test_policy,
            "agentCompatibility": compatibility,
            "agentScope": agent_scope,
            "agent": agent if isinstance(agent, dict) else {},
            "timeout": _timeout_metadata(False, timeout_seconds, duration_ms),
        }

    duration_ms = int((time.monotonic() - started_at) * 1000)
    payload = value if isinstance(value, dict) else {}
    event_fields = payload.pop("_eventFields", {})
    payload["timeout"] = _timeout_metadata(False, timeout_seconds, duration_ms)
    payload["agentScope"] = agent_scope
    payload["agent"] = agent if isinstance(agent, dict) else {}
    if not isinstance(payload.get("resultFacts"), dict):
        payload["resultFacts"] = _tool_result_facts_for_status(
            tool_name,
            payload.get("resultPreview") or payload.get("message") or "",
            status=str(payload.get("status") or ""),
        )
    _record_completed_tool_test(
        tool_name,
        source=source,
        test_policy=test_policy,
        payload=payload,
        duration_ms=duration_ms,
        event_fields=event_fields if isinstance(event_fields, dict) else {},
    )
    return payload


def _record_completed_tool_test(
    tool_name: str,
    *,
    source: str,
    test_policy: dict[str, Any],
    payload: dict[str, Any],
    duration_ms: int,
    event_fields: dict[str, Any],
) -> None:
    status = str(payload.get("status") or "failed")
    level = "warning" if status == "failed" else "info"
    message = "Tool registry test executed."
    if source == "built_in":
        message = "Safe built-in tool test executed."
    elif source == "generated" and status == "failed":
        message = "Generated tool manifest agent compatibility failed."
    elif source == "generated":
        message = "Generated tool manifest test executed."
    compatibility = payload.get("agentCompatibility") if isinstance(payload.get("agentCompatibility"), dict) else {}
    agent_scope = payload.get("agentScope") if isinstance(payload.get("agentScope"), dict) else {}
    agent = payload.get("agent") if isinstance(payload.get("agent"), dict) else {}
    result_facts = payload.get("resultFacts") if isinstance(payload.get("resultFacts"), dict) else {}
    _record_registry_event(
        "tool_registry.test.executed",
        message,
        tool_id=tool_name,
        status=status,
        outcome=status,
        level=level,
        fields={
            "source": source,
            "testPolicy": str(test_policy.get("mode") or ""),
            "agentCompatibility": str(compatibility.get("status") or ""),
            "agentScope": str(agent_scope.get("id") or MAIN_AGENT_SCOPE_ID),
            "agentId": str(agent.get("agentId") or ""),
            "durationMs": duration_ms,
            **result_facts,
            **event_fields,
        },
    )


def _effective_tool_test_timeout() -> float:
    try:
        timeout = float(TOOL_TEST_TIMEOUT_SECONDS)
    except (TypeError, ValueError) as exc:
        _debug_logger.warning(
            f"[工具注册] 测试超时配置解析失败: raw={TOOL_TEST_TIMEOUT_SECONDS}, {type(exc).__name__}: {exc}",
            tag="TOOL_REGISTRY",
        )
        timeout = 3.0
    return max(0.01, min(timeout, 10.0))


def _timeout_metadata(timed_out: bool, timeout_seconds: float, duration_ms: int) -> dict[str, Any]:
    return {
        "timedOut": bool(timed_out),
        "timeoutSeconds": timeout_seconds,
        "durationMs": max(0, int(duration_ms or 0)),
    }


def _agent_parse_tool_args(tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
    return parse_tool_args(json.dumps(args if isinstance(args, dict) else {}, ensure_ascii=False), tool_name=tool_name)


def _build_tool_message_compatibility(
    tool_name: str,
    args: dict[str, Any],
    result_text: str,
    *,
    status: str,
    message: str,
) -> dict[str, Any]:
    tool_call = _agent_tool_call(tool_name, args)
    result_facts = _tool_result_facts_for_status(tool_name, result_text, status=status)
    messages: list[Any] = []
    try:
        ToolLifecycleBridge.handle_tool_result(tool_call, result_text, None, messages)
    except Exception as exc:
        _debug_logger.warning(
            f"[工具注册] 工具兼容性转换失败: tool={tool_name}, resultType={type(result_text).__name__}, {type(exc).__name__}: {exc}",
            tag="TOOL_REGISTRY",
        )
        return _agent_compatibility_result(
            status="failed",
            callable=False,
            message=f"Agent tool message conversion failed: {type(exc).__name__}: {exc}",
            tool_name=tool_name,
            args=args,
            result_facts=_tool_result_facts_for_status(tool_name, str(exc), status="failed", failure_class="message_conversion"),
        )
    message_type = str(getattr(messages[-1], "type", "") or "") if messages else ""
    if message_type != "tool":
        return _agent_compatibility_result(
            status="failed",
            callable=False,
            message="Agent tool result did not produce a tool message.",
            tool_name=tool_name,
            args=args,
            message_type=message_type,
            result_facts=_tool_result_facts_for_status(tool_name, result_text, status="failed", failure_class="message_conversion"),
        )
    return _agent_compatibility_result(
        status=status,
        callable=status == "succeeded",
        message=message,
        tool_name=tool_name,
        args=args,
        message_type=message_type,
        result_preview=result_text[:320],
        result_facts=result_facts,
    )


def _agent_compatibility_result(
    *,
    status: str,
    callable: bool,
    message: str,
    tool_name: str,
    args: dict[str, Any],
    message_type: str = "",
    result_preview: str = "",
    result_facts: dict[str, Any] | None = None,
) -> dict[str, Any]:
    parsed_args = args if isinstance(args, dict) else {}
    if not isinstance(result_facts, dict):
        result_facts = _tool_result_facts_for_status(
            tool_name,
            message,
            status=status,
            timed_out=status == "timeout",
            failure_class=status if status in {"blocked", "failed", "timeout"} else "",
        )
    payload = {
        "status": status,
        "callable": bool(callable),
        "message": message,
        "toolCall": _agent_tool_call(tool_name, parsed_args),
        "argsParsed": parsed_args,
        "messageType": message_type,
        "resultPreview": result_preview,
    }
    payload["resultFacts"] = result_facts
    return payload


def _agent_tool_call(tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": f"tool_registry_test_{tool_name}",
        "name": tool_name,
        "args": args if isinstance(args, dict) else {},
    }


def _validate_args_for_schema(args: dict[str, Any], schema: dict[str, Any]) -> str:
    payload = args if isinstance(args, dict) else {}
    normalized = _normalize_schema(schema)
    required = normalized.get("required") if isinstance(normalized.get("required"), list) else []
    for key in required:
        key_text = str(key)
        if key_text not in payload:
            return f"Missing required tool argument: {key_text}"

    properties = normalized.get("properties") if isinstance(normalized.get("properties"), dict) else {}
    for key, property_schema in properties.items():
        if key not in payload or not isinstance(property_schema, dict):
            continue
        expected = str(property_schema.get("type") or "").strip()
        if expected and not _value_matches_schema_type(payload[key], expected):
            return f"Tool argument `{key}` must be {expected}"
    return ""


def _value_matches_schema_type(value: Any, expected: str) -> bool:
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return (isinstance(value, int) or isinstance(value, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "null":
        return value is None
    return True


def _is_tool_failure_result(result_text: Any) -> bool:
    return not infer_tool_business_success(result_text)


def _canonical_registry_descriptors(items: list[dict[str, Any]]) -> tuple[ToolDescriptor, ...]:
    """Build the active, secret-safe descriptor snapshot or reject ambiguity."""

    descriptors: list[ToolDescriptor] = []
    for item in items:
        source = str(item.get("source") or "built_in").strip()
        if source == "generated" and (item.get("status") != "validated" or not item.get("enabled")):
            continue
        dependency = item.get("dependencyStatus") if isinstance(item.get("dependencyStatus"), dict) else {}
        required_config = [str(dependency.get("dependency") or "").strip()] if dependency.get("dependency") else []
        try:
            descriptors.append(
                build_tool_descriptor(
                    str(item.get("name") or ""),
                    args_schema=item.get("argsSchema") if isinstance(item.get("argsSchema"), dict) else {},
                    source=source,
                    enabled=bool(item.get("enabled")),
                    required_config=required_config,
                )
            )
        except ToolDescriptorError as exc:
            raise ToolRegistryError(str(exc)) from exc
    try:
        return validate_tool_descriptors(descriptors)
    except ToolDescriptorError as exc:
        raise ToolRegistryError(str(exc)) from exc


def _builtin_tool_items(*, existing_only=False) -> list[dict[str, Any]]:
    from tools.Key_Tools import create_key_tools, create_llm_facing_tools
    from tools.web_search_tool import autoglm_search_tool_availability
    from tools.financial_report_tools import financial_report_availability

    built_tools = create_key_tools()
    facing = create_llm_facing_tools() if not existing_only else create_llm_facing_tools(probe_dependencies=False)
    llm_visible_names = {str(tool.name) for tool in facing if getattr(tool, "name", "")}
    available_tool_names = {str(getattr(tool, "name", "") or "").strip() for tool in built_tools if getattr(tool, "name", "")}
    # Bundle metadata is shared by all built-ins in this registry snapshot.
    memberships: dict[str, list[str]] = {}
    for bundle in list_tool_bundles(available_tool_names=available_tool_names):
        for member in bundle["toolNames"]:
            memberships.setdefault(member, []).append(str(bundle["bundleId"]))
    if existing_only:
        from tools import web_search_tool as search
        with search._TOKEN_HEALTH_CACHE_LOCK:
            cached = search._TOKEN_HEALTH_CACHE.get("status")
            fresh = time.monotonic() - float(search._TOKEN_HEALTH_CACHE.get("checkedAt") or 0) < search._TOKEN_HEALTH_CACHE_TTL
            web_search_dependency = (dict(cached) if isinstance(cached, dict) and fresh else
                {"available": False, "dependency": "autoglm_token_service", "status": "unavailable",
                 "availabilityProvisional": True, "blockReason": "Existing dependency health is unavailable; no refresh was started."})
    else:
        web_search_dependency = autoglm_search_tool_availability()
    items: list[dict[str, Any]] = []
    for tool in built_tools:
        name = str(getattr(tool, "name", "") or "").strip()
        if not name:
            continue
        dependency_fields: dict[str, Any] = {}
        llm_visible = name in llm_visible_names
        block_reason = "Built-in tools are protected by the agent runtime."
        if name == "web_search_tool":
            dependency_fields["dependencyStatus"] = dict(web_search_dependency)
            if not web_search_dependency.get("available"):
                llm_visible = False
                block_reason = str(web_search_dependency.get("blockReason") or "AutoGLM token service unavailable.")
        if name == "financial_report_query_tool":
            finance_dependency = financial_report_availability()
            dependency_fields["dependencyStatus"] = finance_dependency
            if not finance_dependency["available"]:
                llm_visible = False
                block_reason = finance_dependency["blockReason"]
        items.append(
            {
                "id": name,
                "name": name,
                "description": _description_for_tool(tool),
                "source": "built_in",
                **metadata_for_tool(name, source="built_in"),
                "bundleIds": memberships.get(name, []),
                "status": "active",
                "enabled": True,
                "validated": True,
                "llmVisible": llm_visible,
                "runtimeActive": True,
                "deleteAllowed": False,
                "blockReason": block_reason,
                "validationError": "",
                "argsSchema": _args_schema_for_tool(tool),
                "testPolicy": _builtin_test_policy(name),
                "permissionPolicy": _permission_policy_for_tool(name),
                "createdAt": "",
                "updatedAt": "",
                **dependency_fields,
            }
        )
    return sorted(items, key=lambda item: item["name"])


def _builtin_tool_names() -> set[str]:
    return {item["name"] for item in _builtin_tool_items()}


def _generated_tool_items(records: list[dict[str, Any]], *, builtin_names: set[str]) -> list[dict[str, Any]]:
    return sorted((_generated_tool_item(record, builtin_names=builtin_names) for record in records), key=lambda item: item["name"])


def _generated_tool_item(record: dict[str, Any], *, builtin_names: set[str]) -> dict[str, Any]:
    item = dict(record)
    name = str(item.get("name") or item.get("id") or "").strip()
    status = str(item.get("status") or ("validated" if item.get("validated") else "draft")).strip()
    validation_error = str(item.get("validationError") or "").strip()
    conflict = name in builtin_names
    if conflict:
        status = "invalid"
        validation_error = validation_error or "Generated tool conflicts with a built-in tool"
    return {
        "id": name,
        "name": name,
        "description": str(item.get("description") or "").strip(),
        "source": "generated",
        **metadata_for_tool(name, source="generated"),
        "bundleIds": [],
        "status": status,
        "enabled": bool(item.get("enabled")) and status == "validated",
        "validated": bool(item.get("validated")) and status == "validated",
        "llmVisible": False,
        "runtimeActive": False,
        "deleteAllowed": True,
        "blockReason": "" if status == "validated" else validation_error,
        "validationError": validation_error,
        "argsSchema": _normalize_schema(item.get("argsSchema")),
        "responseTemplate": str(item.get("responseTemplate") or "").strip(),
        "testPolicy": _generated_test_policy(status == "validated"),
        "permissionPolicy": _permission_policy_for_tool(name),
        "createdAt": str(item.get("createdAt") or ""),
        "updatedAt": str(item.get("updatedAt") or ""),
    }


def _builtin_test_policy(tool_name: str) -> dict[str, Any]:
    if tool_name in SAFE_BUILTIN_TEST_ARGS:
        return {
            "mode": "safe_builtin_fixture",
            "callable": True,
            "runtimeCall": True,
            "simulated": False,
            "reason": SAFE_BUILTIN_TEST_REASONS.get(tool_name, "Safe fixed-argument built-in test."),
            "argsPreview": dict(SAFE_BUILTIN_TEST_ARGS[tool_name]),
        }
    return {
        "mode": "blocked",
        "callable": False,
        "runtimeCall": False,
        "simulated": False,
        "reason": "Built-in tool is not in the safe browser test allow-list.",
        "argsPreview": {},
    }


def _generated_test_policy(validated: bool) -> dict[str, Any]:
    return {
        "mode": "generated_manifest_simulation",
        "callable": bool(validated),
        "runtimeCall": False,
        "simulated": True,
        "reason": "Generated tool tests validate the manifest response template without executing browser-submitted code.",
        "argsPreview": {},
    }


def _permission_policy_for_tool(tool_name: str) -> dict[str, Any]:
    normalized_name = str(tool_name or "").strip()
    if normalized_name in explicit_allow_tool_names():
        return {
            "requiresExplicitAllow": True,
            "reason": "Tool requires explicit allow.",
        }
    return dict(DEFAULT_PERMISSION_POLICY)


def _normalize_agent_scope_id(agent_scope: object) -> str:
    scope_id = str(agent_scope or "").strip()
    if any(scope["id"] == scope_id for scope in AGENT_SCOPE_DEFINITIONS):
        return scope_id
    return MAIN_AGENT_SCOPE_ID


def _agent_scope_summary(scope_id: str, counts: dict[str, int] | None = None) -> dict[str, Any]:
    normalized = _normalize_agent_scope_id(scope_id)
    definition = next(scope for scope in AGENT_SCOPE_DEFINITIONS if scope["id"] == normalized)
    return {
        **definition,
        "counts": counts
        or {
            "total": 0,
            "visible": 0,
            "callable": 0,
            "blocked": 0,
        },
    }


def _agent_scope_summaries(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    summaries: list[dict[str, Any]] = []
    for definition in AGENT_SCOPE_DEFINITIONS:
        scope_id = str(definition["id"])
        states = [
            item.get("agentScopes", {}).get(scope_id, {})
            for item in tools
            if isinstance(item.get("agentScopes"), dict)
        ]
        visible_count = sum(1 for state in states if state.get("visible"))
        callable_count = sum(1 for state in states if state.get("callable"))
        blocked_count = sum(1 for state in states if state.get("visible") and not state.get("callable"))
        summaries.append(
            _agent_scope_summary(
                scope_id,
                counts={
                    "total": len(tools),
                    "visible": visible_count,
                    "callable": callable_count,
                    "blocked": blocked_count,
                },
            )
        )
    return summaries


def _with_agent_scope_states(item: dict[str, Any]) -> dict[str, Any]:
    scoped = dict(item)
    scoped["agentScopes"] = {
        str(definition["id"]): _agent_scope_state_for_tool(scoped, str(definition["id"]))
        for definition in AGENT_SCOPE_DEFINITIONS
    }
    return scoped


def _agent_scope_state_for_tool(item: dict[str, Any], scope_id: str) -> dict[str, Any]:
    normalized = _normalize_agent_scope_id(scope_id)
    test_policy = item.get("testPolicy") if isinstance(item.get("testPolicy"), dict) else {}
    llm_visible = bool(item.get("llmVisible"))
    runtime_active = bool(item.get("runtimeActive"))
    testable = bool(test_policy.get("callable"))

    if normalized == MAIN_AGENT_SCOPE_ID:
        callable_by_agent = runtime_active or (item.get("source") == "generated" and bool(item.get("validated")))
        block_reason = "" if callable_by_agent else str(item.get("blockReason") or item.get("validationError") or "")
        return {
            "visible": True,
            "callable": callable_by_agent,
            "llmVisible": llm_visible,
            "runtimeActive": runtime_active,
            "testable": testable,
            "blockReason": block_reason,
        }

    visible = llm_visible or (item.get("source") == "generated" and bool(item.get("validated")))
    block_reason = ""
    callable_by_agent = bool(visible)
    readonly_block = _readonly_subagent_block_reason(str(item.get("name") or item.get("id") or ""))
    if readonly_block:
        callable_by_agent = False
        block_reason = readonly_block
    elif not visible:
        callable_by_agent = False
        block_reason = "Tool is not visible to this agent scope."

    return {
        "visible": visible,
        "callable": callable_by_agent,
        "llmVisible": llm_visible,
        "runtimeActive": runtime_active,
        "testable": testable and callable_by_agent,
        "blockReason": block_reason,
    }


def _agent_scope_test_block(item: dict[str, Any], scope_id: str) -> str:
    normalized = _normalize_agent_scope_id(scope_id)
    state = item.get("agentScopes", {}).get(normalized, {}) if isinstance(item.get("agentScopes"), dict) else {}
    if state.get("callable"):
        return ""
    return str(state.get("blockReason") or "Tool is not callable in the selected agent scope.")


def _readonly_subagent_block_reason(tool_name: str) -> str:
    normalized = str(tool_name or "").strip()
    if not normalized:
        return ""
    try:
        from core.infrastructure.tool_executor import ToolExecutor

        blocked_tools = ToolExecutor._READ_ONLY_BLOCKED_TOOLS
    except Exception as exc:
        _debug_logger.warning(
            f"[工具注册] 读取只读子代理白名单失败: tool={normalized}, {type(exc).__name__}: {exc}",
            tag="TOOL_REGISTRY",
        )
        blocked_tools = set()
    if normalized not in blocked_tools:
        return ""
    if normalized == "spawn_agent_tool":
        return "[只读子代理] 当前子 agent 运行在只读模式，禁止继续派发子 agent。"
    if normalized == "send_message_tool":
        return "[只读子代理] 当前子 agent 运行在只读模式，禁止给其他子代理发消息。"
    return f"[只读子代理] 当前子 agent 运行在只读模式，禁止调用 `{normalized}`。"


def _normalize_generated_payload(payload: dict[str, Any]) -> dict[str, Any]:
    raw = payload if isinstance(payload, dict) else {}
    name = _normalize_tool_id(raw.get("name") or raw.get("id") or "")
    description = str(raw.get("description") or "").strip()
    response_template = str(raw.get("responseTemplate") or raw.get("response_template") or "").strip()
    if not response_template:
        response_template = f"Generated tool `{name}` is registered for controlled future runtime integration."
    return {
        "id": name,
        "name": name,
        "description": description,
        "argsSchema": _normalize_schema(raw.get("argsSchema") or raw.get("args_schema")),
        "responseTemplate": response_template,
    }


def _validate_generated_tool(
    candidate: dict[str, Any],
    records: list[dict[str, Any]],
    *,
    builtin_names: set[str],
    current_index: int | None = None,
) -> None:
    name = _normalize_tool_id(candidate.get("name") or candidate.get("id") or "")
    if not TOOL_NAME_PATTERN.fullmatch(name):
        raise ToolRegistryError("Tool name must start with a lowercase letter and use only lowercase letters, numbers, and underscores")
    if name in builtin_names:
        raise ToolRegistryConflictError("Generated tool cannot override a built-in tool")
    for index, record in enumerate(records):
        if current_index is not None and index == current_index:
            continue
        if _normalize_tool_id(record.get("name") or record.get("id") or "") == name:
            raise ToolRegistryConflictError("Generated tool name already exists")

    description = str(candidate.get("description") or "").strip()
    if not description:
        raise ToolRegistryError("Generated tool description is required")
    if len(description) > MAX_DESCRIPTION_CHARS:
        raise ToolRegistryError(f"Generated tool description must be {MAX_DESCRIPTION_CHARS} characters or fewer")

    response_template = str(candidate.get("responseTemplate") or "").strip()
    if len(response_template) > MAX_RESPONSE_TEMPLATE_CHARS:
        raise ToolRegistryError(f"Generated tool response template must be {MAX_RESPONSE_TEMPLATE_CHARS} characters or fewer")

    schema = _normalize_schema(candidate.get("argsSchema"))
    if schema.get("type") != "object":
        raise ToolRegistryError("Generated tool argsSchema.type must be object")
    if not isinstance(schema.get("properties"), dict):
        raise ToolRegistryError("Generated tool argsSchema.properties must be an object")
    blocked = _find_blocked_schema_keys(schema)
    if blocked:
        raise ToolRegistryError(f"Generated tool argsSchema contains unsupported keyword: {blocked[0]}")


def _find_generated_record(records: list[dict[str, Any]], tool_id: str) -> tuple[int, dict[str, Any]]:
    normalized = _normalize_tool_id(tool_id)
    for index, record in enumerate(records):
        if _normalize_tool_id(record.get("id") or record.get("name") or "") == normalized:
            return index, record
    raise FileNotFoundError(f"Generated tool not found: {normalized}")


def _load_generated_tools() -> list[dict[str, Any]]:
    path = _generated_tools_path()
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return []
    except json.JSONDecodeError as exc:
        _debug_logger.warning(
            f"[工具注册] 生成工具配置 JSON 解析失败: path={path}, {type(exc).__name__}: {exc}",
            tag="TOOL_REGISTRY",
        )
        return []
    rows = payload.get("tools") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        return []
    return [dict(item) for item in rows if isinstance(item, dict)]


def _save_generated_tools(records: list[dict[str, Any]]) -> None:
    path = _generated_tools_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schemaVersion": 1,
        "updatedAt": _now(),
        "tools": records,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    # 工具定义变更路径的显式失效：不依赖下一次调用的 stat 签名兜底。
    invalidate_tool_registry_cache()


def _generated_tools_path() -> Path:
    configured_path = Path(GENERATED_TOOLS_PATH)
    current_formal_path = developer_sandbox.formal_workspace_path(PROJECT_ROOT, "tool_registry", "generated_tools.json")
    if configured_path.resolve() not in {
        _DEFAULT_GENERATED_TOOLS_PATH.resolve(),
        current_formal_path.resolve(),
    }:
        return configured_path
    return developer_sandbox.route_workspace_path(
        PROJECT_ROOT,
        "tool_registry",
        "tool_registry",
        "generated_tools.json",
        intent="state",
        seed=True,
    )


def _normalize_tool_id(value: object) -> str:
    return str(value or "").strip().replace("-", "_").lower()


def _unique_normalized_tool_ids(values: list[str]) -> list[str]:
    seen: set[str] = set()
    normalized: list[str] = []
    for value in values or []:
        tool_id = _normalize_tool_id(value)
        if not tool_id or tool_id in seen:
            continue
        seen.add(tool_id)
        normalized.append(tool_id)
    return normalized


def _bulk_result_counts(results: list[dict[str, Any]]) -> dict[str, int]:
    success_statuses = {"updated", "deleted"}
    return {
        "successCount": sum(1 for item in results if item.get("status") in success_statuses),
        "skippedCount": sum(1 for item in results if item.get("status") == "skipped"),
        "failedCount": sum(1 for item in results if item.get("status") == "failed"),
    }


def _image2_model_config_payload(public_config: dict[str, Any]) -> dict[str, Any]:
    tools_config = public_config.get("tools", {})
    image2_config = tools_config.get("image2", {}) if isinstance(tools_config, dict) else {}
    default_model_ref = str(image2_config.get("default_model_ref") or "").strip() if isinstance(image2_config, dict) else ""
    models = [
        _image2_model_option_payload(
            option,
            discover=_should_discover_image2_option(option, default_model_ref=default_model_ref),
        )
        for option in list_llm_model_options(public_config)
    ]
    models = [model for model in models if model]
    selected = next((model for model in models if model["modelRef"] == default_model_ref), None)
    fallback = {
        "modelRef": "",
        "label": "Environment / built-in fallback",
        "model": IMAGE2_FALLBACK_MODEL,
        "configuredModel": IMAGE2_FALLBACK_MODEL,
        "resolvedModel": IMAGE2_FALLBACK_MODEL,
        "providerKind": "",
        "source": "fallback",
        "apiKeyEnv": "",
        "apiKeyConfigured": False,
        "discoveredModels": [],
        "modelDiscoveryStatus": "skipped",
        "modelDiscoveryError": "",
        "modelDiscoveryUrl": "",
    }
    return {
        "schemaVersion": 1,
        "toolId": IMAGE2_TOOL_NAME,
        "defaultModelRef": default_model_ref,
        "selectedModel": selected or fallback,
        "models": models,
        "fallbackModel": fallback,
    }


# Sources eligible for the image2 selector: v1 model-library entries and v2
# provider-bound models (``make_model_ref`` refs). Both share the same
# option shape, so the list and the default-model persistence must accept
# exactly the same set or configured models silently vanish after a config
# schema upgrade.
_IMAGE2_MODEL_OPTION_SOURCES = {"model_library", "provider_model"}


def _image2_model_option_payload(option: dict[str, Any], *, discover: bool = False) -> dict[str, Any]:
    model_ref = str(option.get("model_id") or "").strip()
    if not model_ref or str(option.get("source") or "") not in _IMAGE2_MODEL_OPTION_SOURCES:
        return {}
    configured_model = str(option.get("model") or "").strip()
    discovery = _discover_image2_option_model(option) if discover else {}
    resolved_model = str(discovery.get("model") or configured_model).strip() or configured_model
    discovery_payload = discovery.get("discovery") if isinstance(discovery.get("discovery"), dict) else {}
    return {
        "modelRef": model_ref,
        "label": str(option.get("label") or configured_model or model_ref).strip() or model_ref,
        "model": resolved_model,
        "configuredModel": configured_model,
        "resolvedModel": resolved_model,
        "providerKind": str(option.get("provider_kind") or "").strip(),
        "source": str(option.get("source") or "model_library").strip(),
        "apiKeyEnv": str(option.get("api_key_env") or "").strip(),
        "apiKeyConfigured": bool(option.get("api_key_configured")),
        "discoveredModels": list(discovery_payload.get("models") or []),
        "modelDiscoveryStatus": str(discovery_payload.get("status") or ("not_requested" if not discover else "")),
        "modelDiscoveryError": str(discovery_payload.get("error") or ""),
        "modelDiscoveryUrl": str(discovery_payload.get("url") or ""),
    }


def _should_discover_image2_option(option: dict[str, Any], *, default_model_ref: str) -> bool:
    model_ref = str(option.get("model_id") or "").strip()
    configured_model = str(option.get("model") or "").strip()
    label = str(option.get("label") or "").strip().lower()
    if model_ref == default_model_ref:
        return True
    if model_ref == "relay_image2":
        return True
    if "image2" in model_ref.lower() or "image2" in label:
        return True
    return should_discover_image_model(configured_model) and ("image" in model_ref.lower() or "image" in label)


def _discover_image2_option_model(option: dict[str, Any]) -> dict[str, Any]:
    provider = option.get("provider") if isinstance(option.get("provider"), dict) else {}
    api_key_env = str(option.get("api_key_env") or "").strip()
    provider_api_key_env = str(provider.get("api_key_env") or "").strip() if isinstance(provider, dict) else ""
    api_key = _read_registry_env_var(api_key_env) if api_key_env else ""
    if not api_key and provider_api_key_env:
        api_key = _read_registry_env_var(provider_api_key_env)
    extra_headers = provider.get("extra_headers") if isinstance(provider, dict) else {}
    headers = {str(key): str(value) for key, value in extra_headers.items()} if isinstance(extra_headers, dict) else {}
    return resolve_image_model(
        configured_model=str(option.get("model") or "").strip(),
        base_url=str(provider.get("base_url") or "").strip() if isinstance(provider, dict) else "",
        api_key=api_key,
        headers=headers,
        timeout=IMAGE2_MODEL_DISCOVERY_TIMEOUT_SECONDS,
    )


def _read_registry_env_var(name: str) -> str:
    token = str(name or "").strip()
    if not token:
        return ""
    try:
        from config.models import _read_env_var

        return str(_read_env_var(token) or "")
    except Exception as exc:
        _debug_logger.warning(
            f"[工具注册] image2 环境变量读取失败，回退系统环境: env={token}, {type(exc).__name__}: {exc}",
            tag="TOOL_REGISTRY",
        )
        return str(os.environ.get(token) or "")


def _normalize_schema(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {"type": "object", "properties": {}}
    schema = dict(value)
    schema["type"] = str(schema.get("type") or "object").strip() or "object"
    properties = schema.get("properties")
    schema["properties"] = properties if isinstance(properties, dict) else {}
    required = schema.get("required")
    if required is not None and not isinstance(required, list):
        schema["required"] = []
    return schema


def _find_blocked_schema_keys(value: object) -> list[str]:
    found: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            key_text = str(key)
            if key_text in SCHEMA_BLOCKED_KEYS:
                found.append(key_text)
            found.extend(_find_blocked_schema_keys(item))
    elif isinstance(value, list):
        for item in value:
            found.extend(_find_blocked_schema_keys(item))
    return found


def _description_for_tool(tool: object) -> str:
    description = str(getattr(tool, "description", "") or "").strip()
    if len(description) > MAX_DESCRIPTION_CHARS:
        return description[: MAX_DESCRIPTION_CHARS - 1].rstrip() + "…"
    return description


def _args_schema_for_tool(tool: object) -> dict[str, Any]:
    args = getattr(tool, "args", None)
    if isinstance(args, dict):
        return {"type": "object", "properties": args}
    return {"type": "object", "properties": {}}


def _record_registry_event(
    event_code: str,
    message: str,
    *,
    tool_id: str,
    status: str,
    outcome: str,
    level: str = "info",
    fields: dict[str, Any] | None = None,
) -> None:
    try:
        from core.web.services.runtime_scene_service import record_runtime_scene_event

        record_runtime_scene_event(
            "tool_registry",
            "registry",
            event_code,
            message=message,
            level=level,
            outcome=outcome,
            fields={
                "toolId": tool_id,
                "source": "generated",
                "status": status,
                **(fields or {}),
            },
        )
    except Exception as exc:
        _debug_logger.warning(
            f"[工具注册] 记录 registry runtime scene 失败: event={event_code}, toolId={tool_id}, {type(exc).__name__}: {exc}",
            tag="TOOL_REGISTRY",
        )
        return


def _relative_project_path(path: Path) -> str:
    resolved = path.resolve()
    workspace_root = developer_sandbox.formal_workspace_path(PROJECT_ROOT).resolve()
    try:
        return f"workspace/{resolved.relative_to(workspace_root).as_posix()}"
    except ValueError:
        pass
    sandbox_root = developer_sandbox.sandbox_workspace_path(PROJECT_ROOT)
    if sandbox_root is not None:
        try:
            return f"workspace/{resolved.relative_to(sandbox_root.resolve()).as_posix()}"
        except ValueError:
            pass
    try:
        return resolved.relative_to(PROJECT_ROOT.resolve()).as_posix()
    except ValueError:
        return str(path)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()
