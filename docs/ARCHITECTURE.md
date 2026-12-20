# YouAgent — System Architecture

Status: **design baseline, reviewed 2026-12-15** (see `docs/TECHNICAL_REVIEW.md`), implemented through M3a. `BUILD_STATUS.md` tracks what exists; `DECISIONS.md` records where the build refined this design.

## 1. Overview

YouAgent is a single-owner content studio. It turns a natural-language request into researched, scripted, narrated and rendered YouTube Shorts. Nothing is published without an approval bound to the exact render and its metadata, and every paid call stays inside a hard budget.

Style: **modular monolith plus background workers** (D-002).

```mermaid
flowchart LR
  UI[Browser] --> WEB[web: Next.js 16]
  subgraph Host["Docker Compose — all ports on 127.0.0.1"]
    WEB -->|/api proxy, same origin| API[api: FastAPI]
    API --> PG[(PostgreSQL 16<br/>source of truth)]
    API -->|post-commit kick| RQ[(Redis<br/>broker only)]
    BEAT[beat: single leader<br/>outbox sweep, schedules] --> PG
    BEAT --> RQ
    RQ --> W[workers<br/>queues: default · media · publish]
    W --> PG
    W --> S3[(Garage S3<br/>media)]
    W --> FF[FFmpeg / ffprobe]
    W --> LOCAL[local tier:<br/>Kokoro TTS · faster-whisper]
    W --> REN[renderer: Remotion<br/>internal only · M5]
  end
  W -->|url_guard allow-list| EXT[(paid tier: Anthropic · FLUX · Runway<br/>Google: YouTube Data / Analytics)]
```

## 2. Processes

| Process | Image | Responsibility | Scale |
|---|---|---|---|
| `web` | node:24 (standalone Next.js, non-root, read-only) | Dashboard. Proxies `/api/v1/*` to the API through a Route Handler (D-050) | 1 |
| `api` | python:3.12 | REST + SSE, auth, validation, guarded state transitions, outbox writes, post-commit enqueue | 1+ (stateless) |
| `beat` | python | Outbox sweep (every 2 s), stalled-run recovery (every 30 s, M2a), publish scheduler, analytics snapshots, reconcilers, backups, planner (opt-in). Each job runs under an advisory lock | **exactly 1** |
| `worker` | python + ffmpeg (+ Kokoro, whisper from M4) | `default` queue (workflow planning steps, analytics, maintenance) and `publish` queue | 1 container |
| `worker-media` | same image | `media` queue (narration, alignment, re-timing, visuals; later rendering) | concurrency **1** (D-037/D-038) |
| `renderer` (M5) | node:24 + Chromium + Remotion | Motion-graphic templates, internal network only | 1 |
| `postgres`, `redis`, `garage` (+ `garage-init`) | official | Infrastructure | 1 |

Graceful shutdown: Celery warm shutdown (`acks_late` re-queues unfinished work), uvicorn draining on SIGTERM, `stop_grace_period` set per service.

## 3. Repository layout

```
apps/web/                 Next.js dashboard (App Router)
apps/api/youagent_api/    FastAPI app: routers, deps, error handlers, OpenAPI
packages/contracts/       openapi.json + generated TypeScript types (Pydantic is the source)
backend/
  core/                   settings, logging (structlog + correlation IDs), clock, ids, errors, metrics
  db/                     SQLAlchemy models, session, repositories, alembic/
  domain/                 Pydantic schemas (ProductionBrief, Scene, Asset, …) with schema_version
  agents/                 orchestrator, brief_parser, strategy, research, script, storyboard, media, editor, qa_seo, analytics
  workflows/              state_machine.py, LangGraph graph + nodes, checkpointer wiring
  providers/              base protocols, registry, pricing, mock/, local/ (kokoro, whisper), paid/ (anthropic, flux, runway, elevenlabs), google/ (youtube), storage/ (ObjectStorage protocol, s3, in-memory mock)
  budget/                 accounts, reservations, ledger, guard
  editing/                ffmpeg timeline, captions (Pillow cue images + SRT/VTT), audio mix, loudness, probe, manifest, proc.py
  publishing/             approval binding, publish service, reconciler, planner
  memory/                 preferences, memories, retrieval (FTS), similarity/dedup, experiments, proposals
  workers/                celery app, tasks, outbox (dispatch, sweep, re-queue), heartbeat beat scheduler
  security/               auth, sessions, csrf, crypto, redaction, url_guard (SSRF), upload validation
rendering/                Remotion project (M5)
infra/                    Dockerfiles, compose overrides, garage config, Caddy (TLS), backup scripts
config/                   providers.yaml (model IDs, pricing, tiers; no secrets)
assets/                   bundled OFL fonts, demo fixtures, licensed music/SFX library (owner-supplied)
tests/                    unit/, integration/, workflow/, contract/, e2e/, live/ (opt-in), fixtures/
docs/                     architecture, providers, costs, review, runbook, API, backup/restore
```

