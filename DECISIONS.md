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
| Node | 22 LTS in containers | Host Node 20.15 is past end of life. Upgrading the host is an optional owner action. |
| PostgreSQL | 16 (container) → `127.0.0.1:55432` | Native PG 14 already uses 5432. |
| Redis | 8.x (container) → `127.0.0.1:56379` | Native Redis already uses 6379. kombu 5.7 requires `redis>=6.4,<9`. |
| Object storage | **Garage** v2.x (container), see D-021 | Replaces MinIO. |

Library baseline (latest stable on PyPI and npm, 2026-12-15; exact pins in lockfiles): FastAPI 0.168, Pydantic 2.14, SQLAlchemy 2.1, Alembic 1.20, Celery 5.7 / kombu 5.7, redis-py 8.2, LangGraph 1.3 + langgraph-checkpoint-postgres 3.3 (psycopg ≥3.2, psycopg-pool), psycopg 3.3, uvicorn 0.57, httpx 0.29, sse-starlette 4.0, uuid-utils 1.3 (UUIDv7), pytest 9.2, boto3 1.45, anthropic 2.21, google-api-python-client 2.204, kokoro 0.9.4, faster-whisper 1.2; Next.js 16.5, React 19.3, Tailwind 4.3, Playwright 1.66, Remotion 4.0.x, Zod 4.6.
**TypeScript:** pin **5.9.x** until Next.js 16 compatibility with TS 7 (the native compiler) has been checked in M3a. Record the outcome here.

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
MinIO Community Edition entered maintenance mode, stopped publishing official images in October 2025, and its repository has since been archived. Garage (`dxflrs/garage`, pinned v2.x) is lightweight, single-node friendly and actively maintained. It runs unmodified as a separate service, so its AGPL-3.0 licence places no obligations on YouAgent's code. The storage adapter is generic S3 (`boto3`, path-style, region `garage`), so SeaweedFS, RustFS or AWS S3 are a config change away. Garage's bucket and key bootstrap runs in a Compose init job. **M1 gate verifies** put/get, multipart upload and presigned GET against Garage.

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
- Security scans (all free, run through `uv tool` or Docker images, so no host installs): `pip-audit`, `bandit`, `ruff --select S`, `npm audit --omit=dev --audit-level=high`, `gitleaks`, and from M8 `trivy` on built images.
- Blocking: any failing test, any lint, format or type error, any high or critical vulnerability without a documented exception, any secret finding, or coverage below the threshold for the phase's new code.
