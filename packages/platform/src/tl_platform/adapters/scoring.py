"""Both adapters speak ScoreRequest/ScoreResponse (schema_version 1):
request  {"schema_version":1,"features":{"interest_bp","follow_up_due_bp","coverage_gap_bp": int}}
response {"schema_version":1,"model_version":"baseline-1","index":int,"raw_micro":int,
          "contributions":[{"feature","weight_bp","value_bp","micro"}...]}
The Lambda handler reuses handle_score."""

import json
from collections.abc import Mapping
from typing import Any

from tl_decision.errors import InvalidFeatureError
from tl_decision.scoring import score_baseline
from tl_decision.types import FeatureVector

from tl_platform.ports import ScorerTimeout, ScorerUnavailable


def handle_score(request: Mapping[str, Any]) -> dict[str, Any]:
    v = request.get("schema_version")
    if type(v) is not int or v != 1:  # bool is an int: True must not pass as 1
        raise ValueError("unsupported schema_version")
    f = request["features"]
    b = score_baseline(FeatureVector(f["interest_bp"], f["follow_up_due_bp"], f["coverage_gap_bp"]))
    return {
        "schema_version": 1,
        "model_version": "baseline-1",
        "index": b.index,
        "raw_micro": b.raw_micro,
        "contributions": [
            {
                "feature": c.feature,
                "weight_bp": c.weight_bp,
                "value_bp": c.value_bp,
                "micro": c.micro,
            }
            for c in b.contributions
        ],
    }


class InProcessScoringAdapter:
    def score(self, request: Mapping[str, Any]) -> dict[str, Any]:
        try:
            return handle_score(request)
        except (KeyError, ValueError, InvalidFeatureError) as e:
            raise ScorerUnavailable(str(e)) from e


class LambdaScoringAdapter:
    def __init__(
        self, alias_arn: str, timeout_ms: int, region: str | None = None, client: Any = None
    ) -> None:
        self._arn, self._timeout, self._region, self._client = (
            alias_arn,
            timeout_ms / 1000,
            region,
            client,
        )

    def _lambda(self) -> Any:
        if self._client is None:  # lazy: no network, not even client setup, at construction
            import boto3
            from botocore.config import Config

            self._client = boto3.client(
                "lambda",
                region_name=self._region,
                config=Config(
                    connect_timeout=self._timeout,
                    read_timeout=self._timeout,
                    retries={"max_attempts": 0},
                ),
            )
        return self._client

    def score(self, request: Mapping[str, Any]) -> dict[str, Any]:
        from botocore.exceptions import (
            BotoCoreError,
            ClientError,
            ConnectTimeoutError,
            ReadTimeoutError,
        )

        try:
            r = self._lambda().invoke(FunctionName=self._arn, Payload=json.dumps(request).encode())
            if r.get("FunctionError"):
                raise ScorerUnavailable(r["FunctionError"])
            out: dict[str, Any] = json.loads(r["Payload"].read())
            return out
        except (ReadTimeoutError, ConnectTimeoutError) as e:
            raise ScorerTimeout(str(e)) from e
        except (BotoCoreError, ClientError, ValueError) as e:
            raise ScorerUnavailable(str(e)) from e
