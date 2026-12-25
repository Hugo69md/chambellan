from datetime import UTC, date, datetime

import pytest

from app.config import TZ
from app.domain.when import resolve_when

SAT = datetime(2026, 12, 19, 10, 0, tzinfo=TZ)  # Saturday 10:00


def at(s: str) -> datetime:
    return datetime.fromisoformat(s).replace(tzinfo=TZ)


@pytest.mark.parametrize(
    ("words", "expected"),
    [
        ("vendredi 10h", at("2026-12-25T10:00")),  # the LLM said Wednesday here
        ("tous les mercredis de 14h à 15h30", at("2026-12-23T14:00")),  # the LLM said Monday
        ("lundi de 21h à 5h30", at("2026-12-21T21:00")),  # a range: its start
        ("mardi 21h-5h30", at("2026-12-22T21:00")),
        ("chaque jeudi", date(2026, 12, 24)),
        ("jusqu'à 17h", None),  # an end, not a start: the LLM's start (now) stands
        ("mars", None),  # March, not "mar" + s
        ("réunion vendredi 14h", None),  # a word we don't know: LLM decides
        ("lundi vers 9h", at("2026-12-21T09:00")),
        ("lundi à 9h30", at("2026-12-21T09:30")),
        ("demain", date(2026, 12, 20)),
        ("demain matin", date(2026, 12, 20)),
        ("demain midi", at("2026-12-20T12:00")),
        ("tomorrow 6pm", at("2026-12-20T18:00")),
        ("tomorrow morning at 8", at("2026-12-20T08:00")),
        ("samedi 18h", at("2026-12-19T18:00")),  # said on Saturday: tonight, not next week
        ("samedi", None),  # said on Saturday: today or next week?
        ("aujourd'hui 9h", at("2026-12-19T09:00")),
        ("à 18h", at("2026-12-19T18:00")),
        ("9h", at("2026-12-20T09:00")),  # already past today: tomorrow
        ("ce soir", date(2026, 12, 19)),
        ("ce soir 21h", at("2026-12-19T21:00")),
        ("tonight at 9", at("2026-12-19T21:00")),
        ("à 8h ce soir", at("2026-12-19T20:00")),
        ("dans 2h", at("2026-12-19T12:00")),
        ("dans 20 minutes", at("2026-12-19T10:20")),
        ("in 2 hours", at("2026-12-19T12:00")),
        ("dans 3 jours", date(2026, 12, 22)),
        ("dans 2 semaines", date(2027, 1, 2)),
        ("le 3 janvier à 15h", at("2027-01-03T15:00")),
        ("1er janvier", date(2027, 1, 1)),
        ("january 3", date(2027, 1, 3)),
        ("le 31", date(2026, 12, 31)),
        ("29/12 14h", at("2026-12-29T14:00")),
        ("avant vendredi", date(2026, 12, 25)),
        ("vendredi prochain", None),
        ("la semaine prochaine", None),
        ("noël", None),
        ("25h", None),
        ("le 31 février", None),
    ],
)
def test_resolve_when(words: str, expected: datetime | date | None) -> None:
    assert resolve_when(words, SAT) == expected


def test_weekday_time_already_past_is_next_week() -> None:
    monday = datetime(2026, 12, 21, 10, 0, tzinfo=TZ)
    assert resolve_when("lundi 9h", monday) == at("2026-12-28T09:00")
    assert resolve_when("lundi 11h", monday) == at("2026-12-21T11:00")


def test_dst() -> None:
    # Spring forward (29 March 2026 is the last Sunday) and fall back (25 October 2026).
    before_spring = datetime(2026, 3, 28, 12, 0, tzinfo=TZ)
    r = resolve_when("demain 9h", before_spring)
    assert isinstance(r, datetime) and r.utcoffset() is not None
    assert r.utcoffset().total_seconds() == 7200  # type: ignore[union-attr]
    before_fall = datetime(2026, 10, 24, 12, 0, tzinfo=TZ)
    r = resolve_when("demain 9h", before_fall)
    assert isinstance(r, datetime) and r.utcoffset().total_seconds() == 3600  # type: ignore[union-attr]
    # "dans 2h" across the spring-forward hole is real elapsed time.
    night = datetime(2026, 3, 29, 1, 30, tzinfo=TZ)
    r = resolve_when("dans 2h", night)
    assert isinstance(r, datetime) and r == at("2026-03-29T04:30")
    assert (r.astimezone(UTC) - night.astimezone(UTC)).total_seconds() == 7200
