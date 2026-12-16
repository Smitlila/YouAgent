"""M2a acceptance (D-030): concurrent run-event writers never commit out of `seq` order.

Writers race while a reader keeps resuming from its last seen `seq`, exactly like an SSE
client reconnecting with `Last-Event-ID`. If any event committed after a later `seq` was
already visible, the cursor would have jumped past it and the reader would miss it. The
writers hold their transaction open for a moment after inserting, which makes the race
real: without the advisory lock this test fails.
"""

from __future__ import annotations

import threading
import time
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.db.models import RunEvent
from backend.workflows.events import RunEventType, append_run_event, list_run_events
from tests.integration.conftest import Owner
from tests.integration.test_run_transitions import make_run

WRITERS = 8
EVENTS_PER_WRITER = 15


def test_resuming_reader_sees_every_event_in_seq_order(
    db: Session, owner: Owner, session_factory: sessionmaker[Session]
) -> None:
    run_id = make_run(db, owner)
    start = threading.Barrier(WRITERS + 1)
    done = threading.Event()
    errors: list[BaseException] = []

    def writer(index: int) -> None:
        try:
            start.wait()
            for n in range(EVENTS_PER_WRITER):
                with session_factory() as session, session.begin():
                    append_run_event(
                        session, run_id, RunEventType.STEP_STARTED, {"writer": index, "n": n}
                    )
                    time.sleep(0.002 * ((index + n) % 3))  # keep some transactions open
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(WRITERS)]
    for t in threads:
        t.start()
    seen: list[int] = []
    cursor = 0
    start.wait()
    while True:
        finished = done.is_set()
        with session_factory() as session:
            batch = list_run_events(session, run_id, after_seq=cursor, limit=1000)
        for event in batch:
            seen.append(event.seq)
            cursor = event.seq
        if finished:
            break
        if not any(t.is_alive() for t in threads):
            done.set()
    for t in threads:
        t.join(timeout=60)
    assert not errors

    total = WRITERS * EVENTS_PER_WRITER
    all_seqs = sorted(db.scalars(select(RunEvent.seq).where(RunEvent.run_id == run_id)).all())
    assert len(all_seqs) == total
    assert seen == all_seqs, "the resuming reader skipped or reordered events"


def test_event_payloads_are_clipped(db: Session, owner: Owner) -> None:
    run_id = make_run(db, owner)
    event = append_run_event(
        db, run_id, RunEventType.STEP_FAILED, {"error": "x" * 5000, "items": list(range(200))}
    )
    db.commit()
    assert len(event.data["error"]) == 500
    assert len(event.data["items"]) == 50


def test_events_are_filtered_by_run(db: Session, owner: Owner) -> None:
    first, second = make_run(db, owner), make_run(db, owner)
    append_run_event(db, first, RunEventType.CREATED, {})
    append_run_event(db, second, RunEventType.CREATED, {})
    db.commit()
    assert [e.run_id for e in list_run_events(db, first)] == [first]
    assert list_run_events(db, uuid.uuid4()) == []
