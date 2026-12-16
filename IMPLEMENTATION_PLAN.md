# YouAgent — Implementation Plan

Milestones follow spec §10 (M0–M8). M2 and M3 are split into two sub-phases each (D-024). That gives **11 phases**, delivered **one at a time** under the owner's phase-gate rules (D-022, CLAUDE.md).

Legend: 🧪 automated evidence required · 👤 owner action/approval · 💲 may cost money (never without approval)

---

## A. Phase lifecycle (applies to every phase)

```
1. AUTHORIZE    Owner explicitly authorizes phase N. Nothing in phase N starts before this.
2. REVIEW       Re-read the spec sections, dependencies, architecture and acceptance criteria for N.
                Record the review in BUILD_STATUS.md. Raise any blocking gap with the owner before coding.
3. IMPLEMENT    Only phase N's scope. No skipped requirements, no stubs presented as done.
                Blocked external integrations: implement + test against mocks, document the live verification still needed.
4. VERIFY       The 10-step verification (section B). Fix blocking issues, then re-run everything.
5. REPORT       Phase completion report (template in CLAUDE.md). Update BUILD_STATUS, DECISIONS, README, docs.
6. OWNER REVIEW Owner approves, or requests changes (→ back to 3/4).
7. COMMIT       After approval only: one local Git commit with the recommended message. Never push.
8. STOP         Wait for explicit authorization of phase N+1.
```

## B. Standard verification (every phase, from M1 onward)

| # | Step | Command (defined in M1's Makefile) | Blocking when |
|---|---|---|---|
| 1 | Unit tests | `make test-unit` | any failure |
| 2 | Integration tests (real Postgres, Redis, Garage) | `make test-integration` | any failure |
| 3 | Regression tests from earlier phases | `make test` (full suite) + `make test-e2e` once UI exists | any failure |
| 4 | Lint, format, types | `make lint fmt-check typecheck` | any error |
| 5 | Dependency + security scans | `make audit` (pip-audit, bandit, ruff S, npm audit, gitleaks; trivy from M8) | high/critical finding without a documented exception; any secret |
| 6 | Code review of the full phase diff | structured self-review: architecture, correctness, security, error handling, concurrency, resource cleanup, duplication, docs | unresolved blocking finding |
| 7 | Fix blocking issues | — | — |
| 8 | Re-run 1–5 after fixes | `make check` | as above |
| 9 | Acceptance criteria verified with evidence | phase-specific commands below | any unverified item |
| 10 | Manual test instructions for the owner | written in the completion report | missing |

Coverage thresholds (D-025): ≥85% overall Python, ≥90% critical modules. Real numbers only.

---

## C. Phases

### M0 — Inspect, plan and technical review ✅ (awaiting owner approval)
**Deliverables:** environment audit, all planning docs, technical review (`docs/TECHNICAL_REVIEW.md`), `.gitignore`.
**Acceptance:** [x] environment recorded · [x] docs created and reviewed against all spec sections · [x] provider prices checked, each marked verified or unverified · [x] no destructive changes · [ ] 👤 owner approval → `git init` + M0 commit.

### M1 — Foundation
**Depends on:** M0 approved. **Requires authorization of:** Homebrew installs of `uv` and `ffmpeg`, Docker image pulls (~3–4 GB for this phase).
**Scope**
1. Tooling: `pyproject.toml` + `uv.lock`, ruff, mypy, pytest-cov, pre-commit (ruff, gitleaks, prettier), `.editorconfig`, Makefile (`up down logs migrate test test-unit test-integration test-e2e lint fmt fmt-check typecheck audit check demo backup restore`).
2. Config: `pydantic-settings`, `.env.example` (placeholders only), startup validation with clear errors, `config/providers.yaml` skeleton.
3. Logging and observability: structlog JSON, correlation-ID middleware, redaction filter, `/metrics` skeleton.
4. Compose: postgres:16, redis, garage + garage-init (bucket and key bootstrap), api, worker, beat. Healthchecks, loopback ports, stop grace periods, named volumes.
5. Database: SQLAlchemy models for **all** entities in ARCHITECTURE §6, the first Alembic migration (including the LangGraph checkpointer schema), UUIDv7 and UTC helpers, a session factory with pool limits.
6. API: app factory, error envelope, `/health`, `/ready`, OpenAPI metadata, graceful shutdown.
7. Auth: `youagent create-owner` CLI, login/logout/me, Argon2id, DB sessions, CSRF middleware, the `current_owner` dependency, login rate limit.
8. Queue: Celery app (3 queues, acks_late, visibility timeout > time limits), beat with the advisory-lock helper, outbox writer + post-commit kick + `outbox.sweep`.
9. Storage: an S3 adapter (put, get, multipart, presigned GET, delete) with bucket bootstrap.
10. CI: `.github/workflows/ci.yml` (lint, types, tests with service containers, audit). Committed locally, **not pushed** 👤.
11. Basic `make backup` / `make restore` (pg_dump).

