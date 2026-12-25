"""The planner (CLAUDE.md §7.4): pure, deterministic, DST-safe. No I/O, no clock.

Arithmetic is in UTC; local time (Europe/Paris) only for day boundaries and the rules.
v1 is greedy: tasks in priority order, each in the earliest slot that fits.
ponytail: greedy, no global optimum. OR-Tools CP-SAT behind `plan()` if it ever falls short.
"""

import math
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from pydantic import BaseModel, Field

from app.config import TZ

STEP = timedelta(minutes=15)  # start times on the quarter hour
LEAD = timedelta(minutes=15)  # nothing is placed sooner than this from now
GAP = timedelta(minutes=10)  # breathing room after each task
HOME_BUFFER = timedelta(minutes=30)  # after a night shift: home, then this, then sleep
WIND_DOWN = timedelta(hours=1)  # nothing in the hour before a night's sleep
DAYTIME = (time(9), time(19))  # errands and calls: shops and offices are open
HORIZON_DAYS = 7

Interval = tuple[datetime, datetime]


class Routine(BaseModel):
    """Per user, in their own DB. Defaults until they tell the bot otherwise."""

    commute_min: int = Field(30, ge=0, le=240)  # one way, to work
    margin_min: int = Field(10, ge=0, le=60)
    sleep_hours: float = Field(9, ge=3, le=14)  # after a night shift
    sleep_from: time = time(0)  # nights without a shift
    sleep_to: time = time(8)
    max_tasks: int = Field(5, ge=1, le=20)  # flexible tasks per day
    capacity: float = Field(0.65, gt=0, le=1)  # share of free awake time the bot may fill
    estimate_factor: float = Field(1.5, ge=1, le=3)  # estimates are optimistic
    work_words: list[str] = ["shift", "boulot", "taf"]  # an event with one of these is work

    def is_work(self, title: str) -> bool:
        return any(re.search(rf"\b{re.escape(w)}\b", title, re.I) for w in self.work_words)

    def block_min(self, estimate: int | None) -> int:
        """Calendar time for a task: the estimate (default 30) × factor, on the quarter hour."""
        return math.ceil((estimate or 30) * self.estimate_factor / 15) * 15


@dataclass(frozen=True)
class Fixed:
    """Something that doesn't move: a calendar event, a pinned task, a task under way."""

    start: datetime
    end: datetime
    title: str = ""


@dataclass(frozen=True)
class Item:
    """A task the planner may place (or move)."""

    id: int
    minutes: int
    day: date | None = None  # "demain": that day only
    deadline: date | None = None  # must end by the end of that day
    not_before: datetime | None = None
    urgent: bool = False
    important: bool = False
    daytime: bool = False  # errands, calls: 09:00–19:00
    current: datetime | None = None  # where it is now: kept if still valid (no churn)


def local(d: date, t: time) -> datetime:
    return datetime.combine(d, t, TZ).astimezone(UTC)


def merge(spans: list[Interval]) -> list[Interval]:
    out: list[Interval] = []
    for a, b in sorted(spans):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        elif a < b:
            out.append((a, b))
    return out


def subtract(free: list[Interval], taken: list[Interval]) -> list[Interval]:
    out = []
    for a, b in free:
        for c, d in merge(taken):
            if d <= a or c >= b:
                continue
            if c > a:
                out.append((a, c))
            a = max(a, d)
        if a < b:
            out.append((a, b))
    return out


def busy(fixed: list[Fixed], r: Routine, days: list[date]) -> list[Interval]:
    """Fixed things + commute around work + sleep (after night shifts, and every night)."""
    out = [(f.start, f.end) for f in fixed]
    commute = timedelta(minutes=r.commute_min + r.margin_min)
    for f in fixed:
        if not r.is_work(f.title):
            continue
        out += [(f.start - commute, f.start), (f.end, f.end + commute)]
        if f.end.astimezone(TZ).hour < 12:  # night shift: home, wind down, sleep
            home = f.end + commute
            out.append((home, home + HOME_BUFFER + timedelta(hours=r.sleep_hours)))  # real hours
    for d in [days[0] - timedelta(days=1), *days]:
        on = d if r.sleep_from >= time(12) else d + timedelta(days=1)  # 23:30 vs 01:00
        s = local(on, r.sleep_from)
        e = local(on, r.sleep_to)
        if e <= s:
            e = local(on + timedelta(days=1), r.sleep_to)
        out.append((s - WIND_DOWN, e))
    return merge(out)


def _ceil(t: datetime) -> datetime:
    """Up to the quarter hour (UTC and Paris differ by whole hours)."""
    over = (t.minute % 15) * 60 + t.second + t.microsecond / 1e6
    return t if over == 0 else t + timedelta(seconds=15 * 60 - over)


def _minutes_on(free: list[Interval], d: date) -> float:
    lo, hi = local(d, time(0)), local(d + timedelta(days=1), time(0))
    return sum(max(0.0, (min(b, hi) - max(a, lo)).total_seconds() / 60) for a, b in free)


def _rank(it: Item, last_day: date) -> tuple[object, ...]:
    soon = it.deadline is not None and it.deadline <= last_day
    quadrant = 0 if it.urgent and it.important else 1 if it.important else 2 if it.urgent else 3
    return (not soon, it.deadline or date.max, it.day is None, quadrant, it.id)


def plan(
    now: datetime, items: list[Item], fixed: list[Fixed], r: Routine
) -> dict[int, datetime | None]:
    """Where each item goes (UTC start), None if no room within the horizon."""
    today = now.astimezone(TZ).date()
    days = [today + timedelta(days=i) for i in range(HORIZON_DAYS)]
    window = (_ceil(now.astimezone(UTC) + LEAD), local(days[-1] + timedelta(days=1), time(0)))
    free = subtract([window], busy(fixed, r, days))
    cap = {d: r.capacity * _minutes_on(free, d) for d in days}
    used = dict.fromkeys(days, 0.0)
    count = dict.fromkeys(days, 0)
    out: dict[int, datetime | None] = {}

    def fits(it: Item, start: datetime) -> bool:
        stop = start + timedelta(minutes=it.minutes)
        d = start.astimezone(TZ).date()
        if d not in cap or count[d] >= r.max_tasks or used[d] + it.minutes > cap[d]:
            return False
        if it.day and it.day >= today and d != it.day:  # a day already gone: any day
            return False
        if it.not_before and start < it.not_before:
            return False
        if (
            it.deadline
            and it.deadline >= today
            and stop > local(it.deadline + timedelta(days=1), time(0))
        ):
            return False
        if it.daytime and not (local(d, DAYTIME[0]) <= start and stop <= local(d, DAYTIME[1])):
            return False
        return any(a <= start and stop <= b for a, b in free)

    def take(it: Item, start: datetime) -> None:
        nonlocal free
        free = subtract(free, [(start, start + timedelta(minutes=it.minutes) + GAP)])
        d = start.astimezone(TZ).date()
        used[d] += it.minutes
        count[d] += 1
        out[it.id] = start

    def starts() -> Iterator[datetime]:
        for a, b in list(free):
            t = _ceil(a)
            while t < b:
                yield t
                t += STEP

    ordered = sorted(items, key=lambda it: _rank(it, days[-1]))
    for it in ordered:  # stability first: whatever is still valid stays put
        if it.current and fits(it, it.current):
            take(it, it.current)
    for it in ordered:
        if it.id in out:
            continue
        start = next((t for t in starts() if fits(it, t)), None)
        if start is None:
            out[it.id] = None
        else:
            take(it, start)
    return out
