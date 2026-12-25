"""Applies validated actions to the DB and the calendar: one audited batch per message.

The task row is the source of truth and `_sync` makes 🤖 Planning match it. Undo restores
the rows from the audit log, then syncs again (CLAUDE.md §5).
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any
from uuid import uuid4

import structlog
from pydantic import BaseModel
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.config import TZ
from app.domain.models import AuditLog, Batch, ListItem, Setting, Task, TaskStatus
from app.gcal.client import GCal
from app.gcal.mapping import fixed_event, task_event
from app.i18n import fr
from app.nlu.actions import (
    Action,
    AddListItem,
    CompleteTask,
    CreateFixedEvent,
    CreateTask,
    DeleteTask,
    Query,
    RemoveFromList,
    UpdateTask,
)
from app.nlu.parser import OpenTask

log = structlog.get_logger()
Db = sessionmaker[Session]

IN_CALENDAR = {TaskStatus.planned, TaskStatus.in_progress, TaskStatus.done}
UNPLANNED = {TaskStatus.inbox, TaskStatus.backlog, TaskStatus.someday}
OPEN = [TaskStatus.inbox, TaskStatus.backlog, TaskStatus.planned, TaskStatus.in_progress]
SNAP = ("title", "status", "start", "day", "deadline", "estimate_min", "urgent", "important")
EVENT_MIN = 60


def snap(t: Task) -> dict[str, Any]:
    out = {}
    for f in SNAP:
        v = getattr(t, f)
        out[f] = v.isoformat() if isinstance(v, date) else v  # datetime is a date too
    return out


def restore(t: Task, before: dict[str, Any]) -> None:
    """Back to a snapshot. The event id is left alone: `_sync` handles the calendar."""
    for f, v in before.items():
        if v is not None and f == "start":
            v = datetime.fromisoformat(v)
        elif v is not None and f in ("day", "deadline"):
            v = date.fromisoformat(v)
        elif f == "status":
            v = TaskStatus(v)
        setattr(t, f, v)


def list_key(name: str) -> str:
    return name.strip().lower().replace(":", " ")[:24] or "courses"  # ":" breaks callback data


@dataclass
class Outcome:
    batch_id: int
    lines: list[str | None] = field(default_factory=list)  # one per action, None for queries
    ids: list[int | None] = field(default_factory=list)  # task id per action, if any
    queries: list[Query] = field(default_factory=list)
    changed: bool = False


class Executor:
    def __init__(self, db: Db, gcal: GCal | None) -> None:
        self.db = db
        self.gcal = gcal

    # --- applying ---------------------------------------------------------------------

    async def apply(
        self,
        actions: list[Action],
        text: str,
        via: str = "text",
        source: str = "llm",
        drop: int | None = None,
    ) -> Outcome:
        """`drop`: an inbox placeholder (question answered, date picked) to retire."""
        out = Outcome(self._new_batch(text))
        for a in actions:
            line, tid = None, None
            if isinstance(a, Query):
                out.queries.append(a)
            elif isinstance(a, CreateTask):
                line, tid = await self._create_task(out.batch_id, a, via, source)
            elif isinstance(a, CreateFixedEvent):
                line, tid = await self._create_fixed(out.batch_id, a, via, source)
            elif isinstance(a, AddListItem):
                line = self._add_items(out.batch_id, a, source)
            elif isinstance(a, RemoveFromList):
                line = self._remove_items(out.batch_id, a, source)
            elif isinstance(a, CompleteTask):
                line, tid = await self._change(out.batch_id, a.task_id, a, source, _done)
            elif isinstance(a, DeleteTask):
                line, tid = await self._change(out.batch_id, a.task_id, a, source, _dropped)
            elif isinstance(a, UpdateTask):
                line, tid = await self._change(out.batch_id, a.task_id, a, source, _update(a))
            out.lines.append(line)
            out.ids.append(tid)
        if drop is not None:
            await self._change(out.batch_id, drop, None, source, _dropped)
        with self.db() as s:
            n = s.scalar(select(func.count()).where(AuditLog.batch_id == out.batch_id))
        out.changed = bool(n)
        return out

    async def capture(self, text: str, via: str) -> Outcome:
        """Raw text straight to the inbox, no LLM: nothing is ever lost."""
        bid = self._new_batch(text)
        with self.db.begin() as s:
            t = Task(title=text, status=TaskStatus.inbox, created_via=via)
            s.add(t)
            s.flush()
            self._audit(s, bid, "user", "task", t.id, None, None, snap(t))
        return Outcome(bid, ids=[t.id], changed=True)

    def _new_batch(self, text: str) -> int:
        with self.db.begin() as s:
            b = Batch(text=text)
            s.add(b)
            s.flush()
            return b.id

    @staticmethod
    def _audit(
        s: Session,
        bid: int,
        source: str,
        entity: str,
        entity_id: int | str,
        action: BaseModel | None,
        before: dict[str, Any] | None,
        after: dict[str, Any] | None,
    ) -> None:
        dumped = None if action is None else action.model_dump(mode="json")
        s.add(
            AuditLog(
                batch_id=bid,
                source=source,
                entity=entity,
                entity_id=str(entity_id),
                action=dumped,
                before=before,
                after=after,
            )
        )

    async def _create_task(self, bid: int, a: CreateTask, via: str, source: str) -> tuple[str, int]:
        if a.someday:
            status = TaskStatus.someday
        else:
            status = TaskStatus.planned if a.start else TaskStatus.backlog
        with self.db.begin() as s:
            t = Task(
                title=a.title.strip(),
                status=status,
                created_via=via,
                start=a.start,
                day=None if a.start else a.day,
                deadline=a.deadline,
                estimate_min=a.duration_min,
                urgent=a.urgent,
                important=a.important,
                context=a.context,
            )
            s.add(t)
            s.flush()
            self._audit(s, bid, source, "task", t.id, a, None, snap(t))
        ok = await self._sync_safe(t.id)
        return fr.task_line(self._task(t.id), ok), t.id

    async def _create_fixed(
        self, bid: int, a: CreateFixedEvent, via: str, source: str
    ) -> tuple[str, int | None]:
        end = a.start + timedelta(minutes=a.duration_min or EVENT_MIN)
        eid = uuid4().hex
        try:
            if self.gcal is None or self.gcal.fixe_id is None:
                raise RuntimeError("📌 Fixe not configured")
            await self.gcal.insert(fixed_event(eid, a.title, a.start, end), self.gcal.fixe_id)
        except Exception:
            # Kept as a task so nothing is lost; its line says it isn't in the calendar.
            log.exception("gcal_fixed_failed")
            task = CreateTask(title=a.title, start=a.start, duration_min=a.duration_min)
            return await self._create_task(bid, task, via, source)
        with self.db.begin() as s:
            after = {"title": a.title, "start": a.start.isoformat()}
            self._audit(s, bid, source, "fixed_event", eid, a, None, after)
        return fr.fixed_line(a.title, a.start, end), None

    def _add_items(self, bid: int, a: AddListItem, source: str) -> str:
        name = list_key(a.list_name)
        items = [i.strip() for i in a.items if i.strip()]
        with self.db.begin() as s:
            for text in items:
                item = ListItem(list_name=name, text=text)
                s.add(item)
                s.flush()
                self._audit(s, bid, source, "list_item", item.id, a, None, {"text": text})
        return fr.items_line(name, items)

    def _remove_items(self, bid: int, a: RemoveFromList, source: str) -> str:
        name = list_key(a.list_name)
        wanted = [w.strip().lower() for w in a.items if w.strip()]
        with self.db.begin() as s:

            def matching(q: Any) -> list[ListItem]:
                rows = s.scalars(q.order_by(ListItem.id)).all()
                return [i for i in rows if not wanted or any(w in i.text.lower() for w in wanted)]

            gone = matching(select(ListItem).where(ListItem.list_name == name))
            if wanted and not gone:  # the LLM can't see which list holds "les vis"
                gone = matching(select(ListItem))
            name = gone[0].list_name if gone else name
            texts = [i.text for i in gone]
            for i in gone:
                before = {"list_name": i.list_name, "text": i.text, "checked": i.checked}
                self._audit(s, bid, source, "list_item", i.id, a, before, None)
                s.delete(i)
        return fr.removed_line(name, texts, whole=not wanted)

    async def _change(
        self,
        bid: int,
        task_id: int,
        a: BaseModel | None,
        source: str,
        mutate: Callable[[Task], None],
    ) -> tuple[str, int | None]:
        with self.db.begin() as s:
            t = s.get(Task, task_id)
            if t is None or t.status == TaskStatus.dropped:
                return fr.TASK_NOT_FOUND, None
            before = snap(t)
            mutate(t)
            self._audit(s, bid, source, "task", t.id, a, before, snap(t))
        ok = await self._sync_safe(task_id)
        t = self._task(task_id)
        if isinstance(a, CompleteTask):
            return fr.done_line(t.title), task_id
        if isinstance(a, DeleteTask):
            return fr.dropped_line(t.title), task_id
        return fr.task_line(t, ok, updated=True), task_id

    # --- calendar ---------------------------------------------------------------------

    async def _sync(self, task_id: int) -> bool:
        """Make 🤖 Planning match the task row.

        False: calendar not configured. Raises on API errors.
        """
        t = self._task(task_id)
        if t.status in IN_CALENDAR and t.start is not None and t.end is not None:
            if self.gcal is None:
                return False
            eid = t.gcal_event_id or uuid4().hex
            if t.gcal_event_id is None:  # saved before the call, so a retry reuses it
                self._set(task_id, gcal_event_id=eid)
            await self.gcal.upsert(task_event(eid, t.id, t.title, t.start.astimezone(TZ), t.end))
        elif t.gcal_event_id:
            if self.gcal is None:
                return False
            await self.gcal.delete_ours(t.gcal_event_id)
            self._set(task_id, gcal_event_id=None)
        return True

    async def _sync_safe(self, task_id: int) -> bool:
        try:
            return await self._sync(task_id)
        except Exception:
            # ponytail: no retry; the row keeps its event id, so the next sync heals it.
            log.exception("gcal_sync_failed", task_id=task_id)
            return False

    # --- undo ---------------------------------------------------------------------------

    async def undo(self, batch_id: int) -> bool:
        """False if already undone. Each revert is idempotent, so a failed undo can be retried."""
        with self.db.begin() as s:
            claimed = s.execute(
                update(Batch)
                .where(Batch.id == batch_id, Batch.undone.is_(False))
                .values(undone=True)
            )
            if not claimed.rowcount:  # type: ignore[attr-defined]
                return False
            rows = s.scalars(
                select(AuditLog).where(AuditLog.batch_id == batch_id).order_by(AuditLog.id.desc())
            ).all()
        try:
            for row in rows:
                await self._revert(row)
        except Exception:
            with self.db.begin() as s:
                s.execute(update(Batch).where(Batch.id == batch_id).values(undone=False))
            raise
        return True

    async def _revert(self, row: AuditLog) -> None:
        if row.entity == "list_item":
            with self.db.begin() as s:
                iid = int(row.entity_id)
                if row.before is None:  # added: remove it
                    s.execute(delete(ListItem).where(ListItem.id == iid))
                elif s.get(ListItem, iid) is None:  # removed: put it back
                    s.add(ListItem(id=iid, **row.before))
        elif row.entity == "fixed_event":
            if self.gcal and self.gcal.fixe_id:
                await self.gcal.delete_ours(row.entity_id, self.gcal.fixe_id)
        elif row.before is None:  # a task we created
            with self.db() as s:
                t = s.get(Task, int(row.entity_id))
            if t is None:
                return
            if t.gcal_event_id and self.gcal:
                await self.gcal.delete_ours(t.gcal_event_id)
            with self.db.begin() as s:
                s.execute(delete(Task).where(Task.id == t.id))
        else:
            with self.db.begin() as s:
                t = s.get(Task, int(row.entity_id))
                if t is None:
                    return
                restore(t, row.before)
            await self._sync(t.id)

    def last_batch(self) -> Batch | None:
        """The newest batch that changed something and isn't undone yet (for /undo)."""
        with self.db() as s:
            changed = select(AuditLog.batch_id)
            return s.scalars(
                select(Batch)
                .where(Batch.undone.is_(False), Batch.id.in_(changed))
                .order_by(Batch.id.desc())
                .limit(1)
            ).first()

    def batch_by_reply(self, msg_id: int) -> Batch | None:
        with self.db() as s:
            return s.scalars(select(Batch).where(Batch.reply_msg_id == msg_id)).first()

    def set_reply(self, batch_id: int, msg_id: int) -> None:
        with self.db.begin() as s:
            s.execute(update(Batch).where(Batch.id == batch_id).values(reply_msg_id=msg_id))

    # --- reads --------------------------------------------------------------------------

    def _task(self, task_id: int) -> Task:
        with self.db() as s:
            t = s.get(Task, task_id)
        assert t is not None
        return t

    def _set(self, task_id: int, **values: Any) -> None:
        with self.db.begin() as s:
            s.execute(update(Task).where(Task.id == task_id).values(**values))

    def setting(self, key: str) -> Any:
        with self.db() as s:
            row = s.get(Setting, key)
            return None if row is None else row.value

    def set_setting(self, key: str, value: Any) -> None:
        with self.db.begin() as s:
            s.merge(Setting(key=key, value=value))

    def get_task(self, task_id: int) -> Task | None:
        with self.db() as s:
            return s.get(Task, task_id)

    def open_tasks(self, limit: int = 30) -> list[OpenTask]:
        """Minimum context for the LLM: the newest open tasks (CLAUDE.md §8 privacy)."""
        with self.db() as s:
            tasks = s.scalars(
                select(Task).where(Task.status.in_(OPEN)).order_by(Task.id.desc()).limit(limit)
            ).all()
        return [(t.id, t.title, t.start or t.day) for t in tasks]

    def tasks(self, status: TaskStatus, limit: int = 20) -> list[Task]:
        with self.db() as s:
            q = select(Task).where(Task.status == status).order_by(Task.id.desc()).limit(limit)
            return list(s.scalars(q).all())

    def todo_on(self, day: date) -> list[Task]:
        """Tasks for that day that have no time yet."""
        with self.db() as s:
            q = select(Task).where(Task.day == day, Task.start.is_(None), Task.status.in_(OPEN))
            return list(s.scalars(q).all())

    def list_names(self) -> list[str]:
        with self.db() as s:
            return list(s.scalars(select(ListItem.list_name).distinct()).all())

    def lists_overview(self) -> list[tuple[str, int]]:
        with self.db() as s:
            q = (
                select(ListItem.list_name, func.count())
                .where(ListItem.checked.is_(False))
                .group_by(ListItem.list_name)
            )
            return [(name, n) for name, n in s.execute(q).all()]

    def list_items(self, name: str) -> list[ListItem]:
        with self.db() as s:
            q = select(ListItem).where(ListItem.list_name == list_key(name)).order_by(ListItem.id)
            return list(s.scalars(q).all())

    def toggle_item(self, item_id: int) -> str | None:
        """Check/uncheck; returns the item's list name."""
        with self.db.begin() as s:
            item = s.get(ListItem, item_id)
            if item is None:
                return None
            item.checked = not item.checked
            return item.list_name

    def clear_checked(self, name: str) -> None:
        with self.db.begin() as s:
            cond = (ListItem.list_name == list_key(name), ListItem.checked.is_(True))
            s.execute(delete(ListItem).where(*cond))


def _done(t: Task) -> None:
    t.status = TaskStatus.done


def _dropped(t: Task) -> None:
    t.status = TaskStatus.dropped


def _update(a: UpdateTask) -> Callable[[Task], None]:
    def mutate(t: Task) -> None:
        if a.title:
            t.title = a.title
        if a.duration_min:
            t.estimate_min = a.duration_min
        if a.deadline:
            t.deadline = a.deadline
        if a.start:
            t.start, t.day = a.start, None
        elif a.day and t.start:  # same time, other day
            t.start = datetime.combine(a.day, t.start.astimezone(TZ).time(), TZ)
        elif a.day:
            t.day = a.day
        if t.start and t.status in UNPLANNED:
            t.status = TaskStatus.planned

    return mutate
