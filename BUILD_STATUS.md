# YouAgent — Build Status

| | |
|---|---|
| **Current phase** | M2b: Rendering, QA, approvals, API and demo (completes the spec's M2 gate) |
| **Phase state** | ✅ Complete — approved by the owner on 2026-12-17 (UTC) and committed locally (not pushed) |
| **Authorized phase** | **M2b**, authorized by the owner on 2026-12-16 ("start M2b") |
| **Next phase** | M3a: UI foundation, onboarding, assistant (**not authorized**; needs the owner's explicit go-ahead) |
| **Mode** | Mock only. Live providers disabled. $0 spent |
| **Git** | `main` tracks `origin` = https://github.com/Smitlila/YouAgent.git. M0 `0a18f5e`, M1 `b571d20`, M2a `3015846` and the CI fix `165f104` are pushed (owner-approved). Every push needs explicit owner approval |
| **Last updated** | 2026-12-17 |

## Handoff / next action
1. M2b is complete: approved by the owner and committed locally as `M2b: rendering, QA, approvals, API and demo (mock providers)`. The commit is **not pushed**.
2. Stop here. M3a needs the owner's explicit authorization in the conversation; then start with its pre-implementation review.
3. Every push to `origin/main` needs explicit owner approval.

## Development process (permanent)
One phase at a time: authorize → review → implement → 10-step verification → completion report → owner approval → local commit → stop. See CLAUDE.md and IMPLEMENTATION_PLAN.md §A–B.

## Phase tracker
| # | Phase | State | Authorized | Verified | Committed |
|---|---|---|---|---|---|
| M0 | Inspect, plan and technical review | ✅ complete | ✅ approved | docs reviewed | ✅ `0a18f5e` |
| M1 | Foundation | ✅ complete | ✅ 2026-12-15 | ✅ 2026-12-16 | ✅ `b571d20` |
| M2a | Core domain and durable workflow (mock) | ✅ complete | ✅ 2026-12-16 | ✅ 2026-12-16 | ✅ `3015846` |
| M2b | Rendering, QA, approvals, API, demo | ✅ complete | ✅ 2026-12-16 | ✅ 2026-12-17 | ✅ local, not pushed |
| M3a | UI foundation, onboarding, assistant | ⏳ | ❌ | — | — |
| M3b | Studio and dashboard | ⏳ | ❌ | — | — |
| M4 | Real AI integrations | ⏳ | ❌ | — | — |
| M5 | Production quality | ⏳ | ❌ | — | — |
| M6 | YouTube publishing and planner | ⏳ | ❌ | — | — |
| M7 | Analytics, memory and learning | ⏳ | ❌ | — | — |
| M8 | Hardening and delivery | ⏳ | ❌ | — | — |

## M2b pre-implementation review (2026-12-16)
**Requirements in scope:** spec §04 (editor and captions; quality and SEO with the "not a guarantee" disclaimer; publisher approval tied to exact hashes, re-approval after edits), §05 (every API endpoint; pagination, error codes, auth, idempotency headers; stale revisions rejected), §06 (9:16 H.264/AAC 1080×1920 30 fps, 30–60 s; timing from the actual narration; word-level captions; safe zones; controlled transitions; licensed background audio; −14 LUFS / ≤ −1 dBTP; ffprobe and sampled-frame validation; reproducible manifest; caption export; reduced-resolution preview; mock mode makes a real playable MP4), §09 (argument arrays and timeouts for media tools; cancel discloses in-flight calls; restart safety), and the M2b acceptance criteria in IMPLEMENTATION_PLAN.md.
**Dependencies:** M2a (committed `3015846`). No credentials, no spending, no external actions.
**Architecture checks:** D-006 (immutable revisions, outbox), D-007/D-038 (idempotent nodes, IDs-only state, recovery), D-008 (render on the `media` queue, concurrency 1), D-011 (FFmpeg editor), D-012 (owner auth, CSRF), D-015 (approval binding), D-027 (API conventions), D-030 (SSE ordering), D-039 (spend gate).
**Verified on this machine:** host FFmpeg 9.1 (Homebrew) has `loudnorm`, `ebur128`, `xfade`, `zoompan`, `sidechaincompress`, `overlay`, `tile`, but **no libass and no freetype** (`ass`, `subtitles` and `drawtext` are missing). The app image's FFmpeg 5.1 has them. Tests run on the host.

**Findings and adjustments (scope moved or clarified, never dropped):**
1. **Captions are drawn with Pillow, not libass.** Each caption cue becomes a transparent PNG laid out inside the Shorts safe zone, and FFmpeg overlays the cue track. It renders identically on the host, in CI and in the container, and the safe-zone check runs on the exact boxes drawn. SRT and VTT are exported for upload. ASS burn-in is not used, so no ASS file is produced.
2. **Licensed background audio:** no music library exists yet (owner-supplied in M5). The editor generates a deterministic procedural music bed with FFmpeg (no third-party rights), stores it as a `music` asset with its licence, and ducks it under the narration.
3. **Edits re-enter the pipeline through the spend gate.** Every post-render edit resets the spend decision. A scene edit or regeneration whose outstanding cost is above the auto-approve threshold waits in `awaiting_spend_approval` instead of spending silently. The state machine gains edit-back edges to `awaiting_spend_approval`. The generation estimate now counts outstanding work only (missing narration, alignment and scene visuals).
4. **Publish metadata revisions:** title, description and tags are immutable revision rows (`publish_metadata`) with a canonical SHA-256. The metadata-only edit path in ARCHITECTURE §5 needs them. Supporting endpoints are `GET|PATCH /metadata/{id}`.
5. **`POST /publish-jobs`** verifies the approval binding (active approval, render hash, metadata hash and channel all current). It then refuses with `provider_disabled`, because no channel can be connected before M6. No fake job is created.
6. **Generic idempotency store:** an `Idempotency-Key` on any creating or state-changing POST replays the first response. The same key with a different request returns 409. A concurrent duplicate waits for the first request to finish and then replays it (implementation detail settled during M2b, D-046).
7. **Retry** resumes from the stage of the step that stopped. It refuses `ambiguous_paid_outcome` (reconciliation arrives with paid providers in M4) and gives the run a fresh attempt allowance. M2a runs left at `stage_unavailable` can be retried into rendering.
8. **Schema (migration 0004):** `publish_metadata`, `idempotency_keys`, `workflow_runs.current_render_id` / `current_metadata_id` / `last_retry_at`, `scenes.variant` (per-scene regeneration seed), and render idempotency, contact-sheet and VTT columns.
9. **Endpoints now:** every spec §05 endpoint, plus the supporting ones whose features exist: `/auth/*`, `/assistant/parse`, `GET /runs`, `/runs/{id}/approve-spend`, `GET /topics`, `GET /providers`, `GET|PATCH /metadata/{id}`. OAuth, memories, proposals, calendar and topic-inbox decisions arrive with their features (M3b/M6/M7). `GET /analytics` is a real, paginated query; it is empty until M7.
10. **`make demo`** needs the stack and the owner account (as `make brief` does). It follows one run to `awaiting_publish_approval` and downloads the MP4, preview, captions, contact sheet, manifest and QA report to `demo-output/` (gitignored).

**No blocking gaps.** Nothing here needs an owner decision; items 1–10 are recorded as decisions D-042 to D-047.

## M2b evidence (2026-12-17)
All results below are actual command output from this machine.

| Check | Command | Result |
|---|---|---|
| Lint + format | `make lint` (in `make check`) | ruff: all checks passed; 183 files formatted |
| Types | `make typecheck` | mypy --strict: no issues in 176 source files |
| Tests | `make test` (in `make check`) | **746 passed**, 0 failed, 0 skipped, 12 min 12 s (unit, contract, integration, workflow incl. two real-worker crash tests) |
| Coverage | `make test` | **94.64%** overall (threshold 85%); `state_machine`, `budget/summary`, `pagination`, `workflows/service` 100%; `editing/` 91–98%; `qa_seo` 95%; `approvals` 88%; `edits` 84%; API routers 81–97% |
| Dependencies | `make audit` (pip-audit, hashed export) | No known vulnerabilities |
| Static security | `make audit` (bandit) | No issues (2 new false positives annotated: the `"pass"` verdict and check-status enum values) |
| Secrets | `make audit` (gitleaks dir + git) | No leaks found |
| Migration | `test_migrations.py`, `alembic check` | 0004 up/down/up clean (from base too); no model drift; 31 tables; upgrade refuses if approvals exist (no silent re-binding) |
| Demo, live stack | `make up` (image rebuilt), `make demo` on a throwaway database | 7 services healthy. One prompt → `awaiting_publish_approval` in **64 s** end to end; rendered by the container's FFmpeg 5.1. Independent host `ffprobe`: h264 **High**, yuv420p, **1080×1920**, **30/1** fps, AAC **48 kHz** stereo, **39.93 s** / 42.3 s. Host `ebur128`: **−14.0 LUFS**, true peak **−8.1 dBTP**. Preview 540×960. QA verdict `warn` (only `mock_media`). Throwaway DB dropped and its 40 objects deleted; the real database is untouched apart from migration 0004 |
| Render timing | in-container profile, 40 s Short, preset `medium` | 56 s of tool time (final encode 30 s, 9 segments ≈ 1.3 s each, preview 6 s); a first demo took 6 min because the Docker VM was throttled while idle (wall vs in-VM monotonic clock: 20 min vs 63 s), re-measured at 59 s wall |
| Crash tests | `test_worker_crash.py` | SIGKILL mid-`visuals` and SIGKILL mid-`rendering` (FFmpeg encoding) → recovered by the sweep; 1 interrupted + 1 successful attempt; finished steps not re-run; final MP4 valid (H.264 High, 1080×1920, −14 ± 1 LUFS) |
| API acceptance | `test_api_flow.py`, `test_api_resources.py`, `test_route_protection.py` | Hash binding (wrong hash → 409; one metadata byte → old approval invalidated, publish → `approval_required`, re-approval with the new hash); 428 without If-Match, 409 stale; script → `storyboarding`, storyboard → `generating` (only the changed scene regenerated), metadata → `awaiting_publish_approval` without re-render; priced scene edit → `awaiting_spend_approval`; idempotent replay / 409 reuse / expiry; pagination walk; SSE order, `Last-Event-ID` resume, heartbeats; 401 on all 39 protected operations; 403 without CSRF on all 19 mutating operations |
| Disk | `docker system df` | 43 GiB free; build cache trimmed to 1.9 GB (4.6 GB reclaimed) |

**Bugs found and fixed during M2b (each covered by a test):**
1. Re-approving an approved render with different settings (for example `public`) silently returned the earlier private approval. Idempotency now requires the same hashes, privacy and schedule; anything else is a conflict.
2. Tag cleaning let `<`, `>` and control characters through and did not cap tags at 30, so agent metadata could break YouTube's limits. Fixed.
3. An edited scene kept the cost quoted when the storyboard was first planned, so a scene edit under different prices could skip the spend gate. Changed scenes are now re-quoted.
4. A caption token wider than the band crashed the render, and the character-count wrap heuristic could misjudge wide letters. Wrapping is now measured; an over-long token is ellipsized (SRT/VTT keep the full text).
5. The SSE endpoint held its request's database connection for the whole stream (up to 5 minutes). It is released after the ownership check.
6. The `Idempotency-Key` header was accidentally required (422) on creating POSTs. It is optional.

**Known limitations (carried to later phases, not defects):**
- Mock research always uses the fictional "Tessaly" corpus, so mock videos are about Tessaly whatever the prompt; real topics arrive with live providers (M4).
- No dashboard yet (M3a/M3b): approvals and edits work through the API (documented in `docs/API.md`) and are fully tested.
- `POST /publish-jobs` verifies the approval and then refuses with `provider_disabled` until YouTube publishing (M6). The M6 publisher must re-hash the stored bytes immediately before upload.
- The music bed is procedural (D-043) until licensed tracks are supplied (M5, optional).
- Rendering takes about 1 minute per Short in the container at the `medium` preset; tests use `superfast` (still H.264 High). The full suite now takes about 12 minutes.
- Docker Desktop can throttle the VM while the Mac is idle, which stretches render times.
- `GET /audit` lists the owner's own actions plus system actions (single-owner deployment, D-002).

## M2a evidence (2026-12-16)
All results below are actual command output from this machine.

| Check | Command | Result |
|---|---|---|
| Lint + format | `make lint` | ruff: all checks passed; 147 files formatted |
| Types | `make typecheck` | mypy --strict: no issues in 140 source files |
| Tests | `make test` | **656 passed**, 0 failed, 0 skipped (unit, contract, integration, workflow incl. real-worker crash test) |
| Coverage | `make test` | **95.60%** overall (threshold 85%); critical: `workflows/state_machine` 100%, `budget/` 94–100%, `security/` 99–100% (97% combined) |
| Dependencies | `make audit` (pip-audit, hashed export) | No known vulnerabilities |
| Static security | `make audit` (bandit) | No issues (4 false positives annotated with reasons: billing-unit names, seeded mock randomness) |
| Secrets | `make audit` (gitleaks dir + git) | No leaks found |
| Migration | `test_migrations.py` | 0003 up/down/up clean; `alembic check` no drift; 4 LangGraph tables in schema `langgraph` |
| Live stack | `make up`, then `make brief` (spec example) on a throwaway database | 7 services healthy; 2 runs → end of generating in 14.6 s; 24/24 objects in Garage match their SHA-256; all mock, $0; throwaway DB, objects and Redis DB removed afterwards |
| Crash test | `tests/workflow/test_worker_crash.py` | SIGKILL of a real Celery worker mid-`visuals` → recovered; finished steps not re-run; 1 interrupted + 1 successful attempt; no duplicate asset; pre-crash assets untouched (passed all 7 runs: 4 standalone, 3 inside full-suite runs) |
| Disk | `docker system df` | 44 GB free; 3.6 GB of build cache older than 24 h pruned; image 1.11 GB (FFmpeg) |

**Bugs found and fixed during M2a (each with a regression test):**
1. A retried asset call after a definite provider failure reused its *released* budget reservation, so the retry ran without a hold and its cost was never recorded. Retries now take a new key, and `BudgetGuard` refuses a released key (D-039).
2. A retried run restarted its graph from the top and stopped at the first step, whose status no longer matched. Finished steps are now skipped whatever the run's status, and the spend gate passes runs already in `generating` (D-038).
3. Owner-wide monthly and daily caps took their limit from whichever channel reserved last. They now use the smallest channel budget (D-039).
4. Native word timings were lost if a worker died between saving the narration and saving its timings, which would cause an extra, unestimated alignment call. They are now stored before the narration is marked ready.
5. Blank or fragment quotes ("     ", "glass") counted as evidence for a claim. Quotes now need at least 4 words found verbatim in the source.
6. Prohibited topics were checked only on the owner's request, not on topics the model proposed. Both are checked now.
7. An explicit "about X" topic was ignored when the channel had a default niche.
8. `make brief PROMPT="… $5 …"` lost `$5` to make's variable expansion (and could run `$(…)` from a prompt in the shell). The prompt is now passed verbatim.

**Dead code removed:** unused text-similarity helpers, `is_near_duplicate_title`, `ProviderRegistry.statuses()`, an unused node helper, and the unused `ffprobe` setting (returns with M2b QA).

**Known limitations (carried to later phases, not defects):**
- No HTTP API or dashboard for briefs, runs or spend approval yet (M2b/M3). Spend approval works through the service layer and is fully tested; with mock providers every estimate is $0, so runs never wait.
- Runs stop at `blocked` / `stage_unavailable` after generation; rendering, QA and the playable MP4 arrive in M2b.
- If real narration runs longer than estimated, a video scene can exceed the 10 s clip cap; the M2b renderer must hold the last frame for the remainder.
- After an infrastructure error, a run resumes through the recovery sweep (about 60–90 s), not an immediate task retry (D-038).
- A bare `uv run youagent …` needs `PYTHONPATH` on this Mac; `make` targets set it (D-041).

## M2a pre-implementation review (2026-12-16)
**Requirements in scope:** spec §04 (orchestrator, strategy, research, script, storyboard, media agents; LLM output is untrusted data), §05 (typed, versioned schemas; state machine with server-side transitions; step attempts; resume from the last checkpoint; validated JSON with bounded repair), §06 (vendor-neutral provider adapters with capabilities, estimates, submit/status/cancel and normalized errors; deterministic mocks that produce real files; configurable model IDs and prices; missing keys disable calls), §07 (basic similarity for dedup), §08 (transactional reservations before every paid call, reconciliation, concurrency-safe caps, stop on unknown pricing), §09 (retries with backoff for transient errors only, crash tests, untrusted text), and the M2a acceptance criteria in IMPLEMENTATION_PLAN.md.
**Dependencies:** M1 (committed `b571d20`). No credentials, no spending, no external actions.
**Architecture checks:** D-006 (outbox, immutable revisions), D-007 (LangGraph + PostgresSaver, IDs-only state, idempotent nodes, `interrupt()` for spend approval), D-008 (queues, acks_late, provider job IDs persisted before polling), D-009 (provider contract + tiers), D-011 (single-pass narration → alignment → re-timing), D-014 (budget accounts, pricing model, reservations), D-016 (basic similarity in M2a), D-030 (run-event writer lock), D-032 (carried-over items).
**Verified against the installed libraries:** LangGraph 1.3.4 / langgraph-checkpoint-postgres 3.3.0. `interrupt()` pauses with the node pending; `Command(resume=…)` re-runs that node; runtime `interrupt_before` stops before a node and `invoke(None)` continues past it; after an exception the failed node is the next one to run. `PostgresSaver.setup()` uses `CREATE INDEX CONCURRENTLY`, so the migration must run it on an autocommit connection outside the Alembic transaction.

**Findings and adjustments (scope moved or clarified, never dropped):**
1. **Dependency conflict:** langsmith (pulled in by LangGraph) requires `uuid-utils<1.0`, while M1 pinned `>=1.3`. uuid-utils 0.20 has the identical `compat.uuid7()` API (checked: returns a stdlib `uuid.UUID`, version 7). The pin becomes `>=0.12,<2`. LangSmith tracing is forced off (no telemetry egress).
2. **FFmpeg moves earlier, M2b → M2a:** the mock video adapter makes real clips by animating stills with FFmpeg, so the worker image needs FFmpeg now, and `backend/editing/proc.py` (the only subprocess gateway) arrives with it.
3. **Provider categories:** M2a implements protocols + mocks for every category the pipeline uses (LLM, search, image, video, TTS, transcription; storage exists from M1). Publisher and analytics protocols arrive with their contracts in M6/M7, where the spec defines them ("fake API tests").
4. **Where a run stops in M2a:** after `generating` completes, the run moves to `blocked` with reason `stage_unavailable` ("rendering arrives in M2b"). This is honest, needs no fake renderer, and keeps crash recovery from re-queuing a finished run. M2b replaces it with `generating → rendering`.
5. **Crash recovery without the 3 h broker timeout:** each run executes under a per-run Postgres session advisory lock, which the database releases when a worker dies. A beat job re-queues active runs whose lock is free and that have no undelivered outbox event. Abandoned step attempts are closed as `interrupted`; a step that keeps being abandoned fails the run after a bounded number of attempts.
6. **Media queue:** the graph pauses before media nodes and continues on the `media` queue. A separate `worker-media` service runs it with concurrency 1 (D-008), since one Celery worker cannot set per-queue concurrency.
7. **Schema additions (migration 0003):** the `langgraph` schema (checkpointer, D-032); `workflow_runs` spend-estimate and spend-decision columns; `scripts.narration_asset_id` / `alignment_asset_id` (single-pass narration per script revision); `alignment` asset kind. Content columns of revision rows stay immutable; derived links and timings are filled in by the pipeline.
8. **Spend-approval default:** the auto-approve threshold defaults to $0, so any non-zero estimate needs the owner (spec §01: no autonomous spending by default). Mock runs estimate $0.
9. **Scene types:** M2a storyboards use `animated_still` and `generated_video`. `motion_graphic` needs the Remotion renderer (M5), so validation rejects it until then.
10. **Manual entry point:** the brief/run API arrives in M2b, so M2a adds a `youagent brief "<prompt>"` CLI command over the same orchestrator service, for the owner's manual check.

**No blocking gaps.** Nothing here needs an owner decision; items 1–10 are recorded as decisions D-035 to D-040 (D-041 records environment findings made during implementation).

## M1 pre-implementation review (2026-12-15)
**Requirements in scope:** spec §03 (stack, loopback, Compose, migrations, CI, Makefile, .env.example), §05 (UUIDs, UTC, micro-USD, every core entity with FKs, ownership, revisions, indexes and unique idempotency keys), §09 (local auth, secure cookies, CSRF, secret redaction, structured logs, correlation IDs, backups), and the §10 M1 gate.
**Dependencies:** M0 docs. No external credentials are needed.
**Architecture checks:** D-005, D-006, D-008, D-012, D-013, D-020 and D-021 apply.
**Findings and adjustments (scope moved, not dropped):**
- **LangGraph checkpointer schema → M2a.** LangGraph is first used in M2a. Adding its tables now would add an unused dependency. The M2a migration creates them.
- **FFmpeg in the worker image → M2b,** where the FFmpeg editor is built. The M1 image stays lean. ffmpeg is installed on the host now for later tests.
- **Prettier pre-commit hook → M3a,** when the first TypeScript/web code exists. Nothing exists for it to format in M1.
- **Garage bootstrap simplified:** Garage v2.6.0 supports `server --single-node --default-bucket` with `GARAGE_DEFAULT_ACCESS_KEY` / `GARAGE_DEFAULT_SECRET_KEY` / `GARAGE_DEFAULT_BUCKET`, so no init container is needed. (Source: garagehq.deuxfleurs.fr quick-start and configuration reference, read on 2026-12-15.)
- **Schema additions needed for integrity:** `claim_sources` (claim↔source evidence), `experiment_assignments` (experiment↔run) and `budget_reservations` (open reservations for reconciliation, D-014).
- **CSRF ordering:** authentication is checked before CSRF, so unauthenticated requests get 401 and authenticated requests with a bad or missing token get 403. A route-enumeration test makes sure every mutating route is protected.
- **Login rate limit:** Redis counters, **fail-closed** (503) if Redis is unavailable, so brute force stays blocked even then.

## M1 evidence (2026-12-16)
All results below are actual command output from this machine.

| Check | Command | Result |
|---|---|---|
| Lint + format | `make lint` | ruff: all checks passed; 93 files formatted |
| Types | `make typecheck` | mypy --strict: no issues in 85 source files |
| Tests | `make test` | **240 passed**, 0 failed, 0 skipped (unit, contract, integration incl. Docker backup/restore) |
| Coverage | `make test` | **98.23 %** total (threshold 85 %). Security modules: auth 99 %, passwords/rate_limit/redaction/tokens 100 % (threshold 90 %) |
| Dependencies | `make audit` (pip-audit, 113 locked packages, hashed) | No known vulnerabilities |
| Static security | `make audit` (bandit) + ruff `S` rules | 0 issues |
| Secrets | `make audit` (gitleaks v8.30.1, working tree + git history) | No leaks found |
| Migrations | integration tests + `alembic check` | `0001` → `0002` upgrade, full downgrade to base and back, no model drift, single head |
| Full stack | `make up` | api, worker, beat healthy; migrate exited 0; non-root uid 10001, read-only rootfs |
| End to end | outbox event committed without a kick | beat → Redis → worker → Postgres in ≈1–2 s, correlation ID preserved |
| Failure drill | `docker compose stop redis` | `/ready` 503 naming only Redis; login fails closed (503); recovers to 200 after restart |
| Log hygiene | all service logs vs every secret in `.env` | 0 secret values found in logs |

### Code reviews (two rounds, all findings fixed)
**Round 1 (10 findings):** login rate limit could be raced by parallel guesses → count-first atomic counters (D-029); `SET NULL` FKs into append-only tables → `RESTRICT` (D-028); `run_events.seq` commit order → writer rule for M2a (D-030); outbox events whose consumer failed were silently lost → failure marking, stale re-queue, attempt cap, payload validation (D-031); single owner not DB-enforced → partial unique index; `/ready` could hang ~3 min on stalled storage → fast probe client; `user_id` missing from access logs; `restore.sh` relative paths; 8 unindexed FKs (+ a catalog test); a swallowed exception after 413.
**Round 2 (10 findings):** beat healthcheck turned unhealthy after 10 min → heartbeat scheduler; outbox could re-send an event consumed after re-queue; storage `get_bytes` unbounded read + unclosed stream; login rehash applied the new-password policy; uvicorn trusted `X-Forwarded-For`; redaction missed `tokens` keys and over-matched `checks_passed`; migrations inherited the 30 s statement timeout; `backup.sh` relative `BACKUP_DIR`; storage adapter lacked a mock + contract tests (D-034); subprocess rule scoped for tests and ops scripts (CLAUDE.md).
**Found during verification:** Docker builds could ship stale code (uv cache) → `--reinstall-package` (D-026); ~130k log lines/day of sweep noise → narrow filter (D-027); a presigned-URL test that depended on host and VM clocks agreeing → drift-tolerant; a pip-audit hang → request and overall timeouts in `make audit`.
**Dead code removed:** `get_storage` dependency, `ensure_utc` helper, an unused test fixture, unused `alembic.ini` logging sections.

## Feature status: mock-tested vs live-tested
| Feature | Tested against | Notes |
|---|---|---|
| PostgreSQL schema (31 tables), migrations, triggers | real Postgres 16 (Docker) | |
| Owner auth, sessions, CSRF, rate limiting | real Postgres + Redis | |
| Outbox → Celery → worker | real Redis broker + real worker | |
| Object storage | real Garage v2.6.0 + recorded-response contract tests + in-memory mock | |
| Backup / restore | real Postgres via `docker compose exec` | |
| Creative pipeline (research → render → QA) | mock providers + real FFmpeg (host 9.1 and container 5.1) | real MP4s verified with ffprobe/ebur128 |
| HTTP API (M2b) | real Postgres + Redis + Garage via the FastAPI app | |
| Approval binding, edits, retry, cancel | real Postgres | publishing itself is M6 |
| AI / YouTube providers | mock only | M4 / M6 live |

## M0 evidence (2026-12-15)
**Environment** (`docker info`, version checks, `pg_isready`, `redis-cli ping`, `lsof`, `df -h`, `npm view`, `pip index versions`, PyPI JSON metadata):

| Check | Result |
|---|---|
| OS / arch | macOS 27.0.1, arm64, 16 GB RAM |
| Docker | 27.5.1 running. Compose v2.32.4. VM 8 CPUs / 8 GB |
| Python | 3.12.9 at `/opt/homebrew/bin/python3.12` (the default `python3` is 3.11.3) |
| Node / npm | 20.15.0 / 10.7.0 (EOL; containers use 22 LTS) |
| uv / ffmpeg | missing on the host (install requested with M1) |
| Host Postgres / Redis | listening on 5432 / 6379, so Compose uses 55432 / 56379 |
| Ports 3000 / 8000 | free |
| Disk | 46 GB free of 460 GB (**90% used**) |
| Git | 2.54. The directory is not a repo yet |

**Technical review:** completed. 27 findings, all resolved in the docs. See `docs/TECHNICAL_REVIEW.md`.
**Pricing:** see `docs/API_PROVIDERS.md`. Verified: Anthropic, Runway, ElevenLabs, the YouTube upload quota, the `containsSyntheticMedia` field. Unverified: BFL FLUX prices, the Anthropic web-search fee, Runway's minimum top-up.
**Changed files:** `PROJECT_SPECS.md` (rename only). Every other file is new.

## Known limitations (M1)
- Nothing creative runs yet: no briefs, scripts or videos until M2a/M2b. `make demo` says so and exits non-zero.
- Expired login sessions are rejected but their rows are not purged (negligible for one owner; a cleanup job can join the beat schedule later).
- `/metrics` and `/api/v1/docs` are unauthenticated; they are reachable only on 127.0.0.1 (D-005). TLS, image scanning (trivy) and resource limits are M8 hardening.
- CI workflow exists but has never run on GitHub: it was not pushed (needs owner approval).

## Blockers and owner actions
| # | Item | Needed for | Status |
|---|---|---|---|
| B1 | Approve M0. Authorize `git init` + the local M0 commit | M0 close | ✅ done |
| B2 | Authorize M1, including the Homebrew `uv` + `ffmpeg` installs and Docker pulls | M1 | ✅ done |
| B8 | Approve M1 (completion report) → local commit | M1 close | ✅ done (`b571d20`) |
| B3 | LLM tier (Opus 5.5 default / Sonnet 5.5 / mixed) | M4 live | 👤 pending (the default applies) |
| B4 | API keys (Anthropic, Runway, BFL) + a smoke-test budget (~$3) | M4 live smoke | 👤 later |
| B5 | Google Cloud OAuth client + channel connection | M6 live | 👤 later |
| B6 | Niche, style and voice preferences | Real content (a demo topic is used until then) | 👤 later |
| B7 | Licensed music/SFX tracks (optional; synthesized beds otherwise) | M5 | 👤 optional |

## Known risks
See IMPLEMENTATION_PLAN.md §E. Disk: the data volume is ~90 % full (≈43 GB free); Docker build cache is ~7 GB and reclaimable.