## 4. End-to-end flow

```
Assistant chat → brief_parser (LLM in live, rule-based in mock) → ProductionBrief preview + cost estimate
POST /briefs → brief + `count` workflow_runs (status=queued), outbox events in the same tx
outbox → Celery workflow.run(run_id) → LangGraph (thread_id=run_id; state = IDs only):
  researching     strategy + research → topics (scored + rationale), sources, claims (evidence, uncertainty)
  scripting       script agent → script revision (claim IDs, hook/narrative/payoff, est. duration)
  storyboarding   storyboard agent → storyboard revision + scenes (visual prompt, asset type, motion, transition, est. cost)
  [awaiting_spend_approval]   interrupt() when the estimate exceeds the policy's auto-approve threshold
  generating      narration (single pass) → alignment → re-time scenes → stills/clips (BudgetGuard per paid call)
  rendering       FFmpeg (+ Remotion from M5) → preview + final MP4, captions, manifest, contact sheet
  quality_review  QA/SEO → technical, evidence, originality (similarity), policy flags, metadata, report
  awaiting_publish_approval
Owner → POST /renders/{id}/approve (render_sha256 + metadata_sha256 + channel + schedule)
Owner → POST /publish-jobs → approved → scheduled → beat → uploading → published | upload_unknown → reconcile
beat → analytics at 24h/72h/7d → strategy report → proposals → owner accepts/rejects (recorded)
```

## 5. Workflow state machine

```mermaid
stateDiagram-v2
  [*] --> queued
  queued --> researching
  researching --> scripting
  scripting --> storyboarding
  storyboarding --> awaiting_spend_approval
  storyboarding --> generating
  awaiting_spend_approval --> generating
  generating --> rendering
  rendering --> quality_review
  quality_review --> awaiting_publish_approval
  awaiting_publish_approval --> approved
  approved --> scheduled
  scheduled --> uploading
  uploading --> published
  uploading --> upload_unknown
  upload_unknown --> published
  upload_unknown --> blocked
  published --> [*]
```

Additional rules (enforced in `state_machine.py` plus guarded updates):
- **Cancel:** any non-terminal state except `uploading` and `upload_unknown` → `canceled` (terminal). The response lists in-flight paid calls that cannot be refunded.
- **Fail / block:** any active step → `failed` (an error occurred) or `blocked` (needs the owner: budget_exceeded, pricing_unknown, provider_disabled, QA hard fail, or an ambiguous paid outcome). `/retry` resumes from the last successful checkpoint.
- **Edits after render** (allowed in `awaiting_publish_approval`, `approved` and `scheduled`, and never once `uploading` starts): a new revision **invalidates the approval** and cancels any schedule. The run returns to the earliest affected stage:
  - a script edit → `storyboarding`
  - a storyboard or scene edit → `generating` (only the changed scenes)
  - a metadata-only edit (title, description, tags) → `awaiting_publish_approval` with no re-render
- Each node execution writes `step_attempts` (attempt no., times, outcome, error kind, provider job IDs, cost) and `run_events` (UI progress).

## 6. Data model

All tables use a UUIDv7 `id`, plus `created_at` and `updated_at` (UTC). Ownership chains lead back to `users`. Every foreign key is indexed (checked by a test against the live catalog), FKs into append-only tables are `RESTRICT`, and at most one owner can exist (D-028). As built in M1 there are 29 tables (migrations `0001`, `0002`).

