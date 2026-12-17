"""M2b API conventions: pagination, idempotency, If-Match, SSE, run actions and ownership.

Real PostgreSQL, Redis and Garage through the FastAPI app. The full pipeline (render,
approval binding, edits) is exercised in `tests/workflow/test_api_flow.py`.
"""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session
from youagent_api.access import check_channel

from backend.core.clock import utcnow
from backend.core.errors import ForbiddenError
from backend.db.models import AuditEvent, IdempotencyKey, WorkflowRun
from backend.domain.enums import RunStatus, RunStopReason
from backend.workflows.events import RunEventType, append_run_event
from backend.workflows.runs import transition_run
from tests.integration.conftest import ClientFactory, Owner, login
from tests.integration.test_run_transitions import make_run

API = "/api/v1"


class Api:
    """A logged-in client that sends the CSRF header on every request."""

    def __init__(self, client: TestClient, csrf: str) -> None:
        self.client = client
        self.headers = {"X-CSRF-Token": csrf}

    def call(self, method: str, path: str, *, headers: dict[str, str] | None = None,
             **kwargs: Any) -> Any:  # fmt: skip
        return self.client.request(
            method, API + path, headers={**self.headers, **(headers or {})}, **kwargs
        )


@pytest.fixture
def api(make_client: ClientFactory, owner: Owner) -> Api:
    client = make_client()
    return Api(client, login(client, owner))


def error_code(response: Any) -> str:
    code: str = response.json()["error"]["code"]
    return code


# ---------------------------------------------------------------------------- channels
def test_channel_crud_with_default_profile(api: Api) -> None:
    created = api.call("POST", "/channels", json={"name": "Science"})
    assert created.status_code == 201, created.text
    channel = created.json()
    assert channel["connection_status"] == "not_connected"
    assert channel["public_publishing_enabled"] is False

    profiles = api.call("GET", "/profiles", params={"channel_id": channel["id"]}).json()
    assert [p["channel_id"] for p in profiles["items"]] == [channel["id"]]
    assert profiles["items"][0]["monthly_budget_micro_usd"] == 150_000_000

    renamed = api.call("PATCH", f"/channels/{channel['id']}", json={"name": "Space"})
    assert renamed.json()["name"] == "Space"
    assert api.call("PATCH", f"/channels/{channel['id']}", json={}).status_code == 422
    assert api.call("GET", f"/channels/{channel['id']}").json()["name"] == "Space"
    assert api.call("DELETE", f"/channels/{channel['id']}").status_code == 204
    assert api.call("GET", f"/channels/{channel['id']}").status_code == 404


def test_channel_with_history_cannot_be_deleted(api: Api, db: Session, owner: Owner) -> None:
    run_id = make_run(db, owner)
    channel_id = db.get_one(WorkflowRun, run_id).channel_id
    response = api.call("DELETE", f"/channels/{channel_id}")
    assert (response.status_code, error_code(response)) == (409, "conflict")


def test_profile_patch_requires_the_current_revision(api: Api) -> None:
    channel = api.call("POST", "/channels", json={"name": "c"}).json()
    profile = api.call("GET", "/profiles", params={"channel_id": channel["id"]}).json()["items"][0]
    path = f"/profiles/{profile['id']}"
    got = api.call("GET", path)
    assert got.headers["ETag"] == '"r1"'
    body = {"niche": "space", "prohibited_topics": ["gambling"], "timezone": "Europe/Paris"}

    missing = api.call("PATCH", path, json=body)
    assert (missing.status_code, error_code(missing)) == (428, "precondition_required")
    stale = api.call("PATCH", path, json=body, headers={"If-Match": '"r7"'})
    assert (stale.status_code, error_code(stale)) == (409, "stale_revision")
    assert stale.json()["error"]["details"]["current_revision"] == 1
    bad = api.call("PATCH", path, json=body, headers={"If-Match": "yesterday"})
    assert bad.status_code == 422

    ok = api.call("PATCH", path, json=body, headers={"If-Match": '"r1"'})
    assert ok.status_code == 200, ok.text
    assert ok.headers["ETag"] == '"r2"'
    assert ok.json()["niche"] == "space"
    again = api.call("PATCH", path, json={"niche": "oceans"}, headers={"If-Match": '"r1"'})
    assert error_code(again) == "stale_revision"  # the second writer loses
    invalid = api.call("PATCH", path, json={"timezone": "Mars/Base"}, headers={"If-Match": "r2"})
    assert invalid.status_code == 422
    nulled = api.call("PATCH", path, json={"language": None}, headers={"If-Match": "r2"})
    assert nulled.status_code == 422

    duplicate = api.call("POST", "/profiles", json={"channel_id": channel["id"]})
    assert error_code(duplicate) == "conflict"
    assert api.call("DELETE", path).status_code == 204
    recreated = api.call("POST", "/profiles", json={"channel_id": channel["id"], "niche": "x"})
    assert recreated.status_code == 201
    assert recreated.json()["revision"] == 1