**As delivered (D-032):** the `config/providers.yaml` skeleton and the LangGraph checkpointer schema moved to M2a, FFmpeg in the worker image to M2b, and the prettier hook to M3a. `garage-init` was not needed: Garage v2.6 bootstraps its key and bucket itself (D-021). The code review added migration `0002` (FK indexes, single-owner constraint, RESTRICT into append-only tables, D-028).

**Acceptance criteria**
- 🧪 From a clean state, `make up` brings every container to healthy. `make migrate` reaches head. `alembic downgrade base && alembic upgrade head` succeeds.
- 🧪 `/health` returns 200. `/ready` returns 200 when every dependency is up, and 503 with the failing dependency named when one is stopped.
- 🧪 Auth: an unauthenticated mutation gets 401, a missing or invalid CSRF token gets 403, a wrong password gets 401, and the rate limit triggers.
- 🧪 Outbox: a committed event is enqueued exactly once even with two concurrent sweepers plus the post-commit kick. A rolled-back transaction enqueues nothing.
- 🧪 Garage: put/get, multipart (>5 MB), and a presigned GET that works and expires.
- 🧪 Backup → restore round-trip into a fresh database.
- 🧪 Standard verification (section B) passes. Coverage meets D-025.

### M2a — Core domain and durable workflow (mock)
**Depends on:** M1.
**Scope:** domain schemas (versioned); state machine + guarded transitions; `step_attempts`/`run_events`; budget accounts, reservations, ledger, pricing model, `BudgetGuard`; provider protocols + registry + tiers; **mock adapters** for every category (real files); agents (orchestrator, rule-based brief parser, strategy, research, script, storyboard, media) with typed I/O and bounded JSON repair; basic similarity module; LangGraph graph through `generating` with the PostgresSaver, idempotent nodes and the spend-approval interrupt; narration single pass → alignment → scene re-timing. **Carried over from M1 (D-032):** the LangGraph checkpointer schema (in a migration) and the `config/providers.yaml` skeleton consumed by the provider registry. **Run-event writer** inserts under the advisory lock `youagent.run_events` so commit order equals `seq` order (D-030).
**Acceptance criteria**
- 🧪 Run events: concurrent writers never commit out of `seq` order (concurrency test that resumes a cursor while writers race).
- 🧪 One brief with `count: 2` → 2 runs → each reaches the end of `generating`, with mock assets in Garage (hashes stored, provider=`mock`).
- 🧪 Kill the worker during `generating` and restart: the run completes, completed steps are not re-executed, and no asset is created twice.
- 🧪 Every allowed transition succeeds and every disallowed transition is rejected (table-driven test of the full matrix).
- 🧪 50 concurrent reservations against a small cap never overspend. Unknown pricing → `pricing_unknown`. Brief-level cap enforced across runs.
- 🧪 Spend approval: an estimate above the threshold → `awaiting_spend_approval` → approve → resumes. Reject → `canceled`.
- 🧪 Invalid LLM JSON → at most 2 repairs → the step fails with a clear error.
- 🧪 Standard verification passes, with M1 regression.

