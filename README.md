# YouAgent

YouAgent is a personal AI studio for YouTube Shorts. You describe what you want, for example *"Create two original science Shorts for tomorrow, cinematic style, $5 total cap."* YouAgent then researches the topic with cited sources, writes an original script, builds a storyboard, generates visuals and narration, renders a 1080×1920 video, and checks quality. It publishes only after you approve that exact video. Afterwards it learns from the performance numbers and **proposes** changes, which you can accept or reject.

> **Status: M2a (core domain and durable workflow, mock providers) implemented and verified, awaiting owner approval.** From a plain-language request, YouAgent now researches a topic, writes a script, plans scenes, narrates them and generates the visuals, with mock providers and no API keys. Rendering the finished video arrives in M2b, so a run currently stops after generation with "rendering is not available yet". Progress is tracked in [BUILD_STATUS.md](BUILD_STATUS.md).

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

## Quickstart (works today)
Prerequisites: Docker Desktop running, and [uv](https://docs.astral.sh/uv/) (`brew install uv`).
```bash
uv sync                                    # install Python dependencies (locked)
make init-env                              # create .env with generated local secrets (never committed)
make up                                    # build and start everything on 127.0.0.1; waits until healthy
curl http://127.0.0.1:8000/api/v1/ready    # every dependency check should say ok
make create-owner EMAIL=you@example.com    # prompts for a password (12+ characters)
make brief PROMPT="Two original science Shorts, cinematic style, \$5 total cap"
```
`make brief` creates the runs and prints their progress until they stop. Everything it makes is labelled mock and costs $0.
API reference: http://127.0.0.1:8000/api/v1/docs. Stop with `make down` (your data is kept).

| Command | What it does |
|---|---|
| `make up` / `make down` / `make ps` / `make logs` | Start, stop, inspect the stack |
| `make migrate` | Apply database migrations (also runs automatically on `make up`) |
| `make test` | All tests with coverage (needs `make up`); `make test-unit` needs nothing running |
| `make lint` / `make typecheck` / `make audit` | Code quality, types, security scans |
| `make check` | Everything CI runs |
| `make backup` / `make restore FILE=…` | Database backup; restore into a separate check database |
| `make brief PROMPT="…"` | Create a brief from plain language and follow its runs (M2a; the API and dashboard come later) |
| `make demo` | Arrives in M2b (first mock-rendered Short) |

## Requirements
macOS or Linux, Docker Desktop (at least 8 GB for the VM), about 15 GB of free disk, and uv (it provides Python 3.12). Node 22 is needed from M3a, for the dashboard.

## What you will need to provide (later)
API keys (Anthropic, Runway, Black Forest Labs), a Google OAuth client and access to your channel, your niche and style preferences, and explicit approval for any spending or publishing. See [docs/API_PROVIDERS.md](docs/API_PROVIDERS.md#5-owner-setup-checklist-live-mode).
