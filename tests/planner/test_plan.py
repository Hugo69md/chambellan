from datetime import UTC, date, datetime, time, timedelta

from app.config import TZ
from app.planner.plan import (
    DAYTIME,
    GAP,
    Fixed,
    Interval,
    Item,
    Routine,
    busy,
    local,
    plan,
)

R = Routine(commute_min=40, margin_min=10, sleep_hours=9, sleep_from=time(1), sleep_to=time(9))
MON = date(2026, 12, 21)  # a Monday


def at(d: date, h: int, m: int = 0) -> datetime:
    return local(d, time(h, m))


def paris(t: datetime | None) -> str:
    assert t is not None
    return f"{t.astimezone(TZ):%a %H:%M}"


def shift(d: date) -> Fixed:
    """Night shift 21:00 → 05:30 the next morning."""
    return Fixed(at(d, 21), at(d + timedelta(days=1), 5, 30), "Shift Amazon")


def overlaps(a: Interval, b: Interval) -> bool:
    return a[0] < b[1] and b[0] < a[1]


def test_earliest_free_slot_after_now_with_a_gap() -> None:
    got = plan(at(MON, 10, 2), [Item(1, 45), Item(2, 30)], [], R)
    assert paris(got[1]) == "Mon 10:30"  # 10:02 + 15 min lead, on the quarter hour
    assert paris(got[2]) == "Mon 11:30"  # 11:15 end + 10 min gap → next quarter


def test_fixed_events_and_sleep_are_never_used() -> None:
    dentist = Fixed(at(MON, 11), at(MON, 12), "Dentiste")
    got = plan(at(MON, 10), [Item(1, 60), Item(2, 30)], [dentist], R)
    assert paris(got[1]) == "Mon 12:00"  # no room for 60 min before 11:00
    assert paris(got[2]) == "Mon 10:15"
    # Sleep 01–09, and nothing in the hour before it: a 60-min task fits 22:15–23:15 at most.
    assert paris(plan(at(MON, 22), [Item(1, 60)], [], R)[1]) == "Mon 22:15"
    assert paris(plan(at(MON, 23), [Item(1, 60)], [], R)[1]) == "Tue 09:00"
    after_shift = plan(at(MON + timedelta(days=1), 5), [Item(1, 15)], [shift(MON)], R)
    assert paris(after_shift[1]) == "Tue 16:00"  # not 06:20–06:50, between home and bed


def test_night_shift_commute_and_sleep_after() -> None:
    tue = MON + timedelta(days=1)
    b = busy([shift(MON)], R, [MON, tue])
    # commute 40 + 10 before (20:10), shift, 05:30 → home 06:20 → +30 min → sleep 9 h → 15:50
    assert any(a <= at(MON, 20, 10) and at(tue, 15, 50) <= e for a, e in b)
    assert not any(a <= at(MON, 20) < e for a, e in b)  # free until the commute
    assert paris(plan(at(tue, 5), [Item(1, 30)], [shift(MON)], R)[1]) == "Tue 16:00"


def test_capacity_and_max_tasks_per_day() -> None:
    items = [Item(i, 30) for i in range(1, 8)]
    got = plan(at(MON, 9), items, [], R)
    days = [t.astimezone(TZ).date() for t in got.values() if t]
    assert days.count(MON) == R.max_tasks and len(days) == 7
    tight = Routine(sleep_from=time(1), sleep_to=time(9), capacity=0.1)
    days = [t.astimezone(TZ).date() for t in plan(at(MON, 9), items, [], tight).values() if t]
    assert days.count(MON) == 2  # 09:15–24:00 free = 885 min × 10 % = 88 min: two of 30


def test_day_deadline_priority_errand() -> None:
    tue, wed = MON + timedelta(days=1), MON + timedelta(days=2)
    items = [
        Item(1, 30),
        Item(2, 30, day=wed),
        Item(3, 30, deadline=tue, urgent=True),
        Item(4, 30, important=True),
        Item(5, 30, daytime=True),
    ]
    got = plan(at(MON, 7), items, [], R)  # awake from 09:00
    assert paris(got[3]) == "Mon 09:00"  # deadline first
    assert got[2] is not None and got[2].astimezone(TZ).date() == wed
    assert paris(got[4]) == "Mon 09:45"  # important before the rest
    assert local(MON, DAYTIME[0]) <= got[5] and got[5] + timedelta(minutes=30) <= local(  # type: ignore[operator]
        MON, DAYTIME[1]
    )
    # Past day ("hier"): placed anyway; past deadline: still placed, first.
    late = plan(at(MON, 9), [Item(1, 30), Item(2, 30, day=MON - timedelta(days=1)),
                             Item(3, 30, deadline=MON - timedelta(days=2))], [], R)  # fmt: skip
    assert all(late.values()) and paris(late[3]) == "Mon 09:15"


