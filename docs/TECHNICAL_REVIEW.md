# YouAgent — Pre-Implementation Technical Review

**Date:** 2026-12-15 · **Scope:** PROJECT_SPECS.md (§01–§12) against CLAUDE.md, IMPLEMENTATION_PLAN.md, DECISIONS.md, docs/ARCHITECTURE.md, docs/API_PROVIDERS.md and docs/COST_ESTIMATION.md.
**Method:** each spec section was checked requirement by requirement. Dependency compatibility was checked against PyPI metadata (`requires_dist`, `requires_python`), and provider facts against official pages where reachable.
**Result:** 27 findings. **All resolved in the documentation.** None needs a product decision except the LLM tier, which already has a default.

## 1. Review verdicts

| Area | Verdict | Notes |
|---|---|---|
| All product requirements covered | ✅ after fixes | Gaps F11–F20 closed. A requirement-by-section trace is in §3 |
| Stack compatible and maintainable | ✅ after fixes | MinIO replaced (F1). Python 3.12 is confirmed as required by Kokoro (F2). kombu 5.7 accepts redis-py 8.x. LangGraph 1.3 needs psycopg ≥3.2 (satisfied) |
| Phases ordered by dependency | ✅ after fixes | F21–F22. Now strictly sequential with sub-phases M2a/b and M3a/b |
| Providers interchangeable | ✅ | Vendor-neutral protocols, registry, config-driven model IDs and prices, three tiers (F26) |
| Personalized memory + learning | ✅ after fixes | Experiments and proposals modelled (F14). Preferences are kept separate from inferred memory |
| Professional video pipeline | ✅ with limits | Loudness, captions, safe zones, Remotion templates, continuity. Runway 720p limitation documented (F24) |
| $150 budget realistic + enforceable | ✅ | About $118/mo estimated. Transactional reservations, brief/run/day/month scopes, unknown price blocks the call, owner-side caps as a second layer (§4) |
| Security, recovery, testing, observability | ✅ after fixes | F3, F25, F27. Thresholds in D-025 |
| Runs locally without paid credentials | ✅ | The mock tier covers every category and produces a real MP4. The local tier (Kokoro, whisper) is free. No key is needed for the demo or the tests |
| No unnecessary complexity | ✅ after fixes | Dispatcher removed (F7), 3 queues (F8), sync DB only (F5), graph state holds IDs only (F10) |

## 2. Findings and resolutions

### Compatibility and maintainability
| # | Finding | Resolution |
|---|---|---|
| F1 | **MinIO Community Edition is archived** and publishes no official images since October 2025, which makes it unmaintainable | **Garage** v2.x for local S3. Generic S3 adapter. M1 gate tests presign and multipart (D-021) |
| F2 | `kokoro` 0.9.4 requires Python <3.13 | Python 3.12 is confirmed and the constraint recorded (D-003) |
| F3 | Redis broker `visibility_timeout` (default 1 h) would re-deliver long render or poll tasks that are still running | Visibility timeout 3 h > hard time limit 45 min. Provider job IDs persisted before polling, so re-delivery resumes instead of re-submitting (D-008) |
| F4 | The LangGraph PostgresSaver creates its own tables, outside Alembic, and its connections are not fork-safe | `setup()` runs in an Alembic migration (separate schema). Pool created per worker process after fork (D-007) |
| F5 | The convention allowed a mix of async and sync SQLAlchemy, which risks duplicated repositories and subtle bugs | **Sync SQLAlchemy everywhere.** SSE reads through the threadpool (D-020) |
| F6 | TypeScript `latest` is 7.0 (the native compiler). Next 16 support is unconfirmed | Pin 5.9.x and re-check in M3a (D-003) |

### Unnecessary complexity
| # | Finding | Resolution |
|---|---|---|
| F7 | A dedicated `dispatcher` process existed only to drain the outbox | Removed. Post-commit kick plus a beat `outbox.sweep` every 2 s gives the same guarantees (D-006) |
| F8 | Six Celery queues for one owner | Three queues: `default`, `media` (concurrency 1), `publish` (D-008) |
| F9 | `backend/render/` alongside `rendering/` was confusing | Python editing moved to `backend/editing/`. `rendering/` = Remotion (D-011) |
| F10 | LangGraph state could duplicate DB content, creating two sources of truth | The graph state holds IDs only (D-007) |

### Requirement coverage gaps
| # | Spec ref | Finding | Resolution |
|---|---|---|---|
| F11 | §02 Studio "version history" | No revision storage was modelled | Scripts and storyboards are immutable revision rows. Unchanged scenes keep their assets (D-006) |
| F12 | §05 Brief `count`, `budget_limit` | 1 brief → N runs, and the brief-wide cap, were undefined | A brief creates `count` runs. `brief:<id>` budget scope (D-014) |
| F13 | §04 "reapproval after edits" | Edits after render had no defined transitions | Edit → approval invalidated → earliest affected stage (script → storyboarding, scene → generating, metadata → awaiting_publish_approval). Not allowed once uploading (ARCHITECTURE §5) |
| F14 | §07 experiments, accepted/rejected changes | Not modelled | `experiments` and `strategy_proposals` tables (D-016) |
| F15 | §08 "retry costs, provider minimums and currency conversion" | Pricing lacked minimums, rounding and currency | Pricing model: unit, rate, minimum, rounding, currency + FX margin (D-014) |
| F16 | §09 "disclose non-refundable in-flight calls" | The cancel behaviour lacked it | The cancel response lists in-flight paid calls and reserved amounts (D-014) |
| F17 | §02 Assistant converts requests to briefs | No mock-mode path existed (it would need an LLM) | A rule-based brief parser in mock mode and the LLM in live mode (M2a, M4) |
| F18 | §01 "two Shorts per day", frequency editable | Nothing produced content on a cadence | An opt-in planner, off by default, budget-bound, never publishes unapproved (D-023) |
| F19 | §02/§05 features needing extra endpoints (login, spend approval, topics, memories, proposals, OAuth, provider status) | Not listed | Supporting endpoints documented (ARCHITECTURE §7) |
| F20 | §09 synthetic-content disclosure | The API field was unverified | `status.containsSyntheticMedia` is confirmed as settable on `videos.insert`. Semantics to confirm in M6 (D-015) |

