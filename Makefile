# Runs inside the toolbox (scripts/tl.ps1 | scripts/tl.sh).
.PHONY: openapi migrate lint typecheck verify-unit verify-int verify-e2e verify demo

migrate:
	uv run alembic -c packages/platform/alembic.ini upgrade head

openapi:
	uv run python -m tl_api.export_openapi

lint:
	uv run ruff format --check .
	uv run ruff check .

typecheck:
	uv run mypy

verify-unit:
	uv run pytest -m "not integration"

verify-int:
	uv run pytest -m integration

verify-e2e:
	@echo "no e2e tests yet (added in B5)"

verify: lint typecheck verify-unit verify-int verify-e2e

demo:
	@echo "demo: added in B5"