### M2b — Rendering, QA, approvals, API and demo (completes the spec's M2 gate)
**Depends on:** M2a.
**Scope:** FFmpeg in the worker image (carried over from M1, D-032); FFmpeg editor (Ken Burns, clips, transitions, ASS captions in safe zones, music ducking, two-pass loudnorm, preview + final, manifest, SRT/VTT, contact sheet); QA/SEO agent (technical, evidence coverage, originality, policy flags, metadata, the "not a guarantee" disclaimer); approval binding + invalidation; all spec §05 endpoints + the supporting endpoints in ARCHITECTURE §7 that exist by now; SSE; cancel/retry with in-flight disclosure; `youagent demo "<prompt>"`; `docs/API.md`.
**Acceptance criteria**
- 🧪 One prompt → a playable MP4 via `make demo`, with no credentials. ffprobe: h264 High, yuv420p, aac 48 kHz, 1080×1920, 30 fps, 30–60 s. Measured integrated loudness −14 ± 1 LUFS, true peak ≤ −1 dBTP.
- 🧪 Restart mid-`rendering` → the run resumes and the final MP4 is valid.
- 🧪 A stale-revision PATCH → 409. Editing after approval → the approval is invalidated and the run returns to the correct stage (script/scene/metadata cases).
- 🧪 Approval binds the exact hashes. Changing one metadata byte → re-approval required.
- 🧪 API: authorization on every route (owner-only test across all endpoints), idempotency keys, pagination, error codes, SSE ordering and `Last-Event-ID` resume.
- 🧪 Standard verification passes, with M1–M2a regression.

### M3a — UI foundation, onboarding and assistant
**Depends on:** M2b.
**Scope:** Next.js shell, login, theme (dark/light), responsive navigation, design system components (accessible, with loading, empty and error states); generated contracts + typed client; onboarding wizard (all spec §02 fields); provider and YouTube connection status panels (mock/local/paid tiers, actionable errors); assistant (prompt → brief preview → cost estimate → confirm); production queue with live SSE progress and cancel; TS 7 compatibility decision. **Carried over from M1 (D-032):** prettier pre-commit hook and `npm audit` in `make audit`.
**Acceptance criteria**
- 🧪 Playwright: login → onboarding → assistant creates 2 runs → live progress → cancel one → completes the other (mock).
- 🧪 Keyboard-only run of the same flow. axe: no serious or critical violations. Screenshots at 390×844 and 1440×900 reviewed.
- 🧪 `next build`, `tsc`, ESLint and Vitest clean. Standard verification + all backend regression passes.

### M3b — Studio and dashboard (completes the spec's M3 gate)
**Depends on:** M3a.
**Scope:** topic inbox, research view (sources and claims), script editor (revision-aware, version history and diff), storyboard scene cards + per-scene regenerate, asset library, preview player, approval and scheduling UI, calendar, costs (estimate/reserved/actual/remaining), settings (budget, approval policy, preferences), memory view (preferences now, learned memories in M7), audit log, system health. Features from later phases show honest "available in M6/M7" states. Everything mock is badged.
**Acceptance criteria**
- 🧪 Playwright: full mock flow → edit script → approval invalidated → re-render → approve → (publishing shows "not connected"). Per-scene regenerate changes only that scene's asset.
- 🧪 Keyboard, axe and mobile checks as in M3a. No mock value appears without a MOCK badge (automated DOM check).
- 🧪 Standard verification + full regression passes.

### M4 — Real AI integrations
**Depends on:** M3b.
**Scope:** Anthropic LLM adapter (structured outputs, adaptive thinking, effort per stage, prompt caching, refusal fallback); search (Anthropic web search, Wikipedia, RSS); FLUX image; Runway video (submit, persist ID, poll, cancel); Kokoro TTS + faster-whisper (local tier, in the worker image); optional ElevenLabs; `url_guard`; cost reconciliation from provider usage; provenance, licence and disclosure on assets; explicit fallback chains; LLM brief parser (live).
**Acceptance criteria**
- 🧪 Contract tests (recorded fixtures, no network) per adapter: success, transient, rate-limited, permanent, auth, quota, unknown outcome, cancellation.
- 🧪 A missing key → adapter disabled, the run is `blocked` with an actionable message, and no substitution happens.
- 🧪 Local tier: Kokoro + whisper produce real narration and word timings inside the worker container ($0).
- 🧪 SSRF tests: a private IP, a redirect to a private IP, and a non-allow-listed host are all rejected.
- 👤💲 **Live smoke test** only after the owner supplies keys **and** approves a budget (suggested $3): one real provider-backed draft. If not authorized, this is a documented blocker, not a pass.

