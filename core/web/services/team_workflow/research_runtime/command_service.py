"""WorkflowCommandService — the single write entry (spec 7.1/7.2).

Synchronous acceptance flow:
  1. teamId non-empty and exactly equal to the run's teamId;
  2. canonical requestHash;
  3. idempotency lookup FIRST: same hash replays the original receipt,
     different hash raises idempotency_conflict;
  4. expectedRunVersion check;
  5. NodeReadiness recomputed (never cached) for attempt-creating commands;
  6. not ready -> NodeNotReadyError: no attempt, no runVersion bump, no
     event.  Sole exception: a run that is ALREADY blocked gets its stale
     blocked_problem_json refreshed to the current readiness blockers
     (pure projection, idempotent) so recovery offers keyed off that
     projection (evidence_graph_incomplete -> rerun evidence_relations)
     can surface;
  7. ready -> one BEGIN IMMEDIATE transaction: conditional version bump,
     accepted command, NodeAttempt(starting), graph_dispatch outbox,
     command_accepted + node_starting events;
  8. commit -> CommandReceipt; after-commit wakes the graph worker.

No network / model / agent / budget / domain writes happen inside the
transaction.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from core.research.workflow.autonomous_round_definition import WORKFLOW_ID as ROUND_WORKFLOW_ID
from core.research.workflow.contracts import (
    CommandReceipt,
    CommandRequest,
    WorkflowCommandKind,
)
from core.research.workflow.ledger import (
    CommandNotAllowedError,
    IdempotencyConflictError,
    RunVersionConflictError,
    WorkflowLedgerStore,
)
from core.research.workflow.transitions import (
    HumanTaskStatus,
    NodeAttemptStatus,
    RunStatus,
    can_transition_node_attempt,
    require_human_task_transition,
    require_run_transition,
)
from core.research.workflow.models import WorkflowStageId
from core.research.workflow.operator_optimization_definition import (
    OPERATOR_BASELINE_WORKFLOW_ID,
    OPERATOR_WORKFLOW_ID,
)
from core.web.services.team_workflow.research_runtime.readiness import (
    NodeReadinessService,
)
from core.web.services.team_workflow.research_runtime.readiness.common import (
    DomainReadinessContext,
)

from .human_acceptance_artifact import (
    KnowledgeAcceptanceArtifactError,
    PreparedHumanAcceptanceArtifact,
    persist_prepared_human_acceptance_artifact,
    prepare_command_human_acceptance_artifact,
)
from .ids import new_id
from .reconcile_authority import plan_ledger_authority

logger = logging.getLogger(__name__)

# chat_turn snapshot statuses that still represent an in-flight (or possibly
# in-flight) turn; anything else is already terminal and must not be touched
# again by cancel_run turn closure.
_CHAT_TURN_OPEN_STATUSES = frozenset({"", "queued", "running", "stopping", "paused"})


@dataclass
class _CancelRunExecutionScope:
    meetings: list[dict[str, Any]] = field(default_factory=list)
    admission_pending: bool = False


def formal_node_order(run: Any) -> tuple[str, ...]:
    """Canonical node order from this run's pinned definition."""
    definition = _definition_for_ledger_run(run)
    return tuple(node.nodeId for node in definition.nodes)

_ARTIFACT_HUMAN_GATES = frozenset(
    {
        "gate:knowledge_handoff",
        "gate:protocol_freeze",
        "gate:smoke_gate",
    }
)


class WorkflowCommandError(RuntimeError):
    """Base for typed command failures."""


class RunNotFoundError(WorkflowCommandError):
    def __init__(self, run_id: str) -> None:
        super().__init__(f"run {run_id} not found")
        self.run_id = run_id


class TeamScopeMismatchError(WorkflowCommandError):
    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class CommandForbiddenError(WorkflowCommandError):
    def __init__(self, detail: str = "operator lacks permission for this command") -> None:
        super().__init__(detail)
        self.detail = detail


class NodeNotReadyError(WorkflowCommandError):
    def __init__(self, readiness: Any, run_version: int) -> None:
        super().__init__("node_not_ready")
        self.readiness = readiness
        self.run_version = run_version


class InvalidHumanTaskStateError(WorkflowCommandError):
    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class HumanTaskNotFoundError(WorkflowCommandError):
    def __init__(self, task_id: str) -> None:
        super().__init__(f"human task {task_id} not found")
        self.task_id = task_id


class KnowledgeCommandError(WorkflowCommandError):
    """Typed knowledge sideflow command failure; ``code`` is stable for HTTP
    mapping (mirrors KnowledgeSideflowError codes)."""

    def __init__(self, detail: str, *, code: str = "invalid_request") -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


