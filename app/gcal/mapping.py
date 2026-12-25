"""Pure Google Calendar rules and event shapes (mypy --strict, fully tested)."""

from collections.abc import Mapping
from datetime import datetime
from typing import Any

MANAGED_BY = "assistant"


def _private(event: Mapping[str, Any]) -> dict[str, str]:
    ext = event.get("extendedProperties") or {}
    private: dict[str, str] = ext.get("private") or {}
    return private


def is_ours(event: Mapping[str, Any]) -> bool:
    return _private(event).get("managed_by") == MANAGED_BY


def is_movable(event: Mapping[str, Any]) -> bool:
    """The locked rule: movable only if the assistant manages it AND it is explicitly unlocked.

    External events, missing properties and locked=true are all immovable.
    """
    return is_ours(event) and _private(event).get("locked") == "false"


def _event(
    event_id: str, title: str, start: datetime, end: datetime, private: dict[str, str]
) -> dict[str, Any]:
    return {
        "id": event_id,
        "summary": title,
        "start": {"dateTime": start.isoformat(), "timeZone": "Europe/Paris"},
        "end": {"dateTime": end.isoformat(), "timeZone": "Europe/Paris"},
        "extendedProperties": {"private": {"managed_by": MANAGED_BY, **private}},
    }


def task_event(
    event_id: str, task_id: int, title: str, start: datetime, end: datetime
) -> dict[str, Any]:
    """Body for a flexible task block in 🤖 Planning. Our own id makes inserts idempotent."""
    private = {"task_id": str(task_id), "locked": "false", "kind": "task"}
    return _event(event_id, title, start, end, private)


def fixed_event(
    event_id: str, title: str, start: datetime, end: datetime, weekly: bool = False
) -> dict[str, Any]:
    """Body for a fixed event in 📌 Fixe (appointment, shift): ours, but locked."""
    body = _event(event_id, title, start, end, {"locked": "true", "kind": "fixed"})
    if weekly:
        body["recurrence"] = ["RRULE:FREQ=WEEKLY"]
    return body


def is_our_fixed(event: Mapping[str, Any]) -> bool:
    """A 📌 Fixe event the bot created (appointment, shift, block): the bot may remove it."""
    return is_ours(event) and _private(event).get("kind") != "task"


def task_id_of(event: Mapping[str, Any]) -> int | None:
    """The task behind one of our 🤖 Planning blocks."""
    p = _private(event)
    if not is_ours(event) or p.get("kind") != "task" or not p.get("task_id", "").isdigit():
        return None
    return int(p["task_id"])


def event_span(event: Mapping[str, Any]) -> tuple[datetime, datetime] | None:
    """Start/end of a timed event, None for an all-day event."""
    start, end = event["start"], event["end"]
    if "dateTime" not in start:
        return None
    return datetime.fromisoformat(start["dateTime"]), datetime.fromisoformat(end["dateTime"])