# -------------------------------------------------------------------------- pagination
def test_cursor_pagination_walks_every_item_once(api: Api) -> None:
    made = [api.call("POST", "/channels", json={"name": f"c{i}"}).json()["id"] for i in range(5)]
    seen: list[str] = []
    cursor = None
    pages = 0
    while True:
        params: dict[str, Any] = {"limit": 2} | ({"cursor": cursor} if cursor else {})
        page = api.call("GET", "/channels", params=params).json()
        seen += [c["id"] for c in page["items"]]
        pages += 1
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert pages == 3
    assert seen == list(reversed(made))  # newest first, no duplicates, nothing missed
    assert api.call("GET", "/channels", params={"cursor": "%%%"}).status_code == 422
    assert api.call("GET", "/channels", params={"limit": 0}).status_code == 422
    assert api.call("GET", "/channels", params={"limit": 101}).status_code == 422


# ------------------------------------------------------------------------- idempotency
def test_idempotency_key_replays_and_rejects_reuse(api: Api, db: Session) -> None:
    key = {"Idempotency-Key": "make-channel-1"}
    first = api.call("POST", "/channels", json={"name": "One"}, headers=key)
    replay = api.call("POST", "/channels", json={"name": "One"}, headers=key)
    assert (first.status_code, replay.status_code) == (201, 201)
    assert replay.json() == first.json()
    assert replay.headers["Idempotent-Replayed"] == "true"
    assert len(api.call("GET", "/channels").json()["items"]) == 1

    reused = api.call("POST", "/channels", json={"name": "Two"}, headers=key)
    assert (reused.status_code, error_code(reused)) == (409, "conflict")
    invalid = api.call("POST", "/channels", json={"name": "x"}, headers={"Idempotency-Key": "a b"})
    assert invalid.status_code == 422

    # An expired key is forgotten: the request runs again.
    db.execute(update(IdempotencyKey).values(expires_at=utcnow() - timedelta(seconds=1)))
    db.commit()
    fresh = api.call("POST", "/channels", json={"name": "One"}, headers=key)
    assert fresh.status_code == 201
    assert fresh.json()["id"] != first.json()["id"]


def test_a_failed_request_does_not_consume_its_key(api: Api) -> None:
    key = {"Idempotency-Key": "brief-1"}
    missing = {"channel_id": str(uuid.uuid4()), "prompt": "Two science Shorts"}
    assert api.call("POST", "/briefs", json=missing, headers=key).status_code == 404
    channel = api.call("POST", "/channels", json={"name": "c"}).json()
    body = {"channel_id": channel["id"], "prompt": "Two science Shorts", "count": 2}
    created = api.call("POST", "/briefs", json=body, headers={"Idempotency-Key": "brief-2"})
    assert created.status_code == 201, created.text
    assert [r["sequence"] for r in created.json()["runs"]] == [1, 2]
    replay = api.call("POST", "/briefs", json=body, headers={"Idempotency-Key": "brief-2"})
    assert replay.json() == created.json()
    runs = api.call("GET", "/runs", params={"brief_id": created.json()["brief"]["id"]}).json()
    assert len(runs["items"]) == 2