class WorkflowDefinitionUnavailableError(WorkflowCommandError):
    """A mutation targeted a run whose exact pinned definition is unavailable."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.code = "workflow_definition_unavailable"
        self.detail = detail


def _positive_budget_limit(value: object, *, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise WorkflowCommandError(
            f"extend_budget requires a positive integer for budget limit {field}"
        )
    return int(value)


def _merged_budget_extension(
    current_limits: Mapping[str, Any],
    raw_extension: object,
) -> dict[str, Any]:
    if not isinstance(raw_extension, Mapping) or not raw_extension:
        raise WorkflowCommandError(
            "extend_budget requires a concrete non-empty budget limits extension"
        )
    allowed = {"stageTokens", "toolCalls", "wallClockSeconds", "maxRetries"}
    unknown = set(raw_extension) - allowed
    if unknown:
        raise WorkflowCommandError(
            "extend_budget contains unknown budget limits: "
            + ", ".join(sorted(str(item) for item in unknown))
        )

    merged = dict(current_limits)
    scalar_legacy_keys = {
        "toolCalls": "maxToolCalls",
        "wallClockSeconds": "maxSeconds",
        "maxRetries": "autoRetries",
    }
    for key in ("toolCalls", "wallClockSeconds", "maxRetries"):
        if key not in raw_extension:
            continue
        proposed = _positive_budget_limit(raw_extension[key], field=key)
        prior = current_limits.get(key, current_limits.get(scalar_legacy_keys[key], 0))
        prior_value = int(prior) if isinstance(prior, int) and not isinstance(prior, bool) else 0
        if proposed <= prior_value:
            raise WorkflowCommandError(
                f"extend_budget budget limit {key} must increase above {prior_value}"
            )
        merged[key] = proposed

    if "stageTokens" in raw_extension:
        proposed_stages = raw_extension["stageTokens"]
        if not isinstance(proposed_stages, Mapping) or not proposed_stages:
            raise WorkflowCommandError(
                "extend_budget requires a non-empty stageTokens budget mapping"
            )
        current_stages_raw = current_limits.get("stageTokens")
        if isinstance(current_stages_raw, Mapping):
            merged_stages = dict(current_stages_raw)
            fallback_stage_tokens = 0
        else:
            fallback_stage_tokens = (
                int(current_stages_raw)
                if isinstance(current_stages_raw, int)
                and not isinstance(current_stages_raw, bool)
                else 0
            )
            merged_stages = {
                stage.value: fallback_stage_tokens for stage in WorkflowStageId
            }
        for raw_stage, raw_value in proposed_stages.items():
            stage = str(raw_stage or "").strip()
            if not stage:
                raise WorkflowCommandError(
                    "extend_budget stageTokens contains an empty budget stage"
                )
            proposed = _positive_budget_limit(raw_value, field=f"stageTokens.{stage}")
            prior_raw = merged_stages.get(stage, fallback_stage_tokens)
            prior = (
                int(prior_raw)
                if isinstance(prior_raw, int) and not isinstance(prior_raw, bool)
                else 0
            )
            if proposed <= prior:
                raise WorkflowCommandError(
                    "extend_budget budget limit "
                    f"stageTokens.{stage} must increase above {prior}"
                )
            merged_stages[stage] = proposed
        merged["stageTokens"] = merged_stages
    return merged


_ATTEMPT_CREATING_COMMANDS = frozenset(
    {WorkflowCommandKind.START_NODE, WorkflowCommandKind.RETRY_NODE}
)

# Read-only commands never move a run, so they stay servable on a degraded
# run (the snapshot itself is diagnostic-visible).  Everything else is a
# mutation and requires the run's pinned definition to resolve.
_READ_ONLY_COMMANDS = frozenset(
    {WorkflowCommandKind.INSPECT_KNOWLEDGE_COLLECTION}
)

# Knowledge sideflow facade (plan §4.6): team-authorized sessions may ensure
# or inspect a knowledge collection at allowed nodes.  These commands never
# enter the operator-only set and never bump the parent runVersion — the
# parent run is only ever touched by the one appended invocation event owned
# by the knowledge sideflow service.
_KNOWLEDGE_FLOW_COMMANDS = frozenset(
    {
        WorkflowCommandKind.ENSURE_KNOWLEDGE_COLLECTION,
        WorkflowCommandKind.INSPECT_KNOWLEDGE_COLLECTION,
    }
)

_KNOWLEDGE_TERMINAL_RUN_STATUSES = frozenset(
    {"succeeded", "failed", "cancelled", "archived"}
)

# 高影响命令：必须由服务端可验证的 operator 身份执行（P1-6）。
_OPERATOR_ONLY_COMMANDS = frozenset(
    {
        WorkflowCommandKind.CANCEL_NODE,
        WorkflowCommandKind.CANCEL_RUN,
        WorkflowCommandKind.PAUSE_RUN,
        WorkflowCommandKind.RESUME_RUN,
        WorkflowCommandKind.REBIND_NODE,
        WorkflowCommandKind.EXTEND_BUDGET,
        WorkflowCommandKind.RESOLVE_HUMAN_TASK,
        WorkflowCommandKind.FORK_REVISION,
        WorkflowCommandKind.ARCHIVE_RUN,
        WorkflowCommandKind.RECONCILE_RUN,
    }
)


def _compensate_completion_pending_reservations(
    uow,
    *,
    run_id: str,
    correlation_id: str,
    now_ms: int,
) -> list[dict]:
    """Settle/void zombie budget reservations stranded by completion-pending.

    Completion-dependency terminal failures used to leave the attempt's
    budget receipt in 'reserved' with no compensation, so its full estimate
    occupied the stage admission window forever and every later
    start_node/retry_node was rejected with budget_safety_limit_reached.
    Only exact COMPLETION_PENDING adapter_dispatch failures are compensated;
    entries carry the owning ``runId`` so parent-run and knowledge-child-run
    compensations stay distinguishable in the run_blocked payload.
    """
    from .budget_authority_adapter import (
        compensate_terminal_attempt_reservation_in_uow,
    )
    from .completion_dependency import COMPLETION_PENDING

    compensated: list[dict] = []
    zombie_rows = uow.repository.execute(
        """
        SELECT node_run_id FROM node_attempts na
        WHERE na.run_id = ? AND na.status = 'running'
          AND EXISTS (
            SELECT 1 FROM outbox_actions oa
            WHERE oa.node_run_id = na.node_run_id
              AND oa.action_kind = 'adapter_dispatch'
              AND oa.status = 'failed'
          )
        """,
        (run_id,),
    ).fetchall()
    for (zombie_node_run_id,) in zombie_rows:
        problem_row = uow.repository.execute(
            "SELECT last_problem_json FROM outbox_actions "
            "WHERE node_run_id = ? AND action_kind = 'adapter_dispatch' "
            "AND status = 'failed' ORDER BY updated_at_ms DESC LIMIT 1",
            (zombie_node_run_id,),
        ).fetchone()
        try:
            problem = json.loads(str(problem_row[0]) or "{}") if problem_row else {}
        except ValueError:
            continue
        if not isinstance(problem, dict) or problem.get("code") != COMPLETION_PENDING:
            continue
        result = compensate_terminal_attempt_reservation_in_uow(
            uow,
            run_id=run_id,
            node_run_id=zombie_node_run_id,
            reason="reconcile_completion_dependency_compensation",
            correlation_id=correlation_id,
            now_ms=now_ms,
        )
        if result in {"settled", "voided"}:
            compensated.append(
                {"runId": run_id, "nodeRunId": zombie_node_run_id, "result": result}
            )
    return compensated


def _compensate_superseded_knowledge_reservations(
    uow,
    *,
    run_id: str,
    correlation_id: str,
    now_ms: int,
) -> list[dict]:
    """Close reservations of obsolete knowledge attempts during reconcile.

    A source retry can leave a failed/stale attempt behind after a later
    attempt succeeds.  Reconcile owns that supersession, so it must run the
    existing compensation helper before knowledge reuse reads the child:
    known usage is settled, an unused reservation is voided, and unresolved
    usage remains reserved and therefore fail-closed.
    """
    from .budget_authority_adapter import compensate_terminal_attempt_reservation_in_uow

    rows = uow.repository.execute(
        """
        SELECT old.node_run_id
        FROM node_attempts old
        WHERE old.run_id = ?
          AND old.status IN ('failed', 'stale')
          AND EXISTS (
            SELECT 1 FROM node_attempts newer
            WHERE newer.run_id = old.run_id
              AND newer.node_id = old.node_id
              AND newer.attempt > old.attempt
              AND newer.status = 'succeeded'
          )
          AND EXISTS (
            SELECT 1 FROM budget_receipts br
            WHERE br.run_id = old.run_id
              AND br.node_run_id = old.node_run_id
              AND br.reservation_id = 'reservation-' || old.node_run_id
              AND br.status = 'reserved'
          )
        ORDER BY old.attempt, old.node_run_id
        """,
        (run_id,),
    ).fetchall()
    compensated: list[dict] = []
    for (node_run_id,) in rows:
        result = compensate_terminal_attempt_reservation_in_uow(
            uow,
            run_id=run_id,
            node_run_id=node_run_id,
            reason="reconcile_superseded_knowledge_compensation",
            correlation_id=correlation_id,
            now_ms=now_ms,
        )
        compensated.append({"runId": run_id, "nodeRunId": node_run_id, "result": result})
    return compensated


# Sentinel problem carried by a zombie active attempt that reconcile
# finalizes without any terminal dispatch problem to copy (defect ⑭ layer 2).
_RECONCILE_ZOMBIE_ATTEMPT_PROBLEM = {
    "code": "reconcile_zombie_attempt_finalized",
    "detail": "active attempt has no live dispatch after reconcile",
}

# Fallback for the child-only surviving-blocker landing when the surviving
# blocked attempt carries no stored problem at all (defect ⑮ layer 4).
_RECONCILE_SURVIVING_BLOCKER_PROBLEM = {
    "code": "reconcile_landed_on_surviving_blocker",
    "detail": "child run has a surviving blocked attempt with no landing verdict",
}


def _accept_orphaned_auto_gate_handoffs(
    uow,
    run_id: str,
    now_ms: int,
) -> list[str]:
    """Accept one run's orphaned ready auto-gate handoffs, in caller's UoW.

    Extracted from reconcile pass (4) (defect ⑳) so the parent reconcile's
    child cascade can run the same repair BEFORE its reconciliation_required
    gate (defect ⑳-b): after ⑮'s surviving-blocker landing a stuck child is
    usually ``blocked`` — a steady state it never leaves — so a gate that
    only admits ``reconciliation_required`` children would never reach the
    pass and the orphan handoff would keep pinning the successor.

    Condition and repair are unchanged from pass (4): only
    ``status='ready' AND gate_kind='auto'`` handoffs whose from-attempt is
    ``succeeded`` (see pass (4) docstring in
    :func:`_apply_ledger_reconcile_for_run` for why).  Idempotent by the
    ``status='ready'`` filter; ``ready→accepted`` is a legal frozen
    transition and the ``accepted_by`` shape mirrors the worker's.  Like the
    worker's finalize, no dedicated event is written — the acceptance is
    audited through the caller's reconcile event payload
    (``autoAcceptedHandoffIds`` / ``childAutoAcceptedHandoffIds``).

    Returns the accepted handoff ids.
    """
    accepted = [
        str(row[0])
        for row in uow.repository.execute(
            """
            SELECT h.handoff_id
            FROM handoffs h
            JOIN node_attempts na ON na.node_run_id = h.from_node_run_id
            WHERE h.run_id = ?
              AND h.status = 'ready'
              AND h.gate_kind = 'auto'
              AND na.run_id = h.run_id
              AND na.status = 'succeeded'
            """,
            (run_id,),
        ).fetchall()
    ]
    for handoff_id in accepted:
        uow.repository.update_handoff_status(
            handoff_id,
            "accepted",
            now_ms,
            accepted_by_json=json.dumps(
                {"actorType": "system", "actorId": "reconcile"}
            ),
        )
    return accepted


def _apply_ledger_reconcile_for_run(
    uow,
    *,
    run,
    node_order,
    now_ms: int,
) -> tuple[Any, int, list[str]]:
    """Re-project one run onto ledger authority inside the caller's transaction.

    Shared re-plan core for the formal parent reconcile and the knowledge
    sideflow child cascade.  The passes run in a fixed order so each pass
    sees ledger truth instead of stale projection:

    (1) finalize zombie active attempts: an attempt in
        starting/dispatching/running whose node_run_id has NO pending/leased
        outbox row (any action_kind) can never be driven again (the worker
        only advances attempts through dispatch execution), yet it pins
        ``_run_has_active_work`` forever and hides the honest landing from
        the plan (defect ⑭ layer 2: run-1ca97605acf3's source_finding-a2
        stayed ``running`` over its terminally failed adapter dispatch).  It
        is finalized ``failed`` (``finished_at_ms`` set); the carried problem
        copies the newest terminal dispatch row's ``last_problem_json``
        verbatim so the real failure reason survives, falling back to the
        ``reconcile_zombie_attempt_finalized`` sentinel when the attempt has
        no terminal dispatch problem.  Two deliberate keep-alives: an active
        attempt with a failed graph_dispatch row is not a zombie because the
        revive pass below re-arms that row in this same transaction; and a
        completion-pending adapter failure whose budget receipt is still
        ``reserved`` is left untouched so the caller's compensation pass can
        find the stranded reservation on a ``running`` attempt (defect ⑬) —
        the next reconcile finalizes it.  ``waiting_human`` attempts are
        driven by human gate acceptance, not dispatch rows — never finalized.
    (2) re-derive the authority plan from the ledger,
    (3) retire plan-superseded blocked attempts as STALE and cancel their
        graph_dispatch rows,
    (4) accept orphaned auto-gate handoffs: a handoff still ``ready`` whose
        from-attempt is ``succeeded`` can never be accepted by its only other
        executor (the graph worker's success finalize ``_commit_upstream_accept``
        runs when the attempt advances through dispatch execution; a success
        that landed via the receipt write-back path never runs it).  Readiness
        then pins the successor on ``handoff_not_accepted`` forever — retries
        412 and no product surface accepted the handoff (defect ⑳,
        run-1ca97605acf3's evidence_relations→knowledge_ingestion ho-f67bc7db).
        The repair is deliberately narrow: only ``gate_kind='auto'`` (human
        gates keep their own acceptance semantics, e.g.
        ``auto_accept_knowledge_handoffs``) and only a ``succeeded``
        from-attempt (stale/blocked/running from-attempts mean a supersede
        chain will still offer a newer handoff).  Idempotent by the
        ``status='ready'`` filter; ``ready→accepted`` is a legal frozen
        transition and the ``accepted_by`` shape mirrors the worker's.  Like
        the worker's finalize, no dedicated event is written — the
        acceptance is audited through the caller's reconcile event payload
        (``autoAcceptedHandoffIds``).  The repair body is extracted as
        ``_accept_orphaned_auto_gate_handoffs`` and reused by the parent
        reconcile's child cascade before its ``reconciliation_required``
        gate, so ⑮'s blocked-steady-state children are covered too (defect
        ⑳-b; audit key there: ``childAutoAcceptedHandoffIds``).
    (5) re-arm failed graph_dispatch rows for this run so the worker gets a
        fresh routing decision.  Rows stay dead in every scope when
        replaying them cannot succeed: a dispatch bound to a terminal
        attempt is definitionally fulfilled or superseded — the cascade
        revival of a succeeded-attempt-bound duplicate dispatch re-failed
        with the identical receipt-mismatch and flipped the run straight
        back (defect ⑭ layer 1, act-8ec85658 on the succeeded
        evidence_relations-a3) — and rows whose node's latest attempt holds
        a readiness-pipeline verdict (``auto_advance_not_ready``) would
        deterministically re-fail and overwrite that verdict, which both the
        landing ladder and the V2 rerun mapping depend on.  Failed-attempt
        (or attempt-less) rows stay revivable (the checkpoint_node_mismatch
        repair shape).

    Returns ``(plan, revived_dispatch_count, auto_accepted_handoff_ids)``;
    reservation compensation and the run's own landing stay owned by the
    caller.
    """
    from .completion_dependency import COMPLETION_PENDING

    from ..operator_optimization.knowledge_wait import reconcile_knowledge_wait

    wait_plan = reconcile_knowledge_wait(uow, run, now_ms)
    if wait_plan is not None:
        return wait_plan, 0, []

    # -- (1) zombie active attempts: finalize BEFORE the plan is computed. --
    zombie_rows = uow.repository.execute(
        """
        SELECT na.node_run_id
        FROM node_attempts na
        WHERE na.run_id = ?
          AND na.status IN ('starting', 'dispatching', 'running')
          AND NOT EXISTS (
            SELECT 1 FROM outbox_actions oa
            WHERE oa.node_run_id = na.node_run_id
              AND oa.status IN ('pending', 'leased')
          )
          AND NOT EXISTS (
            SELECT 1 FROM outbox_actions oa
            WHERE oa.node_run_id = na.node_run_id
              AND oa.action_kind = 'graph_dispatch'
              AND oa.status = 'failed'
          )
        """,
        (run.run_id,),
    ).fetchall()
    for (zombie_node_run_id,) in zombie_rows:
        # A completion-pending zombie whose reservation is still 'reserved'
        # must stay 'running': the caller's compensation pass scans running
        # attempts only, and finalizing here would strand the reservation
        # (defect ⑬ regression).  Once the receipt is settled/voided, the
        # next reconcile finalizes the attempt.
        owed_reservation = uow.repository.execute(
            """
            SELECT 1 FROM outbox_actions oa
            WHERE oa.node_run_id = ?
              AND oa.action_kind = 'adapter_dispatch'
              AND oa.status = 'failed'
              AND INSTR(oa.last_problem_json, ?) > 0
              AND EXISTS (
                SELECT 1 FROM budget_receipts br
                WHERE br.reservation_id = ?
                  AND br.status = 'reserved'
              )
            """,
            (
                zombie_node_run_id,
                COMPLETION_PENDING,
                f"reservation-{zombie_node_run_id}",
            ),
        ).fetchone()
        if owed_reservation is not None:
            continue
        problem_row = uow.repository.execute(
            """
            SELECT last_problem_json FROM outbox_actions
            WHERE node_run_id = ?
              AND status IN ('failed', 'cancelled')
              AND last_problem_json IS NOT NULL
            ORDER BY updated_at_ms DESC
            LIMIT 1
            """,
            (zombie_node_run_id,),
        ).fetchone()
        problem_json = str(problem_row[0] or "").strip() if problem_row else ""
        if not problem_json:
            problem_json = json.dumps(
                _RECONCILE_ZOMBIE_ATTEMPT_PROBLEM, ensure_ascii=False
            )
        uow.repository.update_attempt_status(
            zombie_node_run_id,
            NodeAttemptStatus.FAILED.value,
            now_ms,
            problem_json=problem_json,
            finished_at_ms=now_ms,
        )
    # -- (2) plan from ledger truth (post-finalization). --------------------
    attempts = uow.repository.list_attempts(run.run_id)
    plan = plan_ledger_authority(attempts, node_order=node_order)
    # -- (3) supersede pass: retire plan-dirty blocked attempts as STALE. ---
    for node_run_id in plan.superseded_node_run_ids:
        uow.repository.update_attempt_status(
            node_run_id,
            NodeAttemptStatus.STALE.value,
            now_ms,
            finished_at_ms=now_ms,
        )
        uow.repository.execute(
            """
            UPDATE outbox_actions
            SET status = 'cancelled',
                lease_owner = NULL,
                lease_expires_at_ms = NULL,
                updated_at_ms = ?
            WHERE node_run_id = ?
              AND action_kind = 'graph_dispatch'
              AND status IN ('failed', 'pending', 'leased')
            """,
            (now_ms, node_run_id),
        )
    # -- (4) orphaned auto-gate handoff acceptance (defect ⑳). --------------
    # Runs AFTER the supersede pass so stale/succeeded attempt statuses are
    # already settled, and BEFORE the revive pass so every revived routing
    # decision in this same UoW sees the handoff accepted.  The repair body
    # lives in _accept_orphaned_auto_gate_handoffs, shared with the child
    # cascade's pre-gate sweep in _handle_reconcile_run (defect ⑳-b).
    auto_accepted_handoff_ids = _accept_orphaned_auto_gate_handoffs(
        uow, run.run_id, now_ms
    )
    # -- (5) revive pass: re-arm failed graph_dispatch rows. ----------------
    # Reconciliation re-derives execution from the durable ledger.  A
    # blocked run usually got there via a terminal-failed graph_dispatch
    # (e.g. checkpoint_node_mismatch); reviving only the run status would
    # strand it as running with nothing left to advance, until the sweep
    # flips it back to reconciliation_required.  Give the worker a fresh
    # routing decision by re-arming failed dispatch rows in this same
    # transaction (same repair shape as _repair_starting_without_progress);
    # live or deliberately cancelled rows stay untouched.  Rows bound to a
    # terminal attempt stay dead (see docstring pass 4).
    uow.repository.execute(
        """
        UPDATE outbox_actions
        SET status = 'pending',
            lease_owner = NULL,
            lease_expires_at_ms = NULL,
            available_at_ms = ?,
            attempt_count = 0,
            last_problem_json = NULL,
            updated_at_ms = ?
        WHERE run_id = ?
          AND action_kind = 'graph_dispatch'
          AND status = 'failed'
          AND NOT EXISTS (
            SELECT 1 FROM node_attempts na
            WHERE na.node_run_id = outbox_actions.node_run_id
              AND (
                na.status IN ('succeeded', 'stale')
                OR (
                  na.status = 'blocked'
                  AND INSTR(na.problem_json, 'auto_advance_not_ready') > 0
                )
              )
          )
        """,
        (now_ms, now_ms, run.run_id),
    )
    revived = int(uow.repository.affected() or 0)
    return plan, revived, auto_accepted_handoff_ids


def _bump_child_run_version(
    uow,
    *,
    run,
    now_ms: int,
) -> tuple[int, int]:
    """Child-scoped variant of _bump: request-free version+sequence bump.

    The cascade runs under the parent's command request, so there is no
    client-supplied expectedRunVersion to guard the child with; the expected
    version is the child row read earlier in this same transaction (the UoW
    writer lock makes that race-free).  Returns (new_version, last_sequence)
    exactly like ``bump_run_version``.
    """
    bumped = uow.repository.bump_run_version(
        run.run_id,
        run.team_id,
        run.run_version,
        1,
        now_ms,
    )
    if bumped is None:
        raise RunVersionConflictError()
    return bumped


def _run_has_active_work(uow, *, run_id: str) -> bool:
    row = uow.repository.execute(
        """
        SELECT
            EXISTS(
                SELECT 1 FROM outbox_actions
                WHERE run_id = ?
                  AND action_kind IN ('graph_dispatch', 'adapter_dispatch', 'checkpoint_fork')
                  AND status IN ('pending', 'leased')
            )
            OR EXISTS(
                SELECT 1 FROM node_attempts
                WHERE run_id = ?
                  AND status IN ('starting', 'dispatching', 'running', 'waiting_human')
            )
        """,
        (run_id, run_id),
    ).fetchone()
    return bool(row and row[0])


def _deepest_surviving_blocked_attempt(uow, *, run_id: str, node_order) -> Any | None:
    """Post-supersede deepest surviving 'blocked' attempt (child-only landing).

    Must be called AFTER ``_apply_ledger_reconcile_for_run`` in the same
    transaction: the supersede pass has already flipped plan-covered blocked
    attempts to ``stale``, so re-querying the repository yields the
    post-supersede truth and only uncovered blocked attempts survive.
    Deepest = max node position in ``node_order``; ties prefer the most
    recently updated attempt.  Returns None when nothing survives.
    """
    depth_of = {node: index for index, node in enumerate(node_order)}
    survivors = [
        attempt
        for attempt in uow.repository.list_attempts(run_id)
        if attempt.status == NodeAttemptStatus.BLOCKED.value
        and str(attempt.node_id) in depth_of
    ]
    if not survivors:
        return None
    return sorted(
        survivors,
        key=lambda attempt: (
            -depth_of[str(attempt.node_id)],
            -int(attempt.updated_at_ms or 0),
        ),
    )[0]


class WorkflowCommandService:
    def __init__(
        self,
        *,
        store: WorkflowLedgerStore,
        readiness_service: NodeReadinessService,
        readiness_context: Callable[[], DomainReadinessContext],
        clock: Callable[[], int] | None = None,
        wake_worker: Callable[[], None] | None = None,
        coordinator_factory: Callable[[], Any] | None = None,
    ) -> None:
        self._store = store
        self._readiness = readiness_service
        self._readiness_context = readiness_context
        self._clock = clock or (lambda: int(time.time() * 1000))
        self._wake_worker = wake_worker or (lambda: None)
        self._coordinator_factory = coordinator_factory
        self._handlers: dict[WorkflowCommandKind, Callable] = {
            WorkflowCommandKind.START_NODE: self._handle_start_node,
            WorkflowCommandKind.RETRY_NODE: self._handle_retry_node,
            WorkflowCommandKind.PAUSE_RUN: self._handle_run_scheduling,
            WorkflowCommandKind.RESUME_RUN: self._handle_run_scheduling,
            WorkflowCommandKind.CANCEL_NODE: self._handle_cancel_node,
            WorkflowCommandKind.CANCEL_RUN: self._handle_cancel_run,
            WorkflowCommandKind.RESOLVE_HUMAN_TASK: self._handle_resolve_human_task,
            WorkflowCommandKind.EXTEND_BUDGET: self._handle_extend_budget,
            WorkflowCommandKind.RECONCILE_RUN: self._handle_reconcile_run,
            WorkflowCommandKind.ARCHIVE_RUN: self._handle_archive_run,
            WorkflowCommandKind.REBIND_NODE: self._handle_rebind_node,
            WorkflowCommandKind.FORK_REVISION: self._handle_fork_revision,
        }

    # ------------------------------------------------------------ public

    def submit(self, request: CommandRequest) -> CommandReceipt:
        if not request.team_id:
            raise TeamScopeMismatchError("teamId 缺失")
        if not request.idempotency_key:
            raise WorkflowCommandError("idempotencyKey 缺失")

        run = self._store.get_run(request.run_id)
        if run is None:
            raise RunNotFoundError(request.run_id)
        if run.team_id != request.team_id:
            raise TeamScopeMismatchError(
                f"run {request.run_id} 属于 {run.team_id}，请求 teamId={request.team_id}"
            )

        if run.workflow_id == ROUND_WORKFLOW_ID and request.command not in _READ_ONLY_COMMANDS:
            from .autonomous_round import round_write_authorized

            if not round_write_authorized(request.team_id, request.run_id, request.command.value):
                raise CommandForbiddenError("command_forbidden")

        request_hash = request.request_hash()
        existing = self._store.get_command_by_idempotency(request.run_id, request.idempotency_key)
        if existing is not None:
            return self._replay(existing, request_hash)

        if request.expected_run_version != run.run_version:
            raise RunVersionConflictError(
                f"expected {request.expected_run_version}, current {run.run_version}"
            )

        if request.command not in _READ_ONLY_COMMANDS:
            # Plan §6.3: a run whose pinned definition cannot be honored never
            # executes a stale mutation — every non-read-only command
            # fail-closes after the runVersion CAS, before any handler runs.
            self._assert_pinned_definition_for_mutation(run)

        authorized_operator_id = ""
        if request.command in _OPERATOR_ONLY_COMMANDS:
            authorized_operator_id = self._authorize_operator(request)

        if request.command in _KNOWLEDGE_FLOW_COMMANDS:
            # The knowledge sideflow service owns its own single-writer
            # transactions, so these handlers run OUTSIDE a command-service
            # ledger transaction (no attempt, no runVersion bump on the
            # parent) and reuse the sideflow's idempotency instead.
            return self._handle_knowledge_flow_command(request)

        handler = self._handlers.get(request.command)
        if handler is None:
            raise WorkflowCommandError(
                f"command {request.command.value} 尚未接入"
            )

        # Recovery artifacts are materialized before a fresh readiness read so
        # the same visible retry command can repair an old accepted handoff and
        # immediately evaluate the successor against the canonical authority.
        try:
            prepared_artifact = prepare_command_human_acceptance_artifact(
                store=self._store,
                run=run,
                request=request,
            )
        except KnowledgeAcceptanceArtifactError as exc:
            raise WorkflowCommandError(str(exc)) from exc
        completed_project_task_recovery = None
        if request.command is WorkflowCommandKind.RECONCILE_RUN:
            # The project task store is an external authority.  Read and
            # validate its completed result before opening the Ledger writer
            # transaction; the handler repeats every Ledger-local predicate.
            from .completed_project_task_recovery import (
                find_completed_project_task_recovery,
            )

            completed_project_task_recovery = find_completed_project_task_recovery(
                self._store,
                run=run,
            )

        if request.command in _ATTEMPT_CREATING_COMMANDS:
            if not request.node_id:
                raise WorkflowCommandError(f"{request.command.value} 需要 nodeId")
            readiness = self._readiness.evaluate(
                team_id=request.team_id,
                run_id=request.run_id,
                node_id=request.node_id,
                context=self._readiness_context(),
                use_cache=False,
            )
            if not readiness.ready:
                self._refresh_blocked_problem_before_refusal(run, request, readiness)
                raise NodeNotReadyError(readiness, run.run_version)
        if request.command is WorkflowCommandKind.RESOLVE_HUMAN_TASK:
            future = self._store.submit(
                lambda uow: self._handle_resolve_human_task(
                    uow,
                    request,
                    request_hash,
                    prepared_artifact,
                ),
                force_flush=True,
            )
        elif request.command is WorkflowCommandKind.RETRY_NODE:
            future = self._store.submit(
                lambda uow: self._handle_retry_node(
                    uow,
                    request,
                    request_hash,
                    prepared_artifact,
                ),
                force_flush=True,
            )
        elif request.command is WorkflowCommandKind.RECONCILE_RUN:
            future = self._store.submit(
                lambda uow: self._handle_reconcile_run(
                    uow,
                    request,
                    request_hash,
                    prepared_artifact,
                    completed_project_task_recovery,
                ),
                force_flush=True,
            )
        elif run.workflow_id in {OPERATOR_WORKFLOW_ID, OPERATOR_BASELINE_WORKFLOW_ID} and (
            request.command is WorkflowCommandKind.CANCEL_RUN
            or (request.command is WorkflowCommandKind.CANCEL_NODE
                and request.node_id in {"operator_execution", "operator_baseline"})
        ):
            from ..operator_optimization.store import gpu_trial_start_lock

            cancel_args = (
                {"operator_id": authorized_operator_id}
                if request.command is WorkflowCommandKind.CANCEL_RUN else {}
            )
            # Keep the fence through commit. A GPU child admitted before this
            # point can complete and settle, but no later child may launch.
            with gpu_trial_start_lock(self._store.path, request.run_id):
                receipt = self._store.submit(
                    lambda uow: handler(uow, request, request_hash, **cancel_args),
                    force_flush=True,
                ).result()
            if request.command is WorkflowCommandKind.CANCEL_RUN and receipt.status == "accepted":
                self._close_cancel_run_inflight_turns(request.run_id)
            return receipt
        elif request.command in {
            WorkflowCommandKind.CANCEL_RUN, WorkflowCommandKind.ARCHIVE_RUN,
            WorkflowCommandKind.PAUSE_RUN, WorkflowCommandKind.RESUME_RUN,
        }:
            future = self._store.submit(
                lambda uow: handler(
                    uow, request, request_hash, operator_id=authorized_operator_id,
                ),
                force_flush=True,
            )
        else:
            future = self._store.submit(
                lambda uow: handler(uow, request, request_hash),
                force_flush=True,
            )
        receipt = future.result(timeout=30)
        if request.command is WorkflowCommandKind.CANCEL_RUN and receipt.status == "accepted":
            # Post-commit, best-effort fast path: the durable cleanup intent
            # was committed with the command and the resident outbox worker
            # remains the retry/terminal-confirmation path. Never runs inside
            # the ledger transaction and never touches the receipt.
            # Replay returns earlier via the idempotency lookup, so a replayed
            # cancel_run cannot re-run this side effect.
            self._close_cancel_run_inflight_turns(request.run_id)
        return receipt

    def _refresh_blocked_problem_before_refusal(
        self, run: Any, request: CommandRequest, readiness: Any
    ) -> None:
        """Refresh a stale blocked reason when a refused retry reveals blockers.

        ``sync_run_blocked`` early-returns for runs that are already blocked,
        so a run first wedged by a different precheck (e.g.
        budget_precheck_insufficient) keeps that stale reason forever even
        after readiness now fails on a different, recoverable blocker.  The
        recovery offers (``succeeded_node_rerun_target``) key off exactly this
        projection, so the stale reason hides the "rerun evidence_relations"
        escape hatch and the operator is deadlocked: the retry is refused 412
        while the rerun offer never projects as available.

        The refresh reuses the worker's ``auto_advance_not_ready`` problem
        shape so single-blocker details satisfy the rerun mapping's exact
        match.  It is a pure projection update on the already-blocked run:
        no attempt, no run_version bump, no event.  The blocked status is
        re-verified inside the transaction so a concurrent unblock can never
        be pulled back to blocked.  Best-effort: any failure is swallowed —
        the NodeNotReadyError refusal semantics are untouched.  Idempotent:
        identical current and new problems skip the write.
        """
        if str(run.status) != "blocked" or not request.node_id:
            return
        blockers = tuple(getattr(readiness, "blockers", ()) or ())
        if not blockers:
            return
        problem = {
            "code": "auto_advance_not_ready",
            "detail": "; ".join(
                str(getattr(blocker, "code", "") or "") for blocker in blockers
            ),
        }
        try:
            current = json.loads(str(run.blocked_problem_json or "") or "{}")
        except (TypeError, ValueError):
            current = {}
        if (
            isinstance(current, dict)
            and str(current.get("code") or "") == problem["code"]
            and str(current.get("detail") or "") == problem["detail"]
        ):
            return
        problem_json = json.dumps(problem, ensure_ascii=False)

        def refresh(uow):
            current_run = uow.repository.get_run(request.run_id)
            if current_run is None or str(current_run.status) != "blocked":
                return False
            return uow.repository.update_run_status(
                request.run_id,
                request.team_id,
                str(current_run.status),
                self._clock(),
                active_node_id=request.node_id,
                blocked_problem_json=problem_json,
            )

        try:
            self._store.submit(refresh, force_flush=True).result(timeout=30)
        except Exception:  # noqa: BLE001 - refresh must never mask the refusal
            logger.exception(
                "blocked_problem refresh failed on refused retry: runId=%s nodeId=%s",
                request.run_id,
                request.node_id,
            )

    def _authorize_operator(self, request: CommandRequest) -> str:
        """Authorize high-impact commands from server request context only.

        Client body ``requestedBy`` must never self-declare operator authority.
        Privileged roles are required for high-impact commands.
        """
        from .operator_authorization import current_server_operator
        from .operator_permissions import (
            operator_has_privileged_role,
            require_operator_permission,
        )

        context = current_server_operator()
        if context is None or not context.operator_id:
            raise CommandForbiddenError("command_forbidden")
        # Body may carry a display actor, but a forged operator id that disagrees
        # with the server context is rejected.
        actor = request.requested_by
        body_type = str(getattr(actor, "actor_type", "") or "").lower()
        body_id = str(getattr(actor, "actor_id", "") or "").strip()
        if body_type in {"operator", "user"} and body_id and body_id != context.operator_id:
            raise CommandForbiddenError("command_forbidden")
        try:
            require_operator_permission(
                operator_id=context.operator_id,
                roles=context.roles,
                command=request.command.value,
            )
        except PermissionError as exc:
            raise CommandForbiddenError("command_forbidden") from exc
        if (
            request.command is WorkflowCommandKind.ARCHIVE_RUN
            and not operator_has_privileged_role(context.roles)
        ):
            raise CommandForbiddenError("command_forbidden")

        return context.operator_id

    # ------------------------------------------------ cancel_run turn closure

    def _close_cancel_run_inflight_turns(self, run_id: str) -> None:
        """Best-effort fast stop of turns owned by a cancelled run.

        Runs strictly AFTER the ledger transaction committed: stopping a turn
        performs chat IO, takes the session chat-state lock and republishes
        the detail projection, none of which may run inside the single-writer
        SQLite transaction or under the 30s submit future timeout.

        Failures are logged and swallowed here because the cancel command must
        stay successful; the command transaction also writes a durable outbox
        intent, which is retried by ``CancelRunCleanupWorker``. This fast path
        deliberately does not acknowledge that intent.
        Idempotency: replayed cancel_run commands return at the idempotency
        lookup before this hook, and turns already carrying a terminal
        snapshot are skipped, so repeats are natural no-ops.
        """
        scope = _CancelRunExecutionScope()
        try:
            pairs = _collect_cancel_run_turn_pairs(run_id, store=self._store, execution_scope=scope)
        except Exception:  # noqa: BLE001 - side effect must never break the command
            logger.exception(
                "cancel_run turn closure could not read the run record: runId=%s",
                run_id,
            )
            return
        for meeting in scope.meetings:
            try:
                _close_cancel_run_meeting(meeting)
            except Exception:  # noqa: BLE001 - isolate native meeting stop failures
                logger.exception("cancel_run meeting closure failed: runId=%s roomId=%s roundId=%s",
                                 run_id, meeting["roomId"], meeting["roundId"])
        from core.web.services import session_service

        outcomes: list[dict[str, str]] = []
        for session_id, turn_id in pairs:
            try:
                outcome = _close_cancel_run_turn(session_service, session_id, turn_id)
            except Exception:  # noqa: BLE001 - per-turn isolation
                logger.exception(
                    "cancel_run turn closure failed: runId=%s sessionId=%s turnId=%s",
                    run_id,
                    session_id,
                    turn_id,
                )
                continue
            outcomes.append(
                {"sessionId": session_id, "turnId": turn_id, "outcome": outcome}
            )
        if outcomes:
            logger.info(
                "cancel_run closed in-flight turns: runId=%s outcomes=%s",
                run_id,
                outcomes,
            )

    # ------------------------------------------------ knowledge sideflow

    def _handle_knowledge_flow_command(self, request: CommandRequest) -> CommandReceipt:
        if request.command is WorkflowCommandKind.ENSURE_KNOWLEDGE_COLLECTION:
            return self._handle_ensure_knowledge_collection(request)
        return self._handle_inspect_knowledge_collection(request)

    def _handle_ensure_knowledge_collection(
        self, request: CommandRequest
    ) -> CommandReceipt:
        """Ensure (idempotently) one knowledge invocation for the parent run.

        The parent run's version/status/active node never move; the sideflow
        service owns the child-run transaction and appends the only parent
        event.  A replayed request returns the SAME invocation without a
        second child run.

        The knowledge child workflow is part of the canonical architecture.
        """
        from .knowledge_capability import normalize_root_ids
        from .knowledge_sideflow_service import (
            KnowledgeSideflowError,
            ensure_knowledge_invocation,
        )

        run = self._store.get_run(request.run_id)
        if run is None:
            raise RunNotFoundError(request.run_id)
        if str(run.status) in _KNOWLEDGE_TERMINAL_RUN_STATUSES:
            raise CommandNotAllowedError(
                f"run {request.run_id} 已结束，不能发起知识搜集"
            )
        payload = dict(request.payload or {})
        question_id = str(payload.get("questionId") or "").strip()
        if not question_id:
            raise KnowledgeCommandError(
                "ensure_knowledge_collection 需要 questionId",
                code="invalid_request",
            )
        parent_node_id = str(request.node_id or run.active_node_id or "").strip()
        if not parent_node_id:
            raise KnowledgeCommandError(
                "ensure_knowledge_collection 需要 nodeId（或 run 存在 activeNode）",
                code="invalid_request",
            )
        self._assert_node_in_pinned_definition(run, parent_node_id)
        try:
            parent_attempt = int(payload.get("parentAttempt") or 1)
        except (TypeError, ValueError):
            parent_attempt = 1
        managed_root_ids = normalize_root_ids(payload.get("managedSourceRootIds"))
        search_envelope = _normalized_search_envelope(payload.get("searchEnvelope"))
        if "searchEnvelope" not in payload:
            # The frontend's default action names a question. Resolve its
            # search scope from the exact completed attempt, not a UI guess.
            from .knowledge_sideflow_trigger import (
                _problem_keywords,
                problem_artifact_for_collection,
            )

            problem_attempt = self._store.latest_attempt(run.run_id, "problem_understanding")
            if problem_attempt is not None and problem_attempt.status == "succeeded":
                artifact = problem_artifact_for_collection(
                    team_id=run.team_id, run_id=run.run_id,
                    node_run_id=problem_attempt.node_run_id,
                )
                if artifact is not None:
                    search_envelope = {
                        "keywords": _problem_keywords(artifact["payload"]),
                        "evidenceTypes": [], "timeWindow": {},
                    }
        scope = {
            "questionId": question_id.strip().upper(),
            "projectId": str(run.project_id or ""),
            "managedSourceRootIds": managed_root_ids,
        }
        try:
            outcome = ensure_knowledge_invocation(
                self._store,
                parent_run_id=request.run_id,
                parent_node_id=parent_node_id,
                question_id=question_id,
                scope=scope,
                search_envelope=search_envelope,
                requirements=_normalized_requirements(payload.get("requirements")),
                source_policy_version=_normalized_source_policy_version(
                    payload.get("sourcePolicyVersion")
                ),
                parent_node_run_id=str(payload.get("parentNodeRunId") or ""),
                parent_attempt=parent_attempt,
                source_manifest_ref=str(payload.get("sourceManifestRef") or ""),
                managed_source_root_ids=managed_root_ids,
                wake_worker=self._wake_worker,
            )
        except KnowledgeSideflowError as exc:
            raise KnowledgeCommandError(str(exc), code=exc.code) from exc
        invocation = outcome["invocation"]
        fresh = self._store.get_run(request.run_id)
        return CommandReceipt(
            command_id=new_id("cmd"),
            run_id=request.run_id,
            status="accepted",
            # The parent runVersion is intentionally unchanged.
            accepted_run_version=int(run.run_version),
            idempotency_key=request.idempotency_key,
            latest_event_sequence=int(fresh.last_event_sequence) if fresh else 0,
            result={
                "invocationId": str(invocation.invocation_id),
                "childRunId": str(
                    outcome.get("childRunId")
                    or invocation.knowledge_child_run_id
                    or ""
                ),
                "replayed": bool(outcome.get("replayed")),
                "reused": bool(outcome.get("reused")),
                "invocationStatus": str(invocation.status),
                "handoffState": str(invocation.handoff_state),
                "managedSourceRootIds": managed_root_ids,
            },
        )

    def _handle_inspect_knowledge_collection(
        self, request: CommandRequest
    ) -> CommandReceipt:
        """Read-only knowledge invocation inspection for the parent run."""
        from core.research.workflow.knowledge_sideflow_definition import (
            KNOWLEDGE_SIDEFLOW_NODE_IDS,
        )
        run = self._store.get_run(request.run_id)
        if run is None:
            raise RunNotFoundError(request.run_id)
        payload = dict(request.payload or {})
        invocation_id = str(payload.get("invocationId") or "").strip()
        store = self._store
        if invocation_id:
            invocation = store.read(
                lambda repo: repo.get_knowledge_invocation(invocation_id)
            )
            if invocation is None or str(invocation.parent_run_id) != request.run_id:
                raise KnowledgeCommandError(
                    f"knowledge invocation {invocation_id} 不属于 run {request.run_id}",
                    code="unknown_invocation",
                )
            invocations = [invocation]
        else:
            invocations = store.read(
                lambda repo: repo.list_knowledge_invocations_for_parent(request.run_id)
            )

        invocation_views = [self._inspect_invocation(item) for item in invocations]
        child_view: dict[str, Any] | None = None
        selected = invocation_views[0] if invocation_views else None
        if selected is None:
            recovery_actions: list[str] = ["ensure_knowledge_collection"]
        else:
            child_view = self._inspect_child_run(
                str(selected["childRunId"] or ""), KNOWLEDGE_SIDEFLOW_NODE_IDS
            )
            recovery_actions = _knowledge_recovery_actions(selected, child_view)
        return CommandReceipt(
            command_id=new_id("cmd"),
            run_id=request.run_id,
            status="accepted",
            accepted_run_version=int(run.run_version),
            idempotency_key=request.idempotency_key,
            latest_event_sequence=int(run.last_event_sequence),
            result={
                "invocationId": invocation_id or (
                    str(selected["invocationId"]) if selected else ""
                ),
                "invocations": invocation_views,
                "childRun": child_view,
                "recoveryActions": recovery_actions,
            },
        )

    def _inspect_invocation(self, invocation: Any) -> dict[str, Any]:
        error: dict[str, Any] | None = None
        raw_error = str(getattr(invocation, "error_json", "") or "")
        if raw_error:
            try:
                parsed = json.loads(raw_error)
                error = dict(parsed) if isinstance(parsed, Mapping) else {"detail": raw_error}
            except (TypeError, ValueError, json.JSONDecodeError):
                error = {"detail": raw_error}
        return {
            "invocationId": str(invocation.invocation_id),
            "parentRunId": str(invocation.parent_run_id),
            "parentNodeId": str(invocation.parent_node_id),
            "parentNodeRunId": str(invocation.parent_node_run_id or ""),
            "parentAttempt": int(invocation.parent_attempt or 1),
            "questionId": str(invocation.question_id),
            "status": str(invocation.status),
            "handoffState": str(invocation.handoff_state),
            "childRunId": str(invocation.knowledge_child_run_id or ""),
            "knowledgePackageRef": str(invocation.knowledge_package_ref or ""),
            "packageContentHash": str(invocation.package_content_hash or ""),
            "sourcePolicyVersion": str(invocation.source_policy_version or ""),
            "error": error,
            "createdAtMs": int(invocation.created_at_ms or 0),
            "updatedAtMs": int(invocation.updated_at_ms or 0),
        }

    def _inspect_child_run(
        self, child_run_id: str, node_ids: tuple[str, ...]
    ) -> dict[str, Any] | None:
        if not child_run_id:
            return None
        store = self._store
        child = store.get_run(child_run_id)
        if child is None:
            return None
        nodes: dict[str, Any] = {}
        for node_id in node_ids:
            latest = store.latest_attempt(child_run_id, node_id)
            nodes[node_id] = {
                "attempt": int(latest.attempt) if latest else 0,
                "status": str(latest.status) if latest else "not_started",
                "nodeRunId": str(latest.node_run_id) if latest else None,
            }
        artifact_count = store.read(
            lambda repo: repo.execute(
                "SELECT COUNT(*) FROM artifact_receipts WHERE run_id = ?",
                (child_run_id,),
            ).fetchone()[0]
        )
        try:
            limits = json.loads(child.safety_limits_json or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            limits = {}
        return {
            "runId": child.run_id,
            "workflowId": child.workflow_id,
            "status": child.status,
            "activeNodeId": child.active_node_id,
            "runVersion": int(child.run_version),
            "nodes": nodes,
            "sourceCount": int(artifact_count or 0),
            "budget": dict(limits) if isinstance(limits, Mapping) else {},
            "completionKind": str(child.completion_kind or ""),
            "terminalReason": str(child.terminal_reason or ""),
        }

    def _assert_pinned_definition_for_mutation(self, run: Any) -> None:
        """Fail closed unless the run's exact pinned definition resolves."""
        from core.research.workflow.definition_registry import (
            WorkflowDefinitionRegistryError,
            resolve_definition,
        )

        workflow_id = str(getattr(run, "workflow_id", "") or "").strip()
        version_id = str(getattr(run, "workflow_version_id", "") or "").strip()
        run_id = str(getattr(run, "run_id", "") or "")
        if not version_id:
            raise WorkflowDefinitionUnavailableError(
                f"run {run_id} 缺少 workflowVersionId；拒绝执行 mutation 命令"
            )
        try:
            resolve_definition(
                workflow_id=workflow_id,
                workflow_version_id=version_id,
                structure_hash=str(getattr(run, "structure_hash", "") or "").strip(),
                run_id=run_id,
            )
        except WorkflowDefinitionRegistryError as exc:
            raise WorkflowDefinitionUnavailableError(
                f"run {run_id} 的钉住定义无法解析（workflowId={workflow_id} "
                f"workflowVersionId={version_id} "
                f"structureHash={str(getattr(run, 'structure_hash', '') or '') or '<absent>'}）："
                f"{exc}；拒绝执行任何 mutation 命令"
            ) from exc

    def _assert_node_in_pinned_definition(self, run: Any, node_id: str) -> None:
        from core.research.workflow.definition_registry import (
            WorkflowDefinitionRegistryError,
            resolve_definition_for_run_record,
        )

        try:
            resolve_definition_for_run_record(
                {
                    "runId": run.run_id,
                    "workflowId": run.workflow_id,
                    "workflowVersionId": run.workflow_version_id,
                    "structureHash": run.structure_hash,
                    "completedNodeIds": [node_id],
                    "runtimeCurrentNodeIds": [],
                },
                expected_node_ids=[node_id],
            )
        except WorkflowDefinitionRegistryError as exc:
            raise KnowledgeCommandError(
                f"node {node_id} 不属于 run {run.run_id} 冻结的工作流定义",
                code="unknown_node",
            ) from exc

    def _replay(self, existing: Any, request_hash: str) -> CommandReceipt:
        if existing.request_hash != request_hash:
            raise IdempotencyConflictError()
        if existing.result_json:
            payload = json.loads(existing.result_json)
            result = payload.get("result")
            return CommandReceipt(
                command_id=str(payload.get("commandId") or ""),
                run_id=str(payload.get("runId") or ""),
                status=str(payload.get("status") or ""),
                accepted_run_version=payload.get("acceptedRunVersion"),
                idempotency_key=str(payload.get("idempotencyKey") or ""),
                latest_event_sequence=int(payload.get("latestEventSequence") or 0),
                result=dict(result) if isinstance(result, Mapping) else None,
            )
        return CommandReceipt(
            command_id=existing.command_id,
            run_id=existing.run_id,
            status=existing.status,
            accepted_run_version=existing.accepted_run_version,
            idempotency_key=existing.idempotency_key,
            latest_event_sequence=0,
        )

    # ------------------------------------------------------- handlers

    def _handle_run_scheduling(
        self, uow, request: CommandRequest, request_hash: str, *, operator_id: str,
    ) -> CommandReceipt:
        from core.research.workflow.transitions import can_pause_run
        from .dispatch_governance import _commit_pause, resume_paused_run

        run = uow.repository.get_run(request.run_id)
        if run is None:
            raise RunNotFoundError(request.run_id)
        pausing = request.command is WorkflowCommandKind.PAUSE_RUN
        if request.node_id:
            raise WorkflowCommandError("run scheduling commands do not take nodeId")
        if pausing:
            if run.status not in {RunStatus.RUNNING.value, RunStatus.WAITING_HUMAN.value} or not can_pause_run(RunStatus(run.status)):
                raise CommandNotAllowedError("only live scheduling can be paused")
            if not uow.repository.list_attempts(request.run_id):
                raise CommandNotAllowedError("run has not started scheduling")
        elif run.status != RunStatus.PAUSED.value:
            raise CommandNotAllowedError("only a paused run can be resumed")
        now_ms = self._clock()
        accepted_version, sequence = _bump(uow, request, event_count=1, now_ms=now_ms)
        command_id = new_id("cmd")
        uow.repository.insert_command(_command_record(
            command_id=command_id, request=request, request_hash=request_hash,
            accepted_run_version=accepted_version, now_ms=now_ms,
        ))
        uow.repository.insert_event(_event_record(
            run_id=request.run_id, sequence=sequence, event_id=new_id("evt"),
            run_version=accepted_version, event_type="command_accepted",
            correlation_id=request.idempotency_key,
            payload={"commandId": command_id, "command": request.command.value},
            now_ms=now_ms,
        ))
        # Re-read after CAS so governance events quote the accepted version.
        run = uow.repository.get_run(request.run_id)
        if pausing:
            changed = _commit_pause(uow.repository, run=run, problem={
                "code": "operator_paused", "pauseKind": "operator",
                "detail": str(request.payload.get("reason") or "operator paused scheduling")[:500],
            }, now_ms=now_ms, actor_id=operator_id, actor_type="operator")
        else:
            target = RunStatus.WAITING_HUMAN if uow.repository.list_pending_human_tasks(request.run_id) else RunStatus.RUNNING
            changed = resume_paused_run(uow.repository, run_id=request.run_id,
                team_id=request.team_id, now_ms=now_ms, actor_id=operator_id,
                actor_type="operator", target=target)
            uow.after_commit(self._wake_worker)
        if not changed:
            raise CommandNotAllowedError("run scheduling changed before acceptance")
        return _receipt(uow, request, command_id, accepted_version, sequence + 1, now_ms)

    def _handle_start_node(
        self, uow, request: CommandRequest, request_hash: str
    ) -> CommandReceipt:
        node_id = request.node_id
        now_ms = self._clock()
        latest = uow.repository.latest_attempt(request.run_id, node_id)
        if latest is not None and latest.status in (
            NodeAttemptStatus.STARTING.value,
            NodeAttemptStatus.DISPATCHING.value,
            NodeAttemptStatus.RUNNING.value,
            NodeAttemptStatus.WAITING_HUMAN.value,
        ):
            raise CommandNotAllowedError("该节点已有进行中的 attempt")
        attempt = (latest.attempt + 1) if latest is not None else 1
        node_run_id = f"nr-{request.run_id}-{node_id}-a{attempt}"
        command_id = new_id("cmd")

        bumped = _bump(uow, request, event_count=2, now_ms=now_ms)
        accepted_version, sequence = bumped

        run = uow.repository.get_run(request.run_id)
        if run is None:
            raise RunNotFoundError(request.run_id)
        definition = _definition_for_ledger_run(run, expected_node_ids=[node_id])
        node_spec = next(item for item in definition.nodes if item.nodeId == node_id)
        binding_snapshot_id = _binding_snapshot_id(uow, request.run_id, node_id)
        uow.repository.insert_command(
            _command_record(
                command_id=command_id,
                request=request,
                request_hash=request_hash,
                accepted_run_version=accepted_version,
                now_ms=now_ms,
            )
        )
        uow.repository.insert_attempt(
            _attempt_record(
                node_run_id=node_run_id,
                run_id=request.run_id,
                node_id=node_id,
                attempt=attempt,
                status=NodeAttemptStatus.STARTING.value,
                command_id=command_id,
                input_snapshot_hash=_input_snapshot_hash(uow, request.run_id),
                started_at_ms=now_ms,
                retry_of_node_run_id=latest.node_run_id if latest else None,
                binding_snapshot_id=binding_snapshot_id,
                actor_kind=node_spec.actorKind.value,
            )
        )
        uow.repository.insert_outbox(
            _graph_dispatch_record(
                uow=uow,
                run=run,
                attempt=_node_attempt_for_dispatch(
                    node_run_id=node_run_id,
                    run_id=request.run_id,
                    node_id=node_id,
                    attempt=attempt,
                    binding_snapshot_id=binding_snapshot_id,
                    actor_kind=node_spec.actorKind.value,
                ),
                command_id=command_id,
                now_ms=now_ms,
            )
        )
        uow.repository.insert_event(
            _event_record(
                run_id=request.run_id,
                sequence=sequence - 1,
                event_id=new_id("evt"),
                run_version=accepted_version,
                event_type="command_accepted",
                correlation_id=request.idempotency_key,
                payload={
                    "commandId": command_id,
                    "nodeId": node_id,
                    "expectedRunVersion": request.expected_run_version,
                    "acceptedRunVersion": accepted_version,
                },
                now_ms=now_ms,
            )
        )
        uow.repository.insert_event(
            _event_record(
                run_id=request.run_id,
                sequence=sequence,
                event_id=new_id("evt"),
                run_version=accepted_version,
                event_type="node_starting",
                correlation_id=request.idempotency_key,
                payload={"nodeRunId": node_run_id, "nodeId": node_id, "attempt": attempt},
                now_ms=now_ms,
            )
        )
        uow.repository.update_run_status(
            request.run_id,
            request.team_id,
            RunStatus.RUNNING.value,
            now_ms,
            active_node_id=node_id,
        )
        uow.after_commit(self._wake_worker)
        return _receipt(uow, request, command_id, accepted_version, sequence, now_ms)

    def _handle_retry_node(
        self,
        uow,
        request: CommandRequest,
        request_hash: str,
        prepared_artifact: PreparedHumanAcceptanceArtifact | None = None,
    ) -> CommandReceipt:
        from .command_offers.retry_node import succeeded_node_rerun_available

        node_id = request.node_id
        latest = uow.repository.latest_attempt(request.run_id, node_id)
        if latest is None:
            raise CommandNotAllowedError("该节点没有可重试的 attempt")
        run = uow.repository.get_run(request.run_id)
        if run is None:
            raise RunNotFoundError(request.run_id)
        if latest.status not in (
            NodeAttemptStatus.FAILED.value,
            NodeAttemptStatus.BLOCKED.value,
            NodeAttemptStatus.CANCELLED.value,
        ) and not succeeded_node_rerun_available(
            node_id=node_id, latest=latest, run=run
        ):
            raise CommandNotAllowedError(f"attempt {latest.status} 不可重试")
        persist_prepared_human_acceptance_artifact(
            uow,
            run=run,
            prepared=prepared_artifact,
            now_ms=self._clock(),
        )
        receipt = self._handle_start_node(uow, request, request_hash)
        # Successful upstream reruns must preserve their completed ancestry:
        # source task replay uses it to distinguish regeneration from recovery
        # of a timed-out task whose side effects already completed.
        if latest.status != NodeAttemptStatus.SUCCEEDED.value:
            uow.repository.update_attempt_status(
                latest.node_run_id,
                NodeAttemptStatus.STALE.value,
                self._clock(),
            )
        return receipt

    def _handle_cancel_node(self, uow, request: CommandRequest, request_hash: str) -> CommandReceipt:
        node_id = request.node_id
        latest = uow.repository.latest_attempt(request.run_id, node_id)
        if latest is None or latest.status not in (
            NodeAttemptStatus.STARTING.value,
            NodeAttemptStatus.DISPATCHING.value,
            NodeAttemptStatus.RUNNING.value,
            NodeAttemptStatus.WAITING_HUMAN.value,
            NodeAttemptStatus.BLOCKED.value,
        ):
            raise CommandNotAllowedError("该节点没有可取消的 attempt")
        now_ms = self._clock()
        command_id = new_id("cmd")
        bumped = _bump(uow, request, event_count=1, now_ms=now_ms)
        accepted_version, sequence = bumped
        uow.repository.insert_command(
            _command_record(
                command_id=command_id,
                request=request,
                request_hash=request_hash,
                accepted_run_version=accepted_version,
                now_ms=now_ms,
            )
        )
        uow.repository.update_attempt_status(
            latest.node_run_id,
            NodeAttemptStatus.CANCELLED.value,
            now_ms,
            finished_at_ms=now_ms,
        )
        uow.repository.insert_event(
            _event_record(
                run_id=request.run_id,
                sequence=sequence,
                event_id=new_id("evt"),
                run_version=accepted_version,
                event_type="node_blocked",
                correlation_id=request.idempotency_key,
                payload={"nodeRunId": latest.node_run_id, "nodeId": node_id, "cancelled": True},
                now_ms=now_ms,
            )
        )
        return _receipt(uow, request, command_id, accepted_version, sequence, now_ms)

    def _handle_cancel_run(
        self, uow, request: CommandRequest, request_hash: str, *, operator_id: str,
    ) -> CommandReceipt:
        now_ms = self._clock()
        run = uow.repository.get_run(request.run_id)
        require_run_transition(RunStatus(run.status), RunStatus.CANCELLED)
        if run.workflow_id == ROUND_WORKFLOW_ID:
            # The U2 service owns native turns. Fence this round's SYSTEM
            # dispatch and any in-flight Ledger commit in this transaction.
            for attempt in uow.repository.list_attempts(run.run_id):
                uow.repository.cancel_outbox_by_node_run(attempt.node_run_id, now_ms)
                if can_transition_node_attempt(
                    NodeAttemptStatus(attempt.status), NodeAttemptStatus.CANCELLED,
                ):
                    uow.repository.update_attempt_status(
                        attempt.node_run_id, NodeAttemptStatus.CANCELLED.value,
                        now_ms, finished_at_ms=now_ms,
                    )

        command_id = new_id("cmd")
        bumped = _bump(uow, request, event_count=1, now_ms=now_ms)
        accepted_version, sequence = bumped
        uow.repository.insert_command(
            _command_record(
                command_id=command_id,
                request=request,
                request_hash=request_hash,
                accepted_run_version=accepted_version,
                now_ms=now_ms,
            )
        )
        # Cancellation and session-turn stopping are separate state machines.
        # Persist the cleanup intent in this same transaction so a process
        # crash after the run transition cannot lose the stop request. The
        # resident workflow outbox tick retries the external session side
        # effect and acknowledges only after terminal snapshot verification.
        from .cancel_run_cleanup import build_cancel_run_cleanup_record

        uow.repository.insert_outbox(
            build_cancel_run_cleanup_record(
                run_id=request.run_id,
                command_id=command_id,
                now_ms=now_ms,
            )
        )
        uow.after_commit(self._wake_worker)
        uow.repository.update_run_status(
            request.run_id,
            request.team_id,
            RunStatus.CANCELLED.value,
            now_ms,
            # Cancellation is an audit settlement: it keeps the node the run
            # was cancelled at (recover_round re-checks it), unlike success
            # and dispatch-failure settlements which clear the pointer.
            active_node_id=str(run.active_node_id or ""),
            completion_kind="cancelled",
            terminal_reason=str(request.payload.get("reason") or "operator cancelled"),
        )
        from .knowledge_sideflow_service import record_knowledge_sideflow_child_failure

        record_knowledge_sideflow_child_failure(
            uow, run_id=request.run_id, outcome="cancelled", now_ms=now_ms,
        )
        uow.repository.insert_event(
            _event_record(
                run_id=request.run_id,
                sequence=sequence,
                event_id=new_id("evt"),
                run_version=accepted_version,
                event_type="run_blocked",
                correlation_id=request.idempotency_key,
                payload={"cancelled": True, "reason": str(request.payload.get("reason") or "")},
                now_ms=now_ms,
            )
        )
        from .scientific_semantic_ledger import (
            CHALLENGE_CUP_WORKFLOW_ID,
            append_scientific_semantic_record_in_uow,
        )

        if run.workflow_id == CHALLENGE_CUP_WORKFLOW_ID:
            from core.research.workflow.contracts.challenge_cup_stage_one_v3 import (
                ActivityExecution,
                ScientificSemanticRecord,
            )

            semantic_record = append_scientific_semantic_record_in_uow(
                uow,
                run_id=request.run_id,
                record_ref=f"execution:{command_id}:cancelled",
                subject_ref=request.run_id,
                semantic=ScientificSemanticRecord(execution=ActivityExecution(
                    status="cancelled",
                    cancelledByAgentRef=operator_id,
                    terminationReasonCode="operator_cancelled",
                )),
                actor_type="person",
                actor_ref=operator_id,
                recorded_at_ms=now_ms,
            )
            sequence = semantic_record["sequence"]
        return _receipt(uow, request, command_id, accepted_version, sequence, now_ms)

    def _handle_resolve_human_task(
        self,
        uow,
        request: CommandRequest,
        request_hash: str,
        prepared_artifact: PreparedHumanAcceptanceArtifact | None = None,
    ) -> CommandReceipt:
        task_id = str(request.payload.get("taskId") or "")
        decision = str(request.payload.get("decision") or "")
        if not task_id or decision not in ("accept", "reject", "revise"):
            raise WorkflowCommandError("resolve_human_task 需要 taskId 和 decision(accept/reject/revise)")
        row = uow.repository.get_human_task(task_id)
        if row is None:
            raise HumanTaskNotFoundError(task_id)
        if str(row[1]) != request.run_id:
            raise TeamScopeMismatchError("human task 不属于该 run")
        now_ms = self._clock()
        target = {
            "accept": HumanTaskStatus.ACCEPTED.value,
            "reject": HumanTaskStatus.REJECTED.value,
            "revise": HumanTaskStatus.REVISED.value,
        }[decision]
        current_status = HumanTaskStatus(str(row[6] or HumanTaskStatus.PENDING.value))
        if current_status is not HumanTaskStatus.PENDING:
            raise InvalidHumanTaskStateError(
                f"human task {task_id} 已处于 {current_status.value} 状态，不能重复决策"
            )
        require_human_task_transition(current_status, HumanTaskStatus(target))
        command_id = new_id("cmd")
        bumped = _bump(uow, request, event_count=1, now_ms=now_ms)
        accepted_version, sequence = bumped
        uow.repository.insert_command(
            _command_record(
                command_id=command_id,
                request=request,
                request_hash=request_hash,
                accepted_run_version=accepted_version,
                now_ms=now_ms,
            )
        )
        decision_json = json.dumps(
            {
                "decision": decision,
                "reason": str(request.payload.get("reason") or ""),
                "requestedBy": request.requested_by.to_dict(),
            },
            ensure_ascii=False,
        )
        if not uow.repository.update_human_task_decision(
            task_id, target, now_ms, decision_json=decision_json
        ):
            # 守卫 UPDATE（WHERE status='pending'）未命中：并发下任务已被解决。
            raise InvalidHumanTaskStateError(
                f"human task {task_id} 已被并发决策，本次决策未生效"
            )
        # 人工决策后通过正式 graph resume 推进（T5 契约：Human 节点可恢复）。
        attempt = uow.repository.get_attempt(str(row[2]))
        pending_action_id = attempt.pending_action_id if attempt else None
        task_kind = str(row[4] or "")
        if decision == "revise":
            # revise：不把决策压成 failed receipt，而是 fork 新 Run
            # （spec 8.4 revision fork；父 Run 保持 lineage）。
            parent_run = uow.repository.get_run(request.run_id)
            from_node_id = str(
                request.payload.get("fromNodeId") or request.node_id or ""
            )
            if parent_run is None or not from_node_id:
                raise WorkflowCommandError(
                    "revise 决策需要 fromNodeId 且父 run 存在"
                )
            self._create_revision_fork(
                uow,
                parent=parent_run,
                from_node_id=from_node_id,
                reason=str(request.payload.get("reason") or "revise protocol"),
                checkpoint_id=str(request.payload.get("checkpointId") or ""),
                requested_by=request.requested_by,
                command_id=command_id,
                now_ms=now_ms,
            )
        else:
            from core.research.workflow.contracts import ExecutionReceipt

            run = uow.repository.get_run(request.run_id)
            if run is None:
                raise RunNotFoundError(request.run_id)
            artifact_receipt_ids = persist_prepared_human_acceptance_artifact(
                uow,
                run=run,
                prepared=prepared_artifact,
                now_ms=now_ms,
            )
            if (
                decision == "accept"
                and task_kind in _ARTIFACT_HUMAN_GATES
                and not artifact_receipt_ids
            ):
                raise WorkflowCommandError(
                    f"{task_kind} accept requires a materialized artifact receipt"
                )
            if pending_action_id:
                receipt = ExecutionReceipt(
                    action_id=pending_action_id,
                    node_run_id=str(row[2]),
                    outcome="succeeded" if decision == "accept" else "failed",
                    artifact_receipt_ids=artifact_receipt_ids,
                    execution_anchor_id=None,
                    budget_receipt_id=None,
                    problem=None,
                    completed_at_ms=now_ms,
                )
                uow.repository.insert_outbox(
                    _human_resume_dispatch(
                        uow, request, str(row[2]), receipt, command_id, now_ms
                    )
                )
        uow.repository.insert_event(
            _event_record(
                run_id=request.run_id,
                sequence=sequence,
                event_id=new_id("evt"),
                run_version=accepted_version,
                event_type="handoff_accepted" if decision == "accept" else "handoff_rejected",
                correlation_id=request.idempotency_key,
                payload={
                    "taskId": task_id,
                    "decision": decision,
                    "nodeRunId": str(row[2]),
                },
                now_ms=now_ms,
            )
        )
        return _receipt(uow, request, command_id, accepted_version, sequence, now_ms)

    def _handle_extend_budget(self, uow, request: CommandRequest, request_hash: str) -> CommandReceipt:
        now_ms = self._clock()
        run = uow.repository.get_run(request.run_id)
        limits = json.loads(run.safety_limits_json)
        if not isinstance(limits, Mapping):
            raise WorkflowCommandError("extend_budget current budget limits are invalid")
        limits = _merged_budget_extension(limits, request.payload.get("limits"))
        command_id = new_id("cmd")
        bumped = _bump(uow, request, event_count=1, now_ms=now_ms)
        accepted_version, sequence = bumped
        uow.repository.insert_command(
            _command_record(
                command_id=command_id,
                request=request,
                request_hash=request_hash,
                accepted_run_version=accepted_version,
                now_ms=now_ms,
            )
        )
        uow.repository.update_run_safety_limits(
            request.run_id, request.team_id, json.dumps(limits), now_ms
        )
        uow.repository.insert_event(
            _event_record(
                run_id=request.run_id,
                sequence=sequence,
                event_id=new_id("evt"),
                run_version=accepted_version,
                event_type="budget_settled",
                correlation_id=request.idempotency_key,
                payload={"limits": limits},
                now_ms=now_ms,
            )
        )
        return _receipt(uow, request, command_id, accepted_version, sequence, now_ms)

    def _handle_reconcile_run(
        self,
        uow,
        request: CommandRequest,
        request_hash: str,
        prepared_artifact: PreparedHumanAcceptanceArtifact | None = None,
        completed_project_task_recovery: Any | None = None,
    ) -> CommandReceipt:
        now_ms = self._clock()
        run = uow.repository.get_run(request.run_id)
        # Reconciliation resets the run projection to ledger authority BEFORE
        # any dispatch is revived. Incident blocked attempts covered by an
        # earlier successful advance (operator-misassigned retries whose
        # nodeId conflicts with the chain frontier) would otherwise pin
        # active_node_id and re-derive the same failing dispatch forever.
        if run is None:
            raise RunNotFoundError(request.run_id)
        from .knowledge_sideflow_service import (
            dead_agent_turn_block_problem,
            record_knowledge_sideflow_child_failure,
        )

        knowledge_child_run_ids: list[str] = []
        for invocation in uow.repository.list_knowledge_invocations_for_parent(run.run_id):
            child = uow.repository.get_run(invocation.knowledge_child_run_id or "")
            if child is None:
                continue
            if child.run_id != run.run_id and child.run_id not in knowledge_child_run_ids:
                knowledge_child_run_ids.append(child.run_id)
            if child.status in {"failed", "cancelled"}:
                record_knowledge_sideflow_child_failure(
                    uow, run_id=child.run_id, outcome=child.status, now_ms=now_ms,
                )
            elif child.status == RunStatus.BLOCKED.value and run.workflow_id != "operator-optimization":
                # Operator children have a formal retry_node route: a failed
                # agent turn is recoverable and must not terminalize its invocation.
                # 死 turn 开口子（fail-closed）：blocked 故意不是终态，但当
                # blocked_problem_json 已证明阻塞原因是 failure-terminal 的
                # agent turn（interrupted/failed；turn journal 落定的 durable
                # 字段）时，操作员对该 turn 没有任何修复面，invocation 永远
                # 停在 live 状态并把 ensure offer 永久锁死。只信 ledger
                # durable 字段，不做任何活性探测；其他 blocked 原因（预算、
                # 围栏、waiting）一律不动。
                dead_turn = dead_agent_turn_block_problem(child.blocked_problem_json)
                if dead_turn is not None:
                    record_knowledge_sideflow_child_failure(
                        uow,
                        run_id=child.run_id,
                        outcome="failed_dead_turn",
                        now_ms=now_ms,
                        dead_turn_detail=dead_turn,
                    )
        from .completed_project_task_recovery import (
            reopen_completed_project_task_recovery,
        )

        recovered_project_task = reopen_completed_project_task_recovery(
            uow,
            candidate=completed_project_task_recovery,
            now_ms=now_ms,
        )
        command_id = new_id("cmd")
        bumped = _bump(
            uow,
            request,
            event_count=2 if recovered_project_task is not None else 1,
            now_ms=now_ms,
        )
        accepted_version, sequence = bumped
        uow.repository.insert_command(
            _command_record(
                command_id=command_id,
                request=request,
                request_hash=request_hash,
                accepted_run_version=accepted_version,
                now_ms=now_ms,
            )
        )
        artifact_receipt_ids = persist_prepared_human_acceptance_artifact(
            uow,
            run=run,
            prepared=prepared_artifact,
            now_ms=now_ms,
        )
        plan, revived, auto_accepted_handoff_ids = _apply_ledger_reconcile_for_run(
            uow,
            run=run,
            node_order=formal_node_order(run),
            now_ms=now_ms,
        )
        compensated = _compensate_completion_pending_reservations(
            uow,
            run_id=request.run_id,
            correlation_id=str(request.idempotency_key),
            now_ms=now_ms,
        )
        # 知识 sideflow 子 run 的 reconcile_run 没有任何前端入口（知识节点
        # offer 白名单只含 ensure/inspect），其 completion-dependency 终态
        # 失败困住的僵尸预留只能靠主 run 面板的「对账运行」闭合；必须在同
        # 一事务内一并扫描补偿，否则阶段准入继续被子 run 的满额预留锁死。
        for child_run_id in knowledge_child_run_ids:
            compensated.extend(
                _compensate_completion_pending_reservations(
                    uow,
                    run_id=child_run_id,
                    correlation_id=str(request.idempotency_key),
                    now_ms=now_ms,
                )
            )
            child = uow.repository.get_run(child_run_id)
            if child is not None and child.status == RunStatus.SUCCEEDED.value:
                compensated.extend(
                    _compensate_superseded_knowledge_reservations(
                        uow,
                        run_id=child_run_id,
                        correlation_id=str(request.idempotency_key),
                        now_ms=now_ms,
                    )
                )
        has_active_work = (
            recovered_project_task is not None
            or revived > 0
            or _run_has_active_work(
                uow, run_id=request.run_id
            )
        )
        zero_work_problem = {
            "code": "reconcile_no_active_work",
            "detail": "ledger authority has no active or revivable workflow work",
        }
        if plan.lands_blocked:
            target_status = RunStatus.BLOCKED
            landing_problem = dict(plan.landing_problem)
        elif has_active_work:
            target_status = RunStatus.RUNNING
            landing_problem = None
        else:
            target_status = RunStatus.RECONCILIATION_REQUIRED
            landing_problem = zero_work_problem
        require_run_transition(RunStatus(run.status), target_status)
        if target_status == RunStatus.BLOCKED:
            # The landing verdict is copied verbatim from the deepest readiness
            # verdict the pipeline itself wrote beyond every success —
            # reconcile only re-projects ledger truth onto the run record,
            # never hand-authors a state. The V2 rerun mapping keys off
            # exactly this projection (blocked + auto_advance_not_ready).
            uow.repository.update_run_status(
                request.run_id,
                request.team_id,
                target_status.value,
                now_ms,
                active_node_id=str(plan.active_node_id or ""),
                blocked_problem_json=json.dumps(landing_problem, ensure_ascii=False),
            )
        else:
            uow.repository.update_run_status(
                request.run_id,
                request.team_id,
                target_status.value,
                now_ms,
                active_node_id=str(run.active_node_id or ""),
                blocked_problem_json=(
                    json.dumps(landing_problem, ensure_ascii=False)
                    if landing_problem is not None
                    else None
                ),
            )
        # 知识 sideflow 子 run 的 reconcile_run 没有任何前端入口（知识节点
        # offer 白名单只含 ensure/inspect），只靠父 run 面板的「对账运行」
        # 闭合。父 run 落态后必须在同一事务内把同一套 ledger 权威重排级联
        # 到卡死在 reconciliation_required 的子 run，否则子 run 永远带着
        # 死 dispatch 卡在该状态（验收缺陷 ⑫：run-1ca97605acf3 的
        # knowledge_ingestion dispatch 因 receipt 身份错配被标 failed）。
        # 只治愈 reconciliation_required：blocked 子 run 持有诚实的
        # readiness 裁决，running/waiting_human/终态子 run 不归对账管。
        # 缺陷 ⑳-b：在 reconciliation_required gate 之前，先对每个存在的
        # child（不管状态）补接受孤儿 auto handoff——⑮ 的 surviving-blocker
        # landing 之后 child 的常见稳态是 blocked 且不会再回到
        # reconciliation_required，先 continue 会让 pass (4) 永远跑不到。
        # gate 跳过的 child 只补接受、不重跑完整 reconcile（⑮ ladder 语义
        # 不变）；这类接受没有 child 自身事件可审计，并入父 run_blocked
        # 事件载荷 childAutoAcceptedHandoffIds（走 ladder 的 child 仍审计
        # 在自己的 autoAcceptedHandoffIds，来源可区分）。
        from core.research.workflow.knowledge_sideflow_definition import (
            KNOWLEDGE_SIDEFLOW_NODE_IDS,
        )

        child_revived_total = 0
        child_unaudited_handoff_ids: list[str] = []
        for child_run_id in knowledge_child_run_ids:
            child = uow.repository.get_run(child_run_id)
            if child is None:
                continue
            pre_accepted = _accept_orphaned_auto_gate_handoffs(
                uow, child.run_id, now_ms
            )
            if child.status != RunStatus.RECONCILIATION_REQUIRED.value:
                child_unaudited_handoff_ids.extend(pre_accepted)
                continue
            child_plan, revived_child, child_auto_accepted = (
                _apply_ledger_reconcile_for_run(
                    uow,
                    run=child,
                    node_order=KNOWLEDGE_SIDEFLOW_NODE_IDS,
                    now_ms=now_ms,
                )
            )
            child_has_active_work = revived_child > 0 or _run_has_active_work(
                uow, run_id=child.run_id
            )
            # 与父 run 相同的落态决策梯：plan 判 blocked 优先；有复活或
            # 活跃工作落 RUNNING。零工作分支与父 run 分叉（见下）。
            child_landing = ""
            if child_plan.lands_blocked:
                child_target = RunStatus.BLOCKED
                child_active_node_id = str(child_plan.active_node_id or "")
                child_blocked_problem_json = json.dumps(
                    dict(child_plan.landing_problem), ensure_ascii=False
                )
            elif child_has_active_work:
                child_target = RunStatus.RUNNING
                child_active_node_id = None
                child_blocked_problem_json = None
            else:
                # 子 run 专属的幸存阻塞落态（缺陷 ⑮ 最后一层）。与父 run 的
                # 差异根源：plan_ledger_authority 只让评估管线自己的
                # readiness 裁决（auto_advance_not_ready）author 落态——
                # FORMAL 父 run 上的事件型阻塞（如 budget_precheck_insufficient）
                # 的恢复由 extend-budget/retry 等既有契约拥有，incident
                # block 从不 author 落态，父 run 的零工作分支因此保持
                # reconcile_no_active_work → reconciliation_required。但知识
                # 子 run 没有任何自己的对账/恢复 surface（knowledge 节点
                # offer 白名单只含 ensure/inspect，对账入口只在父 run 面板），
                # 此处 continue 会让它带着幸存 blocked attempt 永远停在
                # reconciliation_required，零可操作面。把子 run 落到该幸存
                # 阻塞上（problem_json 逐字复制存储，不解析重写）：预算阻塞
                # 由此露出 extend-budget CTA + 重试路径，严格优于永久
                # reconciliation_required。supersede pass 已在本事务内把被
                # 覆盖的 incident block 翻成 stale，重新查询即 post-supersede
                # 真相；真零工作子 run 仍保持诚实跳过，不伪造前进。
                survivor = _deepest_surviving_blocked_attempt(
                    uow, run_id=child.run_id, node_order=KNOWLEDGE_SIDEFLOW_NODE_IDS
                )
                if survivor is None:
                    # 零工作 continue：无 child 事件可审计，同归父载荷。
                    child_unaudited_handoff_ids.extend(pre_accepted)
                    continue
                child_target = RunStatus.BLOCKED
                child_active_node_id = str(survivor.node_id)
                stored_problem = str(survivor.problem_json or "")
                child_blocked_problem_json = (
                    stored_problem
                    if stored_problem.strip()
                    else json.dumps(
                        _RECONCILE_SURVIVING_BLOCKER_PROBLEM, ensure_ascii=False
                    )
                )
                child_landing = "surviving_blocker"
            require_run_transition(RunStatus(child.status), child_target)
            child_version, child_sequence = _bump_child_run_version(
                uow, run=child, now_ms=now_ms
            )
            if child_target == RunStatus.BLOCKED:
                # 落态裁决逐字复制自管线写下的最深 readiness 裁决，与父
                # run 相同：对账只把 ledger 真相投影回 run 记录，从不手工
                # 编造状态。
                uow.repository.update_run_status(
                    child.run_id,
                    child.team_id,
                    child_target.value,
                    now_ms,
                    active_node_id=child_active_node_id,
                    blocked_problem_json=child_blocked_problem_json,
                )
            else:
                uow.repository.update_run_status(
                    child.run_id,
                    child.team_id,
                    child_target.value,
                    now_ms,
                    active_node_id=str(child.active_node_id or ""),
                    blocked_problem_json=None,
                )
            child_payload = {
                "reconciled": True,
                "revivedDispatchCount": revived_child,
                "activeWorkFound": child_has_active_work,
                "reconciledStatus": child_target.value,
                "staleAttemptIds": list(child_plan.superseded_node_run_ids),
                # pass (4) 在上面的 pre-gate 补接受后只会返回空清单；并集
                # 保证 pre-gate 接受也审计在本 child 的事件里（缺陷 ⑳-b）。
                "autoAcceptedHandoffIds": sorted(
                    {*child_auto_accepted, *pre_accepted}
                ),
                "parentRunId": run.run_id,
            }
            if child_landing:
                child_payload["landing"] = child_landing
            uow.repository.insert_event(
                _event_record(
                    run_id=child.run_id,
                    sequence=child_sequence,
                    event_id=new_id("evt"),
                    run_version=child_version,
                    event_type="run_blocked",
                    correlation_id=request.idempotency_key,
                    payload=child_payload,
                    now_ms=now_ms,
                )
            )
            child_revived_total += revived_child
        if (
            recovered_project_task is not None
            or revived > 0
            or child_revived_total > 0
        ):
            uow.after_commit(self._wake_worker)
        if recovered_project_task is not None:
            uow.repository.insert_event(
                _event_record(
                    run_id=request.run_id,
                    sequence=sequence - 1,
                    event_id=new_id("evt"),
                    run_version=accepted_version,
                    event_type="completed_project_task_recovered",
                    correlation_id=request.idempotency_key,
                    payload={
                        "nodeRunId": recovered_project_task.node_run_id,
                        "nodeId": recovered_project_task.node_id,
                        "taskId": recovered_project_task.task_id,
                        "sessionId": recovered_project_task.session_id,
                        "turnId": recovered_project_task.turn_id,
                        "adapterOutboxActionId": recovered_project_task.outbox_action_id,
                        "restoredVoidedUsage": recovered_project_task.restore_voided_usage,
                        "reusedExecution": True,
                    },
                    now_ms=now_ms,
                )
            )
        # 父 run 事件在 child cascade 之后写入：childAutoAcceptedHandoffIds
        # 需要 cascade 的补接受结果（缺陷 ⑳-b）。sequence/run_version 在
        # cascade 前已预留，事件序与键均与旧实现一致。
        uow.repository.insert_event(
            _event_record(
                run_id=request.run_id,
                sequence=sequence,
                event_id=new_id("evt"),
                run_version=accepted_version,
                event_type="run_blocked",
                correlation_id=request.idempotency_key,
                payload={
                    "reconciled": True,
                    "revivedDispatchCount": revived,
                    "activeWorkFound": has_active_work,
                    "reconciledStatus": target_status.value,
                    "artifactReceiptIds": list(artifact_receipt_ids),
                    "staleAttemptIds": list(plan.superseded_node_run_ids),
                    "autoAcceptedHandoffIds": auto_accepted_handoff_ids,
                    "childAutoAcceptedHandoffIds": sorted(
                        set(child_unaudited_handoff_ids)
                    ),
                    "compensatedReservations": compensated,
                    "recoveredCompletedProjectTaskNodeRunIds": (
                        [recovered_project_task.node_run_id]
                        if recovered_project_task is not None
                        else []
                    ),
                    "recomputedActiveNodeId": plan.active_node_id,
                    "landingProblemCode": (
                        str(landing_problem.get("code") or "")
                        if landing_problem
                        else None
                    ),
                    "landingProblemDetail": (
                        str(landing_problem.get("detail") or "")
                        if landing_problem
                        else None
                    ),
                },
                now_ms=now_ms,
            )
        )
        return _receipt(uow, request, command_id, accepted_version, sequence, now_ms)

    def _handle_archive_run(
        self, uow, request: CommandRequest, request_hash: str, *, operator_id: str,
    ) -> CommandReceipt:
        """Archive a terminal run without reviving its execution state."""

        now_ms = self._clock()
        run = uow.repository.get_run(request.run_id)
        if run is None:
            raise RunNotFoundError(request.run_id)
        try:
            current = RunStatus(run.status)
        except ValueError as exc:
            raise WorkflowCommandError("archive_run 的当前 run 状态无效") from exc
        if current not in {
            RunStatus.SUCCEEDED,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
            RunStatus.RECONCILIATION_REQUIRED,
        }:
            raise WorkflowCommandError(
                f"archive_run 不能归档 {current.value} 状态的 run"
            )
        require_run_transition(current, RunStatus.ARCHIVED)
        reason = str(request.payload.get("reason") or "operator archived").strip()
        if not reason:
            reason = "operator archived"

        cancelled_outbox_count = 0
        for attempt in uow.repository.list_attempts(request.run_id):
            cancelled_outbox_count += uow.repository.cancel_outbox_by_node_run(
                attempt.node_run_id, now_ms
            )

        command_id = new_id("cmd")
        accepted_version, sequence = _bump(
            uow, request, event_count=1, now_ms=now_ms
        )
        uow.repository.insert_command(
            _command_record(
                command_id=command_id,
                request=request,
                request_hash=request_hash,
                accepted_run_version=accepted_version,
                now_ms=now_ms,
            )
        )
        if not uow.repository.update_run_status(
            request.run_id,
            request.team_id,
            RunStatus.ARCHIVED.value,
            now_ms,
            completion_kind=run.completion_kind,
            terminal_reason=run.terminal_reason,
            blocked_problem_json=run.blocked_problem_json,
        ):
            raise WorkflowCommandError("archive_run 未能更新目标 run")
        uow.repository.insert_event(
            _event_record(
                run_id=request.run_id,
                sequence=sequence,
                event_id=new_id("evt"),
                run_version=accepted_version,
                event_type="run_archived",
                correlation_id=request.idempotency_key,
                payload={
                    "commandId": command_id,
                    "archivedFromStatus": current.value,
                    "terminalReason": run.terminal_reason,
                    "previousCompletedAtMs": run.completed_at_ms,
                    "archiveReason": reason,
                    "reason": reason,
                    "cancelledOutboxCount": cancelled_outbox_count,
                    "requestedBy": request.requested_by.to_dict(),
                },
                now_ms=now_ms,
            )
        )
        from .scientific_semantic_ledger import (
            CHALLENGE_CUP_WORKFLOW_ID,
            append_scientific_semantic_record_in_uow,
        )

        if run.workflow_id == CHALLENGE_CUP_WORKFLOW_ID:
            from core.research.workflow.contracts.challenge_cup_stage_one_v3 import (
                RecordLifecycle,
                ScientificSemanticRecord,
            )

            semantic_record = append_scientific_semantic_record_in_uow(
                uow,
                run_id=request.run_id,
                record_ref=f"record:{command_id}:archived",
                subject_ref=request.run_id,
                semantic=ScientificSemanticRecord(
                    record=RecordLifecycle(availability="archived"),
                ),
                actor_type="person",
                actor_ref=operator_id,
                recorded_at_ms=now_ms,
            )
            sequence = semantic_record["sequence"]
        return _receipt(uow, request, command_id, accepted_version, sequence, now_ms)

    def _handle_rebind_node(self, uow, request: CommandRequest, request_hash: str) -> CommandReceipt:
        node_id = request.node_id
        if not node_id:
            raise WorkflowCommandError("rebind_node 需要 nodeId")
        now_ms = self._clock()
        command_id = new_id("cmd")
        bumped = _bump(uow, request, event_count=1, now_ms=now_ms)
        accepted_version, sequence = bumped
        uow.repository.insert_command(
            _command_record(
                command_id=command_id,
                request=request,
                request_hash=request_hash,
                accepted_run_version=accepted_version,
                now_ms=now_ms,
            )
        )
        uow.repository.update_run_binding_set(
            request.run_id,
            request.team_id,
            str(request.payload.get("bindingSnapshotSetId") or "rebound"),
            now_ms,
        )
        uow.repository.insert_event(
            _event_record(
                run_id=request.run_id,
                sequence=sequence,
                event_id=new_id("evt"),
                run_version=accepted_version,
                event_type="execution_anchor_bound",
                correlation_id=request.idempotency_key,
                payload={"nodeId": node_id, "rebound": True},
                now_ms=now_ms,
            )
        )
        return _receipt(uow, request, command_id, accepted_version, sequence, now_ms)

    def _handle_fork_revision(
        self, uow, request: CommandRequest, request_hash: str
    ) -> CommandReceipt:
        from_node_id = str(request.payload.get("fromNodeId") or "")
        reason = str(request.payload.get("reason") or "")
        if not from_node_id:
            raise WorkflowCommandError("fork_revision 需要 fromNodeId（实验设计节点）")
        if not reason:
            raise WorkflowCommandError("fork_revision 需要 reason")
        parent = uow.repository.get_run(request.run_id)
        if parent is None:
            raise RunNotFoundError(request.run_id)

        # fromNodeId 必须属于当前 run 钉住定义的知识/实验设计阶段。
        from core.research.workflow.models import WorkflowStageId

        definition = _definition_for_ledger_run(
            parent,
            expected_node_ids=[from_node_id],
        )
        node_spec = next(
            (n for n in definition.nodes if n.nodeId == from_node_id), None
        )
        if node_spec is None:
            raise WorkflowCommandError(f"unknown fromNodeId: {from_node_id}")
        if node_spec.stageId not in (
            WorkflowStageId.EXPERIMENT_DESIGN,
            WorkflowStageId.KNOWLEDGE_COLLECTION,
        ):
            raise WorkflowCommandError("fork_revision 只能从知识/实验设计节点分支")

        if parent.status in ("failed", "cancelled", "archived"):
            raise WorkflowCommandError("failed/cancelled/archived run 不能 fork revision")
        if parent.status == "succeeded":
            self._assert_post_approval_revision_authorized(parent, request.payload)

        now_ms = self._clock()
        command_id = new_id("cmd")
        event_count = 2
        bumped = _bump(uow, request, event_count=event_count, now_ms=now_ms)
        accepted_version, sequence = bumped

        # 新 command 属于父 run（谱系：revision fork 的驱动命令挂在父上）。
        # 必须先插入 command，child attempt/outbox 才能引用它（FK）。
        uow.repository.insert_command(
            _command_record(
                command_id=command_id,
                request=request,
                request_hash=request_hash,
                accepted_run_version=accepted_version,
                now_ms=now_ms,
            )
        )

        child_run_id = self._create_revision_fork(
            uow,
            parent=parent,
            from_node_id=from_node_id,
            reason=reason,
            checkpoint_id=str(request.payload.get("checkpointId") or ""),
            requested_by=request.requested_by,
            command_id=command_id,
            now_ms=now_ms,
        )

        uow.repository.insert_event(
            _event_record(
                run_id=request.run_id,
                sequence=sequence - 1,
                event_id=new_id("evt"),
                run_version=accepted_version,
                event_type="revision_forked",
                correlation_id=request.idempotency_key,
                payload={
                    "commandId": command_id,
                    "childRunId": child_run_id,
                    "fromNodeId": from_node_id,
                    "reason": reason,
                    "requestedBy": request.requested_by.to_dict(),
                },
                now_ms=now_ms,
            )
        )
        uow.repository.insert_event(
            _event_record(
                run_id=request.run_id,
                sequence=sequence,
                event_id=new_id("evt"),
                run_version=accepted_version,
                event_type="command_accepted",
                correlation_id=request.idempotency_key,
                payload={
                    "commandId": command_id,
                    "nodeId": from_node_id,
                    "expectedRunVersion": request.expected_run_version,
                    "acceptedRunVersion": accepted_version,
                    "forkOf": request.run_id,
                },
                now_ms=now_ms,
            )
        )
        uow.after_commit(self._wake_worker)
        return _receipt(uow, request, command_id, accepted_version, sequence, now_ms)

    @staticmethod
    def _assert_post_approval_revision_authorized(
        parent: Any,
        payload: Mapping[str, Any],
    ) -> None:
        """Authorize a terminal-run fork from durable Challenge review state.

        ``postApprovalRevision`` is only a declaration used by the internal V2
        adapter; it is never authority because the legacy formal command route
        can carry arbitrary payload fields.  The registered output and its
        H1-H4 decisions are the server-owned authorization source.
        """

        output_record_id = str(payload.get("outputRecordId") or "").strip()
        if payload.get("postApprovalRevision") is not True or not output_record_id:
            raise WorkflowCommandError(
                "succeeded run 只能通过正式审核修订入口 fork revision"
            )
        from core.web.services.team_workflow.challenge_question_runs import (
            get_challenge_question_run_detail,
        )

        try:
            detail = get_challenge_question_run_detail(
                str(parent.team_id or ""),
                str(parent.question_id or ""),
                run_id=str(parent.run_id or ""),
            )
        except (TypeError, ValueError) as exc:
            raise WorkflowCommandError(
                "正式审核修订授权记录不可用"
            ) from exc
        record = detail.get("record") if isinstance(detail, Mapping) else None
        record = record if isinstance(record, Mapping) else {}
        gates = record.get("humanGates")
        gates = gates if isinstance(gates, Mapping) else {}
        decisions = gates.get("decisions")
        decisions = decisions if isinstance(decisions, Mapping) else {}
        authorized = (
            str(record.get("recordId") or "") == output_record_id
            and str(record.get("questionId") or "").strip().upper()
            == str(parent.question_id or "").strip().upper()
            and str(record.get("runId") or "") == str(parent.run_id or "")
            and str(record.get("status") or "") == "needs_revision"
            and any(
                str(decision or "") == "revision_requested"
                for decision in decisions.values()
            )
        )
        if not authorized:
            raise WorkflowCommandError(
                "正式审核未授权当前 succeeded run 创建修订"
            )

    def _create_revision_fork(
        self,
        uow,
        *,
        parent: Any,
        from_node_id: str,
        reason: str,
        checkpoint_id: str,
        requested_by: Any,
        command_id: str,
        now_ms: int,
    ) -> str:
        """Create the child revision run (parent lineage) in the same transaction.

        Pure child creation: no runVersion bump, no command, no event — the
        caller owns those. Used by fork_revision and by human revise decisions.
        """
        from core.research.workflow.ledger import RunRecord

        definition = _definition_for_ledger_run(
            parent,
            expected_node_ids=[from_node_id],
        )
        node_spec = next(
            (node for node in definition.nodes if node.nodeId == from_node_id),
            None,
        )
        if node_spec is None:
            raise WorkflowCommandError(
                f"unknown node {from_node_id} in pinned workflow definition"
            )

        child_run_id = new_id("run")
        child_thread_id = child_run_id  # threadId == runId (ADR / spec 7.3)
        if not str(checkpoint_id or "").strip():
            raise WorkflowCommandError("fork_revision 需要 checkpointId")
        input_snapshot: dict[str, Any] = {}
        if parent.input_snapshot_json:
            try:
                loaded_snapshot = json.loads(parent.input_snapshot_json)
            except (TypeError, ValueError) as exc:
                raise WorkflowCommandError(
                    "父 run input snapshot 不可解析，已阻断修订分支创建: "
                    f"parentRunId={parent.run_id} error={exc}"
                ) from exc
            if not isinstance(loaded_snapshot, dict):
                raise WorkflowCommandError(
                    "父 run input snapshot 不是对象，已阻断修订分支创建: "
                    f"parentRunId={parent.run_id}"
                )
            input_snapshot = loaded_snapshot
        input_snapshot = dict(input_snapshot)
        input_snapshot["parentRunId"] = parent.run_id
        input_snapshot["forkedFromCheckpointId"] = checkpoint_id
        input_snapshot["forkCorrelationId"] = command_id

        child = RunRecord(
            run_id=child_run_id,
            team_id=parent.team_id,
            workflow_id=parent.workflow_id,
            workflow_version_id=parent.workflow_version_id,
            thread_id=child_thread_id,
            project_id=parent.project_id,
            question_id=parent.question_id,
            status="created",
            run_version=1,
            last_event_sequence=0,
            input_snapshot_json=json.dumps(input_snapshot, ensure_ascii=False),
            input_snapshot_hash=parent.input_snapshot_hash,
            safety_limits_json=parent.safety_limits_json,
            binding_snapshot_set_id=parent.binding_snapshot_set_id,
            active_node_id=from_node_id,
            parent_run_id=parent.run_id,
            forked_from_checkpoint_id=checkpoint_id,
            completion_kind="revision_fork",
            terminal_reason=reason,
            blocked_problem_json=None,
            created_at_ms=now_ms,
            updated_at_ms=now_ms,
            completed_at_ms=None,
            structure_hash=parent.structure_hash,
        )
        uow.repository.insert_run(child)

        node_run_id = f"nr-{child_run_id}-{from_node_id}-a1"
        uow.repository.insert_attempt(
            _attempt_record(
                node_run_id=node_run_id,
                run_id=child_run_id,
                node_id=from_node_id,
                attempt=1,
                status=NodeAttemptStatus.STARTING.value,
                command_id=command_id,
                input_snapshot_hash=parent.input_snapshot_hash,
                started_at_ms=now_ms,
                actor_kind=node_spec.actorKind.value,
            )
        )
        # Durable checkpoint fork outbox — child graph_dispatch is inserted only
        # after CheckpointForkWorker succeeds (crash-safe; no after_commit/daemon).
        uow.repository.insert_outbox(
            _checkpoint_fork_record(
                run_id=child_run_id,
                command_id=command_id,
                node_run_id=node_run_id,
                parent_run_id=parent.run_id,
                workflow_version_id=parent.workflow_version_id,
                checkpoint_id=checkpoint_id,
                resume_node_id=from_node_id,
                now_ms=now_ms,
            )
        )
        return child_run_id

