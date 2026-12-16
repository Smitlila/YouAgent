"""Celery application: Redis broker, Postgres as source of truth (D-008).

Run with `celery --app=backend.workers.celery_app:app worker|beat`.
"""

from __future__ import annotations

from typing import Any

from celery import Celery, signals
from kombu import Queue

from backend.core.logging import configure_logging
from backend.core.settings import Settings, get_settings
from backend.workers import runtime

QUEUES = ("default", "media", "publish")


def create_celery(settings: Settings) -> Celery:
    app = Celery("youagent", broker=settings.redis_url, include=["backend.workers.tasks"])
    app.conf.update(
        # Security: JSON only, never pickle.
        task_serializer="json",
        accept_content=["json"],
        result_serializer="json",
        # Results live in Postgres, not in Celery.
        task_ignore_result=True,
        result_backend=None,
        # Reliability: acknowledge after completion; re-deliver if a worker dies.
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        worker_prefetch_multiplier=1,
        worker_cancel_long_running_tasks_on_connection_loss=True,
        task_time_limit=settings.task_time_limit_s,
        task_soft_time_limit=settings.task_soft_time_limit_s,
        broker_transport_options={"visibility_timeout": settings.broker_visibility_timeout_s},
        broker_connection_retry_on_startup=True,
        task_default_queue="default",
        task_queues=tuple(Queue(name) for name in QUEUES),
        task_create_missing_queues=False,
        beat_schedule={
            "outbox-sweep": {
                "task": "youagent.outbox.sweep",
                "schedule": settings.outbox_sweep_interval_s,
                "options": {"queue": "default", "expires": 30},
            },
            "workflow-recover": {
                "task": "youagent.workflow.recover",
                "schedule": settings.workflow_recover_interval_s,
                "options": {"queue": "default", "expires": 60},
            },
        },
        timezone="UTC",
        enable_utc=True,
        worker_hijack_root_logger=False,
        worker_send_task_events=False,
    )
    return app


@signals.setup_logging.connect
def _setup_logging(**_: Any) -> None:
    settings = get_settings()
    configure_logging(level=settings.log_level, json=settings.log_json)


@signals.worker_process_init.connect
def _worker_process_init(**_: Any) -> None:
    runtime.reset_after_fork()


@signals.worker_process_shutdown.connect
def _worker_process_shutdown(**_: Any) -> None:
    runtime.shutdown()


app = create_celery(get_settings())


def send_via_celery(task_name: str, *, kwargs: dict[str, Any], queue: str, task_id: str) -> None:
    """Default `TaskSender` used by the outbox."""
    app.send_task(task_name, kwargs=kwargs, queue=queue, task_id=task_id)
