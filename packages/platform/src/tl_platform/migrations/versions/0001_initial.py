# ruff: noqa: E501
"""Initial schema (doc 02): tables, immutability triggers, roles, grants, RLS."""

import os

from alembic import op
from sqlalchemy import text
from sqlalchemy.engine import make_url

revision = "0001"
down_revision = None

C = "created_at timestamptz NOT NULL DEFAULT now()"

TABLES = [
    f"tenants(id text PRIMARY KEY, name text NOT NULL, {C})",
    f"""brands(tenant_id text NOT NULL, brand_id text NOT NULL, name text NOT NULL, {C},
       PRIMARY KEY (tenant_id, brand_id), FOREIGN KEY (tenant_id) REFERENCES tenants(id))""",
    f"""territories(tenant_id text NOT NULL, territory_id text NOT NULL, brand_id text NOT NULL,
       name text NOT NULL, {C}, PRIMARY KEY (tenant_id, territory_id),
       FOREIGN KEY (tenant_id, brand_id) REFERENCES brands)""",
    f"""principals(principal_id uuid PRIMARY KEY, issuer text NOT NULL, subject text NOT NULL,
       kind text NOT NULL CHECK (kind IN ('user','service')), {C}, UNIQUE (issuer, subject))""",
    f"""memberships(tenant_id text NOT NULL, membership_id uuid NOT NULL,
       principal_id uuid NOT NULL REFERENCES principals, role text NOT NULL CHECK (role IN
       ('rep','operator','svc_import','svc_snapshot','svc_delivery')), brand_id text NOT NULL,
       revoked_at timestamptz NULL, {C}, PRIMARY KEY (tenant_id, membership_id),
       FOREIGN KEY (tenant_id, brand_id) REFERENCES brands,
       UNIQUE (tenant_id, principal_id, role, brand_id))""",
    "CREATE INDEX ON memberships (tenant_id, principal_id) WHERE revoked_at IS NULL",
    f"""territory_assignments(tenant_id text NOT NULL, membership_id uuid NOT NULL,
       territory_id text NOT NULL, {C}, PRIMARY KEY (tenant_id, membership_id, territory_id),
       FOREIGN KEY (tenant_id, membership_id) REFERENCES memberships,
       FOREIGN KEY (tenant_id, territory_id) REFERENCES territories)""",
    f"""providers(tenant_id text NOT NULL, provider_id bigint NOT NULL, display_name text,
       specialty text, {C}, PRIMARY KEY (tenant_id, provider_id),
       FOREIGN KEY (tenant_id) REFERENCES tenants(id))""",
    f"""provider_territories(tenant_id text NOT NULL, provider_id bigint NOT NULL,
       territory_id text NOT NULL, {C}, PRIMARY KEY (tenant_id, territory_id, provider_id),
       FOREIGN KEY (tenant_id, provider_id) REFERENCES providers,
       FOREIGN KEY (tenant_id, territory_id) REFERENCES territories)""",
    f"""plan_assignments(tenant_id text NOT NULL, brand_id text NOT NULL, provider_id bigint NOT NULL,
       territory_id text NOT NULL, valid_from timestamptz NOT NULL, valid_to timestamptz NULL, {C},
       PRIMARY KEY (tenant_id, brand_id, provider_id, territory_id, valid_from),
       FOREIGN KEY (tenant_id, brand_id) REFERENCES brands,
       FOREIGN KEY (tenant_id, provider_id) REFERENCES providers,
       FOREIGN KEY (tenant_id, territory_id) REFERENCES territories)""",
    f"""import_jobs(tenant_id text NOT NULL, job_id text NOT NULL,
       feed_id text NOT NULL CHECK (feed_id IN ('crm_events','warehouse_delivery')),
       state text NOT NULL CHECK (state IN ('queued','running','failed','complete')),
       cut bigint, attempts int NOT NULL DEFAULT 0, requested_by uuid, cursor_from text,
       cursor_to text, counts jsonb, error_class text, started_at timestamptz,
       finished_at timestamptz, heartbeat_at timestamptz, traceparent text NULL, {C},
       PRIMARY KEY (tenant_id, job_id), FOREIGN KEY (tenant_id) REFERENCES tenants(id))""",
    f"""event_revisions(tenant_id text NOT NULL, source_event_id text NOT NULL,
       source_revision int NOT NULL CHECK (source_revision >= 1), provider_id bigint NOT NULL,
       source_event_kind text NOT NULL, source_schema_version int NOT NULL,
       occurred_at timestamptz NULL, is_tombstone bool NOT NULL DEFAULT false,
       known_at timestamptz NOT NULL DEFAULT now(),
       known_seq bigint GENERATED ALWAYS AS IDENTITY,
       payload jsonb NOT NULL, payload_digest text NOT NULL, import_job_id text NULL, {C},
       PRIMARY KEY (tenant_id, source_event_id, source_revision),
       FOREIGN KEY (tenant_id, provider_id) REFERENCES providers,
       FOREIGN KEY (tenant_id, import_job_id) REFERENCES import_jobs,
       CHECK (is_tombstone OR occurred_at IS NOT NULL))""",
    "CREATE INDEX ON event_revisions (tenant_id, provider_id, known_at)",
    "CREATE INDEX ON event_revisions (tenant_id, known_seq)",
    f"""quarantined_records(tenant_id text NOT NULL, quarantine_id bigint GENERATED ALWAYS AS IDENTITY,
       import_job_id text, reason text NOT NULL, raw_payload jsonb, raw_digest text,
       source_event_id text NULL, source_revision int NULL, {C},
       PRIMARY KEY (tenant_id, quarantine_id),
       FOREIGN KEY (tenant_id, import_job_id) REFERENCES import_jobs)""",
    f"""feed_checkpoints(tenant_id text NOT NULL, brand_id text NOT NULL,
       feed_id text NOT NULL CHECK (feed_id IN ('crm_events','warehouse_delivery')),
       feed_checkpoint_id uuid NOT NULL, cursor text, cut bigint NULL,
       source_watermark timestamptz, last_validated_sync_at timestamptz,
       completeness text NOT NULL DEFAULT 'unknown'
         CHECK (completeness IN ('complete','incomplete','unknown')), {C},
       PRIMARY KEY (tenant_id, brand_id, feed_id), FOREIGN KEY (tenant_id, brand_id) REFERENCES brands)""",
    f"""provider_state(tenant_id text NOT NULL, brand_id text NOT NULL, provider_id bigint NOT NULL,
       state_version bigint NOT NULL, restrictions jsonb NOT NULL,
       latest_touch_event_id text NULL, latest_touch_revision int NULL,
       latest_touch_occurred_at timestamptz NULL, evidence_refs jsonb NOT NULL,
       updated_at timestamptz, feed_checkpoint_id uuid NULL, {C},
       PRIMARY KEY (tenant_id, brand_id, provider_id),
       FOREIGN KEY (tenant_id, brand_id) REFERENCES brands,
       FOREIGN KEY (tenant_id, provider_id) REFERENCES providers)""",
    f"""policy_versions(tenant_id text NOT NULL, brand_id text NOT NULL, policy_version text NOT NULL,
       rules jsonb NOT NULL, checksum text NOT NULL, published_by uuid, published_at timestamptz, {C},
       PRIMARY KEY (tenant_id, brand_id, policy_version),
       FOREIGN KEY (tenant_id, brand_id) REFERENCES brands)""",
    f"""policy_drafts(tenant_id text NOT NULL, brand_id text NOT NULL, draft_id uuid NOT NULL,
       draft_version int NOT NULL, base_policy_version text NOT NULL, rules jsonb NOT NULL,
       checksum text NOT NULL, author uuid, {C}, PRIMARY KEY (tenant_id, brand_id, draft_id),
       FOREIGN KEY (tenant_id, brand_id, base_policy_version) REFERENCES policy_versions)""",
    f"""policy_pointer(tenant_id text NOT NULL, brand_id text NOT NULL, policy_version text NOT NULL,
       pointer_version bigint NOT NULL, {C}, PRIMARY KEY (tenant_id, brand_id),
       FOREIGN KEY (tenant_id, brand_id, policy_version) REFERENCES policy_versions)""",
    f"""snapshots(tenant_id text NOT NULL, snapshot_id uuid NOT NULL, brand_id text NOT NULL,
       territory_id text NOT NULL, source_cut timestamptz, as_of timestamptz NOT NULL,
       status text NOT NULL DEFAULT 'staged' CHECK (status IN ('staged','published','failed')),
       manifest_digest text, feature_version text, decision_version text, policy_version text,
       model_version text, generation bigint NOT NULL, coverage jsonb, {C},
       PRIMARY KEY (tenant_id, snapshot_id),
       UNIQUE (tenant_id, brand_id, territory_id, generation),
       FOREIGN KEY (tenant_id, territory_id) REFERENCES territories,
       FOREIGN KEY (tenant_id, brand_id) REFERENCES brands)""",
    f"""snapshot_rows(tenant_id text NOT NULL, snapshot_id uuid NOT NULL, provider_id bigint NOT NULL,
       territory_id text NOT NULL, specialty text, score int CHECK (score BETWEEN 0 AND 100),
       status text NOT NULL CHECK (status IN
         ('eligible','blocked','needs_review','score_unavailable')),
       reasons jsonb NOT NULL DEFAULT '[]', rank int NULL, evidence jsonb, {C},
       PRIMARY KEY (tenant_id, snapshot_id, provider_id),
       UNIQUE (tenant_id, snapshot_id, rank),
       FOREIGN KEY (tenant_id, snapshot_id) REFERENCES snapshots,
       CHECK (rank IS NULL OR status = 'eligible'))""",
    f"""snapshot_pointer(tenant_id text NOT NULL, brand_id text NOT NULL, territory_id text NOT NULL,
       snapshot_id uuid NOT NULL, generation bigint NOT NULL, source_cut timestamptz,
       manifest_digest text, updated_at timestamptz, {C},
       PRIMARY KEY (tenant_id, brand_id, territory_id),
       FOREIGN KEY (tenant_id, snapshot_id) REFERENCES snapshots)""",
    f"""previews(tenant_id text NOT NULL, preview_id uuid NOT NULL, actor_id uuid NOT NULL,
       provider_id bigint NOT NULL, territory_id text NOT NULL, snapshot_id uuid NOT NULL,
       snapshot_row int, as_of timestamptz, eval_time timestamptz, known_cut timestamptz,
       status text, inputs jsonb, outcome jsonb, policy_version text, model_version text,
       feature_version text, decision_version text, provider_state_version bigint,
       feed_checkpoint_id uuid, freshness_expires_at timestamptz, rule_valid_until timestamptz NULL,
       expires_at timestamptz, consumed_by_key text NULL, consumed_at timestamptz NULL, {C},
       PRIMARY KEY (tenant_id, preview_id), FOREIGN KEY (tenant_id, snapshot_id) REFERENCES snapshots)""",
    f"""decisions(tenant_id text NOT NULL, decision_id uuid NOT NULL, actor_id uuid NOT NULL,
       idempotency_key text NOT NULL, payload_digest bytea,
       action text NOT NULL CHECK (action IN ('prioritize','defer')), provider_id bigint NOT NULL,
       territory_id text NOT NULL, snapshot_id uuid NOT NULL, snapshot_row int,
       preview_id uuid NULL, inputs jsonb, policy_version text, model_version text,
       feature_version text, decision_version text, state_version bigint, evidence_ids text[],
       recorded_at timestamptz NOT NULL DEFAULT now(), {C},
       PRIMARY KEY (tenant_id, decision_id), UNIQUE (tenant_id, actor_id, idempotency_key),
       FOREIGN KEY (tenant_id, snapshot_id) REFERENCES snapshots,
       FOREIGN KEY (tenant_id, preview_id) REFERENCES previews)""",
    f"""audit_log(tenant_id text NOT NULL, audit_id bigint GENERATED ALWAYS AS IDENTITY,
       actor uuid, action text NOT NULL, subject_type text, subject_id text, details jsonb, {C},
       PRIMARY KEY (tenant_id, audit_id))""",
    f"""outbox(tenant_id text NOT NULL, outbox_id uuid NOT NULL,
       operation_type text NOT NULL CHECK (operation_type IN ('crm_note','warehouse_upsert')),
       seq bigint GENERATED ALWAYS AS IDENTITY, event_key text NOT NULL,
       state text NOT NULL DEFAULT 'pending'
         CHECK (state IN ('pending','synced','deferred','failed','unknown')),
       attempts int NOT NULL DEFAULT 0, next_attempt_at timestamptz NOT NULL DEFAULT now(),
       leased_until timestamptz, lease_token uuid NULL, decision_id uuid NULL, job_id text NULL,
       remote_receipt jsonb NULL, error_class text NULL, last_error text NULL,
       traceparent text NULL, updated_at timestamptz NOT NULL DEFAULT now(), {C},
       PRIMARY KEY (tenant_id, outbox_id), UNIQUE (tenant_id, operation_type, event_key),
       FOREIGN KEY (tenant_id, decision_id) REFERENCES decisions)""",
    "CREATE INDEX ON outbox (state, next_attempt_at) WHERE state = 'pending'",
    f"""delivery_attempts(tenant_id text NOT NULL, outbox_id uuid NOT NULL, attempt_no int NOT NULL,
       lease_token uuid, started_at timestamptz, finished_at timestamptz, outcome text,
       error_class text, {C}, PRIMARY KEY (tenant_id, outbox_id, attempt_no),
       FOREIGN KEY (tenant_id, outbox_id) REFERENCES outbox)""",
    f"""simulations(tenant_id text NOT NULL, simulation_id uuid NOT NULL, brand_id text NOT NULL,
       baseline_policy_version text, baseline_checksum text, draft_id uuid, draft_version int,
       draft_rules jsonb, candidate_checksum text, snapshot_id uuid, manifest_digest text,
       feature_version text, decision_version text, model_version text, as_of timestamptz,
       known_cut timestamptz, eval_time timestamptz, population jsonb, feed_checkpoint_id uuid,
       submitted_by uuid, state text NOT NULL DEFAULT 'queued'
         CHECK (state IN ('queued','running','failed','complete')),
       attempts int NOT NULL DEFAULT 0, lease_token uuid NULL, error_class text,
       traceparent text NULL, {C}, PRIMARY KEY (tenant_id, simulation_id),
       FOREIGN KEY (tenant_id, brand_id) REFERENCES brands)""",
    f"""simulation_results(tenant_id text NOT NULL, simulation_id uuid NOT NULL, payload jsonb NOT NULL,
       result_digest text NOT NULL, {C}, PRIMARY KEY (tenant_id, simulation_id),
       FOREIGN KEY (tenant_id, simulation_id) REFERENCES simulations)""",
    f"""feature_flags(tenant_id text NOT NULL,
       flag text NOT NULL CHECK (flag IN ('preview_cache','challenger','briefing')),
       value text NOT NULL DEFAULT 'off', model_version text NULL, model_digest text NULL,
       updated_by uuid, updated_at timestamptz, evidence_ref text NULL, {C},
       PRIMARY KEY (tenant_id, flag), FOREIGN KEY (tenant_id) REFERENCES tenants(id))""",
]

