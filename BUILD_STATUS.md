# YouAgent — Build Status

| | |
|---|---|
| **Current phase** | M1: Foundation |
| **Phase state** | ✅ Implemented and verified. **Awaiting owner approval** of the completion report |
| **Authorized phase** | **M1**, authorized by the owner on 2026-12-15 ("start M1"), including the Homebrew `uv` + `ffmpeg` installs and Docker pulls |
| **Next phase** | M2a (needs explicit authorization after M1 is approved and committed) |
| **Mode** | Mock only. Live providers disabled. $0 spent |
| **Git** | `main` tracks `origin` = https://github.com/Smitlila/YouAgent.git. M0 commit `0a18f5e` pushed with owner approval (2026-12-15). M1 is **uncommitted** until the owner approves. Every push needs explicit owner approval |
| **Last updated** | 2026-12-16 |

## Handoff / next action
1. Owner reviews the M1 completion report and the manual checks below.
2. On approval: run gitleaks, create exactly one local commit with the recommended message, then **stop**. Do not push without approval. Do not start M2a without authorization.

## Development process (permanent)
One phase at a time: authorize → review → implement → 10-step verification → completion report → owner approval → local commit → stop. See CLAUDE.md and IMPLEMENTATION_PLAN.md §A–B.

## Phase tracker
| # | Phase | State | Authorized | Verified | Committed |
|---|---|---|---|---|---|
| M0 | Inspect, plan and technical review | ✅ complete | ✅ approved | docs reviewed | ✅ `0a18f5e` |
| M1 | Foundation | ✅ verified, awaiting approval | ✅ 2026-12-15 | ✅ 2026-12-16 | — |
| M2a | Core domain and durable workflow (mock) | ⏳ | ❌ | — | — |
| M2b | Rendering, QA, approvals, API, demo | ⏳ | ❌ | — | — |
| M3a | UI foundation, onboarding, assistant | ⏳ | ❌ | — | — |
| M3b | Studio and dashboard | ⏳ | ❌ | — | — |
| M4 | Real AI integrations | ⏳ | ❌ | — | — |
| M5 | Production quality | ⏳ | ❌ | — | — |
| M6 | YouTube publishing and planner | ⏳ | ❌ | — | — |
| M7 | Analytics, memory and learning | ⏳ | ❌ | — | — |
| M8 | Hardening and delivery | ⏳ | ❌ | — | — |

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
| B8 | Approve M1 (completion report) → local commit | M1 close | 👤 **pending** |
| B3 | LLM tier (Opus 5.5 default / Sonnet 5.5 / mixed) | M4 live | 👤 pending (the default applies) |
| B4 | API keys (Anthropic, Runway, BFL) + a smoke-test budget (~$3) | M4 live smoke | 👤 later |
| B5 | Google Cloud OAuth client + channel connection | M6 live | 👤 later |
| B6 | Niche, style and voice preferences | Real content (a demo topic is used until then) | 👤 later |
| B7 | Licensed music/SFX tracks (optional; synthesized beds otherwise) | M5 | 👤 optional |

## Known risks
See IMPLEMENTATION_PLAN.md §E. Disk: the data volume is ~90 % full (≈43 GB free); Docker build cache is ~7 GB and reclaimable.
