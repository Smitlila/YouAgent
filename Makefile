# YouAgent developer commands. Run `make help` for the list.
SHELL := /bin/bash
.SHELLFLAGS := -euo pipefail -c
.DEFAULT_GOAL := help

UV ?= uv
COMPOSE ?= docker compose
GITLEAKS_IMAGE ?= ghcr.io/gitleaks/gitleaks:v8.30.1@sha256:c00b6bd0aeb3071cbcb79009cb16a60dd9e0a7c60e2be9ab65d25e6bc8abbb7f
COV_ARGS := --cov --cov-report=term-missing:skip-covered --cov-fail-under=85
# The project's own import paths, set explicitly: on this macOS host the editable-install
# .pth file in .venv gets the `hidden` file flag, and Python >= 3.12.2 skips hidden .pth
# files (gh-113659), so `uv run youagent` would otherwise fail to import `backend`.
export PYTHONPATH := $(CURDIR):$(CURDIR)/apps/api
# Portable hard time limit (macOS has no `timeout`): perl's alarm kills a hung command.
WITH_TIMEOUT := perl -e 'alarm shift; exec @ARGV or die "exec failed: $$!"'

.PHONY: help init-env up down logs ps migrate create-owner brief test test-unit \
	test-integration test-e2e lint fmt fmt-check typecheck audit check demo backup restore

help: ## Show this help
	@grep -E '^[a-z0-9-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-18s %s\n", $$1, $$2}'

init-env: ## Create .env with generated local secrets (never overwrites)
	$(UV) run youagent init-env

up: ## Build and start the stack, waiting until every service is healthy
	$(COMPOSE) up -d --build --wait

down: ## Stop the stack (data volumes are kept)
	$(COMPOSE) down

logs: ## Follow service logs
	$(COMPOSE) logs -f --tail=200

ps: ## Show service status
	$(COMPOSE) ps

migrate: ## Apply database migrations
	$(COMPOSE) run --rm migrate

create-owner: ## Create the owner account: make create-owner EMAIL=you@example.com
	@test -n "$(EMAIL)" || { echo "usage: make create-owner EMAIL=you@example.com" >&2; exit 2; }
	$(UV) run youagent create-owner --email "$(EMAIL)"

# The prompt is passed verbatim: `$(value ...)` stops make expanding "$5", and single quotes
# (with embedded quotes escaped) stop the shell expanding "$..." or backticks.
BRIEF_PROMPT = '$(subst ','\'',$(value PROMPT))'
brief: ## Create a brief and follow its runs: make brief PROMPT="Two science Shorts, $5 cap"
	@test -n $(BRIEF_PROMPT) || { echo 'usage: make brief PROMPT="Two science Shorts"' >&2; exit 2; }
	$(UV) run youagent brief $(BRIEF_PROMPT)

test: ## All Python tests with coverage (needs `make up`)
	$(UV) run pytest $(COV_ARGS)

test-unit: ## Unit tests (no infrastructure needed)
	$(UV) run pytest tests/unit

test-integration: ## Integration tests against Postgres, Redis and Garage (needs `make up`)
	$(UV) run pytest tests/integration

test-e2e: ## Browser end-to-end tests
	@echo "No end-to-end tests yet: Playwright tests arrive with the dashboard in M3a."

lint: ## Lint and check formatting
	$(UV) run ruff check .
	$(UV) run ruff format --check .

fmt: ## Format code and apply safe lint fixes
	$(UV) run ruff format .
	$(UV) run ruff check --fix .

fmt-check: ## Check formatting only
	$(UV) run ruff format --check .

typecheck: ## Static type checks (mypy --strict)
	$(UV) run mypy

audit: ## Dependency vulnerabilities, static security analysis and secret scan
	@reqs="$$(mktemp)"; trap 'rm -f "$$reqs"' EXIT; \
	$(UV) export --frozen --all-groups --no-emit-project --format requirements-txt >"$$reqs"; \
	$(WITH_TIMEOUT) 300 $(UV) run pip-audit --strict --disable-pip --require-hashes --timeout 30 -r "$$reqs"
	$(UV) run bandit -c pyproject.toml -r backend apps/api -q
	docker run --rm -v "$(CURDIR):/repo:ro" $(GITLEAKS_IMAGE) dir /repo \
		--config /repo/.gitleaks.toml --redact --no-banner
	docker run --rm -v "$(CURDIR):/repo:ro" $(GITLEAKS_IMAGE) git /repo \
		--config /repo/.gitleaks.toml --redact --no-banner

check: lint typecheck test audit ## Everything CI runs

DEMO_PROMPT = '$(subst ','\'',$(value PROMPT))'
demo: ## One mock-rendered Short end to end, saved to demo-output/ (optional PROMPT="...")
	$(UV) run youagent demo $(if $(PROMPT),$(DEMO_PROMPT),)

backup: ## Back up the main database to backups/
	infra/scripts/backup.sh

restore: ## Restore a dump into a check database: make restore FILE=backups/x.dump
	@test -n "$(FILE)" || { echo "usage: make restore FILE=backups/<file>.dump" >&2; exit 2; }
	infra/scripts/restore.sh "$(FILE)"