FUNCTIONS = """
CREATE FUNCTION tl_forbid_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION '% is immutable (% rejected)', TG_TABLE_NAME, TG_OP USING ERRCODE = '23000'; END $$;

CREATE FUNCTION tl_snapshot_status() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' OR (to_jsonb(NEW) - 'status') <> (to_jsonb(OLD) - 'status') THEN
    RAISE EXCEPTION 'snapshots are immutable except status' USING ERRCODE = '23000';
  END IF;
  IF NOT (OLD.status = 'staged' AND NEW.status IN ('published', 'failed')) THEN
    RAISE EXCEPTION 'illegal snapshot status transition % -> %', OLD.status, NEW.status
      USING ERRCODE = '23000';
  END IF;
  RETURN NEW;
END $$;

CREATE FUNCTION tl_preview_consume() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE'
     OR (to_jsonb(NEW) - 'consumed_by_key' - 'consumed_at')
        <> (to_jsonb(OLD) - 'consumed_by_key' - 'consumed_at')
     OR OLD.consumed_by_key IS NOT NULL OR NEW.consumed_by_key IS NULL THEN
    RAISE EXCEPTION 'previews are immutable except a set-once consume' USING ERRCODE = '23000';
  END IF;
  RETURN NEW;
END $$;

CREATE FUNCTION tl_state_cas() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.state_version <> OLD.state_version + 1 THEN
    RAISE EXCEPTION 'state_version must increase by exactly 1' USING ERRCODE = '23000';
  END IF;
  RETURN NEW;
END $$;

CREATE FUNCTION tl_generation_advance() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.generation <= OLD.generation THEN
    RAISE EXCEPTION 'generation may only advance' USING ERRCODE = '23000';
  END IF;
  RETURN NEW;
END $$;
"""