| Table | Key columns / constraints |
|---|---|
| `users`, `sessions` | Argon2id hash. The session stores a token hash, CSRF secret and expiry |
| `channels` | owner_id, youtube_channel_id (unique, nullable), oauth_token_encrypted, public_publishing_enabled, planner_enabled |
| `channel_profiles` | niche, audience, language, tone, visual_identity, voice, target_seconds, frequency, timezone, prohibited_topics[], approval_policy, budget settings, revision |
| `briefs` | channel_id, prompt, niche, language, target_seconds, count, style, budget_limit_micro_usd, deadline, approval_policy, schema_version, idempotency_key (unique) |
| `workflow_runs` | brief_id, status, current_script_id, current_storyboard_id, idempotency_key (unique), error |
| `step_attempts`, `run_events` | (run_id, step, attempt) unique; `seq` is a global identity cursor, written under an advisory lock so commit order equals `seq` order (D-030) |
| `topics`, `sources`, `claims` | topic scores + rationale; source url, retrieved_at, content_sha256; claim evidence, confidence, status |
| `scripts` | run_id, **revision**, unique (run_id, revision), hook, body, payoff, claim_ids[], est_seconds, tsv (FTS) |
| `storyboards`, `scenes` | storyboard unique (run_id, revision). Scenes: order, start_ms, duration_ms, narration, visual_prompt, asset_type, asset_id, claim_ids[], motion, transition |
| `assets` | provider, tier, model, external_job_id, uri, sha256, mime, license, disclosure, cost_micro_usd, status, provenance |
| `renders` | kind (preview/final), uri, sha256, manifest_uri, captions_uri, probe, qa_report |
| `approvals` | render_sha256, metadata_sha256, channel_id, scheduled_at, approver_id, approved_at, status (active/invalidated) |
| `publish_jobs` | approval_id **unique**, status, upload_session_uri, youtube_video_id, attempts, last_error |
| `analytics_snapshots` | publish_job_id, metric_window, metrics, source (real/fixture), fetched_at |
| `memories` | kind (preference_hint, style_example, rejected_idea, performance_summary), content, source, confidence, provenance, deleted_at |
| `experiments` | channel_id, hypothesis, variable, variants, min_samples, status, result |
| `strategy_proposals` | proposal, evidence, status (pending/accepted/rejected), decided_by, decided_at |
| `budget_accounts` | (scope, period_key) unique, limit, reserved, committed |
| `cost_ledger` | append-only: kind (reserve/commit/release/adjust), amount, provider, external_job_id, step_attempt_id |
| `audit_events` | append-only (trigger): actor, action, target, at, summary, correlation_id (no sensitive payloads) |
| `outbox_events` | topic, payload (keys declared per topic), status, available_at, attempts, dispatched_at, consumed_at, last_error, correlation_id (D-031) |
| `claim_sources`, `experiment_assignments`, `budget_reservations` | claim↔source evidence; experiment↔run; open reservations for reconciliation |

## 7. API (`/api/v1`)

**Spec endpoints:** `GET /health`, `GET /ready`, CRUD `/channels` and `/profiles`, `POST /briefs`, `POST /runs`, `GET /runs/{id}`, `GET /runs/{id}/events` (SSE), `POST /runs/{id}/cancel`, `POST /runs/{id}/retry`, `GET|PATCH /scripts/{id}`, `GET|PATCH /storyboards/{id}`, `POST /scenes/{id}/regenerate`, `GET /assets`, `GET /renders`, `POST /renders/{id}/approve`, `POST /publish-jobs`, `GET /analytics`, `GET /budget`, `GET /audit`.

**Supporting endpoints** (each one needed by a spec feature):
- `POST /auth/login|logout`, `GET /auth/me`
- `POST /assistant/parse` (prompt → brief preview + estimate, no side effects)
- `GET /runs` (queue)
- `POST /runs/{id}/approve-spend`
- `GET /topics`, `PATCH /topics/{id}` (inbox accept/reject)
- `GET /providers` (status and health)
- `GET /oauth/google/start|callback`, `POST /channels/{id}/disconnect`
- `GET|PATCH|DELETE /memories`, `POST /memories/reset`
- `GET /proposals`, `POST /proposals/{id}/decision`
- `GET /calendar`

