from __future__ import annotations

from datetime import timedelta

import pytest
from kombu import Queue

from backend.core.errors import ValidationFailedError
from backend.db.locks import lock_key
from backend.workers import tasks
from backend.workers.celery_app import QUEUES, app, create_celery
from backend.workers.outbox import RESERVED_KEYS, TOPIC_ROUTES, _backoff, add_outbox_event
from tests.conftest import make_settings


def test_celery_is_configured_for_reliability_and_safety() -> None:
    app = create_celery(make_settings())
    conf = app.conf
    assert conf.task_serializer == "json"
    assert conf.accept_content == ["json"]
    assert conf.task_acks_late is True
    assert conf.task_reject_on_worker_lost is True
    assert conf.worker_prefetch_multiplier == 1
    assert conf.task_time_limit == 2700
    assert conf.task_soft_time_limit == 2400
    assert conf.broker_transport_options["visibility_timeout"] == 10_800
    assert conf.task_create_missing_queues is False
    assert tuple(q.name for q in conf.task_queues if isinstance(q, Queue)) == QUEUES
    sweep = conf.beat_schedule["outbox-sweep"]
    assert sweep["task"] == "youagent.outbox.sweep"
    assert sweep["schedule"] == 2.0


def test_every_outbox_route_targets_a_registered_task_and_known_queue() -> None:
    assert tasks.maintenance_ping.name in app.tasks
    for route in TOPIC_ROUTES.values():
        assert route.task_name in app.tasks
        assert route.queue in QUEUES


def test_unknown_outbox_topic_is_rejected_before_touching_the_session() -> None:
    with pytest.raises(ValidationFailedError, match="Unknown outbox topic"):
        add_outbox_event(None, "nope.unknown", {})  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("attempts", "seconds"), [(1, 2), (2, 4), (5, 32), (8, 256), (9, 300), (100, 300)]
)
def test_outbox_backoff_is_exponential_and_capped(attempts: int, seconds: int) -> None:
    assert _backoff(attempts) == timedelta(seconds=seconds)


def test_lock_key_is_stable_signed_64_bit() -> None:
    key = lock_key("youagent.outbox.sweep")
    assert key == lock_key("youagent.outbox.sweep")
    assert key != lock_key("youagent.other")
    assert -(2**63) <= key < 2**63


@pytest.mark.parametrize(
    "payload",
    [{"unexpected": 1}, {"note": "x", "outbox_event_id": "forged"}, {"correlation_id": "x"}],
)
def test_unexpected_or_reserved_payload_keys_are_rejected(payload: dict[str, object]) -> None:
    with pytest.raises(ValidationFailedError, match="Unexpected payload keys"):
        add_outbox_event(None, "maintenance.ping", payload)  # type: ignore[arg-type]


def test_reserved_keys_are_never_declared_as_payload() -> None:
    for route in TOPIC_ROUTES.values():
        assert not (route.payload_keys & RESERVED_KEYS)