IMMUTABLE = [
    "event_revisions",
    "quarantined_records",
    "policy_versions",
    "snapshot_rows",
    "decisions",
    "audit_log",
    "delivery_attempts",
    "simulation_results",
]
TRIGGERS = [
    f"{t}_immutable BEFORE UPDATE OR DELETE ON {t} FOR EACH ROW EXECUTE FUNCTION tl_forbid_mutation()"
    for t in IMMUTABLE
] + [
    "snapshots_status BEFORE UPDATE OR DELETE ON snapshots FOR EACH ROW "
    "EXECUTE FUNCTION tl_snapshot_status()",
    "previews_consume BEFORE UPDATE OR DELETE ON previews FOR EACH ROW "
    "EXECUTE FUNCTION tl_preview_consume()",
    "provider_state_cas BEFORE UPDATE ON provider_state FOR EACH ROW EXECUTE FUNCTION tl_state_cas()",
    "snapshot_pointer_gen BEFORE UPDATE ON snapshot_pointer FOR EACH ROW "
    "EXECUTE FUNCTION tl_generation_advance()",
]
# table -> (tl_app privileges, tl_worker privileges); no DELETE anywhere, so deletes are denied.
S, SI, SIU = "SELECT", "SELECT, INSERT", "SELECT, INSERT, UPDATE"
GRANTS = {
    "tenants": (S, S),
    "principals": (SI, S),
    "brands": (SI, S),
    "territories": (SI, S),
    "territory_assignments": (SI, S),
    "providers": (SIU, S),
    "provider_territories": (SI, S),
    "memberships": (SIU, S),
    "plan_assignments": (SIU, S),
    "import_jobs": (SI, SIU),
    "event_revisions": (S, SI),
    "quarantined_records": (S, SI),
    "feed_checkpoints": (S, SIU),
    "provider_state": (S, SIU),
    "policy_versions": (SI, S),
    "policy_drafts": (SIU, S),
    "policy_pointer": (SIU, S),
    "snapshots": (f"{SI}, UPDATE (status)", f"{SI}, UPDATE (status)"),
    "snapshot_rows": (S, SI),
    "snapshot_pointer": (SIU, SIU),
    "previews": (f"{SI}, UPDATE (consumed_by_key, consumed_at)", S),
    "decisions": (SI, SI),
    "audit_log": (SI, SI),
    "outbox": (SI, SIU),
    "delivery_attempts": (S, SI),
    "simulations": (SI, f"{S}, UPDATE (state, attempts, lease_token, error_class)"),
    "simulation_results": (S, SI),
    "feature_flags": (SIU, S),
}
NO_RLS = {"principals"}  # global table (doc 02 2.1)


