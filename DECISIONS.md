# YouAgent — Architecture & Technical Decisions

Each decision has an ID, a status and its rationale. Do not change an accepted decision silently: add a new entry that supersedes it.
Statuses: `Accepted`, `Proposed` (owner input pending), `Superseded by D-xxx`.
The pre-implementation technical review (2026-12-15) is recorded in `docs/TECHNICAL_REVIEW.md`.

---

## D-001 Product name and spec file
**Status:** Accepted, 2026-12-15
The product is **YouAgent**. The spec (`PROJECT_SPECS.md`, plural) was written as "ShortForge AI". The names inside it have been changed to YouAgent. It is the single source of product requirements.

## D-002 Modular monolith + background workers
**Status:** Accepted (spec §03)
One Python codebase (`backend/` domain + `apps/api` HTTP layer) is deployed as the processes `api`, `worker`, `beat`, and from M5 `renderer`. "Agents" are modules with typed inputs and outputs, not services or free-roaming LLM loops. **Why:** there is a single owner. Microservices would add network, deployment and consistency costs and give nothing back.

## D-003 Runtime versions
**Status:** Accepted
| Component | Version | Note |
|---|---|---|
| Python | **3.12** (Homebrew 3.12.9 on the host, `python:3.12-slim` in Docker) | The spec asks for 3.12. **Kokoro 0.9.4 requires Python <3.13**, so do not upgrade Python while Kokoro is in use. The host default `python3` is 3.11, so never use it here. |
| Node | ~~22 LTS in containers~~ **24 LTS** (superseded by D-048) | Host Node 20.15 is past end of life; the web tooling uses Homebrew `node@24` (keg-only), installed with the owner's approval on 2026-12-19. |
| PostgreSQL | 16 (container) → `127.0.0.1:55432` | Native PG 14 already uses 5432. |
| Redis | 8.x (container) → `127.0.0.1:56379` | Native Redis already uses 6379. kombu 5.7 requires `redis>=6.4,<9`. |
| Object storage | **Garage** v2.x (container), see D-021 | Replaces MinIO. |

Library baseline (latest stable on PyPI and npm, 2026-12-15; exact pins in lockfiles): FastAPI 0.168, Pydantic 2.14, SQLAlchemy 2.1, Alembic 1.20, Celery 5.7 / kombu 5.7, redis-py 8.2, LangGraph 1.3 + langgraph-checkpoint-postgres 3.3 (psycopg ≥3.2, psycopg-pool), psycopg 3.3, uvicorn 0.57, httpx 0.29, sse-starlette 4.0, uuid-utils 1.3 (UUIDv7), pytest 9.2, boto3 1.45, anthropic 2.21, google-api-python-client 2.204, kokoro 0.9.4, faster-whisper 1.2; Next.js 16.5, React 19.3, Tailwind 4.3, Playwright 1.66, Remotion 4.0.x, Zod 4.6.
**TypeScript:** pin **5.9.x** until Next.js 16 compatibility with TS 7 (the native compiler) has been checked in M3a. *Outcome (M3a): not adopted, see D-049.*

## D-004 Python packaging and tooling
**Status:** Proposed (needs a host install of `uv`, which is part of the M1 authorization)
One root `pyproject.toml` with the import packages `backend` and `youagent_api` (`apps/api/`). Tools: `uv` (lockfile), `ruff` (lint and format, including the `S` security rules), `mypy --strict` on `backend/` and `apps/api/`, and `pytest` with `pytest-cov`. Fallback if `uv` is not approved: `python3.12 -m venv` + `pip-tools`.

## D-005 Local development topology
**Status:** Accepted
Docker Compose is the canonical runtime. A host venv runs fast unit and integration tests against the Compose infrastructure. **Every published port binds to 127.0.0.1.** FFmpeg lives in the worker image, and a host install is optional.

## D-006 Persistence, source of truth and outbox
**Status:** Accepted (revised 2026-12-15: dedicated dispatcher process removed)
- PostgreSQL is authoritative. Redis is only a broker, and losing it must never lose work.
- **Outbox:** state changes that trigger async work write an `outbox_events` row in the same transaction. After commit, the API makes a *best-effort* enqueue for low latency. A beat-scheduled `outbox.sweep` task, run every 2 s under an advisory lock, claims pending rows with `FOR UPDATE SKIP LOCKED` and enqueues them. Consumers are idempotent on `outbox_event_id`. **Why:** this gives the same guarantees with one fewer long-running process.
- UUIDv7 primary keys (`uuid-utils`). `timestamptz` in UTC. Money as integer **micro-USD** (`BIGINT`).
- **Versioned content:** `scripts` and `storyboards` are **immutable revision rows** (unique on `(run_id, revision)`). The run points to its current revision. Scenes belong to a storyboard revision. An unchanged scene keeps its `asset_id`, so regenerating one scene never touches the assets of the others. This provides the Studio's "version history" with no extra history table.
- **Optimistic concurrency:** a PATCH requires `If-Match: <revision>`. A stale revision returns `409 stale_revision`.
- Large media go in S3. The database holds URIs, hashes and metadata.

## D-007 Workflow engine: LangGraph inside Celery, DB state machine authoritative
**Status:** Accepted (revised 2026-12-15)
- `workflow_runs.status` follows the spec §05 state machine, enforced in `backend/workflows/state_machine.py` and by guarded `UPDATE … WHERE status = :expected`.
- The creative pipeline is a LangGraph `StateGraph` with a **PostgresSaver** checkpointer (`thread_id = run_id`). **The graph state holds IDs only.** All content lives in our tables, so there is never a second copy of the truth.
- Checkpointer tables are created through an Alembic migration that calls `PostgresSaver.setup()` (a separate `langgraph` schema). The connection pool is created per worker process, after fork.
- **Idempotent nodes:** each node checks for its persisted output, keyed by run, revision and step, before doing work. Checkpoints are therefore an optimization and correctness does not depend on them.
- Spend approval uses `interrupt()` and is resumed with `Command(resume=…)`. Publishing is outside the graph, as a deterministic service.

## D-008 Job queue, scheduling and long-running work
**Status:** Accepted (revised 2026-12-15: 3 queues instead of 6)
- Celery 5.7 on Redis. Queues: **`default`** (workflow orchestration, analytics, maintenance), **`media`** (TTS, alignment, FFmpeg, Remotion; concurrency 1), and **`publish`**. `acks_late=True`, `task_reject_on_worker_lost=True`.
- **The Redis broker `visibility_timeout` (3 h) must exceed the longest task's hard time limit (45 min).** Otherwise Redis re-delivers tasks that are still running.
- External async jobs (Runway, for example) are polled inside the node with a timeout. The provider job ID is **persisted before polling starts**, so a re-delivered task resumes polling instead of re-submitting.
- **Single scheduler leader:** exactly one `beat` container, plus `pg_try_advisory_xact_lock` on every scheduled job.
- Retries: bounded exponential backoff with full jitter, for transient errors only.
- Graceful shutdown: workers use warm shutdown (finish or re-queue the current task). The API drains connections on SIGTERM. Containers set `stop_grace_period`.

