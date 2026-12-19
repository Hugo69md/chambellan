from datetime import datetime
from types import SimpleNamespace
from typing import Any

import pytest

from app.config import TZ
from app.gcal.client import GCal
from app.gcal.mapping import event_span, is_movable, is_ours, task_event


def ev(**private: str) -> dict[str, Any]:
    return {"extendedProperties": {"private": private}} if private else {}


def test_locked_rule() -> None:
    assert is_movable(ev(managed_by="assistant", locked="false"))
    assert not is_movable({})  # external event, no properties
    assert not is_movable({"extendedProperties": None})
    assert not is_movable(ev(managed_by="assistant", locked="true"))
    assert not is_movable(ev(managed_by="assistant"))  # locked missing
    assert not is_movable(ev(managed_by="someone-else", locked="false"))
    assert not is_movable(ev(locked="false"))


def test_task_event_is_ours_and_movable() -> None:
    start, end = datetime(2026, 11, 12, 18, tzinfo=TZ), datetime(2026, 11, 12, 19, tzinfo=TZ)
    body = task_event("abc123", 7, "Courses", start, end)
    assert is_ours(body) and is_movable(body)
    assert body["extendedProperties"]["private"]["task_id"] == "7"
    assert event_span(body) == (start, end)
    assert event_span({"start": {"date": "2026-11-12"}, "end": {"date": "2026-11-13"}}) is None


class FakeService:
    def __init__(self, event: dict[str, Any]) -> None:
        self.event = event
        self.deleted: list[str] = []

    def events(self) -> "FakeService":
        return self

    def get(self, calendarId: str, eventId: str) -> SimpleNamespace:  # noqa: N803
        return SimpleNamespace(execute=lambda: self.event)

    def delete(self, calendarId: str, eventId: str) -> SimpleNamespace:  # noqa: N803
        self.deleted.append(eventId)
        return SimpleNamespace(execute=lambda: None)


async def test_external_events_are_never_deleted() -> None:
    svc = FakeService({"summary": "Hugo's own event"})  # no assistant metadata
    with pytest.raises(PermissionError):
        await GCal(svc, "planning", ["planning"]).delete_ours("e1")
    assert svc.deleted == []


async def test_own_events_can_be_deleted() -> None:
    svc = FakeService(ev(managed_by="assistant", locked="false"))
    await GCal(svc, "planning", ["planning"]).delete_ours("e1")
    assert svc.deleted == ["e1"]
