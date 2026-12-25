"""Keeps one user's calendar planned: read it, notice their edits, run the planner, write the diff.

The planner itself is pure (app/planner/plan.py); this is the I/O around it.
"""

from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from typing import Any

import structlog

from app.bot.executor import Executor
from app.config import TZ
from app.domain.models import Task
from app.gcal.mapping import event_span, is_movable, task_id_of
from app.planner.plan import HORIZON_DAYS, Fixed, Item, Routine, local, plan

log = structlog.get_logger()
MOVED = timedelta(minutes=1)  # tolerance when comparing our times with the calendar's


@dataclass
class Replan:
    changed: list[int] = field(default_factory=list)  # placed, moved or unplaced by the planner
    unplaced: list[int] = field(default_factory=list)  # no room within the horizon
    deleted: list[int] = field(default_factory=list)  # removed by hand: ask what to do


@dataclass
class Inputs:
    items: list[Item]
    fixed: list[Fixed]
    current: dict[int, datetime | None]


async def gather(ex: Executor, now: datetime, r: Routine, extra: list[Fixed]) -> Inputs | None:
    """Calendar + tasks → planner inputs. Also applies the user's calendar edits first."""
    if ex.gcal is None:
        return None
    today = now.astimezone(TZ).date()
    lo, hi = local(today, time(0)), local(today + timedelta(days=HORIZON_DAYS + 1), time(0))
    events = await ex.gcal.events_between(lo, hi)
    await notice_edits(ex, events, lo, hi)
    fixed = list(extra)
    for ev in events:
        span = event_span(ev)
        if span and not is_movable(ev) and ev.get("status") != "cancelled":  # all-day: not busy
            fixed.append(Fixed(*span, ev.get("summary", "")))
    items: list[Item] = []
    current: dict[int, datetime | None] = {}
    day_start = local(today, time(0))
    for t in ex.plannable():
        if t.start and t.end and (t.pinned or day_start <= t.start <= now):
            fixed.append(Fixed(t.start, t.end, t.title))  # the user's time, or under way today
            continue
        current[t.id] = t.start
        items.append(item(t, r))
    return Inputs(items, fixed, current)


def item(t: Task, r: Routine) -> Item:
    return Item(
        id=t.id,
        minutes=r.block_min(t.estimate_min),
        day=t.day,
        deadline=t.deadline,
        not_before=t.not_before,
        urgent=t.urgent,
        important=t.important,
        daytime=t.context in ("errand", "phone"),
        current=t.start,
    )


async def notice_edits(
    ex: Executor, events: list[dict[str, Any]], lo: datetime, hi: datetime
) -> list[int]:
    """Moved by hand → keep that time (pinned). Deleted by hand → out of the plan, ask."""
    assert ex.gcal is not None
    ours = {ev["id"]: ev for ev in events if task_id_of(ev) is not None}
    deleted = []
    for t in ex.in_calendar_between(lo, hi):
        assert t.gcal_event_id is not None and t.start is not None and t.end is not None
        ev = ours.get(t.gcal_event_id)
        if ev is None:
            if not t.gcal_ok:  # never written (calendar was down): write it now
                await ex._sync_safe(t.id)
                continue
            ev = await ex.gcal.get(t.gcal_event_id)  # moved outside the window?
            if ev is None:
                ex.user_deleted(t.id)
                deleted.append(t.id)
                continue
        span = event_span(ev)
        if span and (abs(span[0] - t.start) > MOVED or abs(span[1] - t.end) > MOVED):
            ex.user_moved(t.id, *span)
    ex.pending_deleted.extend(deleted)
    return deleted


async def replan(ex: Executor, now: datetime | None = None) -> Replan:
    """One pass for one user. Safe to call often: valid placements stay put."""
    async with ex.plan_lock:
        now = now or datetime.now(TZ)
        try:
            inp = await gather(ex, now, ex.routine(), [])
        except Exception:
            log.exception("replan_read_failed")
            return Replan()
        out = Replan(deleted=ex.pending_deleted[:])
        ex.pending_deleted.clear()
        if inp is None:
            return out
        got = plan(now, inp.items, inp.fixed, ex.routine())
        out.changed = await ex.place(got, {i.id: i.minutes for i in inp.items})
        out.unplaced = [tid for tid, start in got.items() if start is None]
        return out


@dataclass
class Preview:
    moved: list[tuple[Task, datetime | None, datetime | None]]  # task, from, to (None: no room)
    kept: list[tuple[str, datetime]]  # fixed things in the window that won't move


async def preview_block(
    ex: Executor, start: datetime, end: datetime, now: datetime | None = None
) -> Preview | None:
    """What a change of plans would do, without doing it (the user confirms first)."""
    now = now or datetime.now(TZ)
    block = Fixed(start, end, "")
    async with ex.plan_lock:
        inp = await gather(ex, now, ex.routine(), [block])
    if inp is None:
        return None
    got = plan(now, inp.items, inp.fixed, ex.routine())
    tasks = ex.get_tasks(list(got))
    moved = [
        (tasks[tid], inp.current.get(tid), to)
        for tid, to in got.items()
        if inp.current.get(tid) and inp.current.get(tid) != to
    ]
    kept = [
        (f.title, f.start)
        for f in inp.fixed
        if f is not block and f.start < end and start < f.end and f.title
    ]
    return Preview(moved, kept)
