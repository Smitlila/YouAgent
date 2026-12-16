# CLAUDE.md — YouAgent project instructions

YouAgent is a personal AI studio. It researches, scripts, narrates, renders, gets approval for, publishes and analyses YouTube Shorts. **`PROJECT_SPECS.md` is the authoritative requirements spec.** The user is the **product owner**, not a developer. Claude owns all technical work: architecture, code, tests, debugging, docs and reviews.

## Start every session by
1. Reading `BUILD_STATUS.md`, which gives the current phase, its authorization state, the next action and any blockers.
2. Reading the current phase in `IMPLEMENTATION_PLAN.md` (scope and acceptance criteria) and its sections A and B (lifecycle, verification).
3. Checking `DECISIONS.md` before you change anything architectural.

## Phase execution rules (permanent: D-022)
1. **Implement only the currently authorized phase.** `BUILD_STATUS.md` records which phase is authorized. If none is, do not write application code.
2. **Before implementing,** review the phase's requirements, dependencies, architecture and acceptance criteria, and record that review in `BUILD_STATUS.md`. Raise a blocking gap with the owner before coding.
3. **Never begin the next phase** without the owner's explicit authorization in the conversation.
4. **Never silently skip a requirement** or deliver an incomplete implementation as complete. No placeholder code presented as working.
5. **Blocked external integration** (for example, missing credentials): implement the provider interface, test it with mocks and recorded fixtures, and document exactly what live verification is still required.

## Production-quality engineering standards (where applicable)
Clean, modular architecture. Strong typing and input validation. Separation of concerns. Structured logging. Comprehensive error handling. Secure configuration and secrets management. Database integrity and migration safety. Idempotency and concurrency safety. Timeouts, retries and failure recovery. Resource management and graceful shutdown. API documentation. Dependency version management (lockfiles, pinned images). Automated tests. Security and performance considerations.
**Avoid:** unnecessary complexity, duplicated code, hardcoded credentials, silent failures (no swallowed exceptions, no fake success responses), and unfinished functionality.

## Mandatory phase verification (after implementing a phase)
1. Run all applicable unit tests.
2. Run the integration tests.
3. Run regression tests from previous phases (the full suite).
4. Run linting, formatting and static type checks.
5. Run dependency and security scans.
6. Review the complete code changes for architectural and implementation issues.
7. Fix every blocking issue.
8. Re-run verification after the fixes.
9. Verify every acceptance criterion with actual evidence.
10. Write clear manual testing instructions for the product owner.

Commands and blocking thresholds: `IMPLEMENTATION_PLAN.md` §B and DECISIONS D-025.
**Never fabricate** test results, coverage percentages, scan results or successful integrations. Report failures exactly as they occurred.

## Phase completion report (deliver at the end of every phase)
Phase objective · Completed functionality · Files created and modified · Architectural decisions · Test commands and actual results · Code coverage results · Security scan results · Known limitations · Remaining blockers · Manual verification instructions · Acceptance criteria checklist (with evidence) · Production readiness assessment · Recommended local Git commit message.
Also update `BUILD_STATUS.md`, `DECISIONS.md`, `README.md` and any affected docs.

## Git and commits
- **Do not create a phase commit until the owner approves** the implementation and verification results. After approval: create exactly one local commit with the recommended message (use the attribution trailer the harness provides), then **stop** and wait for authorization of the next phase.
- Never push, never force-push, never rewrite published history. Run gitleaks before every commit.

## Hard limits (always)
- **Never spend money.** Do not enable paid providers, buy credits or subscriptions, or upgrade plans without explicit owner approval. `YOUAGENT_LIVE_MODE` stays `false` until the owner says otherwise.
- **Never publish content, deploy paid infrastructure, run destructive operations, or push code** without explicit owner approval.
- **Never commit or log secrets.** Keys live only in `.env` (gitignored). `.env.example` holds placeholders.
- **Keep mock and real apart.** Mock output is labelled `provider="mock"` and carries a MOCK badge in the UI. Fixture analytics are never shown as real.
- **Model output is untrusted data.** It never chooses shell commands, file paths, URLs outside allow-lists, or tools outside fixed schemas. The chat creates validated briefs only and never executes anything.
- **Only involve the owner** for product decisions, credentials, spending, destructive operations, external actions and phase approvals. Resolve routine engineering yourself.
- Do not add features beyond the spec (D-019).

