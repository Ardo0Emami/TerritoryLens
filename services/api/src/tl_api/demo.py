"""Demo/test-only controls. Mounted by create_app only when APP_ENV is demo or test (doc 04)."""

from datetime import datetime

from fastapi import APIRouter, Request
from pydantic import BaseModel
from tl_platform.adapters.clock import DemoClock

from tl_api.errors import ApiError
from tl_api.seed import seed, sync_feeds

router = APIRouter(prefix="/_demo", include_in_schema=False)


class ClockBody(BaseModel):
    now: datetime
    sync: bool = False  # also record a validated feed sync at `now` (simulated connector)


def _admin(request: Request):  # type: ignore[no-untyped-def]
    e = request.app.state.admin_engine
    if e is None:
        raise ApiError(503, "service_unavailable", "MIGRATION_DATABASE_URL is not set.")
    return e


@router.post("/seed")
def seed_golden(request: Request) -> dict[str, bool]:
    return {"seeded": seed(_admin(request))}


@router.post("/reset")
def reset(request: Request) -> dict[str, bool]:
    return {"seeded": seed(_admin(request), reset=True)}


@router.post("/clock")
def set_clock(request: Request, body: ClockBody) -> dict[str, str]:
    clock = request.app.state.clock
    if not isinstance(clock, DemoClock):
        raise ApiError(400, "invalid_request", "Demo clock is off (DEMO_CONTROLS).")
    if body.now.tzinfo is None:
        raise ApiError(400, "invalid_request", "now must carry a UTC offset.")
    clock.set(body.now)
    if body.sync:
        sync_feeds(_admin(request), body.now)
    return {"now": clock.now().isoformat()}
