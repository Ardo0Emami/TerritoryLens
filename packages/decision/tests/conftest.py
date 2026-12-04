"""Test helpers. Fixture loading lives here because it needs PyYAML (dev-only)."""

from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from tl_decision.evaluate import evaluate
from tl_decision.policy import PolicyRules, validate_rules
from tl_decision.types import (
    Completeness,
    Evaluation,
    EvaluationInput,
    EventRevision,
    FeedState,
    PlanAssignment,
    ProviderFacts,
    Restriction,
)

GOLDEN = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "golden.yaml"
ts = datetime.fromisoformat
V4 = PolicyRules(48, 1440)
MON = ts("2026-01-05T12:00:00Z")
PLAN = PlanAssignment("PLAN-7", 4, ts("2025-10-01T00:00:00Z"), None)


def ev(
    event_id: str,
    kind: str,
    occurred_at: str | None,
    *,
    known_at: str | None = None,
    revision: int = 1,
    tombstone: bool = False,
    plan_ref: str | None = None,
    provider: int = 1,
) -> EventRevision:
    occ = ts(occurred_at) if occurred_at else None
    known = ts(known_at) if known_at else (occ + timedelta(minutes=5) if occ else MON)
    return EventRevision(event_id, revision, provider, kind, 1, occ, known, tombstone, plan_ref)


def make_input(
    *,
    revisions: tuple[EventRevision, ...] = (),
    restrictions: tuple[Restriction, ...] = (),
    plan: PlanAssignment | None = PLAN,
    completeness: Completeness = Completeness.complete,
    sync_age: timedelta | None = timedelta(minutes=30),
    eval_time: datetime = MON,
    known_cut: datetime | None = None,
    as_of: datetime = MON,
    policy: PolicyRules = V4,
) -> EvaluationInput:
    feed = FeedState(completeness, None if sync_age is None else eval_time - sync_age)
    facts = ProviderFacts(1, revisions, restrictions, plan, feed)
    return EvaluationInput("t", "b", facts, eval_time, known_cut or eval_time, as_of, policy)


class Golden:
    def __init__(self) -> None:
        self.doc: dict[str, Any] = yaml.safe_load(GOLDEN.read_text(encoding="utf-8"))
        self.as_of = ts(self.doc["snapshot"]["as_of"])

    def policy(self, name: str) -> PolicyRules:
        return validate_rules(self.doc["policies"][name]["rules"])

    def evaluate(
        self,
        tenant: str,
        provider: int,
        *,
        cut: datetime | None = None,
        policy: str = "v4",
        as_of: datetime | None = None,
    ) -> Evaluation:
        cut = cut or self.as_of
        t = self.doc["tenants"][tenant]
        revs = tuple(
            EventRevision(
                e["id"],
                e.get("rev", 1),
                provider,
                e["kind"],
                1,
                ts(e["occurred_at"]),
                ts(e["known_at"])
                if "known_at" in e
                else ts(e["occurred_at"]) + timedelta(minutes=5),
                e.get("tombstone", False),
                e.get("plan_ref"),
            )
            for e in t["events"]
            if e["provider"] == provider
        )
        restr = tuple(
            Restriction(r["id"], ts(r["starts_at"]), ts(r["ends_at"]) if r["ends_at"] else None)
            for r in t["restrictions"]
            if r["provider"] == provider
        )
        plan = None
        if provider not in t["no_plan"]:
            p = t["plan"]
            plan = PlanAssignment(p["plan_id"], p["target_contacts"], ts(p["valid_from"]), None)
        syncs = [ts(s) for s in self.doc["feed_syncs"] if ts(s) <= cut]
        feed = FeedState(Completeness.complete, max(syncs) if syncs else None)
        facts = ProviderFacts(provider, revs, restr, plan, feed)
        inp = EvaluationInput(
            tenant, t["brand"], facts, cut, cut, as_of or self.as_of, self.policy(policy)
        )
        return evaluate(inp)


@pytest.fixture(scope="session")
def golden() -> Golden:
    return Golden()


@pytest.fixture
def mk() -> Callable[..., EvaluationInput]:
    return make_input


@pytest.fixture
def mkev() -> Callable[..., EventRevision]:
    return ev
