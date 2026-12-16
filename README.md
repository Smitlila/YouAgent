# YouAgent

YouAgent is a personal AI studio for YouTube Shorts. You describe what you want, for example *"Create two original science Shorts for tomorrow, cinematic style, $5 total cap."* YouAgent then researches the topic with cited sources, writes an original script, builds a storyboard, generates visuals and narration, renders a 1080×1920 video, and checks quality. It publishes only after you approve that exact video. Afterwards it learns from the performance numbers and **proposes** changes, which you can accept or reject.

> **Status: M0 (planning + technical review) complete, awaiting owner approval.** No application code exists yet. Progress is tracked in [BUILD_STATUS.md](BUILD_STATUS.md).

## How it is being built
One phase at a time (11 phases, M0 to M8, with M2 and M3 each split in two). Each phase is reviewed, implemented, fully verified (tests, linting, type checks, security scans, code review), and reported to the owner. It is committed locally only after the owner approves it. The next phase starts only with the owner's explicit authorization. See [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md).

## Principles
- **Safe by default.** It runs in mock mode with $0 spend. Paid providers stay off until you enable them and approve a budget.
- **Hard budget.** The default cap is $150 per month, with daily and per-run caps too. Every paid call reserves money before it runs, so even concurrent jobs cannot overspend.
- **You stay in control.** Nothing is published without your approval, and any edit invalidates that approval. Uploads are private first.
- **Honest data.** Mock output and mock metrics are always labelled. Nothing fake is shown as real.
- **Interchangeable providers.** LLM, search, image, video, voice and publishing are all pluggable.

## Planned stack
Next.js 16 + Tailwind dashboard · FastAPI (Python 3.12) · PostgreSQL 16 · Redis + Celery · LangGraph · FFmpeg + Remotion · Garage (local S3; replaces the archived MinIO CE) · Docker Compose · pytest + Playwright.

## Documentation
| Doc | Purpose |
|---|---|
| [PROJECT_SPECS.md](PROJECT_SPECS.md) | Product specification |
| [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md) | Milestones M0–M8 with acceptance gates |
| [BUILD_STATUS.md](BUILD_STATUS.md) | Live progress, evidence, blockers |
| [DECISIONS.md](DECISIONS.md) | Architecture decisions and rationale |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | System design, data model, workflow |
| [docs/API_PROVIDERS.md](docs/API_PROVIDERS.md) | Providers, pricing, fallbacks, setup |
| [docs/COST_ESTIMATION.md](docs/COST_ESTIMATION.md) | Operating and development costs |
| [docs/TECHNICAL_REVIEW.md](docs/TECHNICAL_REVIEW.md) | Pre-implementation review findings and resolutions |
| [CLAUDE.md](CLAUDE.md) | Rules for Claude Code sessions |

## Quickstart
*Available after M1.* The planned commands are:
```bash
cp .env.example .env        # placeholders only; mock mode needs no keys
make up                     # start the stack on 127.0.0.1
make migrate
make demo                   # one prompt → a playable MP4, no credentials
open http://127.0.0.1:3000
```
Other commands: `make down`, `make test`, `make backup`, `make restore`.

## Requirements
macOS or Linux, Docker Desktop (at least 8 GB for the VM), about 15 GB of free disk, and Python 3.12 plus Node 22 for host development.

## What you will need to provide (later)
API keys (Anthropic, Runway, Black Forest Labs), a Google OAuth client and access to your channel, your niche and style preferences, and explicit approval for any spending or publishing. See [docs/API_PROVIDERS.md](docs/API_PROVIDERS.md#5-owner-setup-checklist-live-mode).
