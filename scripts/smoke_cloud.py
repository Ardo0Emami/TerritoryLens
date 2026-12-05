# ruff: noqa: E501 - long step descriptions and CLI lines
"""make smoke-cloud: explicit opt-in. Without TL_CLOUD_OK=1 it prints the UNRUN steps and exits 3
(UNRUN is not a failure). With the opt-in it runs only the steps marked auto; the rest stay UNRUN.
Nothing here is run in CI or by `make verify`; there is no AWS account yet."""

import os
import subprocess
import sys

STEPS = [
    ("build the scorer zip", "make build-lambda", True),
    ("terraform plan, envs/disposable (-var env_name owner expiry eks_public_access_cidrs)", None, False),
    ("terraform apply, envs/disposable (tags tl:disposable=true, tl:owner, tl:expiry)", None, False),
    ("push tl-api and tl-worker to ECR; pin digests in infra/k8s/overlays/aws", None, False),
    ("kubectl apply -k infra/k8s/overlays/aws; run the migrate, snapshot and audit Jobs", None, False),
    ("python scripts/release_lambda.py release <scorer function> (smoke by version, then alias live)", None, False),
    ("Snowflake unload to S3 through the storage integration; both engines parse the S3 artifacts", None, False),
    ("Lambda cold/warm latency cohorts; CRM retry check", None, False),
    ("TL_DESTROY_APPROVED=<env> python scripts/destroy_cloud.py <env>; verify residuals", None, False),
]  # fmt: skip


def main() -> int:
    if os.environ.get("TL_CLOUD_OK") != "1":
        print(
            "UNRUN: TL_CLOUD_OK=1 not set; needs an AWS account, credentials and a Snowflake account."
        )
    else:
        for name, cmd, auto in STEPS:
            if auto and cmd and subprocess.call(cmd.split()) != 0:
                print(f"FAIL: {name}")
                return 1
    for i, (name, _, auto) in enumerate(STEPS, 1):
        ran = auto and os.environ.get("TL_CLOUD_OK") == "1"
        print(f"{i}. {'RAN  ' if ran else 'UNRUN'} {name}")
    return 3


if __name__ == "__main__":
    sys.exit(main())
