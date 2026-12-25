from datetime import date, datetime
from typing import Any

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.bot.executor import Executor
from app.config import TZ
from app.db.session import Base
from app.domain.models import ListItem, Task, TaskStatus
from app.i18n import fr
from app.nlu import actions as A


class FakeGCal:
    fixe_id = "fixe"

    def __init__(self) -> None:
        self.events: dict[tuple[str, str], dict[str, Any]] = {}

    async def insert(self, body: dict[str, Any], calendar: str | None = None) -> None:
        self.events.setdefault((calendar or "planning", body["id"]), body)

    async def upsert(self, body: dict[str, Any]) -> None:
        self.events[("planning", body["id"])] = body

    async def delete_ours(self, event_id: str, calendar: str | None = None) -> None:
        self.events.pop((calendar or "planning", event_id), None)


@pytest.fixture
def ex() -> Executor:
    engine = create_engine("sqlite://", poolclass=StaticPool)
    Base.metadata.create_all(engine)
    gcal: Any = FakeGCal()
    return Executor(sessionmaker(engine, expire_on_commit=False), gcal)


def at(s: str) -> datetime:
    return datetime.fromisoformat(s).replace(tzinfo=TZ)


def events(ex: Executor) -> dict[tuple[str, str], dict[str, Any]]:
    gcal: Any = ex.gcal
    return gcal.events  # type: ignore[no-any-return]


async def test_one_message_many_items_one_undo(ex: Executor) -> None:
    out = await ex.apply(
        [
            A.AddListItem(items=["savon", "lait"]),
            A.CreateTask(title="Appeler la banque", day=date(2026, 12, 20)),
            A.CreateFixedEvent(title="Dentiste", start=at("2026-12-25T10:00")),
            A.CreateTask(title="Gym", start=at("2026-12-20T08:00"), duration_min=45),
        ],
        "…",
    )
    assert out.changed and len(out.lines) == 4
    assert {cal for cal, _ in events(ex)} == {"fixe", "planning"}
    gym = ex.get_task(out.ids[3])  # type: ignore[arg-type]
    assert gym and gym.status == TaskStatus.planned and gym.end == at("2026-12-20T08:45")
    assert [i.text for i in ex.list_items("Courses")] == ["savon", "lait"]

    assert await ex.undo(out.batch_id)
    assert events(ex) == {} and ex.list_items("courses") == []
    assert ex.get_task(out.ids[1]) is None  # type: ignore[arg-type]
    assert not await ex.undo(out.batch_id)  # double tap


async def test_undo_restores_a_deleted_task_and_its_event(ex: Executor) -> None:
    made = await ex.apply(
        [A.CreateTask(title="Laver la voiture", start=at("2026-12-20T10:00"))], "…"
    )
    tid = made.ids[0]
    assert tid is not None
    old_event = ex.get_task(tid).gcal_event_id  # type: ignore[union-attr]

    gone = await ex.apply([A.DeleteTask(task_id=tid)], "laisse tomber")
    t = ex.get_task(tid)
    assert t and t.status == TaskStatus.dropped and t.gcal_event_id is None and events(ex) == {}

    await ex.undo(gone.batch_id)
    t = ex.get_task(tid)
    assert t and t.status == TaskStatus.planned and t.start == at("2026-12-20T10:00")
    assert t.gcal_event_id and t.gcal_event_id != old_event  # a fresh id: Google keeps deleted ids
    assert list(events(ex)) == [("planning", t.gcal_event_id)]


async def test_update_moves_the_event_and_undo_moves_it_back(ex: Executor) -> None:
    tid = (await ex.apply([A.CreateTask(title="Vélo", day=date(2026, 12, 20))], "…")).ids[0]
    assert tid is not None and events(ex) == {}  # a day without a time: not in the calendar

    moved = await ex.apply([A.UpdateTask(task_id=tid, start=at("2026-12-24T10:00"))], "…")
    t = ex.get_task(tid)
    assert t and t.status == TaskStatus.planned and t.day is None and len(events(ex)) == 1

    await ex.undo(moved.batch_id)
    t = ex.get_task(tid)
    assert t and t.status == TaskStatus.backlog and t.day == date(2026, 12, 20)
    assert t.start is None and events(ex) == {}


