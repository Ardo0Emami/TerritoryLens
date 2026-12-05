"""destroy-cloud guard: only an approved, fully tagged disposable environment may be torn down."""

import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "destroy_cloud", Path(__file__).resolve().parents[2] / "scripts/destroy_cloud.py"
)
assert spec and spec.loader
dc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dc)

OK = {"tl:disposable": "true", "tl:env": "dev1", "tl:owner": "me"}


def test_approved_and_fully_tagged_environment_passes() -> None:
    assert dc.guard([OK, OK], "dev1", "dev1") == 2


@pytest.mark.parametrize(
    "resources, approved",
    [
        ([OK], None),  # no approval
        ([OK], "other"),  # approval names another environment
        ([], "dev1"),  # nothing found: cannot prove it is disposable
        ([OK, {"tl:env": "dev1"}], "dev1"),  # one resource without the disposable tag
        ([OK, {**OK, "tl:disposable": "false"}], "dev1"),
        ([OK, {**OK, "tl:env": "prod"}], "dev1"),  # a resource of another environment
    ],
)
def test_refuses(resources: list[dict[str, str]], approved: str | None) -> None:
    with pytest.raises(SystemExit, match="REFUSED"):
        dc.guard(resources, "dev1", approved)
