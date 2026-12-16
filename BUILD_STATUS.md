# YouAgent — Build Status

| | |
|---|---|
| **Current phase** | M0: Inspect, plan and technical review |
| **Phase state** | ✅ Complete, **awaiting owner approval** |
| **Authorized phase** | none. **No application code may be written.** |
| **Next phase** | M1 Foundation (needs explicit authorization) |
| **Mode** | Mock only. Live providers disabled. $0 spent |
| **Git** | Not initialized. `git init` + the M0 commit happen after the owner approves M0 |
| **Last updated** | 2026-12-15 |

## Handoff / next action
1. The owner reviews M0 (plan + technical review).
2. On approval: `git init`, then commit the M0 docs locally with the message below. Then **stop**.
3. Wait for explicit authorization of **M1**. That authorization also covers the Homebrew installs of `uv` and `ffmpeg` and the Docker image pulls.

Recommended M0 commit message:
```
docs: M0 planning, architecture and technical review for YouAgent

Add CLAUDE.md, IMPLEMENTATION_PLAN.md, BUILD_STATUS.md, DECISIONS.md,
README.md, docs/ARCHITECTURE.md, docs/API_PROVIDERS.md,
docs/COST_ESTIMATION.md, docs/TECHNICAL_REVIEW.md and .gitignore.
Rename ShortForge AI to YouAgent in PROJECT_SPECS.md.
```

## Development process (permanent)
One phase at a time: authorize → review → implement → 10-step verification → completion report → owner approval → local commit → stop. See CLAUDE.md and IMPLEMENTATION_PLAN.md §A–B.

## Phase tracker
| # | Phase | State | Authorized | Verified | Committed |
|---|---|---|---|---|---|
| M0 | Inspect, plan and technical review | ✅ complete | — | docs reviewed | ⏳ awaiting approval |
| M1 | Foundation | ⏳ not started | ❌ | — | — |
| M2a | Core domain and durable workflow (mock) | ⏳ | ❌ | — | — |
| M2b | Rendering, QA, approvals, API, demo | ⏳ | ❌ | — | — |
| M3a | UI foundation, onboarding, assistant | ⏳ | ❌ | — | — |
| M3b | Studio and dashboard | ⏳ | ❌ | — | — |
| M4 | Real AI integrations | ⏳ | ❌ | — | — |
| M5 | Production quality | ⏳ | ❌ | — | — |
| M6 | YouTube publishing and planner | ⏳ | ❌ | — | — |
| M7 | Analytics, memory and learning | ⏳ | ❌ | — | — |
| M8 | Hardening and delivery | ⏳ | ❌ | — | — |

## Feature status: mock-tested vs live-tested
| Feature | Mock-tested | Live-tested |
|---|---|---|
| (nothing implemented yet) | — | — |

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

## Blockers and owner actions
| # | Item | Needed for | Status |
|---|---|---|---|
| B1 | Approve M0. Authorize `git init` + the local M0 commit | M0 close | 👤 pending |
| B2 | Authorize M1, including the Homebrew `uv` + `ffmpeg` installs and Docker pulls | M1 | 👤 pending |
| B3 | LLM tier (Opus 5.5 default / Sonnet 5.5 / mixed) | M4 live | 👤 pending (the default applies) |
| B4 | API keys (Anthropic, Runway, BFL) + a smoke-test budget (~$3) | M4 live smoke | 👤 later |
| B5 | Google Cloud OAuth client + channel connection | M6 live | 👤 later |
| B6 | Niche, style and voice preferences | Real content (a demo topic is used until then) | 👤 later |
| B7 | Licensed music/SFX tracks (optional; synthesized beds otherwise) | M5 | 👤 optional |

## Known risks
See IMPLEMENTATION_PLAN.md §E.
