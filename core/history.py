"""Connection history: when, where to and how long the user was protected.

Kept only on this machine, in the user's own data directory, readable by the
user alone, and cleared with one button.  Nothing about the traffic itself is
recorded: a session is its start, its end, the mode and the place.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass
from pathlib import Path

_MAX = 500
_MAX_BYTES = 512 * 1024


def _path() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "entropy-shield" / "history.json"


@dataclass
class Session:
    mode: str          # "entropy" | "mullvad"
    where: str         # "Stockholm, Sweden" or "Tor · DNSCrypt"
    start: float
    end: float = 0.0   # 0 while it lasts

    @property
    def seconds(self) -> int:
        return int(max(0.0, (self.end or time.time()) - self.start))


def _clean(d) -> Session | None:
    if not isinstance(d, dict):
        return None
    mode = d.get("mode")
    where = d.get("where")
    start = d.get("start")
    end = d.get("end", 0.0)
    if mode not in ("entropy", "mullvad") or not isinstance(where, str):
        return None
    if not isinstance(start, (int, float)) or not isinstance(end, (int, float)):
        return None
    if isinstance(start, bool) or isinstance(end, bool):
        return None
    where = "".join(ch for ch in where if ch.isprintable())[:120]
    return Session(mode, where, float(start), float(end))


def load() -> list[Session]:
    p = _path()
    try:
        if p.stat().st_size > _MAX_BYTES:
            return []
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    out = [s for s in (_clean(d) for d in data[-_MAX:]) if s is not None]
    return out


def _save(sessions: list[Session]) -> None:
    p = _path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = p.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump([asdict(s) for s in sessions[-_MAX:]], f)
        os.replace(tmp, p)
    except OSError:
        pass


def begin(mode: str, where: str, now: float | None = None) -> None:
    """Record a new session; one still open is closed first."""
    sessions = load()
    t = time.time() if now is None else now
    if sessions and not sessions[-1].end:
        sessions[-1].end = t
    sessions.append(Session(mode, where[:120], t))
    _save(sessions)


def update_where(where: str) -> None:
    """The open session moved (a new server): keep its place current."""
    sessions = load()
    if sessions and not sessions[-1].end and sessions[-1].where != where:
        sessions[-1].where = where[:120]
        _save(sessions)


def finish(now: float | None = None) -> None:
    sessions = load()
    if sessions and not sessions[-1].end:
        sessions[-1].end = time.time() if now is None else now
        _save(sessions)


def clear() -> None:
    try:
        _path().unlink()
    except OSError:
        pass


def total_seconds(sessions: list[Session], since: float) -> int:
    """Protected time since *since* (sessions are clipped to it)."""
    total = 0.0
    now = time.time()
    for s in sessions:
        a = max(s.start, since)
        b = s.end or now
        if b > a:
            total += b - a
    return int(total)
