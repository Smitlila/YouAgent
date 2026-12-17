# YouAgent API (`/api/v1`)

The owner-only HTTP API behind the dashboard. The machine-readable contract is the OpenAPI document at `GET /api/v1/openapi.json` (interactive docs: `/api/v1/docs`). This page explains the conventions and lists every endpoint. Decisions: D-012 (auth), D-027 and D-046 (conventions), D-044 (approval binding), D-045 (edits), D-047 (retry and cancel).

## Authentication

1. `POST /auth/login` with `{"email", "password"}` sets an HttpOnly session cookie (`ya_session`) and returns a `csrf_token`.
2. Send `X-CSRF-Token: <csrf_token>` on every `POST`, `PATCH` and `DELETE`. Browsers' cross-site requests are refused by `Origin`.
3. `POST /auth/logout` revokes the session.

| Status | Meaning |
|---|---|
| `401 unauthenticated` | No valid session. Every route except `/health`, `/ready` and `/auth/login` needs one. |
| `403 forbidden` | Missing or wrong CSRF token, a cross-site `Origin`, or a resource that belongs to another account. |
| `404 not_found` | The resource does not exist. |

## Errors

Every error uses one envelope:

```json
{"error": {"code": "stale_revision", "message": "…", "details": {"current_revision": 2}, "correlation_id": "…"}}
```

| Code | HTTP | When |
|---|---|---|
| `validation_error` | 422 | The request body, query or headers are invalid (details list each problem). |
| `unauthenticated` | 401 | See above. |
| `forbidden` | 403 | See above. |
| `not_found` | 404 | See above. |
| `precondition_required` | 428 | A PATCH (or edit) was sent without `If-Match`. |
| `stale_revision` | 409 | `If-Match` names an old revision, the object is not the current revision, or an approval quotes old hashes. |
| `invalid_transition` | 409 | The run cannot do that in its current status (for example retrying a run that is not failed). |
| `conflict` | 409 | Other state conflicts: an `Idempotency-Key` reused for a different request, a channel with history, an edit while a run is processing. |
| `approval_required` | 409 | Publishing without a valid, current approval. |
| `provider_disabled` | 409 | The provider (or, before M6, YouTube publishing) is not available. |
| `budget_exceeded` | 402 | A limit would be exceeded (spec §08). |
| `pricing_unknown` | 409 | A provider's price cannot be computed. |
| `payload_too_large` | 413 | The body is over 1 MiB. |
| `internal_error` | 500 | An unexpected error (logged with the correlation id). |
| `rate_limited` | 429 | Too many login attempts (`Retry-After` header). |
| `service_unavailable` | 503 | A dependency is down. |

## Conventions

**Pagination.** Lists take `limit` (1–100, default 20) and `cursor`, newest first, and return `{"items": [...], "next_cursor": "…" | null}`. Pass `next_cursor` back as `cursor` for the next page. Cursors are opaque.

**Idempotency.** `POST` routes that create or change things accept an `Idempotency-Key` header (1–128 characters of `A–Z a–z 0–9 . _ : -`). Repeating the request with the same key and body returns the first response again (same status and body, plus `Idempotent-Replayed: true`) without doing anything twice. Reusing the key for a different request is `409 conflict`. A request that failed leaves no trace, so it can be retried with the same key. Keys are kept for 24 hours.

**Revisions and `If-Match`.** Scripts, storyboards, metadata and profiles return `ETag: "r<revision>"`. A `PATCH` must send `If-Match` with the revision you edited (`"r3"`, `W/"r3"` or `3`). Missing → 428; different from the current revision → 409 `stale_revision` (details carry `current_revision`). Edits create **new revisions**; old ones stay readable (`is_current: false`).

**Money** is always an integer in micro-USD (1 USD = 1 000 000). **Times** are ISO 8601 UTC. **IDs** are UUIDv7.

**Mock output** is labelled: assets carry `tier: "mock"` / `is_mock: true`, and mock renders have a burned-in MOCK badge and a `mock_media` QA warning.