### Phase ordering
| # | Finding | Resolution |
|---|---|---|
| F21 | QA originality (M5) depended on deduplication scheduled for M7 | Basic similarity module moved to M2a. M7 extends it (D-016) |
| F22 | M3 UI covered features from M6 and M7, and M4 overlapped M3 | Honest "available in Mx" states. Phases are now strictly sequential under the owner's gate rules. M2 and M3 are split into verifiable sub-phases (D-024) |

### Video pipeline quality
| # | Finding | Resolution |
|---|---|---|
| F23 | Per-scene versus whole narration was undefined. Timing must derive from the actual narration | Single-pass narration per script revision, with scenes re-timed from word alignment. Native TTS timestamps used when available, whisper as fallback (D-011, D-010) |
| F24 | Runway `gen4_turbo` outputs 720×1280. Font and SFX licensing was unaddressed | Lanczos upscale, documented as a limitation, with a 1080p model optional. Bundled OFL fonts (Noto for non-Latin scripts). Licensed or CC0 SFX and music recorded on assets (D-011) |

### Security, recovery and observability
| # | Finding | Resolution |
|---|---|---|
| F25 | §09 "restrict storage access" was not specified | Private buckets, scoped keys, presigned GETs ≤15 min (D-013) |
| F26 | Free local providers (Kokoro, whisper) were lumped in with paid ones, so they would have needed live mode | Three tiers: mock, local, paid. Local runs without spend approval (D-009) |
| F27 | Graceful shutdown, the observability rollout and coverage thresholds were implicit | Shutdown semantics (D-008). Logs and metrics land in M1, cost and queue metrics in M2a. Coverage and scan thresholds in D-025 |

## 3. Spec trace (section → where it is covered)
| Spec | Covered by |
|---|---|
| §01 Mission and defaults | D-014 (budget), D-009 (mock first), D-023, M2a/M2b |
| §02 Product experience | M3a (onboarding, assistant, queue), M3b (studio, dashboard), D-017 |
| §03 Architecture and stack | D-002–D-008, D-020, D-021, ARCHITECTURE §1–3 |
| §04 Agent responsibilities | ARCHITECTURE §4, M2a (agents), M2b (QA/SEO), M6 (publisher), M7 (analytics) |
| §05 Contracts, persistence, API | ARCHITECTURE §5–7, D-006, M1 (schema), M2b (API) |
| §06 Providers and rendering | D-009–D-011, API_PROVIDERS, M2b, M4, M5 |
| §07 Personalization and learning | D-016, M7 |
| §08 Budget | D-014, COST_ESTIMATION, M2a |
| §09 Security, reliability, compliance | D-012, D-013, D-015, ARCHITECTURE §9–11, M8 |
| §10 Milestones | IMPLEMENTATION_PLAN §C (M2 and M3 split per D-024) |
| §11 Acceptance and handoff | M8 acceptance + deliverables |

## 4. Budget realism and enforceability
- **Estimate:** about $1.98 per Short and about $118/month at defaults (video $72, LLM $26 with Opus 5.5, images ~$17, search ~$3, voice and hosting $0). That leaves about $32 of contingency under $150. Generated video is the dominant cost, matching the spec's own analysis.
- **Enforcement:** transactional reservations across month, day, brief and run scopes. A fixed lock order avoids deadlocks. An unknown price blocks the call. Ambiguous charges stay reserved. A concurrency test (50 parallel reservations) is a gate in M2a.
- **Second layer, owner-side:** Runway credits are prepaid, and the owner should set a monthly spend limit in the Anthropic Console.
- **Residual risks:** the FLUX price and the web-search fee are unverified (the call is blocked until they are configured). Price drift is handled by config and reservations. Development costs (Claude Code usage) are outside the $150.

## 5. Items deliberately not changed
- **LangGraph is kept.** The spec mandates it. Its role is limited to checkpointed orchestration plus the spend-approval interrupt.
- **Remotion is kept.** The spec mandates it. It is confined to an internal M5 service that does motion-graphic templates only.
- **pgvector is deferred**, as the spec itself suggests.

Sources consulted: PyPI JSON metadata (kombu, celery, langgraph, langgraph-checkpoint-postgres, sqlalchemy, kokoro, faster-whisper), YouTube Data API `videos.insert` reference, Runway API pricing docs, public reporting on MinIO CE's archival and on Garage, SeaweedFS and RustFS.
