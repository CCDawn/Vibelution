"""Operator-granted neutral subjects; intents are receipts, never a second scheduler."""
from __future__ import annotations

import re
import secrets
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError

from .contracts import (
    ACTION_MODELS,
    ACTION_SCOPES,
    SCOPES,
    Binding,
    BindSubject,
    DocumentationCatalogQuery,
    DocumentationDescribeQuery,
    Envelope,
    SessionMetadataQuery,
    contracts,
)
from .store import Store, digest
from .platform_actions import PLATFORM_ACTIONS, RESULT_FIELDS, native_result, verify_target, execute as execute_platform_action


class ManagementError(Exception):
    def __init__(self, code: str, status_code: int = 403):
        self.code = code
        self.status_code = status_code
        super().__init__(code)


@dataclass(frozen=True)
class TargetIdentity:
    binding: dict
    signature: str
    migrated_authority: Callable[[str, str], bool] | None = None

    def accepts(self, authority: str, subject: str) -> bool:
        return authority == self.signature or bool(self.migrated_authority and self.migrated_authority(authority, subject))


def _subset(expected, actual):
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(key in actual and _subset(value, actual[key]) for key, value in expected.items())
    return expected == actual


def _agent_view(agent: dict) -> dict:
    text = lambda key: str(agent.get(key) or "")[:200]
    model_id = (agent.get("llmBindings", {}).get("dialogue") or {}).get("modelId", "")
    return {"agentId": text("agentId"), "directSessionId": text("directSessionId"), "displayName": text("displayName"),
            "configRevision": max(0, int(agent.get("configRevision") or 0)), "updatedAt": text("updatedAt"),
            "modelId": str(model_id)[:200], "avatarImagePath": text("avatarImagePath")}


