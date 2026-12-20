"""Advance one run as far as this worker's queue allows (D-007, D-008).

Exactly one executor works on a run at a time: it holds a session-level advisory lock on a
dedicated connection for the whole execution. PostgreSQL releases that lock the moment a
crashed worker's connection closes, which is what the recovery sweep relies on.

Decision table for a delivery:
- run terminal, failed or blocked → nothing to do (a retry is an explicit owner action);
- awaiting spend approval → nothing to do (the decision service moves it on);
- checkpoint paused on the spend interrupt → resume with the decision;
- no checkpoint, or a finished one while the run is still processing → start from START
  (nodes are idempotent, so this only redoes what is not persisted);
- next node belongs to another queue → hand over without invoking.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import Command
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from backend.core.logging import get_logger
from backend.db.locks import advisory_session_unlock, try_advisory_session_lock
from backend.domain.enums import RunStatus
from backend.workers.outbox import claim_for_consumption
from backend.workflows.context import WorkflowContext
from backend.workflows.graph import NODE_QUEUES, Queue, build_graph
from backend.workflows.runs import close_interrupted_attempts, get_run
from backend.workflows.state_machine import PROCESSING

log = get_logger(__name__)


class Outcome(StrEnum):
    LOCKED = "locked"  # another worker holds the run: retry this delivery later
    DUPLICATE = "duplicate"  # this outbox event was already consumed
    IDLE = "idle"  # nothing to do in the run's current state
    WAITING = "waiting"  # paused for the owner (spend approval)
    HANDOVER = "handover"  # the next node runs on another queue
    FINISHED = "finished"  # the graph reached its end (or halted)


@dataclass(frozen=True, slots=True)
class AdvanceResult:
    outcome: Outcome
    next_queue: Queue | None = None


def run_lock_name(run_id: uuid.UUID) -> str:
    return f"youagent.run.{run_id}"


def _config(run_id: uuid.UUID) -> RunnableConfig:
    return {"configurable": {"thread_id": str(run_id)}}


def advance(
    ctx: WorkflowContext,
    engine: Engine,
    checkpointer: BaseCheckpointSaver[Any],
    run_id: uuid.UUID,
    *,
    queue: Queue,
    decision: str | None = None,
    outbox_event_id: uuid.UUID | None = None,
) -> AdvanceResult:
    lock = run_lock_name(run_id)
    conn = engine.connect().execution_options(isolation_level="AUTOCOMMIT")
    try:
        if not try_advisory_session_lock(conn, lock):
            return AdvanceResult(Outcome.LOCKED)
        try:
            return _advance_locked(
                ctx, checkpointer, run_id, queue=queue, decision=decision,
                outbox_event_id=outbox_event_id,
            )  # fmt: skip
        finally:
            try:
                advisory_session_unlock(conn, lock)
            except SQLAlchemyError:
                # Never return a connection that might still hold the lock to the pool.
                conn.invalidate()
                raise
    finally:
        conn.close()


def _advance_locked(  # noqa: PLR0911 - one exit per executor outcome
    ctx: WorkflowContext,
    checkpointer: BaseCheckpointSaver[Any],
    run_id: uuid.UUID,
    *,
    queue: Queue,
    decision: str | None,
    outbox_event_id: uuid.UUID | None,
) -> AdvanceResult:
    with ctx.sessions() as session, session.begin():
        if outbox_event_id is not None and not claim_for_consumption(session, outbox_event_id):
            return AdvanceResult(Outcome.DUPLICATE)
        run = get_run(session, run_id)
        status = RunStatus(run.status)
        # The database is authoritative for the owner's decision; the message may lack it
        # (for example a delivery created by the recovery sweep).
        decision = run.spend_decision or decision
        if status == RunStatus.AWAITING_SPEND_APPROVAL:
            return AdvanceResult(Outcome.WAITING)
        if status not in PROCESSING:
            # The run was stopped (for example canceled) while a worker was inside a step, and
            # that worker then died or hit an infrastructure error. Nothing will resume the
            # step, so close its attempt now instead of leaving it `running` forever.
            closed = close_interrupted_attempts(
                session, run_id, message=f"The run was {status.value} before this attempt finished."
            )
            if closed:
                log.warning("run_attempts_closed_after_stop", run_id=str(run_id), attempts=closed)
            return AdvanceResult(Outcome.IDLE)
        closed = close_interrupted_attempts(session, run_id)
        if closed:
            log.warning("run_attempts_interrupted", run_id=str(run_id), attempts=closed)

    graph = build_graph(ctx, checkpointer)
    config = _config(run_id)
    snapshot = graph.get_state(config)
    paused = any(task.interrupts for task in snapshot.tasks)
    payload: Any
    if paused:
        if decision is None:
            return AdvanceResult(Outcome.WAITING)
        payload = Command(resume=decision)
    elif snapshot.created_at is not None and snapshot.next:
        next_queue = NODE_QUEUES[snapshot.next[0]]
        if next_queue != queue:
            return AdvanceResult(Outcome.HANDOVER, next_queue)
        payload = None
    else:
        payload = {"run_id": str(run_id), "halted": False}

    other_queue_nodes = [node for node, q in NODE_QUEUES.items() if q != queue]
    graph.invoke(payload, config, interrupt_before=other_queue_nodes)
    after = graph.get_state(config)
    if any(task.interrupts for task in after.tasks):
        return AdvanceResult(Outcome.WAITING)
    if after.next:
        return AdvanceResult(Outcome.HANDOVER, NODE_QUEUES[after.next[0]])
    return AdvanceResult(Outcome.FINISHED)
