"""Native Team blueprint materialization with durable, per-stage proof."""
from __future__ import annotations

from hashlib import sha256

from .state_snapshot import ExistingStateSnapshot
from .store import digest
from .team_blueprint_contracts import TeamBlueprint, member_configuration


_SOURCE = "external_team_blueprint"


def _error(code="OPERATION_UNCONFIRMED", status=503):
    from .service import ManagementError
    return ManagementError(code, status)


def _members(parameters):
    try:
        name = parameters["name"].strip()
        if not name or len(name.splitlines()) != 1:
            raise ValueError("Expected single-line Team name")
        return TeamBlueprint.model_validate(parameters["blueprint"]).model_dump()["members"]
    except (AttributeError, KeyError, ValueError):
        raise _error("INVALID_INPUT", 422) from None


def _read_rows(snapshot, path, field):
    # A never-initialized optional authority is empty. Once observed present,
    # a missing or malformed read remains unavailable.
    try:
        path.lstat()
    except FileNotFoundError:
        return []
    rows = snapshot.read_json(path, strict=True).get(field)
    if not isinstance(rows, list) or len(rows) > 100_000 or any(not isinstance(row, dict) for row in rows):
        raise _error()
    return rows


def _stage(progress, key, *, identity, fingerprint=None):
    if key not in progress:
        return None
    record = progress[key]
    if record == {"status": "creating"}:
        return record
    fields = {"status", identity}
    if fingerprint:
        fields.add(fingerprint)
    if (isinstance(record, dict) and set(record) == fields and record["status"] == "verified"
            and all(isinstance(record[field], str) and record[field] for field in fields - {"status"})):
        return record
    raise _error()


def _related_marker(value, marker):
    return isinstance(value, dict) and any(value.get(key) == marker[key] for key in ("teamSource", "requestKey"))


def _member_roster(members, agents):
    return [
        # The native token normalizer strips trailing underscores. A suffix
        # keeps distinct blueprint keys such as "review" and "review_" unique.
        {"memberId": f"blueprint-{member['member_key']}-member", "agentId": agent["agentId"],
         "role": member["role"], "purpose": member["mission"]}
        for member, agent in zip(members, agents, strict=True)
    ]


