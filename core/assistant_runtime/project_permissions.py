"""Launcher settings for the existing project grant. No separate policy store."""
from __future__ import annotations

import hashlib
import json
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import action_tiers
from .dispatch import DispatchError

ProjectId = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}$")]


class ProjectPermissionsQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    projectId: ProjectId | None = None


class ChangeProjectPermissions(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    projectId: ProjectId
    version: str = Field(pattern=r"^[a-f0-9]{64}$")
    add: bool
    scopes: list[str] = Field(min_length=1, max_length=128)

    @field_validator("scopes")
    @classmethod
    def registered_changes(cls, scopes):
        from core.web.services.external_management.contracts import SCOPES

        if scopes != sorted(set(scopes)) or not set(scopes).issubset(SCOPES):
            raise ValueError("Expected unique, sorted project scopes")
        return scopes


def _digest(parts):
    return hashlib.sha256(json.dumps(parts, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _conflict():
    raise DispatchError("Project permissions changed", code="AUTHORIZATION_CONFLICT")


def _projects(dispatch):
    # List the admitted registry only. Opening settings must not contact every
    # backend, enroll a missing identity or return absolute workspace paths.
    rows = []
    main_roots = set(dispatch.registered_project_roots())
    for project in dispatch.project_ids():
        _, root = dispatch._project_read_binding(project)
        name = root.name or project
        if root not in main_roots and root.parent.name:
            name = f"{name} · {root.parent.name}"
        rows.append((root not in main_roots, name[:160], project))
    projects = [{"projectId": project, "name": name} for _, name, project in sorted(rows)]
    return {"projects": projects, "operatorTierEnabled": action_tiers.operator_tier_enabled()}


async def project_permissions(dispatch, query):
    from core.web.services.external_management.contracts import SCOPES

    project = query.projectId
    if project is None:
        return _projects(dispatch)
    generation, root = dispatch._project_read_binding(project)
    grant = await dispatch.management.project_authorization(project)
    if (generation, root) != dispatch._project_read_binding(project):
        _conflict()
    version = _digest([project, generation, str(root), grant])
    if isinstance(query, ProjectPermissionsQuery):
        return {"projectId": project, "version": version, "scopes": grant["scopes"],
                "availableScopes": sorted(SCOPES)}

    if version != query.version:
        _conflict()
    current, changes = set(grant["scopes"]), set(query.scopes)
    parameters = {"expected_scopes": grant["scopes"]}
    if query.add:
        if changes & current:
            _conflict()
        action = "authorization_upgrade"
        parameters["add_scopes"] = query.scopes
        expected = current | changes
    else:
        if not action_tiers.operator_tier_enabled() or not changes < current:
            _conflict()
        action = "authorization_reduce"
        parameters.update(expected_grant_revision=grant["grantRevision"], remove_scopes=query.scopes)
        expected = current - changes

    # The request key is stable across repeated clicks on this exact snapshot.
    # Use the same locked native writer, original receipt and scope CAS as chat.
    receipt = await dispatch.management.invoke(
        project, action=action, request_id="settings-" + _digest([version, action, query.scopes]),
        parameters=parameters, expected_authorization=grant,
    )
    if receipt.get("status") != "completed" or receipt.get("verified") is not True:
        raise DispatchError("Unconfirmed permission change", code="OPERATION_UNCONFIRMED")
    updated = await dispatch.management.project_authorization(project)
    if ((generation, root) != dispatch._project_read_binding(project)
            or updated["subjectId"] != grant["subjectId"] or updated["binding"] != grant["binding"]
            or updated["grantRevision"] != grant["grantRevision"] + 1 or set(updated["scopes"]) != expected):
        _conflict()
    return {"projectId": project, "version": _digest([project, generation, str(root), updated]),
            "scopes": updated["scopes"], "availableScopes": sorted(SCOPES)}
