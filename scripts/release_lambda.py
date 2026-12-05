"""Scorer Lambda release and rollback (doc 11 section 6). Needs AWS credentials; UNRUN without them.
  python scripts/release_lambda.py release  FUNCTION [--alias live] [--zip dist/scoring_lambda.zip]
  python scripts/release_lambda.py rollback FUNCTION [--alias live]
Release: (optional code update) -> publish version N+1 -> invoke version N+1 with the golden
request -> only then move the alias. The alias Description records `previous=<N>`, which is all
rollback needs (seconds, no API redeploy). A receipt goes to evidence/release/<id>/lambda.json."""

import argparse
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

GOLDEN = {
    "schema_version": 1,
    "features": {"interest_bp": 8000, "follow_up_due_bp": 5000, "coverage_gap_bp": 10000},
}  # provider 1042, doc 00: score 73


def _smoke(client: Any, function: str, version: str) -> None:
    r = client.invoke(FunctionName=function, Qualifier=version, Payload=json.dumps(GOLDEN).encode())
    out = json.loads(r["Payload"].read())
    if r.get("FunctionError") or out.get("index") != 73:
        raise SystemExit(f"smoke failed on version {version}, alias not moved: {out}")


def _move(client: Any, function: str, alias: str, to: str) -> dict[str, str]:
    cur = client.get_alias(FunctionName=function, Name=alias)["FunctionVersion"]
    client.update_alias(
        FunctionName=function, Name=alias, FunctionVersion=to, Description=f"previous={cur}"
    )
    return {"alias_before": cur, "alias_after": to}


def release(client: Any, function: str, alias: str = "live", zip_path: Path | None = None) -> dict:
    if zip_path:
        client.update_function_code(FunctionName=function, ZipFile=zip_path.read_bytes())
        client.get_waiter("function_updated_v2").wait(FunctionName=function)
    new = client.publish_version(FunctionName=function)["Version"]
    _smoke(client, function, new)
    return {"action": "release", "function": function, "alias": alias, "smoke": "pass"} | _move(
        client, function, alias, new
    )


def rollback(client: Any, function: str, alias: str = "live") -> dict:
    desc = client.get_alias(FunctionName=function, Name=alias).get("Description", "")
    m = re.fullmatch(r"previous=(\d+)", desc)
    if not m:
        raise SystemExit(f"alias {alias} has no recorded previous version ({desc!r})")
    return {"action": "rollback", "function": function, "alias": alias} | _move(
        client, function, alias, m.group(1)
    )


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["release", "rollback"])
    ap.add_argument("function")
    ap.add_argument("--alias", default="live")
    ap.add_argument("--zip", type=Path)
    a = ap.parse_args(argv)
    import boto3  # lazy: the unit test uses a fake client

    c = boto3.client("lambda")
    r = (
        release(c, a.function, a.alias, a.zip)
        if a.cmd == "release"
        else rollback(c, a.function, a.alias)
    )
    r["at"] = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    d = Path("evidence/release") / r["at"].replace(":", "")
    d.mkdir(parents=True, exist_ok=True)
    (d / "lambda.json").write_text(json.dumps(r, indent=2, sort_keys=True) + "\n")
    print(json.dumps(r, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
