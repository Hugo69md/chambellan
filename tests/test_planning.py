"""The planner wired to the DB and a (fake) calendar: placing, the user's edits, ❌, changes."""

from datetime import date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.bot import planning
from app.bot.executor import Executor
from app.config import TZ
from app.db.session import Base
from app.domain.models import TaskStatus
from app.gcal.mapping import event_span
from app.nlu import actions as A

MON = date(2026, 12, 21)


def at(h: int, m: int = 0, d: date = MON) -> datetime:
    return datetime(d.year, d.month, d.day, h, m, tzinfo=TZ)


class FakeGCal:
    """Remembers events per calendar, like Google would (no recurrence expansion)."""

    fixe_id = "fixe"
    planning_id = "planning"

    def __init__(self) -> None:
        self.cal: dict[str, dict[str, dict[str, Any]]] = {"planning": {}, "fixe": {}}

    async def insert(self, body: dict[str, Any], calendar: str | None = None) -> None:
        self.cal[calendar or "planning"].setdefault(body["id"], body)

    async def upsert(self, body: dict[str, Any]) -> None:
        self.cal["planning"][body["id"]] = body

    async def delete_ours(self, event_id: str, calendar: str | None = None) -> None:
        self.cal[calendar or "planning"].pop(event_id, None)

    async def get(self, event_id: str, calendar: str | None = None) -> dict[str, Any] | None:
        return self.cal[calendar or "planning"].get(event_id)

    async def events_between(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
        out = []
        for events in self.cal.values():
            for ev in events.values():
                span = event_span(ev)
                if span and span[0] < end and start < span[1]:
                    out.append(ev)
        return out

    def move(self, event_id: str, start: datetime, end: datetime) -> None:
        ev = self.cal["planning"][event_id]
        ev["start"] = {"dateTime": start.isoformat()}
        ev["end"] = {"dateTime": end.isoformat()}


@pytest.fixture
def ex() -> Executor:
    engine = create_engine("sqlite://", poolclass=StaticPool)
    Base.metadata.create_all(engine)
    gcal: Any = FakeGCal()
    return Executor(sessionmaker(engine, expire_on_commit=False), gcal)


def g(ex: Executor) -> FakeGCal:
    gcal: Any = ex.gcal
    return gcal  # type: ignore[no-any-return]


def local(t: datetime | None) -> str:
    assert t is not None
    return f"{t.astimezone(TZ):%a %H:%M}"


async def test_backlog_task_lands_in_the_calendar_around_fixed_events(ex: Executor) -> None:
    await ex.apply([A.CreateFixedEvent(title="Dentiste", start=at(10), duration_min=60)], "…")
    out = await ex.apply([A.CreateTask(title="Lessive", duration_min=40)], "…")  # → 60 min
    tid = out.ids[0]
    assert tid is not None
    rp = await planning.replan(ex, at(9, 30))
    t = ex.get_task(tid)
    assert t is not None and rp.changed == [tid] and t.status == TaskStatus.planned
    last = ex.last_batch()
    assert last is not None and last.id == out.batch_id  # /undo: the message, not the planner
    assert local(t.start) == "Mon 11:00" and t.block_min == 60  # not in the dentist hour
    assert t.gcal_event_id in g(ex).cal["planning"] and t.gcal_ok
    assert (await planning.replan(ex, at(9, 35))).changed == []  # stable: nothing to do


async def test_user_time_is_pinned_and_never_moved(ex: Executor) -> None:
    out = await ex.apply([A.CreateTask(title="Appeler maman", start=at(18))], "…")
    await ex.apply([A.CreateFixedEvent(title="Réunion", start=at(18), duration_min=60)], "…")
    await planning.replan(ex, at(9))
    t = ex.get_task(out.ids[0] or 0)
    assert t is not None and t.pinned and local(t.start) == "Mon 18:00"


async def test_moved_by_hand_is_kept_deleted_by_hand_is_asked(ex: Executor) -> None:
    a = (await ex.apply([A.CreateTask(title="A")], "…")).ids[0] or 0
    b = (await ex.apply([A.CreateTask(title="B")], "…")).ids[0] or 0
    await planning.replan(ex, at(9))
    ta, tb = ex.get_task(a), ex.get_task(b)
    assert ta and tb and ta.gcal_event_id and tb.gcal_event_id

    g(ex).move(ta.gcal_event_id, at(16), at(17))  # Hugo drags A in his calendar app
    g(ex).cal["planning"].pop(tb.gcal_event_id)  # and deletes B
    rp = await planning.replan(ex, at(9, 10))
    ta, tb = ex.get_task(a), ex.get_task(b)
    assert ta and ta.pinned and local(ta.start) == "Mon 16:00" and ta.block_min == 60
    assert rp.deleted == [b] and tb and tb.status == TaskStatus.inbox and tb.start is None

    await ex.requeue(b)  # [🔁 Replanifier]
    await planning.replan(ex, at(9, 20))
    tb = ex.get_task(b)
    assert tb and tb.status == TaskStatus.planned and tb.gcal_event_id in g(ex).cal["planning"]


async def test_never_written_event_is_written_not_asked(ex: Executor) -> None:
    gcal = ex.gcal
    ex.gcal = None  # calendar down when the task was created
    tid = (await ex.apply([A.CreateTask(title="X", start=at(15))], "…")).ids[0] or 0
    ex.gcal = gcal
    t = ex.get_task(tid)
    assert t and not t.gcal_ok and t.gcal_event_id is None
    await ex._sync_safe(tid)  # Phase 2 path when it comes back
    assert (await planning.replan(ex, at(9))).deleted == []


async def test_not_done_moves_it_later_and_undo_restores(ex: Executor) -> None:
    tid = (await ex.apply([A.CreateTask(title="Ranger")], "…")).ids[0] or 0
    await planning.replan(ex, at(9))
    first = (ex.get_task(tid) or pytest.fail()).start
    bid = await ex.not_done(tid, "time", at(9, 30))
    await planning.replan(ex, at(9, 30))
    t = ex.get_task(tid)
    assert t and t.postpone_count == 1 and t.not_done_reason == "time"
    assert t.start and first and t.start >= first + timedelta(minutes=45)
    assert bid is not None and await ex.undo(bid)
    assert (ex.get_task(tid) or pytest.fail()).postpone_count == 0


async def test_change_of_plans_preview_then_apply(ex: Executor) -> None:
    tid = (await ex.apply([A.CreateTask(title="Courses")], "…")).ids[0] or 0
    await ex.apply([A.CreateFixedEvent(title="Kiné", start=at(14), duration_min=60)], "…")
    await planning.replan(ex, at(9))
    assert local((ex.get_task(tid) or pytest.fail()).start) == "Mon 09:15"

    pv = await planning.preview_block(ex, at(9), at(13), now=at(9))
    assert pv is not None and [(t.id, local(b)) for t, a, b in pv.moved] == [(tid, "Mon 13:00")]
    assert pv.kept == []  # the kiné is outside the window
    assert local((ex.get_task(tid) or pytest.fail()).start) == "Mon 09:15"  # preview only

    block = A.CreateFixedEvent(title="Indispo", start=at(9), duration_min=240)
    await ex.apply([block], "…")
    rp = await planning.replan(ex, at(9))
    assert rp.changed == [tid] and local((ex.get_task(tid) or pytest.fail()).start) == "Mon 13:00"


async def test_routine_set_and_undo(ex: Executor) -> None:
    out = await ex.apply([A.SetRoutine(commute_min=40, sleep_from="01:00", sleep_to="09:00")], "…")  # type: ignore[arg-type]
    r = ex.routine()
    assert (r.commute_min, f"{r.sleep_from:%H:%M}", r.max_tasks) == (40, "01:00", 5)
    bad = await ex.apply([A.SetRoutine(sleep_hours=30)], "…")
    assert not bad.changed and ex.routine().sleep_hours == 9
    assert await ex.undo(out.batch_id)
    assert ex.routine().commute_min == 30  # back to the default


def test_fixed_event_end_time_overnight_and_weekly() -> None:
    shift = A.CreateFixedEvent.model_validate(
        {
            "type": "create_fixed_event",
            "title": "Shift",
            "start": "2026-12-21T21:00",
            "end_time": "05:30",
        }
    )
    assert shift.end() == at(5, 30, MON + timedelta(days=1))
    dst = A.CreateFixedEvent(title="Shift", start=at(21, d=date(2026, 3, 28)), end_time="05:30")  # type: ignore[arg-type]
    assert dst.end().timestamp() - dst.start.timestamp() == 7.5 * 3600  # the night lost an hour
    four_h = A.CreateFixedEvent(title="X", start=at(1, d=date(2026, 3, 29)), duration_min=240)
    assert f"{four_h.end():%H:%M}" == "06:00"  # 01:00 + 4 real hours, across 02:00 → 03:00
    from app.gcal.mapping import fixed_event

    assert fixed_event("x", "Maths", at(14), at(15), weekly=True)["recurrence"] == [
        "RRULE:FREQ=WEEKLY"
    ]


def fixe_titles(ex: Executor) -> list[str]:
    return sorted(ev["summary"] for ev in g(ex).cal["fixe"].values())


# "Supprime mes shifts" looks from now on: these tests use a Monday ahead of the real clock.
SOON = date.today() + timedelta(days=7 - date.today().weekday() + 7)


async def test_cancel_duplicates_one_day_or_a_weekly_series(ex: Executor) -> None:
    shift = {"title": "Shift", "end_time": "05:25"}
    twice = [A.CreateFixedEvent(start=at(21, 35, SOON), **shift) for _ in range(2)]  # type: ignore[arg-type]
    tue = A.CreateFixedEvent(start=at(21, 35, SOON + timedelta(days=1)), **shift)  # type: ignore[arg-type]
    await ex.apply([*twice, tue, A.CreateFixedEvent(title="Dentiste", start=at(15, d=SOON))], "…")

    one_day = await ex.apply([A.CancelFixedEvent(title="shift", day=SOON + timedelta(days=1))], "…")
    assert fixe_titles(ex) == ["Dentiste", "Shift", "Shift"]  # only Tuesday's went
    out = await ex.apply([A.CancelFixedEvent(title="SHIFT")], "…")
    assert fixe_titles(ex) == ["Dentiste"] and "Retiré" in (out.lines[0] or "")
    assert await ex.undo(out.batch_id)  # both copies come back (new ids)
    assert fixe_titles(ex) == ["Dentiste", "Shift", "Shift"]
    assert await ex.undo(one_day.batch_id) and len(fixe_titles(ex)) == 4

    none = await ex.apply([A.CancelFixedEvent(title="kiné")], "…")
    assert not none.changed and "Je ne trouve pas" in (none.lines[0] or "")


async def test_cancel_a_weekly_series_or_one_occurrence(ex: Executor) -> None:
    master = {
        "id": "m1",
        "summary": "Shift",
        "start": {"dateTime": at(21, 35, SOON - timedelta(days=70)).isoformat()},
        "end": {"dateTime": at(5, 25, SOON - timedelta(days=69)).isoformat()},
        "recurrence": ["RRULE:FREQ=WEEKLY"],
        "extendedProperties": {"private": {"managed_by": "assistant", "kind": "fixed"}},
    }
    week = {**master, "id": "m1_20261221", "recurringEventId": "m1"}
    week |= {
        "start": {"dateTime": at(21, 35, SOON).isoformat()},
        "end": {"dateTime": at(5, 25, SOON + timedelta(days=1)).isoformat()},
    }
    del week["recurrence"]
    g(ex).cal["fixe"] |= {"m1": master, "m1_20261221": week}

    await ex.apply([A.CancelFixedEvent(title="shift", day=SOON)], "…")  # "pas lundi"
    assert set(g(ex).cal["fixe"]) == {"m1"}  # that night only, the series stays
    g(ex).cal["fixe"]["m1_20261221"] = week
    out = await ex.apply([A.CancelFixedEvent(title="shift")], "…")  # "supprime mes shifts"
    assert "m1" not in g(ex).cal["fixe"] and "chaque semaine" in (out.lines[0] or "")
    assert await ex.undo(out.batch_id)
    back = [ev for ev in g(ex).cal["fixe"].values() if ev.get("recurrence")]
    assert len(back) == 1 and back[0]["id"] != "m1"  # the series, re-created