**Conventions:**
- Auth uses the session cookie plus `X-CSRF-Token` on mutations. `401` means unauthenticated, `403` means not the owner (this also guards against IDOR).
- An `Idempotency-Key` header on the POSTs that create things.
- `If-Match` on PATCH. A mismatch returns `409 stale_revision`.
- Cursor pagination (`limit`, `cursor` → `next_cursor`).
- Error envelope `{"error": {"code", "message", "details", "correlation_id"}}`. Codes: `validation_error`, `unauthenticated`, `forbidden`, `not_found`, `stale_revision`, `invalid_transition`, `budget_exceeded`, `pricing_unknown`, `provider_disabled`, `approval_required`, `rate_limited`, `conflict`.
- OpenAPI is served at `/api/v1/openapi.json`, with docs in [`docs/API.md`](API.md). Implemented in M2b: every spec endpoint plus `/auth/*`, `/assistant/parse`, `GET /runs`, `/runs/{id}/approve-spend`, `GET /topics`, `GET /providers` and `GET|PATCH /metadata/{id}`; the rest of the supporting list arrives with its features.

## 8. Provider layer

```
ProviderRegistry: category → adapter, from config + tier + LIVE_MODE + key presence
  tiers: mock ($0, deterministic, real files) · local ($0, real: Kokoro, whisper) · paid (keys + budget approval)
BudgetGuard: estimate (pricing model: unit, rate, minimum, rounding, currency) → reserve → submit → reconcile
```
LLM output is requested as JSON Schema structured output and validated with Pydantic. A failed validation gets at most 2 repair attempts, then the step fails. Model output is data. It never selects tools, URLs, commands or file paths.

Mock behaviour (for a fresh checkout and CI):
- The LLM returns template-based structured output seeded by a hash of the brief.
- Search uses a fixture corpus about a fictional demo topic.
- Stills are typographic or gradient images drawn with Pillow.
- Clips are FFmpeg-animated stills.
- Narration is synthetic speech-like audio with a known duration of about 150 words per minute and exact word timings.
- Alignment comes from those known timings.

Implemented in M2a (D-037): `backend/providers/{base,config,registry,runner}.py` and `backend/providers/mock/`; configuration in `config/providers.yaml`. Every call goes through `backend/workflows/calls.py`, which reserves budget, runs the job through the runner (job ID persisted before polling), stores media in object storage with its SHA-256, and reconciles the reservation.

### Workflow execution (M2a, D-038)
`backend/workflows/graph.py` builds the LangGraph graph; `executor.advance()` runs it for one run on one queue under a per-run session advisory lock, then hands over to the other queue through the outbox. Nodes are wrapped by `nodes.run_step`, which skips finished steps, records step attempts and maps failures to `failed`/`blocked` with a stable reason code. The beat `workflow.recover` task restarts runs whose worker died.

### Rendering, review and approval (M2b, D-042 to D-047)
After `generating`, the graph runs **render** (queue `media`), then **qa** and the **review gate** (queue `default`):
- `render` builds a timeline from the current storyboard, the narration, its word timings and a procedural music bed, hashes it (`input_sha256`), and runs `backend/editing/render.py`: Ken Burns stills and held clips, xfade transitions, Pillow-drawn captions inside the Shorts safe zone, a MOCK badge for mock inputs, ducked music, two-pass loudnorm to −14 LUFS, H.264 High / AAC 48 kHz 1080×1920 30 fps, then ffprobe, loudness re-measurement, a 540×960 preview, sampled frames, a contact sheet, SRT/VTT and a manifest. Files go to object storage; `renders` rows (final and preview) are claimed per input hash, so a retried step reuses them.
- `qa` writes publish metadata (revision 1, unless the owner has edited it) and an automated report: technical checks, evidence, originality (script and title similarity), policy (prohibited topics, synthetic-media disclosure, licences, sensitive wording, mock media) and metadata limits, with the "not a guarantee" disclaimer. The gate sends `fail` to `blocked`/`qa_failed`, and `pass`/`warn` to `awaiting_publish_approval`.
- Approval binds the final render's SHA-256 and the metadata SHA-256 (with the channel id). Edits create revisions, invalidate approvals and move the run back (script → `storyboarding`; storyboard or scene → `generating` or `awaiting_spend_approval`; metadata → `awaiting_publish_approval`). `backend/workflows/edits.py` and `backend/publishing/approvals.py` hold these rules; the API only checks ownership and calls them.