def upgrade() -> None:
    conn = op.get_bind()
    conn.execute(text("SET LOCAL lock_timeout = '10s'"))
    for t in TABLES:
        conn.execute(text(t if t.startswith("CREATE") else f"CREATE TABLE {t}"))
    for fn in FUNCTIONS.strip().split("\n\n"):  # one statement per execute
        conn.execute(text(fn))
    for t in TRIGGERS:
        conn.execute(text(f"CREATE TRIGGER {t}"))

    # Roles are cluster-wide: create once, (re)set passwords from the env URLs on every database.
    for role, var in (("tl_app", "DATABASE_URL"), ("tl_worker", "WORKER_DATABASE_URL")):
        pw = make_url(os.environ[var]).password
        conn.execute(text("SELECT set_config('tl.pw', :p, true)"), {"p": pw})
        conn.execute(
            text(f"""DO $$ BEGIN
          IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}') THEN
            CREATE ROLE {role} LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
          END IF;
          EXECUTE format('ALTER ROLE {role} PASSWORD %L', current_setting('tl.pw'));
          EXECUTE format('GRANT CONNECT ON DATABASE %I TO {role}', current_database());
        END $$""")
        )
    conn.execute(text("GRANT USAGE ON SCHEMA public TO tl_app, tl_worker"))

    for t, (app, worker) in GRANTS.items():
        conn.execute(text(f"REVOKE ALL ON {t} FROM PUBLIC"))
        conn.execute(text(f"GRANT {app} ON {t} TO tl_app"))
        conn.execute(text(f"GRANT {worker} ON {t} TO tl_worker"))
        if t in NO_RLS:
            continue
        col = "id" if t == "tenants" else "tenant_id"
        cond = f"{col} = NULLIF(current_setting('app.tenant_id', true), '')"
        conn.execute(text(f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY"))
        conn.execute(text(f"ALTER TABLE {t} FORCE ROW LEVEL SECURITY"))
        conn.execute(
            text(
                f"CREATE POLICY tenant_isolation ON {t} TO tl_app, tl_worker "
                f"USING ({cond}) WITH CHECK ({cond})"
            )
        )
    # local WarehousePort target (doc 07 section 5): worker-only, tenant-fenced
    conn.execute(text("CREATE SCHEMA warehouse"))
    conn.execute(
        text(
            "CREATE TABLE warehouse.events (tenant_id text NOT NULL, event_id text NOT NULL, "
            "revision int NOT NULL, payload jsonb NOT NULL, "
            "created_at timestamptz NOT NULL DEFAULT now(), "
            "PRIMARY KEY (tenant_id, event_id, revision))"
        )
    )
    conn.execute(text("GRANT USAGE ON SCHEMA warehouse TO tl_worker"))
    conn.execute(text("GRANT SELECT, INSERT, UPDATE ON warehouse.events TO tl_worker"))
    wcond = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')"
    conn.execute(text("ALTER TABLE warehouse.events ENABLE ROW LEVEL SECURITY"))
    conn.execute(text("ALTER TABLE warehouse.events FORCE ROW LEVEL SECURITY"))
    conn.execute(
        text(
            "CREATE POLICY tenant_isolation ON warehouse.events TO tl_worker "
            f"USING ({wcond}) WITH CHECK ({wcond})"
        )
    )
    # cross-tenant discovery for workers: tenants only (doc 02 section 5)
    conn.execute(
        text("CREATE POLICY worker_discovery ON tenants FOR SELECT TO tl_worker USING (true)")
    )