# ------------------------------------------------------------------------ run actions
def test_assistant_parse_creates_nothing(api: Api, db: Session) -> None:
    empty = api.call("POST", "/assistant/parse", json={"prompt": "Three space Shorts"}).json()
    assert empty["brief"] is None
    assert "no channel" in empty["notes"][0]
    channel = api.call("POST", "/channels", json={"name": "c"}).json()
    audited = db.scalar(select(func.count()).select_from(AuditEvent))
    parsed = api.call("POST", "/assistant/parse", json={"prompt": "Three space Shorts"}).json()
    assert parsed["brief"]["channel_id"] == channel["id"]
    assert parsed["brief"]["count"] == 3
    assert parsed["estimated_cost_micro_usd"] == 0
    assert {p["tier"] for p in parsed["providers"]} <= {"mock", "local"}
    assert api.call("GET", "/runs").json()["items"] == []
    assert db.scalar(select(func.count()).select_from(AuditEvent)) == audited
    # The preview is ready to POST as is.
    created = api.call("POST", "/briefs", json=parsed["brief"])
    assert created.status_code == 201, created.text
    assert len(created.json()["runs"]) == 3


def test_retry_resumes_the_failed_stage_and_cancel_is_final(
    api: Api, db: Session, owner: Owner
) -> None:
    run_id = make_run(db, owner)
    transition_run(db, run_id, RunStatus.RESEARCHING)
    transition_run(db, run_id, RunStatus.SCRIPTING)
    run = db.get_one(WorkflowRun, run_id)
    run.current_step = "script"
    db.flush()
    transition_run(db, run_id, RunStatus.FAILED, error_code=RunStopReason.PROVIDER_ERROR.value)
    db.commit()

    detail = api.call("GET", f"/runs/{run_id}").json()
    assert detail["status"] == "failed"
    assert {"retry", "cancel"} <= set(detail["actions"])
    retried = api.call("POST", f"/runs/{run_id}/retry")
    assert retried.status_code == 200, retried.text
    assert retried.json()["status"] == "scripting"
    assert error_code(api.call("POST", f"/runs/{run_id}/retry")) == "invalid_transition"

    canceled = api.call("POST", f"/runs/{run_id}/cancel")
    assert canceled.status_code == 200
    assert canceled.json()["run"]["status"] == "canceled"
    assert canceled.json()["run"]["error_code"] == "owner_canceled"
    assert canceled.json()["in_flight"] == []
    assert error_code(api.call("POST", f"/runs/{run_id}/cancel")) == "invalid_transition"
    actions = db.scalars(select(AuditEvent.action).order_by(AuditEvent.id)).all()
    assert {"run.retried", "run.canceled"} <= set(actions)


def test_ambiguous_paid_outcome_is_never_retried(api: Api, db: Session, owner: Owner) -> None:
    run_id = make_run(db, owner)
    transition_run(db, run_id, RunStatus.RESEARCHING)
    transition_run(db, run_id, RunStatus.BLOCKED,
                   error_code=RunStopReason.AMBIGUOUS_PAID_OUTCOME.value)  # fmt: skip
    db.commit()
    response = api.call("POST", f"/runs/{run_id}/retry")
    assert (response.status_code, error_code(response)) == (409, "conflict")
    assert "retry" not in api.call("GET", f"/runs/{run_id}").json()["actions"]


def test_add_a_run_to_an_existing_brief(api: Api) -> None:
    channel = api.call("POST", "/channels", json={"name": "c"}).json()
    brief = api.call("POST", "/briefs", json={"channel_id": channel["id"],
                                              "prompt": "One ocean Short"}).json()  # fmt: skip
    extra = api.call("POST", "/runs", json={"brief_id": brief["brief"]["id"]})
    assert extra.status_code == 201
    assert (extra.json()["sequence"], extra.json()["status"]) == (2, "queued")
    queued = api.call("GET", "/runs", params={"status": "queued"}).json()["items"]
    assert len(queued) == 2


# --------------------------------------------------------------------------------- SSE
def _sse(
    api: Api, run_id: uuid.UUID, headers: dict[str, str] | None = None
) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    with api.client.stream("GET", f"{API}/runs/{run_id}/events", headers=headers or {}) as resp:
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        text = resp.read().decode()
    for block in text.split("\n\n"):
        fields: dict[str, Any] = {}
        for line in block.splitlines():
            name, _, value = line.partition(": ")
            fields[name] = value
        if fields:
            frames.append(fields)
    return frames


