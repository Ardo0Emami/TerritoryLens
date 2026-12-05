# ruff: noqa: E501 - long step descriptions and CLI lines
"""Tag-guarded teardown of a disposable environment (doc 11 section 5).
  TL_DESTROY_APPROVED=<env_name> python scripts/destroy_cloud.py <env_name>
Refuses unless the environment's tagged resources exist, ALL carry tl:disposable=true and
tl:env=<env_name>, and the approval variable names the same environment. Live use needs AWS
credentials and is UNRUN here; `guard` is unit-tested offline (tests/release/test_destroy_guard.py)."""

import os
import subprocess
import sys
from collections.abc import Iterable, Mapping


class Refused(SystemExit):
    def __init__(self, why: str) -> None:
        super().__init__(f"REFUSED: {why}")


def guard(resources: Iterable[Mapping[str, str]], env_name: str, approved: str | None) -> int:
    """resources: one tag dict per resource found for the environment. Returns the count."""
    rs = list(resources)
    if approved != env_name:
        raise Refused(f"TL_DESTROY_APPROVED must equal {env_name!r}")
    if not rs:
        raise Refused(
            f"no resources tagged tl:env={env_name}: nothing to verify, nothing to destroy"
        )
    bad = [t for t in rs if t.get("tl:disposable") != "true" or t.get("tl:env") != env_name]
    if bad:
        raise Refused(f"{len(bad)} resource(s) lack tl:disposable=true / tl:env={env_name}")
    return len(rs)


def tagged_resources(env_name: str) -> list[dict[str, str]]:
    import boto3

    pages = boto3.client("resourcegroupstaggingapi").get_paginator("get_resources")
    return [
        {t["Key"]: t["Value"] for t in r["Tags"]}
        for p in pages.paginate(TagFilters=[{"Key": "tl:env", "Values": [env_name]}])
        for r in p["ResourceTagMappingList"]
    ]


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        raise SystemExit("usage: destroy_cloud.py <env_name>")
    env = argv[0]
    tags = tagged_resources(env)
    n = guard(tags, env, os.environ.get("TL_DESTROY_APPROVED"))
    print(f"guard passed: {n} tagged resources, destroying {env}")
    owner, expiry = tags[0].get("tl:owner", "unknown"), tags[0].get("tl:expiry", "2099-01-01")
    cmd = [
        "docker", "run", "--rm", "-v", f"{os.getcwd()}:/work", "-w", "/work/infra/terraform/envs/disposable",
        "-e", "AWS_ACCESS_KEY_ID", "-e", "AWS_SECRET_ACCESS_KEY", "-e", "AWS_SESSION_TOKEN", "-e", "AWS_REGION",
        "hashicorp/terraform:1.9.8", "destroy", "-auto-approve", "-input=false",
        f"-var=env_name={env}", f"-var=owner={owner}", f"-var=expiry={expiry}",
        "-var=eks_public_access_cidrs=[]",
    ]  # fmt: skip
    return subprocess.call(
        cmd
    )  # shortcut: residual sweep and cleanup receipt (doc 11 section 5) not built


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
