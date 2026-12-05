import json
from pathlib import Path

import pytest
from tl_api.export_openapi import DEFAULT, build

pytestmark = pytest.mark.ac("AC-04")


def test_committed_openapi_matches_the_app():
    assert Path(DEFAULT).read_text(encoding="utf-8") == build(), "run: make openapi"


def test_every_v1_route_is_documented_with_the_error_envelope():
    spec = json.loads(build())
    documented = {
        ("get", "/v1/me"),
        ("get", "/v1/territories/{territory_id}/recommendations"),
        ("get", "/v1/providers/{provider_id}/recommendation-detail"),
        ("post", "/v1/providers/{provider_id}/decision-preview"),
        ("post", "/v1/decisions"),
        ("get", "/v1/decisions/{decision_id}"),
        ("post", "/v1/outbox/{outbox_id}/retry"),
        ("get", "/v1/policies"),
        ("post", "/v1/policies/{id}/drafts"),
        ("put", "/v1/policies/{id}/drafts/{draft_id}"),
        ("post", "/v1/policies/{id}/simulation"),
        ("get", "/v1/simulations/{result_id}"),
        ("post", "/v1/policies/{id}/publish"),
    }
    served = {(m, p) for p, ops in spec["paths"].items() if p.startswith("/v1") for m in ops}
    assert served == documented
    for m, p in served:
        op = spec["paths"][p][m]
        assert op["operationId"] and {"401", "404"} <= set(op["responses"])
        assert op["responses"]["404"]["content"]["application/json"]["schema"]["$ref"].endswith(
            "/ErrorEnvelope"
        )
    assert not any(p.startswith("/_demo") for p in spec["paths"])