## Environment facts (macOS arm64)
- Python: `/opt/homebrew/bin/python3.12` (the default `python3` is 3.11, so do not use it). Kokoro requires Python <3.13.
- Native Postgres (5432) and Redis (6379) already run on the host. Compose host ports: **Postgres 55432, Redis 56379, Garage S3 53900, API 8000, web 3000**, all on 127.0.0.1. Garage's admin API (3903) is not published (D-026).
- FFmpeg 9.1 is on the host (Homebrew, used by tests); the app image has FFmpeg 5.1 (D-036). Docker VM: 8 GB RAM, 8 CPUs.
- Use `make` targets: they export `PYTHONPATH`. A bare `uv run youagent …` cannot import `backend` because macOS marks the venv's editable `.pth` file hidden (D-041).
- **The disk is about 90% full.** Prune build caches, check `docker system df` each phase, and never keep large media in the repo.
- Use the session scratchpad for temporary files, not `/tmp`.

## Architecture in one paragraph
A modular monolith (`backend/` domain + `apps/api` FastAPI) runs as `api`, `worker` (Celery queues `default`, `media`, `publish`) and `beat` (single leader: outbox sweep and schedules), plus a Next.js dashboard (`apps/web`) and a Remotion `renderer` from M5. PostgreSQL is the source of truth, Redis is only the broker, and Garage provides local S3. The creative pipeline is a LangGraph graph (PostgresSaver; state holds IDs only) with idempotent nodes. `backend/workflows/state_machine.py` is authoritative for run status. Providers sit behind vendor-neutral protocols in three tiers (mock, local, paid). Every paid call goes through `BudgetGuard` (reserve → call → reconcile). FFmpeg editing lives in `backend/editing/`. Publishing is a deterministic service bound to approvals over the render hash and metadata hash. Details: `docs/ARCHITECTURE.md`.

## Coding conventions
**Python**
- Python 3.12, full type hints, `mypy --strict`, `ruff` (lint, format and `S` rules; line length 100).
- Pydantic v2 at every boundary. **Sync** SQLAlchemy 2.1 with typed `Mapped[]` everywhere (D-020). Repositories own the queries.
- IDs: UUIDv7 (`backend.core.ids`). Times: UTC-aware only (`backend.core.clock.utcnow()`). Money: `int` micro-USD. Never use a float for money.
- Errors: raise domain errors from `backend.core.errors`, which the API maps to the error envelope. No bare `except:`. Never swallow an error without logging and re-raising or converting it.
- Subprocesses: application code only through `backend/editing/proc.py` (argument arrays, `shell=False`, timeouts; arrives in M2b). Tests and `infra/scripts` may call `subprocess.run` directly, but always with argument arrays, `shell=False` and a timeout.
- HTTP egress: only through `backend/security/url_guard.py`, with explicit timeouts on every client.
- Logging: `structlog`, carrying `correlation_id` and `run_id`. Never log secrets, tokens, full prompts or raw provider payloads.
- Every provider adapter needs a mock counterpart plus contract tests with recorded fixtures.

**TypeScript / web**
- Next.js App Router, strict TypeScript (5.9 pin), Tailwind 4, Radix, TanStack Query. API types come only from `packages/contracts`.
- Every data view handles loading, empty and error states. Controls are keyboard-accessible with visible focus. Later-phase features show honest "not available yet" states.

**Database**
- Every schema change ships as an Alembic migration that downgrades cleanly and is tested. Never edit a migration that has already been applied. Index foreign keys and common filters. Add unique constraints for idempotency.
- Editable content is stored as immutable revision rows. A PATCH requires `If-Match`.

**Tests**
- `tests/unit`, `tests/integration` (real Postgres, Redis and Garage), `tests/workflow`, `tests/contract`, `tests/e2e` (Playwright), `tests/live` (skipped unless `YOUAGENT_LIVE_SMOKE=1` is set **and** the owner has approved it).
- Never call live providers in the default test suites.

## Commands
Defined in M1 (`Makefile`): `make up | down | logs | migrate | test | test-unit | test-integration | test-e2e | lint | fmt | fmt-check | typecheck | audit | check | demo | backup | restore`.

## Documentation upkeep
- Update `BUILD_STATUS.md` continuously: the phase, its review, what was done, commands and results, failures, and the next action.
- Record each new architecture or technical choice in `DECISIONS.md` as a D-entry.
- If context runs low, write a handoff at the top of `BUILD_STATUS.md` with exact next steps.