async def test_complete_and_unknown_task(ex: Executor) -> None:
    tid = (await ex.apply([A.CreateTask(title="Impôts")], "…")).ids[0]
    assert tid is not None
    out = await ex.apply([A.CompleteTask(task_id=tid), A.CompleteTask(task_id=999)], "…")
    assert ex.get_task(tid).status == TaskStatus.done  # type: ignore[union-attr]
    assert out.lines[1] == fr.TASK_NOT_FOUND


async def test_calendar_down_keeps_everything(ex: Executor) -> None:
    class Down(FakeGCal):
        async def insert(self, body: dict[str, Any], calendar: str | None = None) -> None:
            raise RuntimeError("down")

        async def upsert(self, body: dict[str, Any]) -> None:
            raise RuntimeError("down")

    ex.gcal = Down()  # type: ignore[assignment]
    out = await ex.apply(
        [A.CreateFixedEvent(title="Dentiste", start=at("2026-12-25T10:00"))], "dentiste"
    )
    t = ex.get_task(out.ids[0])  # type: ignore[arg-type]
    assert t and t.title == "Dentiste" and t.start == at("2026-12-25T10:00")  # kept as a task
    assert out.lines[0] and "Pas dans le calendrier" in out.lines[0]


async def test_capture_and_drop_placeholder(ex: Executor) -> None:
    raw = await ex.capture("bla bla", "voice")
    pid = raw.ids[0]
    assert pid is not None and ex.get_task(pid).status == TaskStatus.inbox  # type: ignore[union-attr]
    ans = await ex.apply([A.AddListItem(items=["pain"])], "bla bla + réponse", drop=pid)
    assert ex.get_task(pid).status == TaskStatus.dropped  # type: ignore[union-attr]
    await ex.undo(ans.batch_id)
    assert ex.get_task(pid).status == TaskStatus.inbox  # type: ignore[union-attr]
    with ex.db() as s:
        assert s.query(ListItem).count() == 0 and s.query(Task).count() == 1


async def test_remove_items_or_whole_list_and_undo(ex: Executor) -> None:
    await ex.apply([A.AddListItem(items=["2 litres de lait", "pain", "savon"])], "…")
    await ex.apply([A.AddListItem(list_name="bricolage", items=["vis"])], "…")

    one = await ex.apply([A.RemoveFromList(items=["Lait"])], "…")
    assert [i.text for i in ex.list_items("courses")] == ["pain", "savon"]
    whole = await ex.apply([A.RemoveFromList()], "…")
    assert ex.list_items("courses") == [] and "courses" not in ex.list_names()
    assert [i.text for i in ex.list_items("bricolage")] == ["vis"]  # other lists untouched
    vis = await ex.apply([A.RemoveFromList(items=["vis"])], "…")  # not in courses: found anyway
    assert ex.list_items("bricolage") == [] and "bricolage" in (vis.lines[0] or "")
    assert await ex.undo(vis.batch_id)

    assert await ex.undo(whole.batch_id) and await ex.undo(one.batch_id)
    assert [i.text for i in ex.list_items("courses")] == ["2 litres de lait", "pain", "savon"]
    nothing = await ex.apply([A.RemoveFromList(list_name="pharmacie")], "…")
    assert not nothing.changed


async def test_batch_actions_once_each(ex: Executor) -> None:
    out = await ex.apply([A.AddListItem(items=["pain", "lait"]), A.CreateTask(title="X")], "…")
    types = [a["type"] for a in ex.batch_actions(out.batch_id)]
    assert types == ["add_list_item", "create_task"]  # 2 items, 1 action