class BlueprintGateway:
    def __init__(self, team_gateway):
        self.native = team_gateway

    def validate(self, parameters):
        from config.public_config import list_llm_model_options
        from core.web.services import tool_policy_configuration_service, tool_registry_service

        members = _members(parameters)
        self.native._owners()
        directory = self.native.agents._owners()
        if self.native.agents._control_store() is None:
            raise _error()
        snapshot = ExistingStateSnapshot(self.native.project_root, directory, pin_workspace=True)
        available_models = {row["model_id"] for row in list_llm_model_options(snapshot.config)}
        providers = snapshot.config.get("llm", {}).get("providers") or {}
        for model_id in dict.fromkeys(member["model_id"] for member in members):
            provider = providers.get(model_id.split("/", 1)[0], {})
            if provider.get("enabled", True) is False or model_id not in available_models:
                raise _error("MODEL_UNAVAILABLE", 422)
        tools = tool_registry_service.get_existing_tool_registry(snapshot)["tools"]
        available = {row["name"] for row in tools if tool_policy_configuration_service._tool_available(row)}
        required = {name for member in members for name in member_configuration(member)["tool_policy"]["allowedTools"]}
        snapshot.verify_workspace()
        if required - available:
            raise _error("INVALID_INPUT", 422)

    def _verify_agent(self, agent, member, directory, marker):
        from core.web.services.agent_config_authority import canonical_agent_config_payload
        from core.web.services.session import conversation_index

        agent_id = agent["agentId"]
        session_id = agent.get("directSessionId")
        config = canonical_agent_config_payload(agent)
        requested = member_configuration(member)
        workspace = directory._agent_workspace_relative_path(agent_id)
        policy_id, memory_id = f"tool-{agent_id}", f"memory-{agent_id}"
        expected = {
            "displayName": requested["display_name"],
            "llmBindings": directory.normalize_agent_llm_bindings(requested["llm_bindings"]),
            "reasoningEffortBySlot": {},
            "modelParametersByRef": {},
            "promptTemplateId": requested["prompt_template_id"],
            "toolPolicyId": policy_id,
            "toolPolicy": directory.normalize_tool_policy(requested["tool_policy"], policy_id),
            "memoryPolicyId": memory_id,
            "memoryPolicy": directory.normalize_memory_policy({}, memory_id, workspace),
            "contextCompressionPolicy": directory.materialize_agent_context_compression_policy(
                None, creation_default=directory.DEFAULT_AGENT_CONTEXT_COMPRESSION_CREATION_POLICY),
            "delegationPolicy": directory.normalize_delegation_policy(requested["delegation_policy"]),
            "supervisionPolicy": directory.normalize_supervision_policy({}),
            "personaProfile": {},
            "taskProfile": directory.normalize_task_profile(requested["task_profile"]),
            "permissionPreset": requested["permission_preset"],
            "status": "active",
        }
        if (not isinstance(session_id, str) or not session_id or config != expected
                or agent.get("kind") != directory.DEFAULT_AGENT_KIND
                or agent.get("workspacePath") != workspace or agent.get("createdBy") != _SOURCE
                or agent.get("primaryMode") != requested["primary_mode"] or agent.get("roleKey") != requested["role_key"]):
            raise _error()
        store = self.native.agents._control_store()
        session = store.repository.get_session(session_id) if store is not None else None
        compiled = self.native.agents.compiled(agent_id, session_id)
        effective = {**config, "toolPolicy": directory._effective_agent_tool_policy(config["toolPolicy"], config["delegationPolicy"])}
        session_key = digest({**marker, "memberKey": member["member_key"]})
        receipt_path = conversation_index._session_create_idempotency_path(
            self.native.project_root, sha256(session_key.encode("utf-8")).hexdigest())
        receipt = conversation_index._read_session_create_idempotency_record(receipt_path)
        expected_receipt = {
            "sessionId": session_id, "agentId": agent_id, "state": "committed",
            "requestDigest": conversation_index._session_create_request_digest(agent_id=agent_id, title=""),
        }
        if not session or compiled != effective or receipt != expected_receipt:
            raise _error()
        return digest(compiled)

    def _verify_team(self, parameters, members, actors, team, rooms, snapshot, owner):
        from core.chat.chat_task_types import trim_lines

        team_id = team["teamId"]
        if (not isinstance(team_id, str) or owner._safe_token(team_id, default="", max_length=96) != team_id
                or team.get("name") != parameters["name"].strip() or team.get("status") != owner.DEFAULT_TEAM_STATUS
                or team.get("teamKind") != "custom" or team.get("teamTemplateId")
                or team.get("purpose") != trim_lines(parameters["goal"], max_lines=4).strip()):
            raise _error()
        actor_map = {actor["agentId"]: actor for actor in actors}
        roster = owner._normalize_members(_member_roster(members, actors), require_active=True, agents_by_id=actor_map)
        if team.get("members") != roster:
            raise _error()
        linked_id = team.get("linkedChatRoomId")
        if len(rooms) != 1 or not linked_id or rooms[0].get("roomId") != linked_id:
            raise _error()
        room = rooms[0]
        config = room.get("config") or {}
        if (config.get("source") != "team" or config.get("teamId") != team_id
                or config.get("teamSource") != team["teamSource"] or room.get("mode") != "round_robin"
                or room.get("purpose") != "discussion" or room.get("status") == "archived"):
            raise _error()
        participants = {(row.get("agentId"), row.get("sessionId") or row.get("directSessionId"))
                        for row in room.get("participants") or []}
        expected_participants = {(actor["agentId"], actor["directSessionId"]) for actor in actors}
        if (participants != expected_participants or len(room["participants"]) != len(expected_participants)
                or owner._team_chat_room_participant_contexts_need_sync(
                    team, room, agent_refs=owner._agent_reference_maps_from_agents(actors))):
            raise _error()
        canvas = snapshot.read_json(snapshot.path("teams", team_id, "canvas.json"), strict=True)
        nodes = owner._default_nodes_for_members(roster)
        actual_nodes = canvas.get("nodes")
        node_fields = ("id", "type", "agentId", "agentCode", "agentName", "role", "purpose")
        if (canvas.get("teamId") != team_id or canvas.get("canvasKind") != owner.CANVAS_KIND
                or canvas.get("schemaVersion") != owner.SCHEMA_VERSION
                or not isinstance(actual_nodes, list) or len(actual_nodes) != len(nodes)
                or any(not isinstance(actual, dict) or actual.get("status") not in {"active", "bound"}
                       or any(actual.get(field) != expected[field] for field in node_fields)
                       for actual, expected in zip(actual_nodes, nodes, strict=True))
                or canvas.get("edges") != owner._default_edges_for_team(team, nodes)):
            raise _error()

    def _inspect(self, parameters, marker, progress, members):
        """Return current stage proofs without reconciling, creating, or saving."""
        if (not isinstance(marker.get("requestKey"), str) or not marker["requestKey"]
                or not isinstance(marker.get("teamSource"), str) or not marker["teamSource"]
                or marker.get("requestFingerprint") != digest(parameters)):
            raise _error()
        recipe_hash = digest([marker, parameters, [member_configuration(member) for member in members]])
        if (progress and (progress.get("recipeHash") != recipe_hash or not isinstance(progress.get("members"), dict))
                or set(progress) - {"recipeHash", "members", "team"}):
            raise _error()
        member_stages = progress.get("members", {})
        member_keys = {member["member_key"] for member in members}
        if set(member_stages) - member_keys:
            raise _error()
        _, _, teams, rooms = self.native._owners()
        directory = self.native.agents._owners()
        if self.native.agents._control_store() is None:
            raise _error()
        snapshot = ExistingStateSnapshot(self.native.project_root, directory, pin_workspace=True)
        with directory._STATE_LOCK:
            rows = _read_rows(snapshot, snapshot.path("agents", "agents.json"), "agents")
            agents_by_key = {}
            for row in rows:
                metadata = row.get("metadata") or {}
                found = metadata.get("teamBlueprintInstantiation")
                if not _related_marker(found, marker):
                    continue
                key = metadata.get("teamBlueprintMemberKey")
                if key not in member_keys or key in agents_by_key:
                    raise _error()
                if found != {**marker, "memberKey": key}:
                    raise _error()
                agents_by_key[key] = row
            actors, fingerprints = {}, {}
            for member in members:
                key = member["member_key"]
                stage = _stage(member_stages, key, identity="agentId", fingerprint="configHash")
                agent = agents_by_key.get(key)
                if stage is None and agent is None:
                    continue
                if stage is None or agent is None or not agent.get("agentId"):
                    raise _error()
                if sum(row.get("agentId") == agent["agentId"] for row in rows) != 1:
                    raise _error()
                fingerprint = self._verify_agent(agent, member, directory, marker)
                if stage["status"] == "verified" and (stage["agentId"] != agent["agentId"] or stage["configHash"] != fingerprint):
                    raise _error()
                actors[key], fingerprints[key] = agent, fingerprint
        stage = _stage(progress, "team", identity="teamId")
        with teams._TEAM_LOCK:
            roster = _read_rows(snapshot, snapshot.path("teams", "teams.json"), "teams")
            matches = [row for row in roster if row.get("teamSource") == marker["teamSource"]]
            room_rows = _read_rows(snapshot, rooms._store().state_path, "rooms")
            owned_rooms = [row for row in room_rows if (row.get("config") or {}).get("teamSource") == marker["teamSource"]]
            if stage is None and not matches:
                if owned_rooms:
                    raise _error()
                team = None
            else:
                if stage is None or len(matches) != 1 or len(actors) != len(members):
                    raise _error()
                team = matches[0]
                if (not team.get("teamId") or sum(row.get("teamId") == team["teamId"] for row in roster) != 1
                        or stage["status"] == "verified" and stage["teamId"] != team["teamId"]):
                    raise _error()
                linked = [row for row in room_rows if row.get("roomId") == team.get("linkedChatRoomId")
                          or (row.get("config") or {}).get("teamSource") == marker["teamSource"]]
                self._verify_team(parameters, members, list(actors.values()), team, linked, snapshot, teams)
        snapshot.verify_workspace()
        return recipe_hash, actors, fingerprints, team

    def recover(self, parameters, marker, progress):
        try:
            _, actors, fingerprints, team = self._inspect(parameters, marker, progress, _members(parameters))
            if team is not None:
                return {"team": team, "createdAgents": list(actors.values()), "configFingerprints": fingerprints}
        except Exception:
            # A query can report absent proof, without repairing any owner.
            return None
        return None

    def can_resume(self, parameters, marker, progress):
        try:
            self._inspect(parameters, marker, progress, _members(parameters))
        except Exception:
            return False
        return True

    def materialize(self, parameters, marker, progress, checkpoint):
        from core.web.services.agent_operation_service import create_configured_agent_with_session

        members = _members(parameters)
        self.validate(parameters)
        _, _, teams, _ = self.native._owners()
        # The caller holds the per-request intent lock. Native creation owns
        # its lifecycle locks, which should not span other members or the Team.
        recipe_hash, actors, fingerprints, team = self._inspect(parameters, marker, progress, members)
        progress.setdefault("recipeHash", recipe_hash)
        stages = progress.setdefault("members", {})
        for member in members:
            key = member["member_key"]
            if key not in actors:
                stages[key] = {"status": "creating"}
                checkpoint()
                member_marker = {**marker, "memberKey": key}
                session_key = digest(member_marker)
                create_configured_agent_with_session(**member_configuration(member),
                    metadata={"teamBlueprintMemberKey": key, "teamBlueprintInstantiation": member_marker},
                    source=_SOURCE, session_idempotency_key=session_key,
                    session_metadata={"source": _SOURCE, "externalTaskId": session_key})
                _, actors, fingerprints, team = self._inspect(parameters, marker, progress, members)
            verified = {"status": "verified", "agentId": actors[key]["agentId"], "configHash": fingerprints[key]}
            if stages[key] != verified:
                stages[key] = verified
                checkpoint()
        if team is None:
            progress["team"] = {"status": "creating"}
            checkpoint()
            teams.create_team(name=parameters["name"], purpose=parameters["goal"],
                              members=_member_roster(members, list(actors.values())), team_source=marker["teamSource"])
            _, actors, fingerprints, team = self._inspect(parameters, marker, progress, members)
        verified = {"status": "verified", "teamId": team["teamId"]}
        if progress["team"] != verified:
            progress["team"] = verified
            checkpoint()
        return {"team": team, "createdAgents": list(actors.values()), "configFingerprints": fingerprints}