## D-009 Provider adapter contract and tiers
**Status:** Accepted (revised 2026-12-15: three tiers)
- Each category (LLM, search, image, video, TTS, transcription, storage, publisher, analytics) has a `Protocol` with `capabilities()`, `estimate_cost()`, `submit(request, idempotency_key)`, `status()`, `cancel()` (where supported), `fetch_result()`, and normalized `ProviderError(kind=transient|rate_limited|quota|auth|policy|permanent|unknown_outcome)`. Interfaces stay vendor-neutral: vendor features (web search, prompt caching) remain inside adapters.
- **Tiers:**
  - `mock`: deterministic, $0, produces real files, labeled MOCK.
  - `local`: real output, $0, no credentials, runs in our containers (Kokoro TTS, faster-whisper).
  - `paid`: requires `YOUAGENT_LIVE_MODE=true`, a key, and budget approval.
- A missing key disables that adapter. **Never** substitute a paid provider silently. Fallback chains are explicit config, and each hop is budget-checked.
- Model IDs, prices and endpoints live in `config/providers.yaml` and environment variables, never in code.

## D-010 Default real providers
**Status:** Proposed. The LLM tier is the owner's choice; everything else is a default the owner can change.
| Category | Default | Alternative |
|---|---|---|
| LLM | Anthropic `claude-opus-5-5` (adaptive thinking, effort set per stage, prompt caching, server-side refusal fallback) | `claude-sonnet-5-5`, `claude-haiku-5-5`, or a mix by stage |
| Search | Anthropic web search tool + Wikipedia REST + owner-approved RSS | Brave or Tavily adapter later |
| Image | Black Forest Labs FLUX (**price to verify**) | Runway `gen4_image` ($0.05–0.08, verified) |
| Video | Runway `gen4_turbo` image-to-video, 720:1280, 5 s or 10 s clips ($0.05/s, verified) | `veo3.1_fast`, `wan3` |
| TTS | Kokoro-82M (local tier, Apache-2.0) | ElevenLabs Flash ($0.04 per 1K characters, verified) |
| Alignment | Native TTS timestamps when the provider returns them (Kokoro English tokens: verify in M4). **faster-whisper** (local tier) otherwise | — |
| Music / SFX | Licensed or CC0 tracks supplied by the owner + synthesized beds | — |
| Storage | Garage locally (D-021), any S3-compatible store remotely | — |
| Publish / analytics | YouTube Data API v3 (`youtube.upload`), YouTube Analytics API (`yt-analytics.readonly`) | — |

## D-011 Rendering pipeline
**Status:** Accepted (revised 2026-12-15)
- Python editing code lives in **`backend/editing/`**. `rendering/` is reserved for the Remotion (Node) project. This avoids two "render" folders.
- **Narration is generated in a single pass per script revision** for natural prosody. Scene boundaries are then **re-timed from word alignment**, so timing derives from the actual narration (spec §06).
- **M2b:** pure FFmpeg. Ken Burns stills, clip normalization, crossfades, ASS captions inside safe zones, music ducking, two-pass `loudnorm` (−14 LUFS, ≤ −1 dBTP), and output as H.264 High yuv420p 1080×1920 at 30 fps with AAC 48 kHz. Also a 540×960 preview, ffprobe validation, a contact sheet of sampled frames, `render_manifest.json`, and SRT and VTT export.
- **M5:** a Remotion service (internal network only) renders motion-graphic templates. FFmpeg still does the final mix and mux.
- **Quality limitation:** Runway `gen4_turbo` outputs 720×1280, which is upscaled with Lanczos and mild sharpening. Owners who want native 1080p clips can choose a 1080p model at a higher cost.
- Fonts: bundled OFL-licensed fonts (Inter, Noto Sans family for non-Latin scripts). SFX and music come only from the licensed library, and licences are recorded on assets.
- Subprocesses use argument arrays, timeouts and a scratch directory per job. Model output only ever reaches data files our code writes.
- Remotion licence: free for individuals and companies of up to 3 people, so personal use qualifies.

## D-012 Authentication and session security
**Status:** Accepted
Single owner account (the schema supports multiple users). Argon2id. Server-side sessions in Postgres. The cookie is `HttpOnly` and `SameSite=Lax`, plus `Secure` under TLS. CSRF double-submit on mutations. Next.js proxies `/api/*`, so requests are same-origin and CORS stays closed. Remote access requires TLS (Caddy config in M8) plus authentication.

## D-013 Secrets handling
**Status:** Accepted
Provider keys come **only** from environment variables (`.env`, gitignored). The UI shows connection status but never the values. OAuth refresh tokens are encrypted in the database with AES-256-GCM using `YOUAGENT_ENCRYPTION_KEY`, and a rotation command re-encrypts them. Logs pass through a redaction filter. gitleaks runs before every commit and in CI. Storage buckets are private, accessed with scoped credentials and short-lived presigned GET URLs (≤15 min).

