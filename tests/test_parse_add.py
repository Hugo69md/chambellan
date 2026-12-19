from datetime import datetime, timedelta

from app.config import TZ
from app.domain.parse_add import parse_add

WED_10H = datetime(2026, 11, 11, 10, 0, tzinfo=TZ)  # a Wednesday


def at(y: int, mo: int, d: int, h: int, mi: int = 0) -> datetime:
    return datetime(y, mo, d, h, mi, tzinfo=TZ)


def test_full_form() -> None:
    p = parse_add("demain 18h 45m Faire les courses", WED_10H)
    assert (p.title, p.start, p.duration_min) == ("Faire les courses", at(2026, 11, 12, 18), 45)


def test_time_only_defaults_and_rolls_to_tomorrow_when_past() -> None:
    assert parse_add("11h Sport", WED_10H).start == at(2026, 11, 11, 11)
    p = parse_add("9h30 Sport", WED_10H)
    assert (p.start, p.duration_min) == (at(2026, 11, 12, 9, 30), 30)


def test_weekday_today_but_past_goes_to_next_week() -> None:
    assert parse_add("mer 9h Banque", WED_10H).start == at(2026, 11, 18, 9)
    assert parse_add("ven. 14:15 Banque", WED_10H).start == at(2026, 11, 13, 14, 15)
    assert parse_add("monday 8h Gym", WED_10H).start == at(2026, 11, 16, 8)


def test_explicit_date_and_durations() -> None:
    p = parse_add("14/11 10h 1h30 Dentiste", WED_10H)
    assert (p.start, p.duration_min, p.title) == (at(2026, 11, 14, 10), 90, "Dentiste")
    assert parse_add("03/01 10h 2h Jan", WED_10H).start == at(2027, 1, 3, 10)  # past: next year
    assert parse_add("aujourd’hui 23h 20min Film", WED_10H).duration_min == 20  # iPhone apostrophe


def test_no_time_keeps_everything_for_the_backlog() -> None:
    assert parse_add("Acheter du savon", WED_10H).start is None
    p = parse_add("demain appeler la banque", WED_10H)
    assert (p.title, p.start) == ("demain appeler la banque", None)
    assert parse_add("25h Truc", WED_10H).start is None


def test_missing_title() -> None:
    assert parse_add("demain 18h", WED_10H).title == ""
    assert parse_add("", WED_10H).title == ""


def test_dst_spring_forward() -> None:
    # Night of 28→29 March 2026: clocks go from +01:00 to +02:00.
    p = parse_add("demain 10h Test", datetime(2026, 3, 28, 20, 0, tzinfo=TZ))
    assert p.start is not None
    assert (p.start.hour, p.start.utcoffset()) == (10, timedelta(hours=2))