def _checkpoint_fork_record(
    *,
    run_id: str,
    command_id: str,
    node_run_id: str,
    parent_run_id: str,
    workflow_version_id: str,
    checkpoint_id: str,
    resume_node_id: str,
    now_ms: int,
) -> Any:
    from core.research.workflow.ledger import OutboxRecord

    from .ids import new_id

    payload = {
        "parentRunId": parent_run_id,
        "workflowVersionId": workflow_version_id,
        "checkpointId": checkpoint_id,
        "childRunId": run_id,
        "resumeNodeId": resume_node_id,
        "commandId": command_id,
        "nodeRunId": node_run_id,
    }
    return OutboxRecord(
        action_id=new_id("act"),
        run_id=run_id,
        command_id=command_id,
        node_run_id=node_run_id,
        action_kind="checkpoint_fork",
        idempotency_key=f"checkpoint_fork:{run_id}:{checkpoint_id}",
        payload_json=json.dumps(payload, ensure_ascii=False, sort_keys=True),
        status="pending",
        attempt_count=0,
        available_at_ms=now_ms,
        lease_owner=None,
        lease_expires_at_ms=None,
        last_problem_json=None,
        created_at_ms=now_ms,
        updated_at_ms=now_ms,
    )


def _bump(uow, request: CommandRequest, *, event_count: int, now_ms: int) -> tuple[int, int]:
    bumped = uow.repository.bump_run_version(
        request.run_id,
        request.team_id,
        request.expected_run_version,
        event_count,
        now_ms,
    )
    if bumped is None:
        raise RunVersionConflictError()
    return bumped