## D-014 Budget enforcement
**Status:** Accepted (revised 2026-12-15)
- `budget_accounts` holds one row per scope and period: `monthly:YYYY-MM`, `daily:YYYY-MM-DD`, `brief:<id>` (the brief's `budget_limit` across all its runs), and `run:<id>`. A paid call reserves its estimate plus a retry margin in **one transaction** that locks every relevant account row in a fixed order. If any scope lacks headroom it fails with `budget_exceeded`.
- **Pricing model** per provider/model in config: `unit` (token, second, image, character, request), `rate_micro_usd`, `minimum_charge`, `rounding` (for example per-second ceil, per-credit ceil), `currency` (USD; any other currency needs a configured FX rate with a safety margin). **A missing or unknown price blocks the call** with `pricing_unknown`.
- The actual charge is reconciled into the append-only `cost_ledger`. Ambiguous outcomes stay reserved until reconciled.
- Defaults: $150 per month, a daily cap of monthly ÷ days in month × 1.5, and $5 per run. All are configurable.
- **Defense in depth (owner-side):** Runway API credits are prepaid, which is a natural hard cap. The owner should also set a monthly spend limit in the Anthropic Console.
- **Cancellation** stops all future work and returns a list of in-flight paid calls that cannot be refunded, with their reserved amounts.

## D-015 Publishing safety
**Status:** Accepted
Approvals bind `render_sha256`, `metadata_sha256` (canonical JSON of title, description, tags, disclosure and privacy), `channel_id` and `scheduled_at`. Any edit invalidates the approval. `publish_jobs` is unique on `approval_id`. Uploads are **private by default**. Public scheduling requires the owner toggle `public_publishing_enabled` **and** a verified (audited) API project. The resumable session URI is persisted. An ambiguous outcome moves the job to `upload_unknown`, and it is reconciled before any retry. **`status.containsSyntheticMedia`** is a settable boolean on `videos.insert`. YouAgent sets it to `true` whenever generated imagery, video or voice is used (the exact YouTube semantics will be confirmed in M6).

## D-016 Memory and learning
**Status:** Accepted (revised 2026-12-15)
- Explicit preferences (`channel_profiles`) are kept separate from inferred `memories` (kind, source, confidence, provenance, timestamps). The owner can edit, delete or reset them.
- PostgreSQL full-text search is used first. pgvector is deferred.
- **Similarity / dedup:** a basic module (normalized titles + 3-gram shingle Jaccard) arrives in **M2a**, because QA's originality check needs it. M7 extends it to the topic inbox and memory.
- **`experiments`** (hypothesis, one variable, variants, assigned runs, min-sample rule, status, result) and **`strategy_proposals`** (proposal, evidence, owner decision, decided_at) make learning auditable. Proposals never change budget, publishing policy or prohibited topics.

## D-017 Frontend
**Status:** Accepted
Next.js 16 App Router, TypeScript (strict), Tailwind 4, Radix primitives (shadcn-style), TanStack Query, `next-themes`. TypeScript types are generated from OpenAPI into `packages/contracts`. SSE drives run progress. Features that arrive in later phases show an honest "not available yet" empty state. They are never filled with fake data.

## D-018 Testing strategy
**Status:** Accepted (thresholds in D-025)
Unit, integration (real Postgres, Redis and Garage), workflow (mock providers), provider contract tests (recorded fixtures, `respx`, no network), Playwright E2E, and FFmpeg output validation. Required failure-mode tests: a worker crash mid-step, duplicate scheduler ticks, concurrent budget reservations, duplicate publish requests, stale revisions, and approval invalidation. A GitHub Actions workflow is committed but **not pushed** without approval.

## D-019 Deferred, out of scope
Cross-platform posting, custom model training, full timeline editing, multi-user teams, pgvector, cloud deployment, and anything not in the spec.

## D-020 Synchronous SQLAlchemy everywhere
**Status:** Accepted, 2026-12-15
Sync SQLAlchemy 2.1 with psycopg 3 in the API (FastAPI runs sync endpoints in its threadpool), the workers and the CLI. SSE endpoints are async and read through `run_in_threadpool`. **Why:** this is a single-owner workload. One session model removes a whole class of async/sync bugs and duplicated repositories.

## D-021 Local S3: Garage instead of MinIO
**Status:** Accepted, 2026-12-15 (supersedes the "MinIO locally" choice)
MinIO Community Edition entered maintenance mode, stopped publishing official images in October 2025, and its repository has since been archived. Garage (`dxflrs/garage`, pinned v2.x) is lightweight, single-node friendly and actively maintained. It runs unmodified as a separate service, so its AGPL-3.0 licence places no obligations on YouAgent's code. The storage adapter is generic S3 (`boto3`, path-style, region `garage`), so SeaweedFS, RustFS or AWS S3 are a config change away. ~~Garage's bucket and key bootstrap runs in a Compose init job.~~ *Amended in M1:* Garage v2.6 runs as `server --single-node --default-bucket` with the key and bucket supplied by `GARAGE_DEFAULT_*` environment variables, so no init job is needed. Only the S3 port (53900) is published; the admin API (3903) stays inside the Compose network. **M1 gate verified** put/get, multipart upload, and presigned GET with expiry against Garage. Note: Garage rejects an expired presigned URL with `400 InvalidRequest (Date is too old)`, where AWS returns `403 AccessDenied`; callers must treat both as expiry.

## D-022 Phase-gated delivery process
**Status:** Accepted, 2026-12-15 (owner directive)
Exactly one phase is implemented at a time, and only once the owner has authorized it. The lifecycle is: authorize → pre-implementation review → implement → mandatory verification (10 steps) → completion report → owner approval → local commit → **stop**. Full rules are in `CLAUDE.md`. This replaces the earlier "continue autonomously through all unblocked phases" instruction.

## D-023 Production planner (autopilot) off by default
**Status:** Accepted, 2026-12-15
To meet the "2 Shorts per day" target without autonomous spending, the M6 planner can create daily briefs according to the channel frequency. It is **off by default**. When on, it still respects every budget cap and the approval policy, and it **never publishes without approval**. Until then, topic suggestions go to the inbox for the owner to act on.

## D-024 Sub-phases for the two largest milestones
**Status:** Accepted, 2026-12-15
Under phase-by-phase verification, M2 and M3 are each split into two independently verifiable phases (M2a/M2b, M3a/M3b). The spec's M2 and M3 gates are met at the end of M2b and M3b. The other milestones are unchanged.

## D-025 Verification thresholds
**Status:** Accepted, 2026-12-15
- Python line coverage: **≥ 85%** overall for `backend/` + `apps/api/`, and **≥ 90%** for critical modules (`workflows/state_machine`, `budget/`, `publishing/`, `security/`). Measured with pytest-cov and reported as actual numbers.
- Web: Vitest for logic modules (target ≥ 70%), and Playwright for user flows (coverage is not measured for the UI).
- Security scans (all free, no host installs): `pip-audit` and `bandit` pinned in the uv lockfile's dev group (*amended in M1*), `gitleaks` as a digest-pinned Docker image, plus `ruff --select S`, `npm audit --omit=dev --audit-level=high`, `gitleaks`, and from M8 `trivy` on built images.
- Blocking: any failing test, any lint, format or type error, any high or critical vulnerability without a documented exception, any secret finding, or coverage below the threshold for the phase's new code.

## D-026 Container and network hardening (M1)
**Status:** Accepted, 2026-12-16
Every published port binds to 127.0.0.1. Garage's admin API is not published at all. Redis requires a password (`--requirepass`). The app containers (`api`, `worker`, `beat`, `migrate`) run as non-root uid 10001 with a read-only root filesystem, a tmpfs `/tmp`, `no-new-privileges` and all Linux capabilities dropped. The app image installs the project as a regular wheel (no source mounts) and is rebuilt with `--reinstall-package youagent`, because uv keys its cached build of a local project on `pyproject.toml` only and would otherwise ship stale code after a source-only change (found during M1 verification). uvicorn runs with `--no-proxy-headers`, so `X-Forwarded-For` can never rewrite the client address used by the per-IP login limit. Beat's healthcheck reads a heartbeat file that `backend.workers.beat.HeartbeatScheduler` touches after every scheduler tick (Celery does not rewrite its schedule file on a fixed cadence, so that file's age is not a liveness signal; found in the second M1 review).

## D-027 API routing and observability conventions (M1)
**Status:** Accepted, 2026-12-16
- Every router declares its full prefix (`/api/v1`, `/api/v1/auth`) and is included without one. With FastAPI 0.168's lazily included routers, `scope["route"].path` inside an included router omits the include prefix, which made metric and log labels ambiguous.
- Metrics and access logs use the route *template* (never the raw path), so label cardinality stays bounded. Unmatched paths are labelled `unmatched`.
- Unhandled errors are converted to the error envelope inside `RequestContextMiddleware`, so 500 responses keep the correlation ID and security headers. Oversized bodies are rejected with 413, including streamed bodies (the app sees a synthetic disconnect).
- `user_id` reaches the access log through `request.state` (sync dependencies run in a worker thread with a copied context, so a contextvar bound there would be lost).
- Log redaction replaces values under secret-like keys (`password`, `passphrase`, `token(s)`, `secret`, `api_key`, `cookie`, `authorization`, …) except known LLM usage counters (`input_tokens`, `max_tokens`, `token_count`, …), and scrubs credential-shaped values (Anthropic/OpenAI/AWS/Google API keys, Google OAuth access and refresh tokens, GitHub tokens, private keys, credentials in database URLs, bearer tokens).
- Celery's routine INFO lines for the 2-second outbox sweep (~130k lines/day) are dropped by a narrow logging filter. Warnings, errors and all other tasks stay visible, and the sweep logs its own `outbox_sweep` event whenever it dispatches anything.

## D-028 Database integrity rules (M1)
**Status:** Accepted, 2026-12-16
- `cost_ledger` and `audit_events` are append-only, enforced by `BEFORE UPDATE OR DELETE` triggers (not only by application code).
- Foreign keys **into** append-only tables use `RESTRICT`, never `SET NULL`/`CASCADE`, because nulling a column is an UPDATE the trigger rejects. Users with history are deactivated (`is_active = false`), never deleted.
- The single-owner rule is enforced by a partial unique index (`uq_users_single_owner`), and email uniqueness is case-insensitive (`lower(email)`).
- Every foreign key has an index whose leading columns are the FK columns. An integration test checks the live catalog, so a new unindexed FK fails CI.
- A reserved word is never used as a column name (`analytics_snapshots.metric_window`, not `window`).
- Migrations that have been applied anywhere are never edited. Review fixes in M1 went into revision `0002` rather than amending `0001`.
- Migrations run without the application's 30-second `statement_timeout`, so index builds and backfills are never cancelled partway.

## D-029 Login rate limiting (M1)
**Status:** Accepted, 2026-12-16
Fixed windows in Redis, per email (default 5 per 15 minutes) and per client IP (20 per 15 minutes). **Every attempt is counted first**, atomically (INCR in one MULTI/EXEC), and only then compared with the limit, so concurrent guesses cannot all read a stale count (a race found in the M1 code review; covered by a 40-thread test). A successful login clears the per-email counter. If Redis is unavailable, login fails closed with 503. Forwarded headers are ignored because no reverse proxy is trusted.

## D-030 Run-event ordering for SSE resumption (requirement for M2a/M3b)
**Status:** Accepted, 2026-12-16
`run_events.seq` is an identity value assigned at INSERT, not at commit, so two concurrent writers could commit out of order, and an SSE client resuming from `seq > last_seen` would skip an event. **Rule:** code that inserts run events must first take the transaction-scoped advisory lock `youagent.run_events` (`backend.db.locks.try_advisory_xact_lock` in a blocking variant), which makes commit order equal `seq` order. Run-event volume is small (dozens per run), so the serialization is cheap. M1 creates the table but writes no run events; M2a implements the writer with a concurrency test.

## D-031 Outbox reliability details (M1)
**Status:** Accepted, 2026-12-16 (extends D-006)
- Each topic declares its allowed payload keys. Unknown topics, unexpected keys and the reserved keys (`outbox_event_id`, `correlation_id`) are rejected at write time.
- Dispatch claims rows with `FOR UPDATE SKIP LOCKED`; a post-commit kick gives low latency, and the beat sweep (every 2 s, under an advisory lock) is the guarantee.
- A consumer marks the event consumed in its own work transaction (`consumed_at`), which makes redelivery harmless. When a consumer gives up for good, an `on_failure` hook marks the event `failed` with the error class.
- The sweep re-queues events that were dispatched but not consumed for longer than `outbox_redispatch_after_s` (default 4 h; validated to exceed the broker visibility timeout plus the hard task time limit, so a live delivery is never duplicated). The attempt cap (default 10) applies to every dispatch, including re-queued ones, so a repeatedly lost message ends as `failed` instead of looping. An event re-queued as stale whose original consumer then finished is closed without being sent again.

## D-032 M1 scope adjustments (moved, not dropped)
**Status:** Accepted, 2026-12-16
- LangGraph checkpointer tables and `config/providers.yaml` → **M2a**, where LangGraph and the provider registry first exist.
- FFmpeg in the worker image → **M2b** (the FFmpeg editor). FFmpeg is installed on the host for later tests.
- Prettier pre-commit hook and `npm audit` → **M3a**, with the first web code.
- `make demo` exits non-zero with an explicit "arrives in M2b" message, and `make test-e2e` says Playwright tests arrive in M3a, rather than pretending to work.

## D-033 Tooling and supply-chain pinning (M1)
**Status:** Accepted, 2026-12-16
Python dependencies (runtime and dev, including pip-audit and bandit) are locked in `uv.lock` and audited from a hashed export. Base images are pinned by tag (`python:3.12-slim-bookworm`, `postgres:16-alpine`, `redis:8-alpine`, `dxflrs/garage:v2.6.0`, `ghcr.io/astral-sh/uv:0.13.15`); gitleaks is pinned by digest. GitHub Actions are pinned to full commit SHAs (checkout v7.0.1, setup-uv v10.4.2). Pre-commit runs ruff and mypy from the project environment, so hook and CI versions never drift.

## D-034 Object storage interface, mock and contract tests (M1)
**Status:** Accepted, 2026-12-16
`backend.providers.storage.base.ObjectStorage` is the vendor-neutral interface; the API depends on it, not on a concrete class. Implementations: `S3Storage` (Garage locally, any S3 remotely) and `InMemoryStorage` (mock, `mock://` presigned URLs). A single contract suite (`tests/contract/test_storage_contract.py`) runs against both; the S3 side is driven by responses recorded from Garage v2.6.0 (`tests/fixtures/storage/garage_responses.json`) through botocore's Stubber, so it needs no running service. Behaviour pinned by the contract: SHA-256 on every write, `NotFoundError` for missing objects (Garage answers `NoSuchKey` on GET but a bare `404` on HEAD), idempotent delete, bounded reads (a single GET, read capped at `max_bytes + 1`, stream always closed), key validation before any network call, and bounded presign lifetimes. Readiness uses a separate client with a 2 s connect / 3 s read timeout and no retries.

## D-035 Workflow dependencies and telemetry (M2a)
**Status:** Accepted, 2026-12-16
LangGraph 1.3 with `langgraph-checkpoint-postgres` 3.3 (PostgresSaver on a per-process `psycopg_pool`, IDs-only state). LangSmith, pulled in by LangGraph, requires `uuid-utils<1.0`, so the M1 pin `>=1.3` becomes `>=0.12,<2`. Version 0.20's `compat.uuid7()` was checked to return a stdlib `uuid.UUID` of version 7, so IDs are unchanged. LangSmith tracing would send prompts off the machine, so Compose sets `LANGSMITH_TRACING=false` and `LANGCHAIN_TRACING_V2=false` (host processes default to off).

## D-036 FFmpeg and the media subprocess gateway move to M2a
**Status:** Accepted, 2026-12-16 (amends D-032)
The mock video provider makes real H.264 clips by animating stills, so FFmpeg is installed in the app image now (Debian bookworm package, 5.1) instead of M2b. The image grows to about 1.1 GB. Host tests use the Homebrew FFmpeg (9.1, installed 2026-12-15); GitHub CI installs Ubuntu 24.04's FFmpeg package before the tests. The test suite stops at start-up with a clear message when FFmpeg is not on PATH, rather than failing scattered tests. Application code runs FFmpeg/ffprobe only through `backend/editing/proc.py`: allow-listed program, argument array, `shell=False`, stdin closed, a minimal environment (no secrets inherited) and a timeout; failures raise `MediaToolError` with a bounded stderr tail.

## D-037 Provider contract, registry and tiers (M2a)
**Status:** Accepted, 2026-12-16 (implements D-009)
- One generic protocol for every category (`capabilities`, `estimate_usage`, `submit`, `status`, `cancel`, `fetch_result`), driven by one runner: submit → persist the job ID → poll → fetch. Only `transient` and `rate_limited` errors are retried (full-jitter backoff, `Retry-After` honoured, bounded attempts). A poll timeout becomes `unknown_outcome`, which is reconciled, never resubmitted.
- M2a categories: LLM, search, image, video, TTS, transcription (storage exists since M1). Publisher and analytics arrive with their contracts in M6/M7.
- `config/providers.yaml` (strictly validated, 256 KB cap) maps each category to one active entry with model, pricing, timeouts and options. A paid entry must name `key_env` and is enabled only with `YOUAGENT_LIVE_MODE=true` **and** the key present; otherwise calls raise `provider_disabled`. There is no silent fallback to a mock, and a mock adapter refuses to serve a non-mock entry.
- Mocks are deterministic per run seed and produce real files: a fictional corpus ("Tessaly", CC0, `.invalid` URLs), PNG cards with a MOCK badge, FFmpeg clips, WAV speech with exact word timings, and an aligner that checks the audio length. `mock-tts` takes `native_word_timestamps: false` to exercise the alignment path. Test-only prices for mocks live in tests, never in `config/`.

## D-038 Workflow execution, queues and crash recovery (M2a)
**Status:** Accepted, 2026-12-16 (implements D-007 and D-008)
- **Graph:** research → script → storyboard → spend gate (queue `default`), then narrate → align → retime → visuals (queue `media`). The executor stops before the other queue's nodes and hands over through the outbox. A separate `worker-media` service consumes `media` with concurrency 1; the main worker takes `default` and `publish`.
- **Execution lock:** each run advances under a per-run PostgreSQL *session* advisory lock on a dedicated connection. A dead worker's connection closes, so the database releases the lock. A delivery that finds the lock taken retries for about 10 minutes.
- **Recovery:** the beat task `workflow.recover` (every 30 s) restarts runs that are in a processing state, unchanged for `workflow_stall_after_s` (60 s), not locked and without an undelivered start event. Abandoned attempts are closed as `interrupted`; a step abandoned or failed `workflow_max_step_attempts` (5) times fails the run with `too_many_attempts`. A delivery is claimed before the graph runs, so a retry of the same delivery is a harmless duplicate and the sweep is the retry mechanism. Proved by a test that SIGKILLs a real worker mid-generation.
- **Idempotent steps:** each step first checks whether its result exists and skips it if so, whatever the run's status, so a restarted or retried graph passes through finished steps to the failed one. Assets are keyed per scene and kind and produced once.
- **Where M2a stops:** after `generating` the run moves to `blocked` with `stage_unavailable` (rendering arrives in M2b). That is honest, and recovery never re-queues a finished run.
- **Statuses** change only through `transition_run` (guarded `UPDATE … WHERE status = current`, plus a `run.status_changed` event), checked against the table in `workflows/state_machine.py`.

## D-039 Spend gate and budget rules in the workflow (M2a)
**Status:** Accepted, 2026-12-16 (implements D-014)
- The spend gate quotes everything `generating` will buy (narration, alignment when needed, a still per scene and a maximum-length clip for video scenes), with the 20% retry margin. Above the remaining budget → `blocked`/`budget_exceeded` before any call. At or below the brief's auto-approve threshold (default **$0**) → continue. Otherwise → `awaiting_spend_approval` with a LangGraph `interrupt()`; `decide_spend` records the decision, audit and resume event in one transaction; reject → `canceled` (`spend_rejected`). A run already in `generating` (resumed or retried) passes the gate, and every call still reserves its own budget.
- Every provider call reserves before it runs. Keys are unique per call: LLM/search keys include the step attempt; asset keys carry a submission counter after a definite failure (`asset:still:<scene>#1`). `BudgetGuard.reserve` returns the existing hold for a repeated key, but **refuses a released one**: handing it back would let the call run unguarded and leave its cost unrecorded (found in the M2a review, covered by a regression test).
- The monthly and daily accounts are owner-wide, but budgets are set per channel, so their limits use the **smallest** monthly budget among the owner's channels. No channel's cap is ever exceeded, and the limit never depends on which channel reserved last. The per-run cap comes from the run's own channel.
- Zero-cost calls hold nothing; a $0 estimate that is charged anyway is still recorded. Unknown pricing (a unit with no price, or a foreign currency without an FX rate) blocks the run with `pricing_unknown`.

## D-040 M2a domain details: schema 0003, agents and entry point
**Status:** Accepted, 2026-12-16
- **Migration 0003:** the `langgraph` schema with PostgresSaver's tables (created by `setup()` on a separate autocommit connection, because it uses `CREATE INDEX CONCURRENTLY`); `workflow_runs` spend estimate and decision columns; `scripts.narration_asset_id` / `alignment_asset_id` (one narration per script revision); asset kind `alignment` (word timings stored as JSON in object storage). Downgrade drops all of it, tested.
- **Agents:** structured LLM output is validated (Pydantic plus semantic checks) with at most **2 repairs**, then the step fails with `llm_output_invalid`; nothing invalid is persisted. Claims count as supported only when their quote (at least 4 words) appears verbatim in the source text, after folding case and whitespace. Topic dedup uses character 3-gram Jaccard (≥ 0.6 is a duplicate). The channel's prohibited topics are checked on the owner's request **and** on every model-proposed topic.
- **Scenes:** `animated_still` and `generated_video` (≤ 10 s). `motion_graphic` is rejected until the Remotion renderer (M5).
- **Entry point:** `youagent brief "<prompt>"` (`make brief PROMPT="…"`) parses the request with a rule-based parser, creates the brief and runs through the same orchestrator service the M2b API will use, and follows progress. Values the request does not state come from the channel profile and are listed as defaults used.

## D-041 Developer environment findings (M2a)
**Status:** Accepted, 2026-12-16
- uv's editable install puts `_editable_impl_youagent.pth` in the venv, and on this Mac the file carries the `hidden` flag (re-applied by `uv sync`). Python 3.12.2+ skips hidden `.pth` files, so `uv run youagent` outside `make` cannot import `backend`. The Makefile exports `PYTHONPATH=<repo>:<repo>/apps/api`, so every `make` target works; direct `uv run` calls need the same variable.
- `make brief` passes the prompt through verbatim: `$(value PROMPT)` in single quotes, so `$5` is not expanded by make and `$…` or backticks are never run by the shell.

## D-042 Editor: Pillow captions, a MOCK badge and the render pipeline (M2b)
**Status:** Accepted, 2026-12-16 (implements D-011)
- **Captions are drawn with Pillow** (built-in Aileron font, CC0) as transparent PNGs of the caption band and fed to FFmpeg as an ffconcat cue track, then overlaid. Homebrew FFmpeg on the dev host has no libass or freetype (`subtitles`, `ass` and `drawtext` are missing), while the app image has them; drawing in Python renders identically everywhere, and the safe-zone check runs on the exact boxes drawn. Cues: at most 3 words / 24 characters / 2.4 s, break after punctuation, gaps under 250 ms bridged. Wrapping is measured, not estimated; a token that cannot fit is shortened with an ellipsis at the smallest size rather than failing the render, while SRT and VTT keep the full text. No ASS file is produced.
- **Safe zone** (1080×1920): x 72–912, y 240–1440; captions sit in the band y 1060–1400. Every cue box is checked; a violation fails QA.
- **MOCK badge:** when any input came from a mock provider, a red "MOCK · test render" pill is burned into the top-left of the safe zone for the whole video, so a test render cannot pass for real content even outside the dashboard.
- **Pipeline:** per-scene segments (stills: Ken Burns via 2× upscale + `zoompan`; clips: scale/crop/30 fps, the last frame held to the scene length), every segment normalized with `settb=AVTB,setpts=PTS-STARTPTS`, then joined with `xfade` (fade / fadeblack, ≤ 400 ms and ≤ ⅓ of either scene) or concatenated for cuts; captions and the badge overlaid. Audio: narration plus music bed, ducked by `sidechaincompress`, two-pass `loudnorm` (linear) to −14 LUFS with the true-peak target 1 dB under the ceiling. Final encode: libx264 High, yuv420p, 30 fps, CRF 20, AAC 192 kbit/s 48 kHz, `+faststart`, bitexact flags. The final file is measured again; at most one corrective gain pass (video stream copied) if it is outside −14 ± 1 LUFS or above −1 dBTP.
- **Validation and outputs:** ffprobe of final and 540×960 preview, frames sampled at scene midpoints (luma statistics; near-uniform frames are flagged blank), a labelled contact sheet, SRT, VTT and a manifest (timeline, tool versions, encoding, loudness, cue boxes). The timeline's canonical JSON hash (`input_sha256`) identifies a render's inputs; render rows are claimed per input hash, so a retried render step reuses its rows.

## D-043 Background music: a deterministic procedural bed (M2b)
**Status:** Accepted, 2026-12-16
- There is no licensed music library yet (owner-supplied tracks arrive in M5). The editor synthesises a quiet chord-pad bed with FFmpeg `aevalsrc` (I–V–vi–IV progression, sin² cross-fades, a bass line, low-pass and fades). It is a pure function of the run seed, the model name and the duration, so it is reproducible and carries no third-party rights.
- It is stored as a `music` asset with provider `youagent-procedural-music`, tier `local`, cost 0 and a licence note, like any other input. `render_music_enabled=false` renders narration only.

## D-044 Publish metadata revisions and the approval hash binding (M2b)
**Status:** Accepted, 2026-12-16 (implements D-015)
- Title, description, tags, language and `contains_synthetic_media` are immutable `publish_metadata` revision rows, validated against YouTube's limits (title 1–100 characters without line breaks or `<>`, description ≤ 5000 bytes, ≤ 30 unique tags without commas totalling ≤ 500 characters). Their hash is SHA-256 of canonical JSON **including the channel id**.
- The QA/SEO agent writes revision 1 (the LLM proposes; sources, the AI disclosure line and `#Shorts` are appended deterministically). Owner edits create new revisions; an owner revision is kept when the pipeline re-runs QA, and agent metadata is rewritten only when the script changed.
- `POST /renders/{id}/approve` must quote the render's SHA-256 **and** the current metadata SHA-256; anything else is `stale_revision`. Repeating the same approval (same hashes, privacy and schedule) is idempotent; different settings on an approved run are a conflict. Non-private privacy needs the channel's `public_publishing_enabled`. Any later edit invalidates active approvals (`invalidated_reason` records why). `POST /publish-jobs` re-verifies the binding (active, render current and unchanged, metadata current and unchanged, same channel), then refuses with `provider_disabled` until the YouTube publisher arrives in M6; no job row is created.

## D-045 Edits re-enter the pipeline through the spend gate (M2b)
**Status:** Accepted, 2026-12-16
- Edits need `If-Match` with the edited revision (missing → 428 `precondition_required`; different → 409 `stale_revision`), are allowed after a render exists (`awaiting_publish_approval`, `approved`, `scheduled`) and, for script and storyboard edits, on `failed` / `blocked` runs (never `ambiguous_paid_outcome`), and never during processing or upload.
- Script edit → new script revision (claims kept, prohibited topics re-checked) → `storyboarding`. Storyboard edit or scene regeneration → new storyboard revision; a scene keeps its ready visual unless its prompt or type (or a clip's motion) changed; regeneration bumps the scene's `variant`, which changes its seed. Changed scenes are re-quoted at today's prices. Metadata edit → `awaiting_publish_approval` with no re-render, and the QA report is refreshed for the new hash.
- Every edit invalidates approvals and resets the spend decision. The generation estimate counts **outstanding** work only (missing narration or alignment, scenes without a ready visual); above the brief's auto-approve threshold the run waits in `awaiting_spend_approval`. The state machine gains the edges post-render → `awaiting_spend_approval` and `failed`/`blocked` → `awaiting_spend_approval`.

## D-046 API conventions in practice (M2b)
**Status:** Accepted, 2026-12-16 (implements D-027)
- **Idempotency:** an `Idempotency-Key` header (1–128 of `A–Z a–z 0–9 . _ : -`) on POSTs that create or change things. The key row (`idempotency_keys`, unique per user and key) is inserted in the same transaction as the request's effects, with a fingerprint of method, route and canonical body. A repeat with the same fingerprint replays the stored status and body (`Idempotent-Replayed: true`); a different fingerprint is 409; a concurrent duplicate waits on the unique index and then replays (or runs, if the first rolled back). Failed requests store nothing. Keys expire after `idempotency_ttl_hours` (24 h).
- **Revisions:** ETag `"r<revision>"` on scripts, storyboards, metadata and profiles; PATCH requires `If-Match` (weak or bare forms accepted).
- **Pagination:** keyset on the UUIDv7 id, newest first; `limit` 1–100 (default 20); the cursor is the base64url of the last id.
- **Ownership:** every lookup resolves to a channel; another account's resource is 403, a missing one 404. Lists filter by the caller's channels.
- **SSE:** `GET /runs/{id}/events` replays events after `Last-Event-ID` (or `?after=`) in `seq` order, then polls (`sse_poll_interval_s`), sends `: keepalive` comments (`sse_heartbeat_s`), and closes with a `stream.end` event once caught up while the run is not processing, or after `sse_max_stream_s`; clients reconnect with `Last-Event-ID`.
- **Media access:** render and asset files are served as presigned GET URLs valid for `presigned_url_ttl_s` (300 s); object keys are generated, never taken from input.
- `POST /assistant/parse` previews a brief with no side effects; its cost estimate is 0 when every active provider is free and `null` when a paid one is active (the exact quote happens after storyboarding).

## D-047 Retry, cancel and the render/QA steps in the workflow (M2b)
**Status:** Accepted, 2026-12-16 (extends D-038)
- The graph ends render (queue `media`) → qa → review gate (queue `default`). QA verdict `fail` → `blocked` (`qa_failed`); `pass` or `warn` → `awaiting_publish_approval`. FFmpeg errors fail the run with `render_error`. The M2a stop reason `stage_unavailable` is kept for historical rows only.
- **Retry** (`failed` / `blocked`): resumes at the stage of the step that stopped (`spend_gate` re-quotes from `storyboarding`), sets `last_retry_at` so failed-attempt limits count from the retry, and refuses `ambiguous_paid_outcome`. Finished steps are skipped by their done-checks.
- **Cancel:** allowed wherever the state machine allows it; the response lists paid calls still in flight (open reservations and submitted jobs), which may be charged anyway (spec §09). Active approvals are invalidated.
- `youagent demo "<prompt>"` / `make demo` creates a one-run brief, follows it, and saves the final MP4, preview, captions, contact sheet, manifest, QA report and metadata to `demo-output/<run_id>/` (gitignored).

## D-048 Node 24 LTS for the web (M3a)
**Status:** Accepted, 2026-12-19 (supersedes the Node row of D-003)
- The dashboard image is `node:24.24.0-bookworm-slim`, and host tooling uses Homebrew `node@24` (keg-only, so the owner's default `node` is untouched; the Makefile puts it first on `PATH`). CI uses `actions/setup-node` with Node 24.24.0.
- **Why:** Vitest 5, jsdom 31 and @axe-core/playwright 4.14 need Node ≥ 22.12; Node 22 reaches end of life in April 2027, while Node 24 is supported until April 2028. Node 26 (the newest LTS) was not chosen because its ecosystem support is still young; re-check in M8.
- `package.json` pins `engines.node` to `>=24.11.0 <25` with `engine-strict=true`, and npm 11 does not run dependency install scripts (only `fsevents`, which is optional, has one).

## D-049 TypeScript 7 not adopted; lint and contract tooling (M3a)
**Status:** Accepted, 2026-12-19 (resolves the TS 7 check in D-003)
- **TypeScript stays on 5.9.3.** typescript-eslint 8.76 (used by eslint-config-next 16.5) supports TypeScript `>=4.8.4 <6.1.0`, and openapi-typescript 7.13 needs `^5.x`, so TS 7 (and 6.0) would break lint or contract generation. Re-check in M8.
- **ESLint 10.17** (ESLint 9 is out of support). eslint-config-next declares `eslint >=9`, but three of its plugins (react, jsx-a11y, import) still declare peer ranges up to `^9`; npm `overrides` point them at the workspace ESLint, and a probe file confirmed their rules fire under ESLint 10. The full jsx-a11y recommended rule set is enabled on top of Next's rules.
- Contracts are generated with `--root-types --root-types-no-schema-prefix --default-non-nullable=false`, so request fields that have server defaults stay optional in TypeScript (a `BriefCreate` without `count` is valid, as in the API).

## D-050 Dashboard architecture: same-origin proxy and client-side session (M3a)
**Status:** Accepted, 2026-12-19 (implements D-012, D-017)
- **Proxy as a Route Handler** (`apps/web/app/api/v1/[...path]/route.ts`), not `rewrites`: a standalone build fixes rewrite destinations at build time, while the handler reads `YOUAGENT_API_ORIGIN` at runtime. It forwards only allow-listed request headers (cookie, CSRF, If-Match, Idempotency-Key, Last-Event-ID, Origin, …) and response headers (every `Set-Cookie`, ETag, Retry-After, correlation id, …), refuses unsafe path segments and bodies over 1 MiB, times ordinary requests out after 60 s, and streams SSE without a timeout (the API closes streams after 5 minutes). Response compression is off so streams are never buffered. When the API is unreachable it answers with the API's own error envelope (`service_unavailable`).
- The API sees the web server's address, so the per-IP login limit (D-029) counts every login together; with one owner that is acceptable. The API still ignores forwarded headers.
- **Session:** the HttpOnly cookie never reaches JavaScript. The UI checks `GET /auth/me`; any `unauthenticated` response marks the owner signed out and the auth gate sends them to `/login?next=…` (`next` accepts same-site paths only). Mutations send `X-CSRF-Token` read from the `ya_csrf` cookie. TanStack Query retries only transient failures (network, 5xx).
- **Security headers** on every page: a same-origin CSP (Next.js and next-themes need inline scripts, so `script-src` has `'unsafe-inline'`; nothing else is allowed), `frame-ancestors 'none'`, `nosniff`, `no-referrer`, COOP and a restrictive Permissions-Policy.
- **Container:** Next.js standalone output in a non-root (uid 10001), read-only container with a tmpfs cache, all capabilities dropped and `no-new-privileges`, published on 127.0.0.1:3000 only.
- Pages are server components that set the title and render a client view; data views always handle loading, empty and error states; the error state shows the correlation id.

## D-051 Onboarding and assistant behaviour (M3a)
**Status:** Accepted, 2026-12-19
- **Onboarding** maps every spec §02 field onto the existing channel profile, so no schema change was needed: niche, audience, language, tone; `visual_identity.style` (already used as the brief's default style) and `accent_color` (for M5 templates); `voice.voice` (used by narration) and `voice.style`; `target_seconds`, `frequency_per_day`, `timezone`; `prohibited_topics`; monthly and per-run budgets; `approval_policy` (spend auto-approve threshold; `require_publish_approval` is always written as `true` and shown as "always required", spec §01/§09).
- Each step validates with the API's limits, then sends **only the changed fields** as one profile revision (`If-Match`); maps are merged so keys the form does not edit survive. A `stale_revision` reloads the profile while keeping the owner's typed values. Client-side rules on top of the API: the niche is required (spec: never assume one), per-video budget ≤ monthly budget, auto-approve ≤ per-video budget.
- A brand-new owner (no channel) is sent to onboarding; a channel without a niche or style shows a "finish setup" notice. The time zone of an untouched profile defaults to the browser's zone. Channel and profile creation use one idempotency key per wizard visit.
- **Assistant:** `POST /assistant/parse` (side-effect free) → an editable preview that says which values came from the channel setup → the cost estimate (`$0` only when every active provider is free; otherwise "quoted after storyboarding" with the approval threshold) → confirm with one idempotency key per preview. The conversation lives in the page only (not persisted); the API's developer-oriented `notes` are not shown, the UI writes its own explanations.

## D-052 Live queue updates (M3a)
**Status:** Accepted, 2026-12-19 (implements D-046's SSE contract in the UI)
- The queue polls `GET /runs` every 4 s while any run is processing, and opens a live event stream for at most **3** processing runs (the newest): browsers allow about six HTTP/1.1 connections per origin, and more streams would stall the rest of the UI.
- `RunEventStream` listens for every named event type, ignores events at or below its cursor (the browser's own `Last-Event-ID` reconnect can replay), resumes with `?after=<seq>` when the API ends a stream while the run is still processing (the 5-minute limit), and reports a permanent failure (for example an expired session) so the page falls back to polling. Bursts of events become one refetch (400 ms).
- Status changes are announced in one polite live region. Cancel always asks for confirmation (focus starts on "Keep running") and shows the in-flight paid calls the API returns. Retry and spend approval appear only when the run's `actions` allow them. Review and approval of rendered videos arrive with the studio (M3b) and are labelled as such.

## D-053 Web verification (M3a)
**Status:** Accepted, 2026-12-19 (extends D-018, D-025)
- **Vitest** covers the logic modules in `apps/web/lib` (threshold 70 % lines, branches, functions and statements; measured with v8).
- **Playwright** (`make test-e2e`, `infra/scripts/e2e.sh`) drives the real Compose stack, the production web container included, on a throwaway `*_e2e` database: the script creates it, points the app containers at it with a Compose override, creates a one-off owner, and afterwards restores the plain stack, deletes the run's stored media by their exact URIs and drops the database. Specs reset it between flows (waiting until no run or step is active; the helper refuses any database whose name does not end in `_e2e`).
- **Accessibility and layout:** axe with the WCAG 2.0/2.1 A and AA tags on every page and key states, in light and dark themes at 390×844 and 1440×900; any serious or critical violation fails, and so does any page that scrolls sideways. All findings are written to `tests/e2e/.output/axe-findings.json` and the screenshots to `tests/e2e/.output/screenshots/` (gitignored) for review.
- `make lint` includes a **contracts drift check** (regenerate and compare checksums), and `make check` includes the production web build. CI runs the same targets with Node 24.

## D-054 Run row lock ordering and stopped-run attempt clean-up (M3a, fixes an M2a defect)
**Status:** Accepted, 2026-12-19 (extends D-008, D-046)
The M3a browser tests cancel runs while they are processing and found a canceled run whose step stayed `running` for good. Three causes, each fixed:
- **Check-then-move race.** `run_step` and `_stop_run` read the run's status without a lock, so a cancel could commit between the check and `ensure_status`, which then raised `InvalidTransitionError` ("cannot move from 'canceled' to 'researching'") and failed the task. Both now read the run `FOR UPDATE`, like `cancel_run`.
- **Lock order.** A transaction that inserts rows referencing the run (script, storyboard, render rows) holds Postgres's implicit `FOR KEY SHARE` on the run row; asking for `FOR UPDATE` only afterwards deadlocks against a cancel that already holds it. **Rule:** a transaction that will both write rows referencing a run and lock the run takes the run lock first (`lock_run_first`).
- **No clean-up after a stop.** When a worker fails with an infrastructure error (for example the deadlock above) after the run was stopped, the retried task found a non-processing run and returned `IDLE` without closing the attempt. The executor now closes such attempts (`interrupted`, "The run was canceled before this attempt finished.") whenever it holds the run lock and finds the run stopped or finished. Safe because no live worker can own a step while the lock is held.
