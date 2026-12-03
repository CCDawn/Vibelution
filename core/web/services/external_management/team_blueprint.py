"""Versioned team plans, using native creation and the original workflow receipt."""
from __future__ import annotations

from copy import deepcopy

from core.web.services.team_workflow import one_shot
from core.web.services.team_workflow.generic import service as workflows
from core.web.services.team_workflow.generic import store as workflow_store
from core.web.services.team_workflow.generic.models import Flow, SaveFlow, StartRun

from .store import digest
from .team import TeamIntents
from .team_blueprint_contracts import TeamBlueprint
from .team_blueprint_native import BlueprintGateway


_INSTRUCTION = ("使用已配置工具执行并给出结果、证据和未完成项。最后一位成员汇总最终交付；"
                "不要修改成员配置、授权或模型，不自行重建任务或发起额外付费任务。")
_FLOW_RECIPE = digest(["blueprint-flow-v1", _INSTRUCTION])


def blueprint_flow(flow_id: str, parameters: dict, created: dict) -> Flow:
    blueprint = TeamBlueprint.model_validate(parameters["blueprint"]).model_dump()
    agents = {(row.get("metadata") or {}).get("teamBlueprintMemberKey"): row
              for row in created["createdAgents"]}
    keys = [member["member_key"] for member in blueprint["members"]]
    if set(agents) != set(keys) or len(agents) != len(created["createdAgents"]):
        raise ValueError("Blueprint members are not uniquely materialized")
    roster = workflow_store.team(created["team"]["teamId"])
    owners = {row.get("agentId") for row in roster.get("members", []) if row.get("status") != "archived"}
    if roster.get("status") == "archived" or any(agents[key]["agentId"] not in owners for key in keys):
        raise ValueError("Blueprint roster changed")
    return Flow.model_validate({
        "id": flow_id, "name": parameters["name"],
        "fields": [{"id": "goal", "label": "目标", "kind": "text", "required": True}],
        "steps": [{"id": member["member_key"], "label": member["display_name"], "kind": "agent",
                   "owner": agents[member["member_key"]]["agentId"],
                   "expectedAgentConfigHash": created["configFingerprints"][member["member_key"]],
                   "instruction": "根据 values.goal 和 previousResults 完成以下职责：" + member["mission"]
                   + "。" + _INSTRUCTION}
                  for member in blueprint["members"]],
    }, strict=True)