def test_stability_keeps_a_valid_placement() -> None:
    now = at(MON, 9)
    first = plan(now, [Item(1, 30)], [], R)
    assert paris(first[1]) == "Mon 09:15"
    later_slot = at(MON, 15)
    again = plan(now, [Item(1, 30, current=later_slot), Item(2, 30)], [], R)
    assert again[1] == later_slot  # not pulled back to 09:15
    clash = Fixed(at(MON, 15), at(MON, 16), "Réunion")
    assert plan(now, [Item(1, 30, current=later_slot)], [clash], R)[1] != later_slot
    assert paris(plan(now, [Item(1, 30, not_before=at(MON, 14))], [], R)[1]) == "Mon 14:00"


def test_dst_spring_forward() -> None:
    sun = date(2026, 3, 29)  # 02:00 → 03:00
    sat = sun - timedelta(days=1)
    night = Fixed(at(sat, 21), at(sun, 5, 30), "Shift")
    b = busy([night], R, [sat, sun])
    block = next(e for a, e in b if a <= at(sun, 6, 50) < e)
    # 9 real hours of sleep from 06:50: ends at 15:50 local (the lost hour was before).
    assert block.astimezone(TZ).strftime("%H:%M") == "15:50"
    assert (block - at(sun, 6, 50)).total_seconds() == 9 * 3600
    # Bed at 03:30 (exists), wind-down from 01:30 CET: one real hour, across the jump.
    got = plan(at(sun, 0, 30), [Item(1, 30)], [], Routine(sleep_from=time(3, 30), sleep_to=time(9)))
    assert paris(got[1]) == "Sun 00:45"


def test_dst_fall_back() -> None:
    sun = date(2026, 10, 25)  # 03:00 → 02:00, the night lasts 25 h
    sat = sun - timedelta(days=1)
    b = busy([Fixed(at(sat, 21), at(sun, 5, 30), "Shift")], R, [sat, sun])
    block = next(e for a, e in b if a <= at(sun, 6, 50) < e)
    assert block.astimezone(TZ).strftime("%H:%M") == "15:50"
    assert (block - at(sun, 6, 50)).total_seconds() == 9 * 3600
    got = plan(at(sun, 9), [Item(i, 30) for i in range(1, 4)], [], R)
    assert [paris(got[i]) for i in (1, 2, 3)] == ["Sun 09:15", "Sun 10:00", "Sun 10:45"]


def test_simulated_week_with_night_shifts() -> None:
    """Invariants over a busy week: nothing in sleep/commute/fixed, no overlaps, caps held."""
    shifts = [shift(MON - timedelta(days=1)), shift(MON), shift(MON + timedelta(days=2))]
    lesson = Fixed(at(MON + timedelta(days=2), 14), at(MON + timedelta(days=2), 15, 30), "Cours")
    fixed = [*shifts, lesson]
    items = [
        Item(i, 30 + 15 * (i % 4), day=MON + timedelta(days=i % 3) if i % 5 == 0 else None,
             deadline=MON + timedelta(days=4) if i % 7 == 0 else None,
             urgent=i % 3 == 0, important=i % 2 == 0, daytime=i % 6 == 0)
        for i in range(1, 31)
    ]  # fmt: skip
    now = at(MON, 7)
    got = plan(now, items, fixed, R)
    days = [MON + timedelta(days=i) for i in range(7)]
    blocked = busy(fixed, R, days)
    placed = {i.id: (got[i.id], i) for i in items if got[i.id] is not None}
    assert len(placed) >= 25  # a full week of room for 30 small tasks
    spans = []
    for start, it in placed.values():
        assert start is not None
        span = (start, start + timedelta(minutes=it.minutes))
        assert span[0] >= now
        assert not any(overlaps(span, b) for b in blocked), (paris(start), it)
        assert all(not overlaps((span[0], span[1] + GAP), s) for s in spans), paris(start)
        spans.append(span)
        d = start.astimezone(TZ).date()
        if it.day and it.day >= MON:
            assert d == it.day
        if it.deadline:
            assert span[1] <= local(it.deadline + timedelta(days=1), time(0))
        if it.daytime:
            assert time(9) <= start.astimezone(TZ).time() and span[1] <= local(d, time(19))
    per_day = [s[0].astimezone(TZ).date() for s in spans]
    assert max(per_day.count(d) for d in days) <= R.max_tasks
    assert all(s[0].astimezone(UTC).minute % 15 == 0 for s in spans)
