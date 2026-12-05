"""Lambda release/rollback on an in-memory Lambda: the alias moves only after the smoke passes."""

import importlib.util
import io
import json
from pathlib import Path

import pytest
from tl_scoring_lambda.handler import lambda_handler

spec = importlib.util.spec_from_file_location(
    "release_lambda", Path(__file__).resolve().parents[2] / "scripts/release_lambda.py"
)
assert spec and spec.loader
rl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rl)


class FakeLambda:
    def __init__(self, broken: bool = False) -> None:
        self.versions = ["1"]
        self.alias = {"FunctionVersion": "1", "Description": ""}
        self.broken = broken

    def publish_version(self, FunctionName):
        self.versions.append(str(len(self.versions) + 1))
        return {"Version": self.versions[-1]}

    def invoke(self, FunctionName, Qualifier, Payload):
        out = {"index": 0} if self.broken else lambda_handler(json.loads(Payload))
        return {"Payload": io.BytesIO(json.dumps(out).encode())}

    def get_alias(self, FunctionName, Name):
        return dict(self.alias)

    def update_alias(self, FunctionName, Name, FunctionVersion, Description):
        self.alias = {"FunctionVersion": FunctionVersion, "Description": Description}


def test_release_moves_alias_to_new_version_and_rollback_restores_previous() -> None:
    c = FakeLambda()
    r = rl.release(c, "tl-scorer")
    assert (r["alias_before"], r["alias_after"], c.alias["FunctionVersion"]) == ("1", "2", "2")
    b = rl.rollback(c, "tl-scorer")
    assert (b["alias_before"], b["alias_after"], c.alias["FunctionVersion"]) == ("2", "1", "1")


def test_failed_smoke_leaves_alias_untouched() -> None:
    c = FakeLambda(broken=True)
    with pytest.raises(SystemExit):
        rl.release(c, "tl-scorer")
    assert c.alias["FunctionVersion"] == "1"


def test_rollback_without_a_recorded_previous_version_refuses() -> None:
    with pytest.raises(SystemExit):
        rl.rollback(FakeLambda(), "tl-scorer")
