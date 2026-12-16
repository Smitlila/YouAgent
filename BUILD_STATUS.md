# YouAgent — Build Status

| | |
|---|---|
| **Current phase** | M2a: Core domain and durable workflow (mock) |
| **Phase state** | ✅ Implemented, verified, approved by the owner and committed (2026-12-16) |
| **Authorized phase** | **M2a**, authorized by the owner on 2026-12-16 ("start M2a") |
| **Next phase** | M2b (needs explicit authorization after M2a is approved and committed) |
| **Mode** | Mock only. Live providers disabled. $0 spent |
| **Git** | `main` tracks `origin` = https://github.com/Smitlila/YouAgent.git. M0 `0a18f5e` pushed (owner-approved). M1 `b571d20` pushed. M2a committed and pushed on the owner's instruction ("push code", 2026-12-16). Every push needs explicit owner approval |
| **Last updated** | 2026-12-16 |

## Handoff / next action
1. M2a is complete: verified, approved by the owner and committed (evidence below).
2. **Next: M2b**, which needs the owner's explicit authorization. Do not start it before then.
3. Every push to `origin/main` needs explicit owner approval.

## Development process (permanent)
One phase at a time: authorize → review → implement → 10-step verification → completion report → owner approval → local commit → stop. See CLAUDE.md and IMPLEMENTATION_PLAN.md §A–B.

## Phase tracker
| # | Phase | State | Authorized | Verified | Committed |
|---|---|---|---|---|---|
| M0 | Inspect, plan and technical review | ✅ complete | ✅ approved | docs reviewed | ✅ `0a18f5e` |
| M1 | Foundation | ✅ complete | ✅ 2026-12-15 | ✅ 2026-12-16 | ✅ `b571d20` |
| M2a | Core domain and durable workflow (mock) | ✅ implemented | ✅ 2026-12-16 | ✅ 2026-12-16 | ✅ 2026-12-16 |
| M2b | Rendering, QA, approvals, API, demo | ⏳ | ❌ | — | — |
| M3a | UI foundation, onboarding, assistant | ⏳ | ❌ | — | — |
| M3b | Studio and dashboard | ⏳ | ❌ | — | — |
| M4 | Real AI integrations | ⏳ | ❌ | — | — |
| M5 | Production quality | ⏳ | ❌ | — | — |
| M6 | YouTube publishing and planner | ⏳ | ❌ | — | — |
| M7 | Analytics, memory and learning | ⏳ | ❌ | — | — |
| M8 | Hardening and delivery | ⏳ | ❌ | — | — |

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
| PostgreSQL schema (29 tables), migrations, triggers | real Postgres 16 (Docker) | |
| Owner auth, sessions, CSRF, rate limiting | real Postgres + Redis | |
| Outbox → Celery → worker | real Redis broker + real worker | |
| Object storage | real Garage v2.6.0 + recorded-response contract tests + in-memory mock | |
| Backup / restore | real Postgres via `docker compose exec` | |
| AI / YouTube providers | — | not in M1 scope (M2a mocks, M4/M6 live) |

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
