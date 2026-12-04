"""Settings from env and .env. Invalid combinations fail at construction (doc 11 §2)."""

from typing import Annotated, Literal, Self

from pydantic import SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: Literal["demo", "test", "production"] = "demo"

    auth_mode: Literal["demo", "oidc"] = "demo"
    demo_auth: str | None = None
    demo_controls: bool = False  # demo clock, reset, X-Eval-Time, crm faults
    oidc_issuers: Annotated[list[str], NoDecode] = []
    oidc_audience: str | None = None

    scorer_mode: Literal["local", "lambda"] = "local"
    scorer_lambda_alias_arn: str | None = None
    scorer_timeout_ms: int = 2000
    scorer_fault: str | None = None

    queue_mode: Literal["memory", "sqs"] = "memory"
    queue_url: str | None = None
    dlq_url: str | None = None
    aws_endpoint_url: str | None = None
    aws_region: str | None = None

    object_store_mode: Literal["fs", "s3"] = "fs"
    object_store_root: str = "/tmp/tl-object-store"
    artifact_bucket: str | None = None

    warehouse_mode: Literal["postgres", "snowflake"] = "postgres"
    snowflake_account: str | None = None
    snowflake_user: str | None = None
    snowflake_password: SecretStr | None = None
    snowflake_database: str | None = None
    snowflake_warehouse: str | None = None
    snowflake_stage: str | None = (
        None  # external stage on the artifact bucket (storage integration)
    )
    snowflake_storage_integration: str | None = None

    crm_base_url: str = "http://crm_mock:8081"
    crm_client_secret: SecretStr | None = None  # OAuth client credentials (id = tenant)
    crm_auth_secret_ref: str | None = None  # path of a file holding the bearer token
    crm_note_idempotent: bool = True  # false: the CRM ignores external_ref (doc 07 section 7)
    demo_clock_file: str | None = None  # demo/test only: shares the demo clock with the dispatcher

    briefing_provider: Literal["none", "anthropic"] = "none"
    briefing_model: str = "claude-haiku-5-5"
    tl_briefing_api_key: SecretStr | None = None

    preview_ttl_seconds: int = 120
    cursor_ttl_seconds: int = 900
    sim_max_population: int = 20000
    sim_top_k: int = 20

    postgres_password: SecretStr | None = None
    database_url: str | None = None
    worker_database_url: str | None = None
    migration_database_url: str | None = None
    cursor_hmac_keys: SecretStr | None = None

    @field_validator("oidc_issuers", mode="before")
    @classmethod
    def _split(cls, v: object) -> object:
        return [s.strip() for s in v.split(",") if s.strip()] if isinstance(v, str) else v

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.app_env == "production":
            on = [
                n
                for n, v in (
                    ("AUTH_MODE=demo", self.auth_mode == "demo"),
                    ("DEMO_AUTH", bool(self.demo_auth)),
                    ("DEMO_CONTROLS", self.demo_controls),
                    ("SCORER_FAULT", bool(self.scorer_fault)),
                    ("DEMO_CLOCK_FILE", bool(self.demo_clock_file)),
                )
                if v
            ]
            if on:
                raise ValueError(f"refusing APP_ENV=production with demo/fault controls: {on}")
        elif self.auth_mode == "demo" and self.demo_auth != "enabled":
            raise ValueError("AUTH_MODE=demo requires DEMO_AUTH=enabled")
        need = {
            "oidc": (
                self.auth_mode == "oidc",
                self.oidc_issuers and self.oidc_audience,
                "OIDC_ISSUERS+OIDC_AUDIENCE",
            ),
            "lambda": (
                self.scorer_mode == "lambda",
                self.scorer_lambda_alias_arn,
                "SCORER_LAMBDA_ALIAS_ARN",
            ),
            "sqs": (self.queue_mode == "sqs", self.queue_url, "QUEUE_URL"),
            "s3": (self.object_store_mode == "s3", self.artifact_bucket, "ARTIFACT_BUCKET"),
            "snowflake": (
                self.warehouse_mode == "snowflake",
                self.snowflake_account and self.snowflake_user,
                "SNOWFLAKE_ACCOUNT+SNOWFLAKE_USER",
            ),
        }
        for mode_on, present, names in need.values():
            if mode_on and not present:
                raise ValueError(f"{names} required by the selected mode")
        return self
