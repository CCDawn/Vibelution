"""Small allowlisted projection of the native loopback operator API."""

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import httpx


def check(condition, reason):
    if not condition:
        raise ValueError(reason)


def ident(value):
    check(
        isinstance(value, str) and re.fullmatch(r"[\w-][\w.:-]{0,199}", value),
        "invalid_id",
    )
    return value


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def pick(row, names):
    return {k: row[k] for k in names.split() if k in row}


def final_text(session, turn):
    for m in reversed(session.get("messages", [])):
        if (
            m.get("role") != "assistant"
            or (m.get("turnId") or m.get("metadata", {}).get("turnId")) != turn
        ):
            continue
        for item in reversed(m.get("turnItems", [])):
            if (
                item.get("type") == "agent_message"
                and item.get("phase") == "final_answer"
                and item.get("turnId") == turn
                and item.get("text")
            ):
                return item["text"]
        if not m.get("turnItems") and m.get("content"):
            return m["content"]
    return ""


def _release_path(root, server):
    path = Path(root)
    return path.parent == server / "releases" and bool(
        re.fullmatch(r"vibe-[0-9a-f]{9,40}", path.name)
    )


def _verify_workbench(health, server):
    """Corroborate the loopback response with the actual msa2 user service."""
    pid = health.get("pid")
    storage = server / "state/data/workspace"
    root = Path(health.get("workspaceRoot") or "")
    check(
        type(pid) is int
        and pid > 0
        and health.get("storageWorkspaceRoot") == str(storage)
        and _release_path(root, server),
        "instance_mismatch",
    )
    proc = Path("/proc") / str(pid)
    try:
        result = subprocess.run(
            [
                "/usr/bin/systemctl",
                "--user",
                "show",
                "vibelution-workbench.service",
                "--property=ActiveState,MainPID,WorkingDirectory",
            ],
            capture_output=True,
            text=True,
            timeout=3,
            check=True,
        )
        unit = dict(
            line.split("=", 1) for line in result.stdout.splitlines() if "=" in line
        )
        check(
            unit.get("ActiveState") == "active"
            and unit.get("MainPID") == str(pid)
            and unit.get("WorkingDirectory") == str(root)
            and proc.stat().st_uid == os.getuid()
            and (proc / "cwd").resolve(strict=True) == root
            and root.resolve(strict=True) == root
            and root.stat().st_uid == os.getuid()
            and storage.resolve(strict=True) == storage
            and storage.stat().st_uid == os.getuid()
            and health.get("runningVersion")
            and (root / "VERSION").read_text(encoding="utf-8").strip()
            == health["runningVersion"],
            "instance_mismatch",
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("instance_mismatch") from exc


class Platform:
    def __init__(self, client, root, *, follow_workbench=False, patrol=False):
        self.http = client
        server = Path.home() / ".local/share/vibelution-server"
        managed = (
            follow_workbench
            and sys.platform == "linux"
            and client.base_url.scheme == "http"
            and client.base_url.host == "127.0.0.1"
            and client.base_url.port == 18642
            and _release_path(root, server)
        )
        if managed:
            check(Path(root).resolve() == Path(root), "instance_mismatch")
        self.health = self._health(server if managed else None, managed and patrol)
        self.root = self.health["workspaceRoot"] if managed else root
        if not managed:
            check(
                self.health.get("workspaceRoot")
                and Path(self.health["workspaceRoot"]).resolve()
                == Path(root).resolve(),
                "instance_mismatch",
            )
        auth = self.get("control-token")
        check(
            auth["header"].lower() == "x-vibelution-control-token"
            and auth["controlToken"],
            "control_error",
        )
        client.headers[auth["header"]] = auth["controlToken"]

    def _health(self, server, retry):
        # Only probe readiness again. Never repeat authentication or operations.
        attempts = 4 if retry else 1
        for attempt in range(attempts):
            if attempt:
                time.sleep(2**attempt)
            try:
                health = self.get("health")
                check(
                    health.get("status") == "ok" and health.get("routesReady") is True,
                    "workbench_not_ready",
                )
                if server:
                    # The service may switch releases between GET and systemctl.
                    _verify_workbench(health, server)
                return health
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != 503 or attempt + 1 == attempts:
                    raise
            except (
                httpx.ConnectError,
                httpx.ReadError,
                httpx.RemoteProtocolError,
                ValueError,
            ):
                if attempt + 1 == attempts:
                    raise

    def get(self, path, **params):
        return self.http.get(path, params=params).raise_for_status().json()

    def post(self, path, body, **headers):
        return (
            self.http.post(path, json=body, headers=headers).raise_for_status().json()
        )

    def agents(self):
        return [
            dict(
                pick(
                    a,
                    "agentId displayName status primaryMode roleKey conversationIndexKind",
                ),
                model=((a.get("llmBindings") or {}).get("dialogue") or {}).get(
                    "modelId"
                ),
            )
            for a in self.get("agents")
        ]

    def teams(self):
        return [
            dict(
                pick(t, "teamId name status"),
                members=[m["agentId"] for m in t["members"]],
            )
            for t in self.get("teams")["teams"]
        ]

    def team_config(self, team):
        """Compare declared roles with current settings, without reading sessions."""
        team = ident(team)
        target = next(
            (t for t in self.get("teams")["teams"] if t["teamId"] == team), None
        )
        check(target is not None, "unknown_team")
        members = target["members"]
        ids = {m["agentId"] for m in members}
        agents = {a["agentId"]: a for a in self.get("agents") if a["agentId"] in ids}

        def profile(member):
            row = pick(member, "agentId role")
            agent = agents.get(member["agentId"])
            if agent is None:
                return dict(row, missing=True)
            meta = agent.get("metadata") or {}
            model = ((agent.get("llmBindings") or {}).get("dialogue") or {}).get(
                "modelId"
            )
            params = (meta.get("llmModelParameters") or {}).get(model) or {}
            return dict(
                row,
                **pick(
                    agent,
                    "agentCode displayName roleKey primaryMode status permissionPreset configRevision",
                ),
                model=model,
                reasoningEffort=params.get("reasoningEffort"),
                mission=(agent.get("taskProfile") or {}).get("mission"),
                memoryEnabled=(agent.get("memoryPolicy") or {}).get("enabled"),
                compression=pick(
                    agent.get("contextCompressionEffectivePolicy") or {},
                    "enabled effectiveTokenLimit compressionTriggerTokenLimit",
                ),
                delegation=pick(
                    meta.get("delegationPolicy") or {},
                    "allowSubagents maxConcurrent maxDepth",
                ),
            )

        def step_view(step):
            row = pick(step, "id label kind owner")
            if step.get("kind") != "agent":
                return row
            owner = step.get("owner")
            expected = step.get("expectedAgentConfigHash")
            actual = agents.get(owner, {}).get("configHash")
            if owner not in ids:
                state = "not_in_team"
            elif owner not in agents or (expected and not actual):
                state = "unavailable"
            elif not expected:
                state = "unbound"
            else:
                state = "matched" if actual == expected else "changed"
            return dict(row, binding=state)

        flows = self.get(f"teams/{team}/workflows")["flows"]
        return {
            "version": self.health["runningVersion"],
            "team": pick(target, "teamId name status purpose"),
            "members": [profile(m) for m in members],
            "flows": [
                dict(
                    pick(f, "id name revision description"),
                    steps=[step_view(s) for s in f["steps"]],
                )
                for f in flows
            ],
        }

    def sessions(self):
        rows, cursor = {}, ""
        for _ in range(100):
            page = self.get(
                "sessions/query", limit=100, **({"cursor": cursor} if cursor else {})
            )
            # The workbench repeats pinned/direct sessions on later pages.
            for item in page["items"]:
                sid = ident(item["id"])
                if sid not in rows or (item.get("updatedAt") or "") > (
                    rows[sid].get("updatedAt") or ""
                ):
                    rows[sid] = pick(item, "id agentId status currentPhase updatedAt")
            cursor = page.get("nextCursor")
            if not cursor:
                return list(rows.values())
        raise ValueError("session_scan_incomplete")

    def pending(self, sid):
        items = self.get(f"sessions/{ident(sid)}/tool-approvals", status="pending")
        return [
            dict(
                pick(a, "requestId turnId toolName risk externalTaskApproval"),
                sessionId=sid,
                revision=digest(a),
            )
            for a in items
            if a.get("status") == "pending" and a.get("sessionId", sid) == sid
        ]

    def approvals(self, tracked, sessions=None):
        coverage = "visible+tracked"
        try:
            ids = self.get("tool-approvals/pending")
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 404:
                raise
            coverage = "visible+tracked (per-session fallback)"
            ids = [
                s["id"] for s in (sessions if sessions is not None else self.sessions())
            ]
        return {
            "coverage": coverage,
            "items": [
                a for sid in sorted(set(ids).union(tracked)) for a in self.pending(sid)
            ],
        }

    def decide(self, sid, request, revision, decision):
        check(decision in ("accept", "decline"), "single_decision_only")
        check(
            any(
                a["requestId"] == request and a["revision"] == revision
                for a in self.pending(sid)
            ),
            "approval_changed",
        )
        result = self.post(
            f"sessions/{ident(sid)}/tool-approvals/{ident(request)}/decision",
            {"decision": decision},
        )
        check(
            result["requestId"] == request
            and result["sessionId"] == sid
            and result["decision"] == decision,
            "receipt_mismatch",
        )
        return pick(result, "sessionId requestId status decision")

    def check_personal(self, agent):
        check(
            any(
                a["agentId"] == agent
                and a["status"] == "active"
                and not a.get("roleKey")
                and a["conversationIndexKind"] == "personal_agent"
                for a in self.agents()
            )
            and not any(agent in team["members"] for team in self.teams()),
            "use_personal_agent",
        )

    def dispatch(self, agent, key, body, save):
        submission = "pa-" + digest(key)
        data = self.post(
            "sessions",
            {"agentId": ident(agent), "title": "PA · " + key},
            **{"Idempotency-Key": submission},
        )
        sid = ident(data["id"])
        check(data["agentId"] == agent, "agent_mismatch")
        save(sid)
        result = self.post(
            f"sessions/{sid}/messages",
            {"clientSubmissionId": submission, "content": body},
            Prefer="respond-async",
        )
        check(
            result["accepted"]
            and result["sessionId"] == sid
            and result["clientSubmissionId"] == submission,
            "receipt_mismatch",
        )
        return ident(result["turnId"])

    def session_state(self, sid, turn):
        data = self.get(
            f"sessions/{ident(sid)}", messageLimit=12, includeSecondary="false"
        )
        check(data["id"] == sid, "session_mismatch")
        return self._turn_state(data, sid, turn)

    def member_receipt(self, team, agent, sid, turn):
        """Check one already known turn. Current membership is not a workflow run."""
        team, agent, sid, turn = map(ident, (team, agent, sid, turn))
        check(
            any(
                t["teamId"] == team and any(m["agentId"] == agent for m in t["members"])
                for t in self.get("teams")["teams"]
            ),
            "not_team_member",
        )
        data = self.get(f"sessions/{sid}", messageLimit=12, includeSecondary="false")
        bound = data.get("teamId") or None
        check(
            data.get("id") == sid
            and data.get("agentId") == agent
            and bound in (None, team),
            "session_mismatch",
        )
        state, items = self._turn_state(data, sid, turn)
        row = {
            "memberOf": team,
            "agentId": agent,
            "sessionTeamId": bound,
            "sessionId": sid,
            "turnId": turn,
            "state": state,
        }
        if items:
            row["responseSha256"] = hashlib.sha256(
                items[0]["content"].encode()
            ).hexdigest()
            message = next(
                m
                for m in reversed(data["messages"])
                if m.get("role") == "assistant"
                and (m.get("turnId") or m.get("metadata", {}).get("turnId")) == turn
            )
            row["usage"] = pick(
                (message.get("metadata") or {}).get("llmUsage") or {},
                "source llmModelId provider model inputTokens cachedInputTokens outputTokens totalTokens",
            )
        return row

    @staticmethod
    def _turn_state(data, sid, turn):
        if data.get("activeTurnId") == turn:
            return "running", []
        if data.get("lastTurnTerminalTurnId") != turn:
            return "unverified", []
        if data.get("terminalReason") != "success":
            return (
                "failed" if data.get("lastTurnStatus") == "failed" else "interrupted"
            ), []
        text = final_text(data, turn)
        if not text:
            return "missing_output", []
        return "completed", [{"sessionId": sid, "turnId": turn, "content": text}]

    def stop(self, sid, turn):
        state, _ = self.session_state(sid, ident(turn))
        check(state == "running", "turn_changed")
        receipt = self.post(f"sessions/{ident(sid)}/stop", {"turnId": turn})
        check(receipt["id"] == sid, "receipt_mismatch")
        return pick(receipt, "id status")

    def run(self, team, run):
        data = self.get(f"teams/{ident(team)}/workflow-runs/{ident(run)}")
        check(data["id"] == run and data["teamId"] == team, "run_mismatch")
        return data

    def artifacts(self, run):
        path = (
            f"teams/{ident(run['teamId'])}/workflow-runs/{ident(run['id'])}/artifacts"
        )
        refs = {
            (a["sessionId"], a["turnId"]) for a in run["attempts"] if a.get("turnId")
        }
        return [
            pick(x, "sessionId turnId nodeId content")
            for x in self.get(path)["artifacts"]
            if x.get("content") and (x["sessionId"], x["turnId"]) in refs
        ]
