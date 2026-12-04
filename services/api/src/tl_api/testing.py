"""Named pause/fault points inside the commit transaction (doc 06 section 10). Tests register a
callable per point; `fire` is a no-op unless APP_ENV=test, so production never runs them."""

from collections.abc import Callable

HOOKS: dict[str, Callable[[], None]] = {}
POINTS = ("after_locks", "before_insert", "after_insert")


def fire(name: str, app_env: str) -> None:
    if app_env == "test" and (h := HOOKS.get(name)):
        h()