### M5 — Production quality
**Depends on:** M4.
**Scope:** Remotion service + templates (title card, kinetic captions, lower thirds, fact/stat cards, transitions); visual continuity (palette, typography, style seed per channel); word-level captions; audio ducking and SFX; per-scene revisions; full QA report.
**Acceptance criteria**
- 🧪 ffprobe + loudness validation. A contact sheet of sampled frames is stored and reviewed.
- 🧪 A failed-scene retry does not regenerate unrelated assets (IDs and hashes unchanged).
- 🧪 Caption safe-zone test: no text inside the Shorts UI overlay zones.

### M6 — YouTube publishing and planner
**Depends on:** M5.
**Scope:** Google OAuth (least scope, PKCE, state, encrypted refresh token, disconnect/revoke); resumable private upload; approval-bound publish service; scheduler; `upload_unknown` reconciler; public scheduling behind a separate toggle + verified-project check; `containsSyntheticMedia`; monetization and policy checks (inauthentic/repetitive content) documented; planner (opt-in, D-023).
**Acceptance criteria**
- 🧪 Against a local fake YouTube API: happy path, resume after interruption, duplicate publish requests → exactly one upload, ambiguous outcome → reconcile before any retry, duplicate beat ticks → one upload.
- 🧪 Planner on: creates briefs per frequency within budget, never publishes without approval.
- 👤 A real **private** upload only with explicit authorization. Public release needs a separate approval and the policy checks.

### M7 — Analytics, memory and learning
**Depends on:** M6.
**Scope:** snapshots at 24h/72h/7d, channel baseline, strategy reports, experiments (one variable, min-sample rule), proposals with owner decisions, memory retrieval (previous scripts, approved styles, rejected ideas, performance summaries), memory edit/delete/reset, dedup for the topic inbox.
**Acceptance criteria**
- 🧪 Fixture-based analytics (labelled "fixture", never shown as real).
- 🧪 Deleted or reset memory no longer appears in retrieval or prompts.
- 🧪 Dedup catches near-duplicates. Proposals never alter budget, publishing policy or prohibited topics.
- 👤 Real analytics are verified once the channel is connected and has published videos.

### M8 — Hardening and delivery
**Depends on:** M7.
**Scope:** fault-injection suite (crashes, duplicate ticks, budget concurrency soak), auth-boundary and IDOR tests, trivy, backup manifest + restore drill, Caddy TLS config (optional remote), runbook (including secret rotation), provider setup guide, test report, sample video, known limitations, deployment instructions.
**Acceptance criteria**
- 🧪 A fresh clone → `make up && make demo` → an MP4. The full mock E2E passes. The restore drill passes.
- 🧪 ≥95% workflow completion over 40 mock runs with injected faults. Zero duplicate uploads in controlled tests.
- 🧪 No secrets in the repo or images. Every scan is clean or has a documented exception.
- 👤 No paid deployment without approval.

---

## D. Dependency chain (strictly sequential)
```
M0 → M1 → M2a → M2b → M3a → M3b → M4 → M5 → M6 → M7 → M8
```
Each arrow is an owner authorization. Live checks marked 👤💲 never block mock-side completion of later phases. They are tracked as blockers in BUILD_STATUS.

## E. Risk register
| Risk | Impact | Mitigation |
|---|---|---|
| Disk at 90% (46 GB free) | Builds or media fill the disk | Slim images, pruning, media retention, `docker system df` checked each phase |
| 8 GB Docker VM | Remotion, whisper and Kokoro memory pressure | `media` concurrency 1, small whisper model |
| TS 7 vs Next 16 | Build breakage | Pin TS 5.9, re-check in M3a |
| Garage S3 differences (region in signature) | Presigned URL failures | Region pinned to `garage`. M1 gate tests presign and multipart |
| Kokoro pins Python <3.13 | Python upgrades blocked | Accepted. Recorded in D-003 |
| Redis visibility timeout vs long tasks | Duplicate task execution | D-008 settings + idempotent nodes + crash tests |
| Runway 720p output | Softer generated clips | Lanczos upscale. A 1080p model is optional at higher cost |
| Unverified YouTube project | Uploads forced private | Expected and documented. Public only after the audit |
| Provider price drift | Budget overrun | Prices in config, unknown price blocks the call, reservations, owner-side caps |