def _json_dumps(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


def _command_record(
    *,
    command_id: str,
    request: CommandRequest,
    request_hash: str,
    accepted_run_version: int,
    now_ms: int,
) -> Any:
    from core.research.workflow.ledger import CommandRecord

    return CommandRecord(
        command_id=command_id,
        run_id=request.run_id,
        team_id=request.team_id,
        node_id=request.node_id,
        command_kind=request.command.value,
        expected_run_version=request.expected_run_version,
        accepted_run_version=accepted_run_version,
        idempotency_key=request.idempotency_key,
        request_hash=request_hash,
        request_json=json.dumps(
            {
                "teamId": request.team_id,
                "runId": request.run_id,
                "nodeId": request.node_id,
                "command": request.command.value,
                "expectedRunVersion": request.expected_run_version,
                "idempotencyKey": request.idempotency_key,
                "payload": dict(request.payload),
            },
            ensure_ascii=False,
            sort_keys=True,
        ),
        requested_by_json=json.dumps(request.requested_by.to_dict()),
        status="accepted",
        result_json=None,
        problem_json=None,
        created_at_ms=now_ms,
        completed_at_ms=None,
    )


def _definition_for_ledger_run(
    run: Any,
    *,
    expected_node_ids: list[str] | None = None,
) -> Any:
    from core.research.workflow.definition_registry import (
        resolve_definition_for_run_record,
    )

    return resolve_definition_for_run_record(
        {
            "runId": run.run_id,
            "workflowId": run.workflow_id,
            "workflowVersionId": run.workflow_version_id,
            "structureHash": run.structure_hash,
        },
        expected_node_ids=expected_node_ids or [],
    )


def _attempt_record(
    *,
    node_run_id: str,
    run_id: str,
    node_id: str,
    attempt: int,
    status: str,
    command_id: str,
    input_snapshot_hash: str,
    started_at_ms: int,
    retry_of_node_run_id: str | None = None,
    binding_snapshot_id: str | None = None,
    actor_kind: str | None = None,
) -> Any:
    from core.research.workflow.ledger import NodeAttemptRecord

    if not str(actor_kind or "").strip():
        raise WorkflowCommandError("attempt record requires pinned actor_kind")

    return NodeAttemptRecord(
        node_run_id=node_run_id,
        run_id=run_id,
        node_id=node_id,
        attempt=attempt,
        actor_kind=str(actor_kind),
        status=status,
        command_id=command_id,
        binding_snapshot_id=binding_snapshot_id,
        input_snapshot_hash=input_snapshot_hash,
        pending_action_id=None,
        execution_anchor_id=None,
        retry_of_node_run_id=retry_of_node_run_id,
        problem_json=None,
        started_at_ms=started_at_ms,
        updated_at_ms=started_at_ms,
        finished_at_ms=None,
    )


def _node_attempt_for_dispatch(
    *,
    node_run_id: str,
    run_id: str,
    node_id: str,
    attempt: int,
    binding_snapshot_id: str | None = None,
    actor_kind: str,
) -> Any:
    from core.research.workflow.ledger import NodeAttemptRecord

    return NodeAttemptRecord(
        node_run_id=node_run_id,
        run_id=run_id,
        node_id=node_id,
        attempt=attempt,
        actor_kind=actor_kind,
        status="starting",
        command_id="",
        binding_snapshot_id=binding_snapshot_id,
        input_snapshot_hash="",
        pending_action_id=None,
        execution_anchor_id=None,
        retry_of_node_run_id=None,
        problem_json=None,
        started_at_ms=0,
        updated_at_ms=0,
        finished_at_ms=None,
    )


def _graph_dispatch_record(*, uow, run: Any, attempt: Any, command_id: str, now_ms: int) -> Any:
    from .graph_dispatch_factory import build_graph_dispatch_record

    return build_graph_dispatch_record(
        run=run,
        attempt=attempt,
        command_id=command_id,
        dispatch_kind="start",
        now_ms=now_ms,
    )


def _binding_snapshot_id(uow, run_id: str, node_id: str) -> str | None:
    from .graph_dispatch_factory import binding_snapshot_id_for_node

    run = uow.repository.get_run(run_id)
    if run is None or not run.input_snapshot_json:
        return None
    import json

    try:
        input_snapshot = json.loads(run.input_snapshot_json)
    except (TypeError, ValueError):
        return None
    return binding_snapshot_id_for_node(input_snapshot, node_id)


def _event_record(
    *,
    run_id: str,
    sequence: int,
    event_id: str,
    run_version: int,
    event_type: str,
    correlation_id: str,
    payload: dict[str, Any],
    now_ms: int,
) -> Any:
    from core.research.workflow.ledger import EventRecord

    return EventRecord(
        run_id=run_id,
        sequence=sequence,
        event_id=event_id,
        run_version=run_version,
        event_type=event_type,
        actor_json=json.dumps({"actorType": "system", "actorId": "workflow-command-service"}),
        correlation_id=correlation_id,
        causation_id=None,
        payload_json=json.dumps(payload, ensure_ascii=False),
        occurred_at_ms=now_ms,
    )


def _receipt(
    uow,
    request: CommandRequest,
    command_id: str,
    accepted_version: int,
    sequence: int,
    now_ms: int,
    result: Mapping[str, Any] | None = None,
) -> CommandReceipt:
    receipt = CommandReceipt(
        command_id=command_id,
        run_id=request.run_id,
        status="accepted",
        accepted_run_version=accepted_version,
        idempotency_key=request.idempotency_key,
        latest_event_sequence=sequence,
        result=result,
    )
    uow.repository.complete_command(
        command_id, "accepted", now_ms, result_json=json.dumps(receipt.to_dict())
    )
    return receipt


def _input_snapshot_hash(uow, run_id: str) -> str:
    run = uow.repository.get_run(run_id)
    return run.input_snapshot_hash if run else ""


def _human_resume_dispatch(uow, request: CommandRequest, node_run_id: str, receipt: Any, command_id: str, now_ms: int):
    from .graph_dispatch_factory import build_graph_dispatch_record

    run = uow.repository.get_run(request.run_id)
    attempt = uow.repository.get_attempt(node_run_id)
    if run is None or attempt is None:
        raise WorkflowCommandError(f"resume dispatch 缺少 run/attempt: {node_run_id}")
    return build_graph_dispatch_record(
        run=run,
        attempt=attempt,
        command_id=command_id,
        dispatch_kind="resume_human",
        now_ms=now_ms,
        receipt_payload=receipt.to_dict(),
    )


def _normalized_search_envelope(raw: Any) -> dict[str, Any]:
    """Client envelope -> canonical search-envelope fingerprint input.

    Only the three contract fields are accepted: keywords, evidenceTypes and
    the time window; everything else is dropped so the envelope hash can
    never be polluted by client-controlled extras.
    """
    if not isinstance(raw, Mapping):
        return {}
    envelope: dict[str, Any] = {}
    keywords = raw.get("keywords")
    if isinstance(keywords, (list, tuple)):
        envelope["keywords"] = [
            str(item).strip() for item in keywords[:32] if str(item).strip()
        ]
    evidence_types = raw.get("evidenceTypes")
    if isinstance(evidence_types, (list, tuple)):
        envelope["evidenceTypes"] = [
            str(item).strip() for item in evidence_types[:32] if str(item).strip()
        ]
    time_window = raw.get("timeWindow")
    if isinstance(time_window, Mapping):
        envelope["timeWindow"] = dict(time_window)
    return envelope


def _normalized_requirements(raw: Any) -> dict[str, Any]:
    if isinstance(raw, Mapping):
        return dict(raw)
    return {}


def _normalized_source_policy_version(raw: Any) -> str:
    from .knowledge_sideflow_service import DEFAULT_SOURCE_POLICY_VERSION

    version = str(raw or "").strip()
    return version or DEFAULT_SOURCE_POLICY_VERSION


def _knowledge_recovery_actions(
    invocation_view: Mapping[str, Any],
    child_view: Mapping[str, Any] | None,
) -> list[str]:
    """Fail-closed recovery hints derived from durable state only."""
    actions: list[str] = []
    status = str(invocation_view.get("status") or "")
    if status == "awaiting_handoff":
        actions.append("resolve_human_task:knowledge_handoff")
    elif status == "failed":
        actions.append("ensure_knowledge_collection:retry")
    elif status == "cancelled":
        actions.append("ensure_knowledge_collection")
    elif status == "completed" and str(invocation_view.get("handoffState")) == "rejected":
        actions.append("ensure_knowledge_collection")
    child_status = str((child_view or {}).get("status") or "")
    if child_status in {"blocked", "reconciliation_required"}:
        actions.append(f"reconcile_run:{invocation_view.get('childRunId')}")
    if not actions:
        actions.append("none")
    return actions


def _collect_cancel_run_turn_pairs(
    run_id: str, *, store: WorkflowLedgerStore | None = None,
    execution_scope: _CancelRunExecutionScope | None = None,
) -> list[tuple[str, str]]:
    """Collect exact native execution identities from this run's authority.

    Ledger execution anchors take precedence once present. Only the current
    attempt of each node can contribute; a stale JSON projection must not add
    turns after the formal run has acquired its Ledger execution identity.
    Legacy runs without Ledger anchors retain their JSON compatibility path:
    ``taskBundles[].subtasks[]`` — only entries still in an active status
    (mirrors ``task_bundle_lifecycle._ACTIVE_SUBTASK_STATUSES`` so already
    cancelled/failed/succeeded subtasks are never touched) and
    ``bindingSnapshots[]`` (sessionId+taskId+turnId bindings, filtered again
    by the chat_turn snapshot status at stop time).
    """
    scope = execution_scope if execution_scope is not None else _CancelRunExecutionScope()
    if store is not None:
        anchors = store.read(lambda repo: repo.execute(
            """SELECT e.anchor_id,e.node_run_id,e.session_id,e.turn_id,e.anchor_json,
                      a.execution_anchor_id,
                      NOT EXISTS (
                          SELECT 1 FROM node_attempts newer
                          WHERE newer.run_id=a.run_id AND newer.node_id=a.node_id
                            AND newer.attempt>a.attempt
                      ) AS current_attempt
               FROM execution_anchors e
               JOIN node_attempts a ON a.node_run_id=e.node_run_id
               WHERE a.run_id=?
               ORDER BY a.node_id,a.attempt,e.anchor_id""", (run_id,),
        ).fetchall())
        if anchors:
            pairs: list[tuple[str, str]] = []
            seen: set[tuple[str, str]] = set()

            def add(session_id: Any, turn_id: Any) -> None:
                pair = (str(session_id or "").strip(), str(turn_id or "").strip())
                if all(pair) and pair not in seen:
                    seen.add(pair)
                    pairs.append(pair)

            for anchor_id, node_run_id, session_id, turn_id, raw, linked_id, current in anchors:
                if not current or (linked_id and linked_id != anchor_id):
                    continue
                try:
                    payload = json.loads(raw or "{}")
                except (TypeError, ValueError):
                    add(session_id, turn_id)
                    continue
                if not isinstance(payload, Mapping):
                    add(session_id, turn_id)
                    continue
                admission = payload.get("executionAdmission")
                if isinstance(admission, Mapping) and admission.get("status") == "creating":
                    # This flag and the published child identities come from
                    # one snapshot. Never ack an empty/partial admission.
                    scope.admission_pending = True
                meeting = payload.get("meeting")
                if isinstance(meeting, Mapping):
                    from .completion_dependency import _receipt_handles
                    from .domain_ports import AgentTaskHandle

                    handle = AgentTaskHandle(
                        str(session_id or ""), int(payload.get("sessionAttempt") or 1),
                        str(payload.get("taskId") or ""), str(turn_id or ""),
                        meeting_room_id=str(meeting.get("roomId") or ""),
                        meeting_round_id=str(meeting.get("roundId") or ""),
                        meeting_participants=tuple(meeting.get("participants") or ()),
                    )
                    participants = _receipt_handles(handle)
                    if (not handle.meeting_room_id or not handle.meeting_round_id
                            or not any(p["sessionId"] == session_id and p["turnId"] == turn_id for p in participants)):
                        raise ValueError("cancel_run meeting anchor has inconsistent scalar identity")
                    scope.meetings.append({"runId": run_id, "nodeRunId": node_run_id,
                        "roomId": handle.meeting_room_id, "roundId": handle.meeting_round_id,
                        "participants": participants})
                    # Speaker identities are synthetic chat-room Turns. Their
                    # stop and terminal proof belong to the native round.
                    continue
                add(session_id, turn_id)
                root = payload.get("rootSession")
                root = root if isinstance(root, Mapping) else {}
                root_id = str(session_id or root.get("sessionId") or "").strip()
                # Scalar columns own an existing root Turn. JSON cannot replace
                # it with a later Turn on the same reusable Session.
                if not turn_id and root_id and root.get("sessionId") == root_id:
                    add(root_id, root.get("turnId"))
                for child in payload.get("scopedSessions") or []:
                    if not isinstance(child, Mapping) or not root_id:
                        continue
                    lineage = [str(child.get(key) or "").strip()
                               for key in ("rootSessionId", "parentSessionId") if child.get(key)]
                    if (child.get("workflowRunId", run_id) != run_id
                            or child.get("nodeRunId", node_run_id) != node_run_id
                            or not lineage or any(value != root_id for value in lineage)):
                        continue
                    if child.get("sessionId") == root_id:
                        continue
                    add(child.get("sessionId"), child.get("turnId"))
            return pairs

    from .store import WorkflowRunStore
    from .task_bundle_lifecycle import _ACTIVE_SUBTASK_STATUSES

    record = WorkflowRunStore().get_run(run_id)
    if record is None:
        return []
    pairs: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for bundle in record.get("taskBundles") or []:
        if not isinstance(bundle, Mapping):
            continue
        for subtask in bundle.get("subtasks") or []:
            if not isinstance(subtask, Mapping):
                continue
            if str(subtask.get("status") or "") not in _ACTIVE_SUBTASK_STATUSES:
                continue
            session_id = str(subtask.get("sessionId") or "").strip()
            turn_id = str(subtask.get("turnId") or "").strip()
            if session_id and turn_id and (session_id, turn_id) not in seen:
                seen.add((session_id, turn_id))
                pairs.append((session_id, turn_id))
    for snapshot in record.get("bindingSnapshots") or []:
        if not isinstance(snapshot, Mapping):
            continue
        session_id = str(snapshot.get("sessionId") or "").strip()
        turn_id = str(snapshot.get("turnId") or "").strip()
        if session_id and turn_id and (session_id, turn_id) not in seen:
            seen.add((session_id, turn_id))
            pairs.append((session_id, turn_id))
    return pairs


def _close_cancel_run_meeting(target: Mapping[str, Any]) -> bool:
    """Stop only the frozen native round, and prove its own terminal record."""
    from core.web.services import chat_room_service

    room_id, round_id = target["roomId"], target["roundId"]
    room = chat_room_service.get_chat_room_detail(room_id, reconcile=False, participant_index=False)
    if not isinstance(room, Mapping) or room.get("roomId") != room_id:
        raise ValueError("cancel_run meeting room is unavailable")
    config = room.get("config") or {}
    authority = config.get("operatorDiscussionAuthority") or {}
    rounds = [item for item in room.get("rounds") or []
              if isinstance(item, Mapping) and item.get("roundId") == round_id]
    if len(rounds) != 1:
        raise ValueError("cancel_run frozen meeting round is unavailable")
    native_round = rounds[0]
    for binding in (config, authority, native_round.get("config") or {}):
        if (binding.get("workflowRunId") != target["runId"]
                or binding.get("nodeRunId") != target["nodeRunId"]):
            raise ValueError("cancel_run meeting belongs to another run or attempt")
    agent_ids = {item.get("agentId") for item in authority.get("participants") or []}
    seats = {(item.get("sessionId"), item.get("participantId"))
             for item in room.get("participants") or [] if item.get("agentId") in agent_ids}
    frozen = {(item["sessionId"], item["participantId"]) for item in target["participants"]}
    if not agent_ids or seats != frozen:
        raise ValueError("cancel_run meeting participants differ from the frozen anchor")
    status = str(native_round.get("status") or "").lower()
    if status in chat_room_service.RUNNING_ROUND_STATUSES:
        if room.get("activeRoundId") != round_id:
            raise ValueError("cancel_run frozen meeting is not the active round")
        if status != "stopping":
            chat_room_service.stop_chat_room_round(room_id, expected_round_id=round_id,
                                                  reason="Research workflow cancelled")
        return False
    if (status not in {"completed", "stopped", "failed"}
            or not native_round.get("finishedAt") or room.get("activeRoundId") == round_id):
        return False
    store = chat_room_service._work_run_store()
    snapshot = store.load_snapshot("chat_room_round", round_id) or {}
    return bool(snapshot.get("roomId") == room_id and snapshot.get("roundId") == round_id
                and snapshot.get("status") in {"completed", "stopped", "failed"}
                and snapshot.get("finishedAt")
                and store.load_run_index("chat_room_round").get("activeRunId") != round_id)


def _close_cancel_run_turn(session_service: Any, session_id: str, turn_id: str) -> str:
    """Stop one in-flight turn or close its stale chat_turn snapshot.

    Returns an outcome label; raises on unexpected failures so the caller can
    isolate per-turn errors.

    When the in-process running set no longer knows the session,
    ``request_stop_session_turn`` early-returns WITHOUT persisting any
    terminal state (control.py early-exit branch).  In that case this writes
    the terminal snapshot directly through ``_persist_chat_turn_work_run`` —
    the canonical single writer for chat_turn records, whose terminal status
    also clears the work-run index activeRunId.  Chosen over
    ``_settle_stale_chat_turn_work_run`` because the latter additionally
    rewrites conversation state, appends runtime notices and clears turn
    control — recovery side effects owned by the stale-run reconciler, not
    needed to close a cancelled run's turn.
    """
    store = getattr(session_service, "_WORK_RUN_STORE", None)
    snapshot = store.load_snapshot("chat_turn", turn_id) if store is not None else None
    if snapshot is not None:
        status = str(
            snapshot.get("status") or snapshot.get("currentPhase") or ""
        ).strip().lower()
        if status not in _CHAT_TURN_OPEN_STATUSES:
            return "already_terminal"
    if session_service._is_session_running(session_id):
        session_service.request_stop_session_turn(session_id, expected_turn_id=turn_id)
        return "stop_requested"
    session_service._persist_chat_turn_work_run(
        session_id=session_id,
        turn_id=turn_id,
        status="stopped",
        summary=session_service.text_for(
            session_service.get_web_language(),
            zh="研究工作流已取消，本轮已停止。",
            en="The research workflow was cancelled; this turn was stopped.",
        ),
        finished_at=session_service._now_timestamp(),
        updated_at=session_service._now_timestamp(),
    )
    return "snapshot_closed"
