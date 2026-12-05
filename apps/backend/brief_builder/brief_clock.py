"""The brief's clock: asOf names the brief's date, clock is when the build runs.

Live builds use the wall clock. `tasks.py --asOf --clock` freezes both for a
replay. Live-only inputs (snapshots, premarket quotes, the latest-news feed)
are read only when the clock is within LIVE_TOLERANCE of the wall clock.
"""

from __future__ import annotations

import os
from datetime import datetime, time, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
LIVE_TOLERANCE = timedelta(minutes=20)

_state = {"as_of": None, "clock": None, "test": False}


def parse_clock(text: str) -> datetime:
    moment = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=NY)
    return moment.astimezone(NY)


def set_clock(as_of: Optional[str] = None, clock: Optional[str | datetime] = None, *, test: bool = False) -> None:
    if isinstance(clock, str):
        clock = parse_clock(clock)
    if as_of:
        datetime.strptime(as_of, "%Y-%m-%d")
    if clock is None and as_of:
        clock = datetime.combine(datetime.strptime(as_of, "%Y-%m-%d").date(), time(7, 30), tzinfo=NY)
    _state["as_of"] = as_of
    _state["clock"] = clock
    _state["test"] = bool(test)


def reset() -> None:
    set_clock(None, None)


def configure_from_env() -> None:
    """BRIEF_AS_OF / BRIEF_CLOCK, for callers that cannot pass arguments."""
    as_of = os.getenv("BRIEF_AS_OF", "").strip() or None
    clock = os.getenv("BRIEF_CLOCK", "").strip() or None
    if as_of or clock:
        set_clock(as_of, clock, test=_state["test"])


def now() -> datetime:
    clock = _state["clock"]
    return clock if clock is not None else datetime.now(NY)


def as_of() -> str:
    return _state["as_of"] or now().date().isoformat()


def frozen() -> bool:
    return _state["clock"] is not None


def is_test() -> bool:
    """A replay or rehearsal. It never publishes and never reaches subscribers."""
    return bool(_state["test"]) or frozen()


def is_live() -> bool:
    clock = _state["clock"]
    if clock is None:
        return True
    return abs(clock - datetime.now(NY)) <= LIVE_TOLERANCE and clock.date().isoformat() == as_of()


def news_cutoff() -> datetime:
    """No article published after 9:30 AM ET on asOf, or after the clock if that is earlier."""
    day = datetime.strptime(as_of(), "%Y-%m-%d").date()
    morning = datetime.combine(day, time(9, 30), tzinfo=NY)
    return min(now(), morning)


def news_cutoff_utc() -> str:
    return news_cutoff().astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def as_of_morning() -> datetime:
    """7:30 AM ET on asOf. Session-pinned lookups (pivots, prior session) use this, not the clock."""
    day = datetime.strptime(as_of(), "%Y-%m-%d").date()
    return datetime.combine(day, time(7, 30), tzinfo=NY)


def prior_session(day_iso: Optional[str] = None) -> str:
    """The last NYSE session before asOf."""
    from market_calendar import prior_session as _prior

    return _prior(datetime.strptime(day_iso or as_of(), "%Y-%m-%d").date()).isoformat()