def test_sse_replays_in_order_and_resumes_after_last_event_id(
    api: Api, db: Session, owner: Owner
) -> None:
    run_id = make_run(db, owner)
    transition_run(db, run_id, RunStatus.RESEARCHING)
    for n in range(3):
        append_run_event(db, run_id, RunEventType.STEP_STARTED, {"n": n})
    transition_run(db, run_id, RunStatus.CANCELED)
    db.commit()

    frames = _sse(api, run_id)
    events = [f for f in frames if "id" in f]
    seqs = [int(f["id"]) for f in events]
    assert seqs == sorted(seqs)
    assert len(seqs) == 5
    assert [f["event"] for f in events][1:4] == ["step.started"] * 3
    assert json.loads(events[1]["data"])["data"] == {"n": 0}
    assert frames[0].get("retry")
    assert frames[-1]["event"] == "stream.end"
    assert json.loads(frames[-1]["data"]) == {"status": "canceled"}

    resumed = [f for f in _sse(api, run_id, {"Last-Event-ID": str(seqs[2])}) if "id" in f]
    assert [int(f["id"]) for f in resumed] == seqs[3:]
    by_query = api.client.get(f"{API}/runs/{run_id}/events", params={"after": seqs[-1]})
    assert "id:" not in by_query.text
    bad = api.client.get(f"{API}/runs/{run_id}/events", headers={"Last-Event-ID": "x"})
    assert bad.status_code == 422


def test_sse_on_a_processing_run_sends_heartbeats_until_the_time_limit(
    make_client: ClientFactory, db: Session, owner: Owner
) -> None:
    client = make_client(sse_heartbeat_s=0.1, sse_max_stream_s=0.6)
    api = Api(client, login(client, owner))
    run_id = make_run(db, owner)
    frames = _sse(api, run_id)
    assert any(f.get("") == "keepalive" for f in frames)  # ": keepalive" comment lines
    assert all(f.get("event") != "stream.end" for f in frames)


# ----------------------------------------------------------------------- authorization
def test_every_mutating_route_requires_the_csrf_token(api: Api) -> None:
    spec = api.client.get(f"{API}/openapi.json").json()
    checked = 0
    for path, operations in spec["paths"].items():
        for method in operations:
            if method.upper() in {"GET", "HEAD"} or path.endswith("/auth/login"):
                continue
            concrete = path.removeprefix(API).replace("{", "").replace("}", "")
            concrete = "/".join(
                str(uuid.uuid4()) if part.endswith("_id") else part for part in concrete.split("/")
            )
            response = api.client.request(method.upper(), API + concrete, json={})
            assert response.status_code == 403, f"{method} {path} -> {response.status_code}"
            checked += 1
    assert checked >= 19  # every POST, PATCH and DELETE of M2b


def test_foreign_resources_are_forbidden_and_missing_ones_not_found(
    api: Api, db: Session, owner: Owner
) -> None:
    run_id = make_run(db, owner)
    channel_id = db.get_one(WorkflowRun, run_id).channel_id
    with pytest.raises(ForbiddenError):
        check_channel(db, channel_id, uuid.uuid4())  # another account's id
    for path in (f"/runs/{uuid.uuid4()}", f"/scripts/{uuid.uuid4()}",
                 f"/renders/{uuid.uuid4()}", f"/metadata/{uuid.uuid4()}",
                 f"/assets/{uuid.uuid4()}", f"/storyboards/{uuid.uuid4()}"):  # fmt: skip
        response = api.call("GET", path)
        assert (response.status_code, error_code(response)) == (404, "not_found"), path


def test_read_only_operational_endpoints(api: Api, db: Session, owner: Owner) -> None:
    budget = api.call("GET", "/budget").json()
    assert budget["spent_month_micro_usd"] == 0
    assert budget["monthly_limit_micro_usd"] == 150_000_000
    assert budget["live_mode"] is False
    assert api.call("GET", "/analytics").json() == {"items": [], "next_cursor": None}
    assert api.call("GET", "/topics").json()["items"] == []
    providers = api.call("GET", "/providers").json()
    assert {p["category"] for p in providers} >= {"llm", "image", "video", "tts"}
    api.call("POST", "/channels", json={"name": "audited"})
    audit = api.call("GET", "/audit", params={"action": "channel.created"}).json()
    assert [a["summary"] for a in audit["items"]] == ["audited"]
    assert api.call("GET", "/assets").json()["items"] == []
    assert api.call("GET", "/renders").json()["items"] == []
