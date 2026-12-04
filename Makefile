# Runs inside the toolbox (scripts/tl.ps1 | scripts/tl.sh).
.PHONY: lint typecheck verify-unit verify-int verify-e2e verify demo

lint:
	uv run ruff format --check .
	uv run ruff check .

typecheck:
	uv run mypy

verify-unit:
	uv run pytest -m "not integration and not adapters"

# no integration tests yet: pytest exit 5 (nothing collected) is success
verify-int:
	uv run pytest -m integration || [ $$? -eq 5 ]

verify-e2e:
	@echo "no e2e tests yet (added in B5)"

verify: lint typecheck verify-unit verify-int verify-e2e

demo:
	@echo "demo: added in B5"