## 9. Security boundaries

- **Network:** every port binds to loopback. Egress goes only through `url_guard`: an https allow-list per provider, private, link-local and metadata IPs blocked, and redirects re-validated.
- **Untrusted text** (web pages, captions, provider responses) is delimited and labeled as data in prompts. It is never used for routing.
- **Uploads:** content sniffing, size limits, random storage keys, no user-supplied paths.
- **Storage:** private buckets, scoped keys, presigned GETs that expire within 15 minutes. All access goes through the `ObjectStorage` interface (S3 adapter or in-memory mock, one shared contract suite, D-034).
- **Subprocesses:** argument arrays, timeouts, a scratch directory per job.
- **Audit:** the audit log records actor, action and target, but never prompts, keys or tokens.

## 10. Observability

- structlog JSON logs carry a `correlation_id` (propagated API → outbox → task) and the `run_id`.
- `/metrics` (Prometheus text format, loopback only) reports queue depth, step durations, error rate by kind, and cost by provider and tier.
- The dashboard's "System health" view shows the same data from the database.
- `/health` is liveness. `/ready` checks the DB, Redis, Garage and the Alembic head, and answers within about 5 seconds even if a dependency stalls.
- Metrics and access logs use route templates (never raw paths); access logs include `user_id` once authenticated. Routine outbox-sweep heartbeat lines are filtered out (D-027).

## 11. Backup and recovery

- M1: `make backup` (pg_dump custom format, mode 600, verified readable) / `make restore FILE=…` (restores into `youagent_restore_check` by default; overwriting the main database needs `FORCE=1`).
- M8: adds a bucket manifest (keys + sha256), 14-day retention, and a documented restore drill into a fresh Compose project that verifies row counts and media hashes.

## 12. Platform notes

- arm64 macOS. All images are multi-arch. Kokoro and whisper run on CPU in containers, which is adequate for about 45 s of narration.
- Docker VM: 8 GB RAM / 8 CPUs. The `media` queue concurrency is 1.
- The disk was 90% full (46 GB free) on 2026-12-15. Expect about 10–15 GB for images and media. Intermediates are pruned after 14 days, and finals are kept.

## 13. Dashboard (`apps/web`, M3a)
```
apps/web/
  app/
    api/v1/[...path]/route.ts   same-origin proxy to the API (runtime YOUAGENT_API_ORIGIN, header allow-lists, SSE streaming)
    (auth)/login/               sign-in (no app shell)
    (app)/layout.tsx            AuthGate (session) → SetupGate (no channel → onboarding) → AppShell
    (app)/page.tsx              overview: setup status, queue counts, connections, month spend
    (app)/onboarding/           7-step channel setup wizard (every spec §02 field), one profile revision per step
    (app)/assistant/            request → brief preview (editable) → cost estimate → confirm
    (app)/queue/                production queue: filters, live progress (SSE + polling), cancel, retry, spend approval
    (app)/connections/          AI providers (tier, readiness, fix) and the YouTube connection, shown separately
  components/                   app shell, connection panels, design-system primitives (components/ui)
  hooks/                        TanStack Query hooks (one place for query keys), the live run-events hook
  lib/                          pure, unit-tested logic: typed API client, errors, money, runs, SSE, onboarding, brief, proxy
packages/contracts/             openapi.json (exported by `youagent openapi`) + generated schema.d.ts
tests/e2e/                      Playwright specs and the throwaway-database helper
```
- Every request goes browser → web (`/api/v1/*`) → API. The session cookie is HttpOnly; mutations carry the CSRF token from the readable `ya_csrf` cookie (D-012, D-050).
- API types come only from `packages/contracts`; `make contracts` regenerates them and `make lint` fails when they are stale (D-049, D-053).
- The queue streams live events for up to three processing runs and polls the list for the rest (D-052).
- Features of later phases are labelled as such in the UI (review and approval in M3b, YouTube in M6), never simulated.
