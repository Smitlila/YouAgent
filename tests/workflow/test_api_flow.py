"""M2b acceptance through the API: render → approve (hash-bound) → edit → re-approve.

The pipeline runs in-process (`run_inline`) between API calls, exactly where the Celery
workers would run it. Covers: approval binds the exact render and metadata hashes; one
changed metadata byte needs re-approval; stale and missing If-Match; script, storyboard and
scene edits return the run to the right stage and invalidate the approval; only changed
scenes get new visuals; publishing re-checks the binding and is refused until M6.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.db.models import Approval, Asset, Scene, WorkflowRun
from backend.domain.enums import RunStatus
from backend.workflows import edits
from backend.workflows.context import WorkflowContext
from backend.workflows.edits import SceneChange
from tests.integration.conftest import ClientFactory, Owner, login
from tests.workflow.conftest import Channels, ContextFactory, Runner, load_config, priced

API = "/api/v1"


class Api:
    def __init__(self, client: TestClient, csrf: str) -> None:
        self.client = client
        self.csrf = csrf

    def __call__(
        self, method: str, path: str, *, if_match: int | None = None, **kwargs: Any
    ) -> Any:
        headers = {"X-CSRF-Token": self.csrf}
        if if_match is not None:
            headers["If-Match"] = f'"r{if_match}"'
        return self.client.request(method, API + path, headers=headers, **kwargs)


@pytest.fixture
def api(make_client: ClientFactory, owner: Owner) -> Api:
    client = make_client()
    return Api(client, login(client, owner))


def rendered_run(ctx: WorkflowContext, runner: Runner, channels: Channels) -> uuid.UUID:
    run_id = channels.brief(channels.create())[0]
    runner.run_inline(ctx, run_id)
    return run_id


def approve(api: Api, run: dict[str, Any]) -> Any:
    render = api("GET", f"/renders/{run['current_render_id']}").json()
    metadata = api("GET", f"/metadata/{run['current_metadata_id']}").json()
    return api(
        "POST",
        f"/renders/{render['id']}/approve",
        json={"render_sha256": render["sha256"], "metadata_sha256": metadata["sha256"]},
    )


def test_approval_binds_exact_hashes_and_one_metadata_byte_needs_reapproval(
    ctx: WorkflowContext, runner: Runner, channels: Channels, api: Api, db: Session
) -> None:
    run_id = rendered_run(ctx, runner, channels)
    run = api("GET", f"/runs/{run_id}").json()
    assert run["status"] == "awaiting_publish_approval"
    assert "approve" in run["actions"]

    render = api("GET", f"/renders/{run['current_render_id']}").json()
    assert render["is_current"] is True
    assert render["qa_report"]["verdict"] in {"pass", "warn"}
    assert set(render["files"]) == {
        "video",
        "manifest",
        "captions_srt",
        "captions_vtt",
        "contact_sheet",
    }
    assert all(url and "X-Amz-Signature" in url for url in render["files"].values())
    renders = api("GET", "/renders", params={"run_id": str(run_id)}).json()["items"]
    assert sorted(r["kind"] for r in renders) == ["final", "preview"]
    metadata_resp = api("GET", f"/metadata/{run['current_metadata_id']}")
    metadata = metadata_resp.json()
    assert metadata_resp.headers["ETag"] == '"r1"'
    assert metadata["contains_synthetic_media"] is True
    assert "#Shorts" in metadata["description"]

    # Wrong hashes are refused, the right ones approve (and a repeat is idempotent).
    wrong = api(
        "POST",
        f"/renders/{render['id']}/approve",
        json={"render_sha256": "0" * 64, "metadata_sha256": metadata["sha256"]},
    )
    assert (wrong.status_code, wrong.json()["error"]["code"]) == (409, "stale_revision")
    first = approve(api, run)
    assert first.status_code == 201, first.text
    assert approve(api, run).json()["id"] == first.json()["id"]
    approval = first.json()
    assert (approval["render_sha256"], approval["metadata_sha256"]) == (
        render["sha256"],
        metadata["sha256"],
    )
    assert approval["privacy_status"] == "private"
    assert api("GET", f"/runs/{run_id}").json()["status"] == "approved"
    public = api(
        "POST",
        f"/renders/{render['id']}/approve",
        json={
            "render_sha256": render["sha256"],
            "metadata_sha256": metadata["sha256"],
            "privacy_status": "public",
        },
    )
    assert public.json()["error"]["code"] == "conflict"  # already approved with other settings

    # Publishing re-checks the binding, then refuses: YouTube is connected in M6.
    refused = api("POST", "/publish-jobs", json={"approval_id": approval["id"]})
    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "provider_disabled")

    edit_one_metadata_byte_and_reapprove(
        api, db, run_id, render=render, metadata=metadata, approval=approval
    )


def edit_one_metadata_byte_and_reapprove(
    api: Api,
    db: Session,
    run_id: uuid.UUID,
    *,
    render: dict[str, Any],
    metadata: dict[str, Any],
    approval: dict[str, Any],
) -> None:
    patch = {"title": metadata["title"] + "!"}
    assert api("PATCH", f"/metadata/{metadata['id']}", json=patch).status_code == 428
    edited = api("PATCH", f"/metadata/{metadata['id']}", json=patch, if_match=1)
    assert edited.status_code == 200, edited.text
    assert edited.headers["ETag"] == '"r2"'
    assert edited.json()["status"] == "awaiting_publish_approval"
    assert edited.json()["approvals_invalidated"] == 1
    stale = api("PATCH", f"/metadata/{metadata['id']}", json={"title": "Another"}, if_match=1)
    assert (stale.status_code, stale.json()["error"]["code"]) == (409, "stale_revision")
    assert api(
        "PATCH", f"/metadata/{metadata['id']}", json={"title": "x<y"}, if_match=1
    ).status_code in {409, 422}

    old = db.get_one(Approval, uuid.UUID(approval["id"]))
    db.refresh(old)
    assert (old.status, old.invalidated_reason) == ("invalidated", "metadata edited (revision 2)")
    gone = api("POST", "/publish-jobs", json={"approval_id": approval["id"]})
    assert gone.json()["error"]["code"] == "approval_required"
    again = api(
        "POST",
        f"/renders/{render['id']}/approve",
        json={"render_sha256": render["sha256"], "metadata_sha256": metadata["sha256"]},
    )
    assert again.json()["error"]["code"] == "stale_revision"  # the old metadata hash

    run = api("GET", f"/runs/{run_id}").json()
    new_metadata = api("GET", f"/metadata/{run['current_metadata_id']}").json()
    assert new_metadata["title"] == patch["title"]
    assert new_metadata["author"] == "owner"
    assert new_metadata["sha256"] != metadata["sha256"]
    assert run["current_render_id"] == render["id"]  # metadata edits never re-render
    public = api(
        "POST",
        f"/renders/{render['id']}/approve",
        json={
            "render_sha256": render["sha256"],
            "metadata_sha256": new_metadata["sha256"],
            "privacy_status": "public",
        },
    )
    assert public.json()["error"]["code"] == "validation_error"  # public uploads are off
    reapproved = approve(api, run)
    assert reapproved.status_code == 201
    assert reapproved.json()["metadata_sha256"] == new_metadata["sha256"]
    synthetic = api(
        "PATCH",
        f"/metadata/{new_metadata['id']}",
        json={"contains_synthetic_media": False},
        if_match=2,
    )
    assert synthetic.status_code == 422


def test_script_edit_after_approval_replans_and_rerenders(
    ctx: WorkflowContext, runner: Runner, channels: Channels, api: Api, db: Session
) -> None:
    run_id = rendered_run(ctx, runner, channels)
    before = api("GET", f"/runs/{run_id}").json()
    assert approve(api, before).status_code == 201
    script = api("GET", f"/scripts/{before['current_script_id']}").json()
    assert script["is_current"] is True

    body = {"hook": "Here is a stranger fact.", "body": script["body"], "payoff": script["payoff"]}
    assert api("PATCH", f"/scripts/{script['id']}", json=body, if_match=9).status_code == 409
    same = {k: script[k] for k in ("hook", "body", "payoff")}
    assert api("PATCH", f"/scripts/{script['id']}", json=same, if_match=1).status_code == 422
    edited = api("PATCH", f"/scripts/{script['id']}", json=body, if_match=1)
    assert edited.status_code == 200, edited.text
    assert (edited.json()["status"], edited.json()["revision"]) == ("storyboarding", 2)
    assert edited.json()["approvals_invalidated"] == 1

    runner.run_inline(ctx, run_id)
    after = api("GET", f"/runs/{run_id}").json()
    assert after["status"] == "awaiting_publish_approval"
    new_script = api("GET", f"/scripts/{after['current_script_id']}").json()
    assert (new_script["revision"], new_script["author"]) == (2, "owner")
    assert new_script["hook"] == body["hook"]
    board = api("GET", f"/storyboards/{after['current_storyboard_id']}").json()
    assert board["revision"] == 2
    assert board["script_id"] == new_script["id"]
    assert after["current_render_id"] != before["current_render_id"]
    assert after["current_metadata_id"] != before["current_metadata_id"]
    old_script = api("GET", f"/scripts/{script['id']}").json()
    assert old_script["is_current"] is False  # revisions are immutable and kept


def test_storyboard_edit_regenerates_only_changed_scenes(
    ctx: WorkflowContext, runner: Runner, channels: Channels, api: Api, db: Session
) -> None:
    run_id = rendered_run(ctx, runner, channels)
    run = api("GET", f"/runs/{run_id}").json()
    board = api("GET", f"/storyboards/{run['current_storyboard_id']}").json()
    scenes = board["scenes"]
    still = next(s for s in scenes if s["asset_type"] == "animated_still")
    change = {"scenes": [{"id": still["id"], "visual_prompt": "a red lighthouse at dawn"}]}

    assert api("PATCH", f"/storyboards/{board['id']}", json=change).status_code == 428
    unsupported = {"scenes": [{"id": still["id"], "asset_type": "motion_graphics"}]}
    assert (
        api("PATCH", f"/storyboards/{board['id']}", json=unsupported, if_match=1).status_code == 422
    )
    edited = api("PATCH", f"/storyboards/{board['id']}", json=change, if_match=1)
    assert edited.status_code == 200, edited.text
    assert (edited.json()["status"], edited.json()["revision"]) == ("generating", 2)
    assert edited.json()["spend_estimate_micro_usd"] == 0
    runner.run_inline(ctx, run_id)

    run = api("GET", f"/runs/{run_id}").json()
    assert run["status"] == "awaiting_publish_approval"
    new_board = api("GET", f"/storyboards/{run['current_storyboard_id']}").json()
    old_assets = {s["scene_index"]: s["asset_id"] for s in scenes}
    new_assets = {s["scene_index"]: s["asset_id"] for s in new_board["scenes"]}
    changed = {i for i in new_assets if new_assets[i] != old_assets[i]}
    assert changed == {still["scene_index"]}
    edited_scene = next(s for s in new_board["scenes"] if s["scene_index"] == still["scene_index"])
    assert edited_scene["visual_prompt"] == "a red lighthouse at dawn"

    # Regenerate one scene: a new variant (new seed) of the same prompt.
    regen = api("POST", f"/scenes/{edited_scene['id']}/regenerate")
    assert regen.status_code == 200, regen.text
    assert regen.json()["revision"] == 3
    old_scene = api("POST", f"/scenes/{still['id']}/regenerate")
    assert old_scene.json()["error"]["code"] == "conflict"  # not editable while generating
    runner.run_inline(ctx, run_id)
    final = api("GET", f"/runs/{run_id}").json()
    third = api("GET", f"/storyboards/{final['current_storyboard_id']}").json()
    regenerated = next(s for s in third["scenes"] if s["scene_index"] == still["scene_index"])
    assert regenerated["variant"] == 1
    assert regenerated["asset_id"] != edited_scene["asset_id"]
    a = db.get_one(Asset, uuid.UUID(regenerated["asset_id"]))
    b = db.get_one(Asset, uuid.UUID(edited_scene["asset_id"]))
    assert a.sha256 != b.sha256
    others = {s["scene_index"]: s["asset_id"] for s in third["scenes"]}
    assert all(others[i] == new_assets[i] for i in others if i != still["scene_index"])
    stale = api("POST", f"/scenes/{edited_scene['id']}/regenerate")
    assert stale.json()["error"]["code"] == "stale_revision"  # scene of an old revision


def test_a_priced_scene_edit_waits_for_spend_approval(
    *,
    make_context: ContextFactory,
    ctx: WorkflowContext,
    runner: Runner,
    channels: Channels,
    db: Session,
    owner: Owner,
) -> None:
    run_id = rendered_run(ctx, runner, channels)
    priced_ctx = make_context(load_config(mock_image=priced(40_000, "image")))
    run = db.get_one(WorkflowRun, run_id)
    scene = db.scalars(
        select(Scene).where(
            Scene.storyboard_id == run.current_storyboard_id, Scene.asset_type == "animated_still"
        )
    ).first()
    assert scene is not None
    result = edits.edit_storyboard(
        db,
        priced_ctx,
        run.current_storyboard_id or uuid.uuid4(),
        owner_id=owner.id,
        if_match=1,
        changes=[
            SceneChange(
                scene_id=scene.id, visual_prompt="a blue whale", fields=frozenset({"visual_prompt"})
            )
        ],
    )
    db.commit()
    assert result.status == RunStatus.AWAITING_SPEND_APPROVAL
    assert (result.spend_estimate_micro_usd or 0) > 0
