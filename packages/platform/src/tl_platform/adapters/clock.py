from datetime import UTC, datetime, timedelta
from pathlib import Path


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


class DemoClock:
    """Settable clock; only built when demo controls are on. With `path`, the value is shared
    through that file, so the dispatcher process sees the clock the API was set to."""

    def __init__(self, start: datetime, path: str | None = None) -> None:
        self._path = Path(path) if path else None
        self._now = start
        if self._path is None or not self._path.exists():
            self.set(start)

    def set(self, at: datetime) -> None:
        if at.utcoffset() != timedelta(0):
            raise ValueError("instants must be timezone-aware UTC")
        self._now = at
        if self._path:
            self._path.write_text(at.isoformat())

    def advance(self, by: timedelta) -> None:
        self.set(self.now() + by)

    def now(self) -> datetime:
        if self._path and self._path.exists():
            return datetime.fromisoformat(self._path.read_text())
        return self._now
