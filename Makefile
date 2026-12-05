# Runs inside the toolbox (scripts/tl.ps1 | scripts/tl.sh).
.PHONY: smoke-k8s smoke-k8s-down release-k8s iac-validate build-lambda smoke-cloud destroy-cloud openapi migrate lint typecheck verify-unit verify-int verify-pipeline verify-e2e ac05-perf verify demo demo-stop demo-reset demo-replay web-gen web-check smoke-import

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

# analytics pipeline: manifest, two engines, parity, publication, Snowflake export contract
verify-pipeline:
	uv run pytest tests/pipelines

web-gen:
	cd web && pnpm install --frozen-lockfile && pnpm gen:api

# tsc + unit tests + generated-client drift check
web-check:
	cd web && pnpm install --frozen-lockfile && pnpm typecheck && pnpm test && pnpm gen:api && git diff --exit-code -- src/api/schema.d.ts

# Needs sibling compose services, so it works on a host with make/docker, not inside the toolbox
# (scripts/tl.* run it on the host instead).
verify-e2e:
	sh scripts/e2e.sh

# AC-05: 10,000 providers, writes evidence/ac05/ac05-perf.json (resets demo data)
ac05-perf:
	sh scripts/e2e.sh perf

verify: lint typecheck verify-unit verify-int web-check verify-e2e

# Host-side: LocalStack + crm_mock + a real worker process; throwaway database
smoke-import:
	sh scripts/smoke_import.sh

# Host-side (drive compose); same scripts as scripts/tl.*
demo demo-stop demo-reset demo-replay:
	sh scripts/demo.sh $@

# kind cluster tl-kind (host-side, drives docker): create/reuse, images, kind overlay, Jobs, rank 3
smoke-k8s:
	sh scripts/k8s_smoke_host.sh up
smoke-k8s-down:
	sh scripts/k8s_smoke_host.sh down
# api v1 -> v2 -> kubectl rollout undo (run after smoke-k8s); evidence in evidence/release/
release-k8s:
	sh scripts/k8s_smoke_host.sh release

build-lambda:
	uv run python scripts/build_lambda.py

# terraform fmt -check + validate (init -backend=false) in the pinned hashicorp/terraform image
iac-validate:
	sh scripts/iac_validate.sh

# Cloud: explicit opt-in only. smoke-cloud prints UNRUN steps unless TL_CLOUD_OK=1.
smoke-cloud:
	uv run python scripts/smoke_cloud.py
destroy-cloud:
	uv run python scripts/destroy_cloud.py $(ENV)