class BlueprintIntents(TeamIntents):
    def __init__(self, owner, native):
        super().__init__(owner, native)
        self.gateway = BlueprintGateway(native)

    def _validate_record(self, record):
        parameters = record["parameters"]
        if (record.get("blueprintVersion") != 1 or digest(parameters) != record["fingerprint"]
                or digest(parameters["goal"]) != record["goalHash"]
                or record["finalStepId"] != TeamBlueprint.model_validate(parameters["blueprint"]).members[-1].member_key):
            raise ValueError("Frozen blueprint intent changed")
        return parameters

    def _view(self, record, *, reused):
        result = {"status": "unknown", "action": "team_run", "requestId": record["requestId"], "verified": False,
                  "reused": reused, "code": "OPERATION_UNCONFIRMED", "phase": "materialization_pending", "resumeAllowed": False}
        evidence = deepcopy(record)
        try:
            parameters = self._validate_record(record)
            if record.get("teamId") and record.get("flowFingerprint"):
                if not self.native.owns(record["teamId"], record["marker"]):
                    return result, evidence, None
                try:
                    return self._accepted(result, evidence, self._run_view(evidence))
                except workflow_store.NotFound:
                    if record.get("runId"):
                        return result, evidence, None
            if record.get("flowRecipeFingerprint") != _FLOW_RECIPE:
                return result, evidence, None
            self.gateway.validate(parameters)
            created = self.gateway.recover(parameters, record["marker"], record["blueprintStages"])
            if not created:
                result["resumeAllowed"] = self.gateway.can_resume(parameters, record["marker"], record["blueprintStages"])
                return result, evidence, None
            team_id = workflow_store.token(created["team"]["teamId"])
            if record.get("teamId") and team_id != record["teamId"]:
                return result, evidence, None
            flow = blueprint_flow(record["flowId"], parameters, created)
            fingerprint = one_shot._flow_fingerprint(flow.model_dump(exclude_none=True))
            if record.get("flowFingerprint") and record["flowFingerprint"] != fingerprint:
                return result, evidence, None
            evidence.update(teamId=team_id, flowFingerprint=fingerprint)
            result.update(phase="materialized", teamRun={"teamId": team_id, "flowId": record["flowId"]})
            try:
                saved = Flow.model_validate(workflow_store.read(workflow_store.path(team_id, "flows", record["flowId"])), strict=True)
            except workflow_store.NotFound:
                result["resumeAllowed"] = not bool(record.get("flowSaved") or record.get("runId"))
                return result, evidence, flow
            if saved.revision != 1 or one_shot._flow_fingerprint(saved.model_dump(exclude_none=True)) != fingerprint:
                return result, evidence, None
            evidence.update(flowSaved=True, phase="flow_saved")
            result["phase"] = "flow_saved"
            try:
                view = self._run_view(evidence)
            except workflow_store.NotFound:
                result["resumeAllowed"] = not bool(record.get("runId"))
                return result, evidence, saved
            return self._accepted(result, evidence, view)
        except Exception:  # Unavailable proof never permits another creation or dispatch.
            return result, evidence, None

    def run(self, request_id, parameters):
        from .service import ManagementError

        key = self._key(request_id)
        path = self.store.path("team-requests", key)
        with self.store.lock("team-requests", key):
            record = self.store.read(path)
            reused = record is not None
            if record:
                self._check(record, request_id)
                if record.get("fingerprint") != digest(parameters):
                    raise ManagementError("IDEMPOTENCY_CONFLICT", 409)
                self._validate_record(record)
            else:
                self.gateway.validate(parameters)  # All models and capabilities before the first effect.
                marker = {"subjectType": "operator", "subjectId": self.owner.subject_id, "binding": self.owner.binding,
                          "requestKey": key, "requestFingerprint": digest(parameters), "teamSource": "external_team:" + key[:40]}
                record = {"subjectId": self.owner.subject_id, "binding": self.owner.binding, "authority": self.owner.authority,
                          "requestId": request_id, "fingerprint": digest(parameters), "goalHash": digest(parameters["goal"]),
                          "marker": marker, "blueprintVersion": 1, "parameters": deepcopy(parameters), "blueprintStages": {},
                          "flowRecipeFingerprint": _FLOW_RECIPE,
                          "finalStepId": parameters["blueprint"]["members"][-1]["member_key"],
                          "flowId": "ops-dev-" + key[:32], "phase": "materialization_pending"}
                self.store.write(path, record)
            view, evidence, _ = self._view(record, reused=reused)
            if view["verified"]:
                self.store.write(path, evidence)
                return view
            # A known unavailable model/tool is a preflight error, not a lost
            # creation ACK. Surface it before the uncertain-effect boundary.
            self.gateway.validate(parameters)
            if not view["resumeAllowed"]:
                return view
            try:
                if view["phase"] == "materialization_pending":
                    self.gateway.materialize(parameters, record["marker"], record["blueprintStages"],
                                             lambda: self.store.write(path, record))
                return self._advance_blueprint(path, record, request_id, parameters, reused=reused)
            except Exception:  # Lost acknowledgements recover only through the original native identities.
                return self._view(self.store.read(path) or record, reused=reused)[0]

    def _advance_blueprint(self, path, record, request_id, parameters, *, reused):
        result, evidence, flow = self._view(record, reused=reused)
        if result["verified"]:
            self.store.write(path, evidence)
            return result
        if not result["resumeAllowed"] or flow is None:
            return result
        self.store.write(path, evidence)
        if not evidence.get("flowSaved"):
            workflows.save_flow(evidence["teamId"], evidence["flowId"], SaveFlow(flow=flow, expectedRevision=0).model_dump(exclude_none=True))
            evidence.update(flowSaved=True, phase="flow_saved")
            self.store.write(path, evidence)
        payload = StartRun(expectedRevision=1, idempotencyKey=request_id, values={"goal": parameters["goal"]})
        run = workflows.start_run(evidence["teamId"], evidence["flowId"], payload.model_dump(exclude_none=True))
        one_shot._verify_run(run, evidence, request_id, parameters["goal"])
        evidence.update(runId=run["id"], phase="started")
        self.store.write(path, evidence)
        return self._view(evidence, reused=reused)[0]