class ManagementService:
    def __init__(self, root: Path, *, identity: Callable[[], TargetIdentity], native, teams=None):
        self.root = Path(root)
        self.identity = identity
        self.native = native
        self.store = Store(self.root)
        self.teams = teams

    def _team_intents(self, grant):
        from .team import TeamIntents, TeamOwner
        from .team_native import NativeTeamGateway
        owner = TeamOwner(grant["subject_id"], grant["binding"], grant["authority"], self.root)
        native = self.teams if self.teams is not None else NativeTeamGateway(self.native.project_root)
        return TeamIntents(owner, native)

    def binding(self) -> dict:
        current = self.identity()
        Binding.model_validate(current.binding)
        from .contracts import EXPLICIT_UPGRADE_SCOPES
        return {"protocolVersion": 1, "binding": current.binding, "scopes": [scope for scope in SCOPES if scope not in EXPLICIT_UPGRADE_SCOPES | {"tasks:read", "source:read", "knowledge:catalog:read"}], "actions": contracts()}

    def _expected(self, expected: dict):
        current = self.identity()
        if expected != current.binding:
            raise ManagementError("TARGET_BINDING_CHANGED", 409)
        return current

    @staticmethod
    def _default_read_backfill(grant: dict) -> set:
        """Default read scopes a refresh may add for platform-level bindings, minus reductions.

        Narrow single-resource subjects (which do not hold ``platform:describe``)
        remain frozen so their bind recovery stays strictly idempotent.
        """
        from .contracts import DEFAULT_READ_SCOPES
        saved = set(grant.get("scopes") or [])
        if "platform:describe" not in saved:
            return set()
        reduced: set = set()
        for proof in (grant.get("scopeReductions") or {}).values():
            receipt = proof.get("receipt") if isinstance(proof, dict) else None
            authorization = (receipt or {}).get("authorization") if isinstance(receipt, dict) else None
            if not isinstance(authorization, dict) or authorization.get("revoked") is True:
                continue
            removed = authorization.get("removedScopes")
            if isinstance(removed, list):
                reduced.update(item for item in removed if isinstance(item, str))
        return set(DEFAULT_READ_SCOPES) - reduced

    def bind(self, payload: dict) -> dict:
        try:
            request = BindSubject.model_validate(payload)
        except ValidationError:
            raise ManagementError("INVALID_INPUT", 422) from None
        current = self._expected(request.expected_binding.model_dump())
        scopes = sorted(set(request.scopes))
        if len(scopes) != len(request.scopes):
            raise ManagementError("INVALID_INPUT", 422)
        client_path = self.store.path("clients", request.client_id)
        with self.store.lock("clients", request.client_id):
            index = self.store.read(client_path)
            if index is not None:
                grant = self.store.read(self.store.path("subjects", index["subject_id"]))
                if grant and grant.get("revoked") is True:
                    raise ManagementError("SUBJECT_REVOKED")
                if (not grant or grant.get("binding") != current.binding
                    or not current.accepts(grant.get("authority"), index["subject_id"])):
                    raise ManagementError("SUBJECT_GRANT_CONFLICT", 409)
                # A binding refresh silently gains new default READ scopes so
                # bindings created before they existed stay usable without a
                # manual upgrade. Granted writes and explicit-upgrade scopes
                # can only change through authorization_upgrade, and scopes an
                # operator explicitly reduced are never re-added.
                saved_scopes = set(grant.get("scopes") or [])
                requested_scopes = set(scopes)
                backfill = self._default_read_backfill(grant)
                if ((requested_scopes - saved_scopes) - backfill
                        or (saved_scopes - requested_scopes) - backfill):
                    raise ManagementError("SUBJECT_GRANT_CONFLICT", 409)
                merged_scopes = sorted(saved_scopes | requested_scopes | backfill)
                if merged_scopes != grant.get("scopes"):
                    grant = {**grant, "scopes": merged_scopes}
                    # The topped-up grant is durable before the refresh ACK.
                    self.store.write(self.store.path("subjects", grant["subject_id"]), grant)
            else:
                from .contracts import EXPLICIT_UPGRADE_SCOPES
                if EXPLICIT_UPGRADE_SCOPES & set(scopes):
                    raise ManagementError("SCOPE_DENIED", 403)
                grant = {"subject_id": "ops-" + uuid4().hex, "subject_capability": secrets.token_urlsafe(48),
                         "binding": current.binding, "authority": current.signature, "scopes": scopes}
                # The private grant is durable before its client index and before returning credentials.
                self.store.write(self.store.path("subjects", grant["subject_id"]), grant)
                self.store.write(client_path, {"subject_id": grant["subject_id"]})
        return {key: grant[key] for key in ("subject_id", "subject_capability", "binding", "scopes")} | {"protocolVersion": 1}

    def _authorize(self, subject: str, capability: str, scope: str | None, expected: dict | None = None) -> dict:
        if not re.fullmatch(r"ops-[0-9a-f]{32}", subject) or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", capability):
            raise ManagementError("SUBJECT_DENIED")
        grant = self.store.read(self.store.path("subjects", subject))
        if not grant or not secrets.compare_digest(str(grant.get("subject_capability") or ""), capability):
            raise ManagementError("SUBJECT_DENIED")
        return self._validate_current_grant(grant, subject, scope, expected)

    def _validate_current_grant(self, grant, subject, scope, expected=None):
        if grant.get("revoked") is True:
            raise ManagementError("SUBJECT_REVOKED")
        current = self.identity()
        if grant.get("binding") != current.binding or not current.accepts(grant.get("authority"), subject):
            raise ManagementError("TARGET_BINDING_CHANGED", 409)
        if expected is not None and expected != current.binding:
            raise ManagementError("TARGET_BINDING_CHANGED", 409)
        if scope is not None and scope not in grant.get("scopes", []):
            raise ManagementError("SCOPE_DENIED")
        return grant

    def _authorization_upgrades(self):
        from .authorization_upgrade import UpgradeOwner
        # This self-subject operation is exposed only by operator-control
        # transport. Old read scopes do not grant an upgrade privilege.
        return UpgradeOwner(self.store,
            lambda subject, capability, expected=None: self._authorize(subject, capability, None, expected), self.identity)

    def authorization_status(self, subject, capability):
        from .contracts import AuthorizationStateResponse
        return AuthorizationStateResponse.model_validate(self._authorization_upgrades().current_subject(subject, capability)).model_dump()

    def _authorization_reductions(self):
        from .authorization_reduction import ReductionOwner
        return ReductionOwner(self.store,
            lambda subject, capability, expected=None: self._authorize(subject, capability, None, expected), self.identity)

    def _legacy_observations(self):
        from .legacy_observation import LegacyObservationOwner
        return LegacyObservationOwner(self.store,
            lambda subject, capability, expected=None: self._authorize(subject, capability, "legacy:receipts:read", expected),
            self.native)

    def create_legacy_observer(self, subject, capability, payload):
        return self._legacy_observations().create(subject, capability, payload)

    def list_legacy_observers(self, subject, capability):
        return self._legacy_observations().list(subject, capability)

    def read_legacy_receipts(self, subject, capability, observer_id):
        return self._legacy_observations().read(subject, capability, observer_id)

    def read_agent(self, subject: str, capability: str, agent_id: str) -> dict:
        self._authorize(subject, capability, "agents:read")
        if not isinstance(agent_id, str) or not 1 <= len(agent_id) <= 128:
            raise ManagementError("INVALID_INPUT", 422)
        agent = self.native.read(agent_id)
        if not agent:
            raise ManagementError("AGENT_UNAVAILABLE", 404)
        result = {"agent": _agent_view(agent)}
        eligibility = getattr(self.native, "read_archive_eligibility", None)
        if callable(eligibility):
            from .contracts import ArchiveEligibility
            result["archiveEligibility"] = ArchiveEligibility.model_validate(eligibility(agent_id)).model_dump()
        return result

    def read_purge_preview(self, subject: str, capability: str, agent_id: str) -> dict:
        from .contracts import AgentPurgePreviewResponse
        self._authorize(subject, capability, "agents:read")
        if not isinstance(agent_id, str) or not 1 <= len(agent_id) <= 128:
            raise ManagementError("INVALID_INPUT", 422)
        agent = self.native.read_purge_preview(agent_id)
        if not isinstance(agent, dict) or agent.get("agentId") != agent_id or agent.get("status") != "archived":
            raise ManagementError("AGENT_UNAVAILABLE", 404)
        return AgentPurgePreviewResponse.model_validate({"agent": _agent_view(agent), "status": "archived",
            "irreversible": True, "untrustedContent": True}).model_dump()

    def read_avatar_options(self, subject: str, capability: str, *, offset=0, limit=20) -> dict:
        from .contracts import AvatarOption, AvatarOptionsQuery, AvatarOptionsResponse
        self._authorize(subject, capability, "agents:read")
        try:
            query = AvatarOptionsQuery.model_validate({"offset": offset, "limit": limit})
        except ValidationError:
            raise ManagementError("INVALID_INPUT", 422) from None
        try:
            raw = self.native.avatar_options()
            if not isinstance(raw, list) or len(raw) > 50000:
                raise ValueError("Invalid avatar list")
            # Validate the whole native snapshot, including candidates outside
            # this page. A malformed tail cannot be silently skipped.
            rows = [AvatarOption.model_validate(row).model_dump() for row in raw]
            end = query.offset + query.limit
            return AvatarOptionsResponse.model_validate({"options": rows[query.offset:end], "total": len(rows),
                "offset": query.offset, "nextOffset": end if end < len(rows) else None,
                "untrustedContent": True}).model_dump()
        except (ValidationError, ValueError, TypeError):
            raise ManagementError("AVATAR_LIBRARY_UNAVAILABLE", 503) from None

    def read_sessions(self, subject: str, capability: str, **parameters) -> dict:
        from .contracts import SessionListQuery, SessionListResponse
        self._authorize(subject, capability, "sessions:read")
        try:
            query = SessionListQuery.model_validate(parameters)
        except ValidationError:
            raise ManagementError("INVALID_INPUT", 422) from None
        try:
            return SessionListResponse.model_validate(self.native.read_sessions(query)).model_dump()
        except ValidationError:
            raise ManagementError("SESSION_LIST_UNAVAILABLE", 503) from None

    def read_active_tasks(self, subject: str, capability: str, **parameters) -> dict:
        from .contracts import ActiveTasksQuery, ActiveTasksResponse
        self._authorize(subject, capability, "tasks:read")
        try:
            query = ActiveTasksQuery.model_validate(parameters)
        except ValidationError:
            raise ManagementError("INVALID_INPUT", 422) from None
        try:
            return ActiveTasksResponse.model_validate(self.native.read_active_tasks(query)).model_dump()
        except (ValidationError, ValueError, OSError, TypeError):
            raise ManagementError("TASK_INDEX_UNAVAILABLE", 503) from None

    def source_query(self, subject, capability, operation, parameters):
        from .contracts import SourceReadQuery, SourceReadResponse, SourceSearchQuery, SourceSearchResponse
        self._authorize(subject, capability, "source:read")
        query_model, response_model, reader = {
            "read": (SourceReadQuery, SourceReadResponse, self.native.read_source),
            "search": (SourceSearchQuery, SourceSearchResponse, self.native.search_source),
        }[operation]
        try:
            query = query_model.model_validate(parameters)
        except ValidationError:
            raise ManagementError("INVALID_INPUT", 422) from None
        try:
            return response_model.model_validate(reader(query)).model_dump()
        except ValidationError:
            raise ManagementError("SOURCE_UNAVAILABLE", 503) from None

    def read_runtime(self, subject, capability, operation, parameters, *, legacy=False):
        from .runtime_contracts import (RuntimeOperationsQuery, RuntimeOperationsResponse,
            RuntimeOperationQuery, RuntimeOperationResponse)
        grant = self._authorize(subject, capability, "operations:read")
        query_type, response_type, reader = {
            "list": (RuntimeOperationsQuery, RuntimeOperationsResponse, self.native.read_runtime_operations),
            "get": (RuntimeOperationQuery, RuntimeOperationResponse, self.native.read_runtime_operation),
        }[operation]
        if legacy:
            from .runtime_legacy_contracts import LegacyRuntimeOperationsQuery, LegacyRuntimeOperationQuery
            query_type = LegacyRuntimeOperationsQuery if operation == "list" else LegacyRuntimeOperationQuery
        try:
            query = query_type.model_validate(parameters)
        except ValidationError:
            raise ManagementError("INVALID_INPUT", 422) from None
        try:
            raw = response_type.model_validate(reader(query)).model_dump()
            if legacy:
                from .runtime_legacy_contracts import legacy_runtime_result
                result = legacy_runtime_result(raw, operation)
            else:
                result = raw
        except (ValidationError, ValueError, TypeError, OSError):
            raise ManagementError("OPERATION_SOURCE_UNAVAILABLE", 503) from None
        if self._authorize(subject, capability, "operations:read") != grant:
            raise ManagementError("AUTHORIZATION_CONFLICT", 409)
        return result

    def read_platform_overview(self, subject: str, capability: str, parameters: dict) -> dict:
        from .platform_overview_contracts import OVERVIEW_SCOPE, PlatformOverviewQuery, PlatformOverviewResponse
        grant = self._authorize(subject, capability, OVERVIEW_SCOPE)
        try:
            query = PlatformOverviewQuery.model_validate(parameters)
        except ValidationError:
            raise ManagementError("INVALID_INPUT", 422) from None
        try:
            result = PlatformOverviewResponse.model_validate(self.native.read_platform_overview(query)).model_dump()
        except ManagementError:
            raise
        except (ValidationError, ValueError, TypeError, OSError):
            raise ManagementError("PLATFORM_OVERVIEW_UNAVAILABLE", 503) from None
        if self._authorize(subject, capability, OVERVIEW_SCOPE) != grant:
            raise ManagementError("AUTHORIZATION_CONFLICT", 409)
        return result

    def read_knowledge_catalog(self, subject, capability, parameters):
        from .knowledge_catalog_contracts import KnowledgeCatalogQuery, KnowledgeCatalogResponse
        grant = self._authorize(subject, capability, "knowledge:catalog:read")
        try:
            query = KnowledgeCatalogQuery.model_validate(parameters)
        except ValidationError:
            raise ManagementError("INVALID_INPUT", 422) from None
        try:
            result = KnowledgeCatalogResponse.model_validate(self.native.read_knowledge_catalog(query)).model_dump()
        except (ValidationError, ValueError, OSError, TypeError):
            raise ManagementError("KNOWLEDGE_DIRECTORY_UNAVAILABLE", 503) from None
        if self._authorize(subject, capability, "knowledge:catalog:read") != grant:
            raise ManagementError("AUTHORIZATION_CONFLICT", 409)
        return result

    def read_team_recovery(self, subject, capability, parameters):
        from .team_recovery_control import read
        grant = self._authorize(subject, capability, "operations:read")
        result = read(self.native, parameters)
        if self._authorize(subject, capability, "operations:read") != grant:
            raise ManagementError("AUTHORIZATION_CONFLICT", 409)
        return result

    def read_research(self, subject, capability, parameters):
        from .research_contracts import ResearchReadQuery, ResearchReadResponse
        from .research_control import read
        grant = self._authorize(subject, capability, "operations:read")
        try:
            query = ResearchReadQuery.model_validate(parameters)
        except ValidationError:
            raise ManagementError("INVALID_INPUT", 422) from None
        result = ResearchReadResponse.model_validate(read(self.native, query.model_dump())).model_dump()
        if self._authorize(subject, capability, "operations:read") != grant:
            raise ManagementError("AUTHORIZATION_CONFLICT", 409)
        return result

    def read_asset(self, subject, capability, operation, parameters):
        from .agent_configuration_contracts import AgentConfigurationQuery, AgentConfigurationResponse
        from .agent_configuration import AgentConfigurationControl
        from .configuration_discovery_contracts import (AgentPromptQuery, AgentPromptResponse,
            ToolPolicyInspectQuery, ToolPolicyInspectResponse)
        from .configuration_discovery import ConfigurationDiscovery
        from .asset_contracts import (TeamAssetQuery, TeamAssetResponse, ToolPolicyQuery, ToolPolicyResponse,
            KnowledgeACLQuery, KnowledgeACLResponse, DispatchAccessQuery, DispatchAccessResponse)
        from .asset_control import AssetControl
        from .team_lifecycle_contracts import TeamArchivePreviewResponse
        from .team_lifecycle_control import TeamLifecycleControl
        from .dispatch_access import DispatchAccessControl
        control = AssetControl(self.native)
        scope, query_type, response_type, reader = {
            "agent-config": ("agents:configuration:read", AgentConfigurationQuery, AgentConfigurationResponse,
                             AgentConfigurationControl(self.native).read_configuration),
            "agent-prompt": ("agents:configuration:read", AgentPromptQuery, AgentPromptResponse,
                             ConfigurationDiscovery(self.native).read_prompt),
            "tool-policy-inspect": ("agents:tool-policy:read", ToolPolicyInspectQuery, ToolPolicyInspectResponse,
                             ConfigurationDiscovery(self.native).inspect_policy),
            "team": ("teams:manage:read", TeamAssetQuery, TeamAssetResponse, control.read_team),
            "team-archive": ("teams:manage:read", TeamAssetQuery, TeamArchivePreviewResponse, TeamLifecycleControl(self.native).read_archive_preview),
            "tool-policy": ("agents:tool-policy:read", ToolPolicyQuery, ToolPolicyResponse, control.read_tool_policy),
            "knowledge-acl": ("knowledge:acl:read", KnowledgeACLQuery, KnowledgeACLResponse, control.read_knowledge_acl),
            "dispatch-access": ("agents:dispatch-access:read", DispatchAccessQuery, DispatchAccessResponse,
                                DispatchAccessControl(self.native).read),
        }[operation]
        grant = self._authorize(subject, capability, scope)
        try:
            query = query_type.model_validate(parameters)
        except ValidationError:
            raise ManagementError("INVALID_INPUT", 422) from None
        result = response_type.model_validate(reader(**query.model_dump())).model_dump()
        if self._authorize(subject, capability, scope) != grant:
            raise ManagementError("AUTHORIZATION_CONFLICT", 409)
        return result

    def read_flow(self, subject, capability, operation, parameters):
        from .flow_contracts import FlowListQuery, FlowListResponse, FlowReadQuery, FlowReadResponse
        from .flow_control import FlowControl
        grant = self._authorize(subject, capability, "teams:flows:read")
        query_type, response_type, reader = {
            "list": (FlowListQuery, FlowListResponse, FlowControl(self.native).list_flows),
            "get": (FlowReadQuery, FlowReadResponse, FlowControl(self.native).read_flow),
        }[operation]
        try:
            query = query_type.model_validate(parameters)
        except ValidationError:
            raise ManagementError("INVALID_INPUT", 422) from None
        result = response_type.model_validate(reader(query)).model_dump()
        if self._authorize(subject, capability, "teams:flows:read") != grant:
            raise ManagementError("AUTHORIZATION_CONFLICT", 409)
        return result

    def _directory_read(self, subject, capability, action, parameters):
        from .contracts import (DirectoryQuery, TeamReadQuery, RoomReadQuery, TeamListResponse,
            TeamReadResponse, RoomListResponse, RoomReadResponse)
        scope, query_model, response_model = {
            "team_list": ("teams:directory:read", DirectoryQuery, TeamListResponse),
            "team_get": ("teams:directory:read", TeamReadQuery, TeamReadResponse),
            "room_list": ("rooms:read", DirectoryQuery, RoomListResponse),
            "room_get": ("rooms:read", RoomReadQuery, RoomReadResponse),
        }[action]
        self._authorize(subject, capability, scope)
        try:
            query = query_model.model_validate(parameters)
        except ValidationError:
            raise ManagementError("INVALID_INPUT", 422) from None
        if action == "team_list":
            raw = self.native.read_teams(query)
        elif action == "team_get":
            raw = self.native.read_team(query.team_id, query)
        elif action == "room_list":
            raw = self.native.read_rooms(query)
        else:
            raw = self.native.read_room(query.room_id)
        try:
            return response_model.model_validate(raw).model_dump()
        except ValidationError:
            raise ManagementError("DIRECTORY_UNAVAILABLE", 503) from None

    def read_agents(self, subject, capability, **parameters):
        from .contracts import AgentDirectoryReadQuery, AgentDirectoryResponse
        grant = self._authorize(subject, capability, "agents:directory:read")
        try:
            query = AgentDirectoryReadQuery.model_validate(parameters)
        except ValidationError:
            raise ManagementError("INVALID_INPUT", 422) from None
        try:
            result = AgentDirectoryResponse.model_validate(self.native.read_agents(query)).model_dump(exclude_unset=True)
        except ValidationError:
            raise ManagementError("AGENT_DIRECTORY_UNAVAILABLE", 503) from None
        if self._authorize(subject, capability, "agents:directory:read") != grant:
            raise ManagementError("AUTHORIZATION_CONFLICT", 409)
        return result

    def read_teams(self, subject, capability, **parameters):
        return self._directory_read(subject, capability, "team_list", parameters)

    def read_team(self, subject, capability, team_id, **parameters):
        return self._directory_read(subject, capability, "team_get", {**parameters, "team_id": team_id})

    def read_team_knowledge(self, subject, capability, team_id, **parameters):
        from .contracts import TeamKnowledgeQuery, TeamKnowledgeResponse
        grant = self._authorize(subject, capability, "teams:directory:read")
        if "knowledge:catalog:read" not in grant.get("scopes", []):
            raise ManagementError("SCOPE_DENIED")
        try:
            query = TeamKnowledgeQuery.model_validate({**parameters, "team_id": team_id})
        except ValidationError:
            raise ManagementError("INVALID_INPUT", 422) from None
        try:
            return TeamKnowledgeResponse.model_validate(self.native.read_team_knowledge(query)).model_dump()
        except ValidationError:
            raise ManagementError("KNOWLEDGE_DIRECTORY_UNAVAILABLE", 503) from None

    def read_rooms(self, subject, capability, **parameters):
        return self._directory_read(subject, capability, "room_list", parameters)

    def read_room(self, subject, capability, room_id):
        return self._directory_read(subject, capability, "room_get", {"room_id": room_id})

    def read_session(self, subject: str, capability: str, session_id: str) -> dict:
        self._authorize(subject, capability, "sessions:read")
        try:
            query = SessionMetadataQuery.model_validate({"session_id": session_id})
        except ValidationError:
            raise ManagementError("INVALID_INPUT", 422) from None
        return self.native.read_session(query.session_id)

    def read_session_content_summary(self, subject: str, capability: str, parameters: dict) -> dict:
        from .session_content_contracts import SESSION_CONTENT_SCOPE, SessionContentSummaryQuery, SessionContentSummaryResponse
        grant = self._authorize(subject, capability, "sessions:read")
        self._authorize(subject, capability, SESSION_CONTENT_SCOPE)
        try:
            query = SessionContentSummaryQuery.model_validate(parameters)
        except ValidationError:
            raise ManagementError("INVALID_INPUT", 422) from None
        try:
            result = SessionContentSummaryResponse.model_validate(
                self.native.read_session_content_summary(query.session_id, query)
            ).model_dump(exclude_unset=True)
        except ManagementError:
            raise
        except (ValidationError, ValueError, TypeError, OSError, KeyError, RuntimeError):
            raise ManagementError("SESSION_CONTENT_UNAVAILABLE", 503) from None
        if self._authorize(subject, capability, "sessions:read") != grant:
            raise ManagementError("AUTHORIZATION_CONFLICT", 409)
        return result

    def read_cli_terminal(self, subject: str, capability: str, parameters: dict) -> dict:
        from .cli_terminal import read
        from .cli_terminal_contracts import CLI_READ_SCOPES, CliTerminalReadQuery, CliTerminalReadResponse

        visibility, content = CLI_READ_SCOPES
        grant = self._authorize(subject, capability, visibility)
        self._authorize(subject, capability, content)
        try:
            query = CliTerminalReadQuery.model_validate(parameters)
        except ValidationError:
            raise ManagementError("INVALID_INPUT", 422) from None
        key = self._request_key(subject, "cli_terminal_task", query.task_request_id) if query.task_request_id else ""
        result = CliTerminalReadResponse.model_validate(
            read(self.native, query, project_id=grant["binding"]["projectId"], request_key=key)
        ).model_dump()
        if self._authorize(subject, capability, content) != grant:
            raise ManagementError("AUTHORIZATION_CONFLICT", 409)
        return result

    def read_session_config(self, subject: str, capability: str, session_id: str) -> dict:
        from .contracts import SessionMetadataQuery
        self._authorize(subject, capability, "sessions:read")
        try:
            query = SessionMetadataQuery.model_validate({"session_id": session_id})
        except ValidationError:
            raise ManagementError("INVALID_INPUT", 422) from None
        return self.native.read_session_config(query.session_id)

    def read_session_config_comparison(self, subject: str, capability: str, session_id: str) -> dict:
        from .contracts import SessionMetadataQuery
        self._authorize(subject, capability, "sessions:read")
        try:
            query = SessionMetadataQuery.model_validate({"session_id": session_id})
        except ValidationError:
            raise ManagementError("INVALID_INPUT", 422) from None
        return self.native.read_session_config_comparison(query.session_id)

    def read_session_parameters(self, subject: str, capability: str, session_id: str) -> dict:
        from .contracts import SessionParametersResponse
        self._authorize(subject, capability, "sessions:read")
        self._authorize(subject, capability, "sessions:parameters:read")
        try:
            query = SessionMetadataQuery.model_validate({"session_id": session_id})
        except ValidationError:
            raise ManagementError("INVALID_INPUT", 422) from None
        try:
            return SessionParametersResponse.model_validate(self.native.read_session_parameters(query.session_id)).model_dump()
        except ValidationError:
            raise ManagementError("SESSION_PARAMETERS_UNAVAILABLE", 503) from None

    def documentation_catalog(self, subject: str, capability: str, *, query="", tag="", offset=0, limit=20) -> dict:
        from .documentation import api_catalog
        self._authorize(subject, capability, "platform:describe")
        try:
            parameters = DocumentationCatalogQuery.model_validate({"query": query, "tag": tag, "offset": offset, "limit": limit})
        except ValidationError:
            raise ManagementError("INVALID_INPUT", 422) from None
        self.native._owners()  # The documented registry belongs to this canonical backend binding.
        return api_catalog(**parameters.model_dump())

    def documentation_describe(self, subject: str, capability: str, operation_id: str) -> dict:
        from .documentation import api_describe
        self._authorize(subject, capability, "platform:describe")
        try:
            parameters = DocumentationDescribeQuery.model_validate({"operation_id": operation_id})
        except ValidationError:
            raise ManagementError("INVALID_INPUT", 422) from None
        self.native._owners()
        return api_describe(parameters.operation_id)

    def _request_key(self, subject: str, action: str, request_id: str) -> str:
        if action not in ACTION_MODELS or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", request_id):
            raise ManagementError("INVALID_INPUT", 422)
        return digest([subject, action, request_id])

    @staticmethod
    def _verify_request_identity(record, *, binding, action, request_id, subject, key):
        if (record.get("binding") != binding or record.get("action") != action
                or record.get("requestId") != request_id or not isinstance(record.get("parameters"), dict)
                or not isinstance(record.get("marker"), dict) or record["marker"].get("subjectId") != subject
                or record["marker"].get("requestKey") != key
                or record["marker"].get("requestFingerprint") != digest(record["parameters"])):
            raise ManagementError("TARGET_BINDING_CHANGED", 409)

    def _receipt(self, record: dict, *, reused: bool) -> dict:
        if record.get("receipt"):
            return {**record["receipt"], "reused": reused}
        receipt = {"status": "unknown", "action": record["action"], "requestId": record["requestId"],
                   "verified": False, "reused": reused, "code": "OPERATION_UNCONFIRMED"}
        if record["action"] == "agent_purge_batch":
            # Unknown batches still report every durably recorded item outcome.
            try:
                from .contracts import AgentPurgeBatchResult
                receipt["purgeBatch"] = AgentPurgeBatchResult.model_validate(record.get("nativeResult")).model_dump()
            except Exception:  # noqa: BLE001 -- an unreadable partial batch stays a bare unknown
                pass
        return receipt

    def _verify(self, record: dict, agent: dict | None) -> bool:
        if not isinstance(agent, dict) or not agent.get("agentId") or agent.get("status") != "active":
            return False
        if agent.get("roleKey") == "personal_assistant" or (agent.get("metadata") or {}).get("personalAssistantProfile"):
            return False
        parameters = record["parameters"]
        metadata = agent.get("metadata") or {}
        if record["action"] == "agent_create":
            from .contracts import agent_create_tool_policy
            low_policy = agent_create_tool_policy(parameters.get("capability_preset"))
            if parameters.get("capability_preset") is None:
                low_policy.pop("maxCallsPerTurn")  # Historical receipts did not check the budget.
            delegation = {"allowSubagents": False, "allowWakeMessages": False}
            registry_matches = (metadata.get("externalManagementCreation") == record["marker"] and bool(agent.get("directSessionId"))
                and agent.get("displayName") == parameters["display_name"] and agent.get("roleKey") == "assistant_worker"
                and agent.get("permissionPreset") == "request_approval"
                and _subset({"dialogue": {"modelId": parameters["model_id"]}}, agent.get("llmBindings"))
                and _subset({"mission": parameters["mission"]}, agent.get("taskProfile"))
                and _subset(low_policy, agent.get("toolPolicy"))
                and _subset(delegation, metadata.get("delegationPolicy")))
            if not registry_matches:
                return False
            compiled = self.native.compiled(agent["agentId"], agent["directSessionId"])
            return _subset({"displayName": parameters["display_name"], "permissionPreset": "request_approval",
                "llmBindings": {"dialogue": {"modelId": parameters["model_id"]}}, "taskProfile": {"mission": parameters["mission"]},
                "toolPolicy": low_policy, "delegationPolicy": delegation}, compiled)
        if agent.get("agentId") != parameters["agent_id"] or metadata.get("externalManagementMutation") != record["marker"]:
            return False
        if record["action"] == "agent_update":
            return (int(agent.get("configRevision") or 0) > parameters["expected_config_revision"]
                    and _subset(parameters["updates"], agent)
                    and _subset(parameters["updates"], self.native.current_compiled(agent["agentId"])))
        if parameters["reset_to_default"]:
            return bool(agent.get("avatarImagePath")) and metadata.get("avatarImageSource") == "default"
        return agent.get("avatarImagePath") == parameters["avatar_image_path"]

    def _confirm(self, record: dict) -> bool:
        if record["action"] in PLATFORM_ACTIONS:
            try:
                if not record.get("nativeResult"):
                    from .platform_actions import reconcile
                    proof = reconcile(self.native, record["action"], record["parameters"], record["marker"])
                    if proof["state"] == "confirmed":
                        record["nativeResult"] = proof["result"]
                result = native_result(record["action"], record.get("nativeResult"))
                verify_target(record["action"], result, record["parameters"], record["marker"])
                record["receipt"] = {"status": "completed", "action": record["action"], "requestId": record["requestId"],
                    "verified": True, RESULT_FIELDS[record["action"]]: result}
                return True
            except (ValidationError, ValueError, TypeError, KeyError, StopIteration):
                return False
        if record["action"] == "agent_purge":
            try:
                from .contracts import AgentPurgeResult
                # Absence alone cannot recover a lost native acknowledgement.
                # Only this request's persisted successful result can be verified.
                result = AgentPurgeResult.model_validate(record.get("nativeResult"))
                agent_id = record["parameters"]["agent_id"]
                if result.agentId != agent_id or self.native.read_archive_state(agent_id) is not None:
                    return False
                record["receipt"] = {"status": "completed", "action": "agent_purge", "requestId": record["requestId"],
                    "verified": True, "purge": result.model_dump()}
                return True
            except Exception:  # noqa: BLE001 -- recovery never replays deletion or invents native proof
                return False
        if record["action"] == "agent_purge_batch":
            try:
                from .contracts import AgentPurgeBatchResult
                batch = AgentPurgeBatchResult.model_validate(record.get("nativeResult"))
                if len(batch.results) != len(record["parameters"]["purges"]):
                    return False  # An interrupted batch never claims completion.
                for item in batch.results:
                    if item.outcome == "unknown" or item.outcome == "purged" and self.native.read_archive_state(item.agentId) is not None:
                        return False
                record["receipt"] = {"status": "completed", "action": "agent_purge_batch", "requestId": record["requestId"],
                    "verified": True, "purgeBatch": batch.model_dump()}
                return True
            except Exception:  # noqa: BLE001 -- recovery never replays deletion or invents native proof
                return False
        if record["action"] == "agent_archive":
            try:
                from .contracts import AgentView
                agent = self.native.read_archive_state(record["parameters"]["agent_id"])
                if (not isinstance(agent, dict) or agent.get("agentId") != record["parameters"]["agent_id"]
                    or agent.get("status") != "archived" or type(agent.get("configRevision")) is not int
                    or agent["configRevision"] < record["parameters"]["expected_config_revision"]):
                    return False
                view = AgentView.model_validate(_agent_view(agent)).model_dump()
                record["receipt"] = {"status": "completed", "action": record["action"], "requestId": record["requestId"],
                    "verified": True, "agent": view}
                return True
            except Exception:  # noqa: BLE001 -- unknown intent permits readback only
                return False
        if record["action"] == "session_pin":
            # A completed receipt freezes this first canonical observation;
            # current state remains available through session_get.
            try:
                from .contracts import SessionReadResponse
                session = SessionReadResponse.model_validate(self.native.read_session(record["sessionId"])).session
                if session.id != record["sessionId"] or session.pinned is not record["parameters"]["pinned"]:
                    return False
                record["receipt"] = {"status": "completed", "action": record["action"], "requestId": record["requestId"],
                    "verified": True, "session": session.model_dump()}
                return True
            except Exception:  # noqa: BLE001 -- unavailable metadata never authorizes a repeat write
                return False
        if record["action"] == "session_message":
            try:
                from .contracts import SessionMessageReceipt
                proof = self.native.confirm_session_message(record["parameters"], record["marker"])
                if proof is None:
                    return False
                message = SessionMessageReceipt.model_validate(proof)
                if (message.sessionId != record["parameters"]["session_id"]
                        or message.agentId != record["parameters"]["agent_id"]
                        or message.targetProjectId != record["binding"]["projectId"]
                        or message.messageId != "pa-session-" + record["marker"]["requestKey"]):
                    return False
                record["receipt"] = {"status": "completed", "action": "session_message", "requestId": record["requestId"],
                                     "verified": True, "sessionMessage": message.model_dump()}
                return True
            except Exception:  # noqa: BLE001 -- preserve the original request if evidence is unavailable
                return False
        if record["action"] == "session_create":
            try:
                from .contracts import SessionView
                session = SessionView.model_validate(self.native.confirm_session_creation(record["parameters"], record["marker"]))
                record["receipt"] = {"status": "completed", "action": "session_create", "requestId": record["requestId"],
                                     "verified": True, "session": session.model_dump()}
                return True
            except Exception:  # noqa: BLE001 -- only canonical readback can confirm this admission
                return False
        try:
            if record["action"] == "agent_create":
                candidates = self.native.find_created(record["marker"]["requestKey"])
                if len(candidates) != 1:
                    return False
                agent = candidates[0]
                if record.get("agentId") and agent.get("agentId") != record["agentId"]:
                    return False
            else:
                agent = self.native.read(record["parameters"]["agent_id"])
            if not self._verify(record, agent):
                return False
            record["receipt"] = {"status": "completed", "action": record["action"], "requestId": record["requestId"],
                                 "verified": True, "agent": _agent_view(agent)}
            return True
        except Exception:  # noqa: BLE001 -- unavailable recovery reads cannot authorize a repeat write
            return False  # An unavailable native read never authorizes another write.

    def invoke(self, subject: str, capability: str, action: str, payload: dict, *, launcher_authority: str = "",
               initial_session_create: bool = False) -> dict:
        if action not in ACTION_MODELS:
            raise ManagementError("UNKNOWN_ACTION", 404)
        session_creation = action == "session_create"
        if initial_session_create and action != "authorization_upgrade":
            raise ManagementError("INVALID_INPUT", 422)
        session_message = action == "session_message"
        if session_message:
            from .session_message import SessionMessageDeferred
        launcher_bound_write = session_creation or session_message
        if launcher_bound_write or initial_session_create:
            from core.infrastructure.launcher_assistant_authority import verify_launcher_authority
            if not verify_launcher_authority(launcher_authority):
                raise ManagementError("LAUNCHER_AUTHORITY_REQUIRED")
        try:
            envelope = Envelope.model_validate(payload)
        except ValidationError:
            raise ManagementError("INVALID_INPUT", 422) from None
        if action in {"authorization_reduce", "authorization_revoke"}:
            try:
                parameters = ACTION_MODELS[action].model_validate(envelope.parameters).model_dump()
            except ValidationError:
                raise ManagementError("INVALID_INPUT", 422) from None
            return self._authorization_reductions().invoke(subject, capability, action, envelope.request_id,
                expected_binding=envelope.expected_binding.model_dump(), **parameters)
        grant = self._authorize(subject, capability, ACTION_SCOPES[action], envelope.expected_binding.model_dump())
        try:
            from .contracts import validate_management_parameter_size
            validate_management_parameter_size(envelope.parameters)
            parameters = ACTION_MODELS[action].model_validate(envelope.parameters).model_dump(
                exclude_unset=action in {"agent_update", "team_update", "agent_tool_policy_update"})
            if action == "agent_create" and parameters.get("capability_preset") is None:
                parameters.pop("capability_preset", None)  # Preserve historical intent fingerprints.
            if action == "team_run" and parameters.get("blueprint") is None:
                parameters.pop("blueprint", None)  # Preserve historical template receipts.
        except (ValidationError, ValueError):
            raise ManagementError("INVALID_INPUT", 422) from None
        if action == "agent_create" and parameters.get("capability_preset") is not None:
            self._authorize(subject, capability, "agents:create:files", envelope.expected_binding.model_dump())
        if action == "team_run" and parameters.get("blueprint") is not None:
            self._authorize(subject, capability, "teams:run:blueprint", envelope.expected_binding.model_dump())
        if action == "team_archive":
            self._authorize(subject, capability, "agents:archive", envelope.expected_binding.model_dump())
        key = self._request_key(subject, action, envelope.request_id)
        if action == "authorization_upgrade":
            return self._authorization_upgrades().invoke(subject, capability, envelope.request_id,
                expected_binding=envelope.expected_binding.model_dump(), initial_session_create=initial_session_create,
                launcher_authority=launcher_authority, **parameters)
        if action == "team_run":
            return self._team_intents(grant).run(envelope.request_id, parameters)
        retained_parameters = parameters
        if session_message:
            parameters["target_project_id"] = grant["binding"]["projectId"]
            # The target's Session Journal owns the body. Keep only its digest in the management intent.
            retained_parameters = {key: value for key, value in parameters.items() if key != "text"}
            retained_parameters["textDigest"] = digest(parameters["text"])
        if action == "cli_terminal_task":
            # Recovery uses the target and digest. The native task owns the body.
            retained_parameters = {key: value for key, value in parameters.items() if key != "task"}
            retained_parameters["taskDigest"] = digest(parameters["task"])
        fingerprint = digest(retained_parameters)
        path = self.store.path("requests", key)
        subject_lock = self.store.lock("subjects", subject) if launcher_bound_write else nullcontext()
        with self.store.lock("requests", key), subject_lock:
            if launcher_bound_write:
                grant = self._authorize(subject, capability, ACTION_SCOPES[action], envelope.expected_binding.model_dump())
                if not verify_launcher_authority(launcher_authority):
                    raise ManagementError("LAUNCHER_AUTHORITY_REQUIRED")
                if session_message:
                    self._authorize(subject, capability, "sessions:read", envelope.expected_binding.model_dump())
            record = self.store.read(path)
            if record is not None:
                if record.get("fingerprint") != fingerprint or record.get("binding") != grant["binding"]:
                    raise ManagementError("IDEMPOTENCY_CONFLICT", 409)
                if launcher_bound_write:
                    self._verify_request_identity(record, binding=grant["binding"], action=action,
                                                  request_id=envelope.request_id, subject=subject, key=key)
                deferred = (session_message and record.get("nativePreDispatchDeferred") is True
                            and record.get("failure") == {"code": "SESSION_WAITING_FOR_PERSON", "status_code": 409}
                            and not record.get("receipt"))
                if not deferred:
                    if record.get("failure"):
                        raise ManagementError(record["failure"]["code"], record["failure"]["status_code"])
                    if not record.get("receipt") and self._confirm(record):
                        self.store.write(path, record)
                    return self._receipt(record, reused=True)
                marker = record["marker"]
                record.pop("failure")
                record.pop("nativePreDispatchDeferred")
            else:
                marker = {"subjectType": "operator", "subjectId": subject, "requestKey": key, "requestFingerprint": fingerprint}
                record = {"action": action, "requestId": envelope.request_id, "fingerprint": fingerprint,
                          "binding": grant["binding"], "parameters": retained_parameters, "marker": marker}
            if action == "session_pin":
                record["sessionId"] = parameters["session_id"]
            self.store.write(path, record)  # Admission is durable before any native side effect.
            try:
                if action == "session_pin":
                    self.native.pin_session(parameters)
                elif session_creation:
                    self.native.create_session(parameters, marker)
                elif session_message:
                    self.native.send_session_message(parameters, marker)
                elif action == "agent_purge":
                    from .contracts import AgentPurgeResult
                    result = AgentPurgeResult.model_validate(self.native.purge(parameters, marker))
                    if result.agentId != parameters["agent_id"]:
                        raise ValueError("Mismatched native purge acknowledgement")
                    record["nativeResult"] = result.model_dump()
                elif action == "agent_purge_batch":
                    from .agent_purge_batch import prevalidate, purge_item
                    rejections = prevalidate(self.native, parameters)
                    if rejections:
                        # All-or-nothing admission: one rejected target blocks
                        # every deletion in this batch, and each item keeps its
                        # own recorded reason for the operator.
                        record["nativeResult"] = {"results": [
                            {"agentId": item["agent_id"], "outcome": "rejected",
                             "code": rejections.get(item["agent_id"], "BATCH_REJECTED")}
                            for item in parameters["purges"]]}
                    else:
                        record["nativeResult"] = {"results": []}
                        for item in parameters["purges"]:
                            record["nativeResult"]["results"].append(purge_item(self.native, item, marker))
                            # Per-item progress is durable before the next
                            # deletion; replay never re-executes a recorded item.
                            self.store.write(path, record)
                elif action in PLATFORM_ACTIONS:
                    if action == "cli_terminal_task":
                        record["nativeResult"] = execute_platform_action(
                            self.native, action, retained_parameters, marker, cli_task=parameters["task"]
                        )
                    else:
                        record["nativeResult"] = execute_platform_action(self.native, action, parameters, marker)
                else:
                    agent = getattr(self.native, {"agent_create": "create", "agent_update": "update", "agent_avatar": "avatar", "agent_archive": "archive"}[action])(parameters, marker)
            except ManagementError as exc:
                if (action in {"agent_purge", "agent_purge_batch", *PLATFORM_ACTIONS} and exc.code == "OPERATION_UNCONFIRMED"
                    or action in {"flow_save", "flow_start"} and exc.code in {"FLOW_SAVE_UNCONFIRMED", "FLOW_START_UNCONFIRMED"}):
                    return self._receipt(record, reused=False)
                record["failure"] = {"code": exc.code, "status_code": exc.status_code}
                if session_message and isinstance(exc, SessionMessageDeferred):
                    record["nativePreDispatchDeferred"] = True
                self.store.write(path, record)
                raise
            except Exception:  # noqa: BLE001 -- lost native acknowledgement remains an unknown durable intent
                return self._receipt(record, reused=False)
            if action not in {"session_pin", "session_create", "session_message", "agent_purge", "agent_purge_batch", *PLATFORM_ACTIONS}:
                record["agentId"] = agent.get("agentId", "")
            self.store.write(path, record)
            self._confirm(record)
            self.store.write(path, record)
            return self._receipt(record, reused=False)

    def receipt(self, subject: str, capability: str, action: str, request_id: str) -> dict:
        if action not in ACTION_MODELS:
            raise ManagementError("UNKNOWN_ACTION", 404)
        if action == "authorization_upgrade":
            return self._authorization_upgrades().receipt(subject, capability, request_id)
        if action in {"authorization_reduce", "authorization_revoke"}:
            return self._authorization_reductions().receipt(subject, capability, action, request_id)
        if action == "team_run":
            return self.team_receipt(subject, capability, request_id)
        grant = self._authorize(subject, capability, ACTION_SCOPES[action])
        if action == "session_message":
            self._authorize(subject, capability, "sessions:read")
        key = self._request_key(subject, action, request_id)
        path = self.store.path("requests", key)

        def read_record():
            record = self.store.read(path)
            if record is None:
                raise ManagementError("REQUEST_UNAVAILABLE", 404)
            if action in {"session_create", "session_message"}:
                self._verify_request_identity(record, binding=grant["binding"], action=action,
                                              request_id=request_id, subject=subject, key=key)
            if action == "agent_create" and (record.get("parameters") or {}).get("capability_preset") is not None:
                self._authorize(subject, capability, "agents:create:files")
            if record.get("failure"):
                raise ManagementError(record["failure"]["code"], record["failure"]["status_code"])
            return record

        try:
            with self.store.lock("requests", key, timeout=0):
                record = read_record()
                if not record.get("receipt") and self._confirm(record):
                    self.store.write(path, record)
                return self._receipt(record, reused=True)
        except TimeoutError:
            # Native writes retain the admission lock until their final ACK is
            # durable. Store.write uses strict atomic replacement, so readers
            # can return the last complete snapshot without waiting for that
            # writer or entering its busy native owner. Recovery still uses
            # the same lock once execution has ended; no write is replayed.
            return self._receipt(read_record(), reused=True)

    def team_receipt(self, subject: str, capability: str, request_id: str) -> dict:
        grant = self._authorize(subject, capability, "teams:read")
        self._request_key(subject, "team_run", request_id)
        return self._team_intents(grant).receipt(request_id)

    def reconcile_request(self, subject, capability, action, request_id):
        from .reconciliation_contracts import ReconciliationQuery, ReconciliationResponse, PUBLIC_REFERENCE_FIELDS
        from .platform_actions import reconcile
        try:
            query = ReconciliationQuery(action=action, request_id=request_id)
        except ValidationError:
            raise ManagementError("INVALID_INPUT", 422) from None
        if action not in ACTION_MODELS or action in {"team_run", "authorization_upgrade", "authorization_reduce", "authorization_revoke"}:
            raise ManagementError("RECONCILIATION_UNAVAILABLE", 409)
        grant = self._authorize(subject, capability, ACTION_SCOPES[action])
        key = self._request_key(subject, query.action, query.request_id)
        path = self.store.path("requests", key)
        with self.store.lock("requests", key):
            record = self.store.read(path)
            if record is None:
                raise ManagementError("REQUEST_UNAVAILABLE", 404)
            self._verify_request_identity(record, binding=grant["binding"], action=action,
                                          request_id=request_id, subject=subject, key=key)
            if record.get("failure"):
                raise ManagementError(record["failure"]["code"], record["failure"]["status_code"])
            if action == "agent_create" and record.get("parameters", {}).get("capability_preset"):
                self._authorize(subject, capability, "agents:create:files")
            proof = (reconcile(self.native, action, record["parameters"], record["marker"]) if action in PLATFORM_ACTIONS else
                {"state": "requires_review", "evidence": "none", "code": "NATIVE_OUTCOME_REQUIRES_REVIEW"})
            if not record.get("receipt") and self._confirm(record):
                self.store.write(path, record)
            if (record.get("receipt") or {}).get("status") == "completed" and proof["state"] != "confirmed":
                proof = {"state": "confirmed", "evidence": "management_receipt", "code": "MANAGEMENT_RECEIPT_CONFIRMED"}
            result = ReconciliationResponse(action=action, requestId=request_id, state=proof["state"], evidence=proof["evidence"],
                code=proof["code"], verified=proof["state"] == "confirmed", requiresReview=proof["state"] != "confirmed",
                target={k: str(v) for k, v in record["parameters"].items() if k in PUBLIC_REFERENCE_FIELDS and v}, untrustedContent=True).model_dump()
        if self._authorize(subject, capability, ACTION_SCOPES[action]) != grant:
            raise ManagementError("AUTHORIZATION_CONFLICT", 409)
        return result

    def flow_result(self, subject: str, capability: str, request_id: str, parameters: dict) -> dict:
        from .contracts import FlowResultQuery, FlowResultResponse
        from .flow_result import read_flow_result

        grant = self._authorize(subject, capability, "teams:results:read")
        self._request_key(subject, "flow_start", request_id)
        try:
            query = FlowResultQuery.model_validate(parameters)
        except ValidationError:
            raise ManagementError("INVALID_INPUT", 422) from None
        result = read_flow_result(self.native, self.store, grant, request_id, query)
        if self._authorize(subject, capability, "teams:results:read") != grant:
            raise ManagementError("AUTHORIZATION_CONFLICT", 409)
        return FlowResultResponse.model_validate(result).model_dump()

    def team_result(self, subject: str, capability: str, request_id: str) -> dict:
        from .contracts import TeamResultResponse
        from .team_result import read_team_result

        grant = self._authorize(subject, capability, "teams:results:read")
        self._request_key(subject, "team_run", request_id)
        result = read_team_result(self._team_intents(grant), request_id, self.native.project_root)
        if self._authorize(subject, capability, "teams:results:read") != grant:
            raise ManagementError("AUTHORIZATION_CONFLICT", 409)
        return TeamResultResponse.model_validate(result).model_dump()