## Live run events (SSE)

`GET /runs/{id}/events` is a `text/event-stream`:

```
retry: 3000

id: 7
event: render.ready
data: {"seq":7,"type":"render.ready","data":{…},"created_at":"2026-12-16T10:00:00+00:00"}

: keepalive

event: stream.end
data: {"status":"awaiting_publish_approval"}
```

- Events arrive in `seq` order. Reconnect with the `Last-Event-ID` header (browsers' `EventSource` does this) or `?after=<seq>` to resume without gaps or repeats.
- The stream closes with `stream.end` once it has sent everything and the run is no longer processing (waiting for you, or finished), or after 5 minutes. Open it again after you act on the run.
- Event types: `run.created`, `run.status_changed`, `step.started`, `step.succeeded`, `step.failed`, `step.skipped`, `asset.ready`, `run.spend_approval_required`, `run.spend_decided`, `render.ready`, `qa.completed`, `run.approved`, `approval.invalidated`, `revision.created`, `run.retried` (see `backend/workflows/events.py`).

## Endpoints

### Health and auth
| Method | Path | Notes |
|---|---|---|
| GET | `/health` | Liveness (public). |
| GET | `/ready` | Database, Redis, storage and migration checks (public). |
| POST | `/auth/login` | Public. Rate-limited. |
| POST | `/auth/logout` | |
| GET | `/auth/me` | The owner. |

### Channels and profiles
| Method | Path | Notes |
|---|---|---|
| GET | `/channels` | Paginated. |
| POST | `/channels` | `{"name"}`; also creates a default profile. Idempotent. |
| GET, PATCH | `/channels/{id}` | PATCH: `name`, `public_publishing_enabled` (allows non-private approvals; off by default). |
| DELETE | `/channels/{id}` | Only a channel with no briefs or media (history is kept): otherwise 409. |
| GET | `/profiles` | Paginated; `?channel_id=`. |
| POST | `/profiles` | For a channel without one (409 otherwise). Idempotent. |
| GET, PATCH | `/profiles/{id}` | ETag / `If-Match`. Niche, audience, language, tone, visual identity, voice, target length, frequency, time zone, prohibited topics, approval policy, monthly and per-run budgets. |
| DELETE | `/profiles/{id}` | The channel falls back to the defaults. |

### Briefs and runs
| Method | Path | Notes |
|---|---|---|
| POST | `/assistant/parse` | `{"prompt", "channel_id"?}` → a brief preview ready to POST, the defaults used, the providers in use and a cost estimate. Creates nothing. |
| POST | `/briefs` | A `ProductionBrief` (`channel_id`, `prompt`, `count` 1–10, …; missing values come from the profile). Creates the brief and its runs and starts them. Idempotent. |
| GET | `/runs` | The queue. Filters: `status` (repeatable), `channel_id`, `brief_id`. |
| POST | `/runs` | `{"brief_id"}`: one more run for a brief. Idempotent. |
| GET | `/runs/{id}` | The run, its brief, step attempts and `actions` (what you can do now). |
| GET | `/runs/{id}/events` | SSE, see above. |
| POST | `/runs/{id}/approve-spend` | `{"approve": true\|false}` for a run in `awaiting_spend_approval`. Reject cancels it. |
| POST | `/runs/{id}/retry` | A `failed` or `blocked` run resumes at the stage that stopped. Refused for `ambiguous_paid_outcome`. |
| POST | `/runs/{id}/cancel` | Returns `in_flight`: paid calls already sent that may still be charged. Not possible once uploading. |

### Content (revisioned)
| Method | Path | Notes |
|---|---|---|
| GET | `/scripts/{id}` | ETag. |
| PATCH | `/scripts/{id}` | `{"hook", "body", "payoff"}` + `If-Match`. New revision; the run returns to `storyboarding` and is rebuilt from there. |
| GET | `/storyboards/{id}` | With its scenes. ETag. |
| PATCH | `/storyboards/{id}` | `{"scenes": [{"id", "visual_prompt"?, "asset_type"?, "motion"?, "transition"?}]}` + `If-Match`. New revision; only changed scenes get new visuals. |
| POST | `/scenes/{id}/regenerate` | A new visual (new seed) for one scene of the current storyboard. Optional `If-Match`. Idempotent. |
| GET | `/metadata/{id}` | Title, description, tags, language, `contains_synthetic_media`, and `sha256`. ETag. |
| PATCH | `/metadata/{id}` | Any of those fields + `If-Match`. New revision; the run returns to `awaiting_publish_approval` without re-rendering. Synthetic media must stay disclosed. |

Edits (and regenerations) are possible once a run has a render, and script and storyboard edits also after it failed or was blocked. Every edit **invalidates any approval** (`approvals_invalidated` in the response). A scene edit whose new visuals cost more than the brief's auto-approve threshold waits in `awaiting_spend_approval`.

### Media, approval and publishing
| Method | Path | Notes |
|---|---|---|
| GET | `/assets` | Paginated; `run_id`, `kind`, `channel_id`. |
| GET | `/assets/{id}` | With a 5-minute `download_url`. |
| GET | `/renders` | Final and preview renders; `run_id`, `kind`. |
| GET | `/renders/{id}` | With the QA report, ffprobe facts and 5-minute file URLs (`video`, `manifest`, `captions_srt`, `captions_vtt`, `contact_sheet`). |
| POST | `/renders/{id}/approve` | `{"render_sha256", "metadata_sha256", "privacy_status"?, "scheduled_at"?}`. Both hashes must be the current ones (else 409 `stale_revision`). `privacy_status` defaults to `private`. Idempotent. |
| POST | `/publish-jobs` | `{"approval_id"}`. Re-checks the approval binding, then answers `409 provider_disabled`: YouTube publishing arrives in M6. Nothing is uploaded. |

The quality report always carries the disclaimer: *"Automated checks are not a guarantee of copyright, policy or factual compliance. A person must review this video before it is published."*

### Operations (read-only)
| Method | Path | Notes |
|---|---|---|
| GET | `/budget` | Month and day limits, spent, held, remaining, unknown outcomes, spend per provider, live mode. |
| GET | `/audit` | Your actions and system actions; `action`, `target_id`. |
| GET | `/analytics` | Analytics snapshots of published videos (empty until M7). |
| GET | `/topics` | Researched topics; `channel_id`, `status`. |
| GET | `/providers` | The active provider per category, its tier, and whether it is usable (and why not). |

Arriving later with their features: OAuth and channel connection (M6), memories and strategy proposals (M7), calendar (M7), topic-inbox decisions (M3b).

## Example

```bash
B=http://127.0.0.1:8000/api/v1
CSRF=$(curl -s -c jar -H 'Content-Type: application/json' \
  -d '{"email":"you@example.com","password":"…"}' $B/auth/login | jq -r .csrf_token)
H=(-b jar -H "X-CSRF-Token: $CSRF" -H 'Content-Type: application/json')

CH=$(curl -s "${H[@]}" -d '{"name":"Science"}' $B/channels | jq -r .id)
RUN=$(curl -s "${H[@]}" -H 'Idempotency-Key: first-brief' \
  -d "{\"channel_id\":\"$CH\",\"prompt\":\"One surprising science fact\"}" $B/briefs | jq -r '.runs[0].id')
curl -sN -b jar $B/runs/$RUN/events            # follow until stream.end
R=$(curl -s -b jar $B/runs/$RUN | jq -r .current_render_id)
M=$(curl -s -b jar $B/runs/$RUN | jq -r .current_metadata_id)
curl -s "${H[@]}" -d "{\"render_sha256\":\"$(curl -s -b jar $B/renders/$R | jq -r .sha256)\",
  \"metadata_sha256\":\"$(curl -s -b jar $B/metadata/$M | jq -r .sha256)\"}" $B/renders/$R/approve
```