def build_default_service(project_root: Path, *, storage_resolver=None) -> ManagementService:
    """Use native routing by default; isolated readers may pin a target route.

    The internal resolver supplies both runtime and data authority. It is not
    an RPC parameter and does not skip any grant or migration-proof checks.
    """
    from vibelution_storage import (
        instance_id_for_project,
        load_project_identity,
        resolve_project_data_home,
        resolve_project_storage_paths,
        storage_migration_complete,
    )

    from .native import NativeAgentGateway
    from .storage import management_home, migrated_management_subject_exists
    root = Path(project_root).resolve()

    def storage():
        return storage_resolver(root) if storage_resolver is not None else None

    store = management_home(root, active_paths=storage())

    def identity():
        paths = storage()
        if management_home(root, active_paths=paths) != store:
            raise ManagementError("TARGET_BINDING_CHANGED", 409)
        binding = {"projectId": load_project_identity(root).project_id, "instanceId": instance_id_for_project(root)}
        source = str(root).casefold()
        data = str(paths.data if paths is not None else resolve_project_data_home(root)).casefold()
        store_runtime = store.parent
        signature = digest([source, data, str(store_runtime).casefold(), binding])
        # Preserve the authority on server-owned legacy records and their
        # receipts. A different project root or data directory still fails.
        canonical = resolve_project_storage_paths(root)
        legacy_signature = digest([source, data, str(root / ".runtime").casefold(), binding])

        def migrated_authority(authority, subject):
            return (authority == legacy_signature and store_runtime == canonical.runtime
                    and storage_migration_complete(canonical)
                    and migrated_management_subject_exists(canonical, Store(store).path("subjects", subject)))

        return TargetIdentity(binding, signature, migrated_authority)

    identity()  # A missing canonical project identity cannot mint a grant.
    return ManagementService(store, identity=identity, native=NativeAgentGateway(root))
