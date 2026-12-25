"""Applies validated actions to the DB and the calendar: one audited batch per message.

The task row is the source of truth and `_sync` makes 🤖 Planning match it. Undo restores
the rows from the audit log, then syncs again (CLAUDE.md §5).
"""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any
from uuid import uuid4

import structlog
from pydantic import BaseModel, ValidationError
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.config import TZ
from app.domain.models import AuditLog, Batch, ListItem, Setting, Task, TaskStatus
from app.gcal.client import GCal
from app.gcal.mapping import event_span, fixed_event, is_our_fixed, task_event
from app.i18n import fr
from app.nlu.actions import (
    Action,
    AddListItem,
    CancelFixedEvent,
    ChangeOfPlans,
    CompleteTask,
    CreateFixedEvent,
    CreateTask,
    DeleteTask,
    Query,
    RemoveFromList,
    SetRoutine,
    UpdateTask,
)
from app.nlu.parser import OpenTask
from app.planner.plan import Routine

log = structlog.get_logger()
Db = sessionmaker[Session]

IN_CALENDAR = {TaskStatus.planned, TaskStatus.in_progress, TaskStatus.done}
UNPLANNED = {TaskStatus.inbox, TaskStatus.backlog, TaskStatus.someday}
OPEN = [TaskStatus.inbox, TaskStatus.backlog, TaskStatus.planned, TaskStatus.in_progress]
SNAP = (
    *("title", "status", "start", "day", "deadline", "estimate_min", "urgent", "important"),
    *("pinned", "block_min", "not_before", "postpone_count", "not_done_reason"),
)
EVENT_MIN = 60
CANCEL_DAYS = 60  # "supprime mes shifts" looks this far ahead for one-off events


def snap(t: Task) -> dict[str, Any]:
    out = {}
    for f in SNAP:
        v = getattr(t, f)
        out[f] = v.isoformat() if isinstance(v, date) else v  # datetime is a date too
    return out


def restore(t: Task, before: dict[str, Any]) -> None:
    """Back to a snapshot. The event id is left alone: `_sync` handles the calendar."""
    for f, v in before.items():
        if v is not None and f in ("start", "not_before"):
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
    plans: list[ChangeOfPlans] = field(default_factory=list)  # previewed, applied on ✅
    changed: bool = False


class Executor:
    def __init__(self, db: Db, gcal: GCal | None) -> None:
        self.db = db
        self.gcal = gcal
        self.plan_lock = asyncio.Lock()  # one replan at a time (messages + the 10-min loop)
        self.pending_deleted: list[int] = []  # deleted by hand, question not sent yet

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
            elif isinstance(a, ChangeOfPlans):
                out.plans.append(a)
            elif isinstance(a, CreateTask):
                line, tid = await self._create_task(out.batch_id, a, via, source)
            elif isinstance(a, CreateFixedEvent):
                line, tid = await self._create_fixed(out.batch_id, a, via, source)
            elif isinstance(a, CancelFixedEvent):
                line = await self._cancel_fixed(out.batch_id, a, source)
            elif isinstance(a, AddListItem):
                line = self._add_items(out.batch_id, a, source)
            elif isinstance(a, RemoveFromList):
                line = self._remove_items(out.batch_id, a, source)
            elif isinstance(a, SetRoutine):
                line = self._set_routine(out.batch_id, a, source)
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
                pinned=a.start is not None,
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
        end = a.end()
        eid = uuid4().hex
        try:
            if self.gcal is None or self.gcal.fixe_id is None:
                raise RuntimeError("📌 Fixe not configured")
            body = fixed_event(eid, a.title, a.start, end, weekly=a.weekly)
            await self.gcal.insert(body, self.gcal.fixe_id)
        except Exception:
            # Kept as a task so nothing is lost; its line says it isn't in the calendar.
            log.exception("gcal_fixed_failed")
            minutes = int((end.timestamp() - a.start.timestamp()) // 60)  # real minutes (DST)
            task = CreateTask(title=a.title, start=a.start, duration_min=minutes)
            return await self._create_task(bid, task, via, source)
        with self.db.begin() as s:
            after = {"title": a.title, "start": a.start.isoformat()}
            self._audit(s, bid, source, "fixed_event", eid, a, None, after)
        return fr.fixed_line(a.title, a.start, end, a.weekly), None

    async def _cancel_fixed(self, bid: int, a: CancelFixedEvent, source: str) -> str:
        if self.gcal is None or self.gcal.fixe_id is None:
            return fr.CALENDAR_NOT_CONFIGURED
        fixe = self.gcal.fixe_id
        lo = datetime.combine(a.day, time(0), TZ) if a.day else datetime.now(TZ)
        hi = lo + (timedelta(days=1) if a.day else timedelta(days=CANCEL_DAYS))
        word = a.title.strip().lower()

        def wanted(ev: dict[str, Any]) -> bool:
            span = event_span(ev)
            if not (is_our_fixed(ev) and word in ev.get("summary", "").lower()):
                return False
            # "pas mardi": what starts Tuesday, not Monday's night shift ending Tuesday 05:25
            return a.day is None or (span is not None and span[0].astimezone(TZ).date() == a.day)

        hits = [ev for ev in await self.gcal.events_between(lo, hi) if wanted(ev)]
        gone: list[tuple[str, datetime | None, bool]] = []  # title, start, whole series
        series_done: set[str] = set()
        for ev in hits:
            series = ev.get("recurringEventId")
            target = ev
            if series and not a.day:  # "supprime mes shifts": the weekly series itself, once
                if series in series_done:
                    continue
                series_done.add(series)
                target = await self.gcal.get(series, fixe) or ev
            await self.gcal.delete_ours(target["id"], fixe)
            keep = {
                k: target[k]
                for k in ("summary", "start", "end", "recurrence", "extendedProperties")
                if k in target
            }
            with self.db.begin() as s:
                self._audit(s, bid, source, "fixed_event", target["id"], a, {"body": keep}, None)
            span = event_span(ev)
            gone.append(
                (ev.get("summary", ""), span[0] if span else None, bool(series and not a.day))
            )
        return fr.cancelled_line(a.title, gone)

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

    def routine(self) -> Routine:
        return Routine.model_validate(self.setting("routine") or {})

    def _set_routine(self, bid: int, a: SetRoutine, source: str) -> str:
        before = self.setting("routine")
        new = a.model_dump(exclude={"type"}, exclude_none=True, mode="json")
        try:
            r = Routine.model_validate({**self.routine().model_dump(mode="json"), **new})
        except ValidationError:
            return fr.ROUTINE_INVALID
        with self.db.begin() as s:
            s.merge(Setting(key="routine", value=r.model_dump(mode="json")))
            self._audit(s, bid, source, "setting", "routine", a, {"value": before}, None)
        return fr.routine_line(r)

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
                self._set(task_id, gcal_event_id=eid, gcal_ok=False)
            await self.gcal.upsert(task_event(eid, t.id, t.title, t.start.astimezone(TZ), t.end))
            if not t.gcal_ok:
                self._set(task_id, gcal_ok=True)
        elif t.gcal_event_id:
            if self.gcal is None:
                return False
            await self.gcal.delete_ours(t.gcal_event_id)
            self._set(task_id, gcal_event_id=None, gcal_ok=False)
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
        elif row.entity == "setting":
            with self.db.begin() as s:
                old = (row.before or {}).get("value")
                if old is None:
                    s.execute(delete(Setting).where(Setting.key == row.entity_id))
                else:
                    s.merge(Setting(key=row.entity_id, value=old))
        elif row.entity == "fixed_event":
            if not (self.gcal and self.gcal.fixe_id):
                return
            if row.before is None:  # we created it: remove it
                await self.gcal.delete_ours(row.entity_id, self.gcal.fixe_id)
            else:  # we removed it: put a copy back (new id: Google keeps the old one deleted)
                body = {**row.before["body"], "id": uuid4().hex}
                await self.gcal.insert(body, self.gcal.fixe_id)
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
        """The newest batch of the user's that isn't undone yet (for /undo): not the planner's."""
        with self.db() as s:
            changed = select(AuditLog.batch_id).where(AuditLog.source.in_(["user", "llm"]))
            return s.scalars(
                select(Batch)
                .where(Batch.undone.is_(False), Batch.id.in_(changed))
                .order_by(Batch.id.desc())
                .limit(1)
            ).first()

    def batch_actions(self, batch_id: int) -> list[dict[str, Any]]:
        """What the LLM proposed in that batch (for a /probleme ticket)."""
        with self.db() as s:
            q = select(AuditLog.action).where(AuditLog.batch_id == batch_id).order_by(AuditLog.id)
            out, seen = [], set()
            for action in s.scalars(q).all():
                key = repr(action)  # one action can touch several rows (3 list items)
                if action and key not in seen:
                    seen.add(key)
                    out.append({k: v for k, v in action.items() if v not in (None, False, "", [])})
            return out

    def batch_by_reply(self, msg_id: int) -> Batch | None:
        with self.db() as s:
            return s.scalars(select(Batch).where(Batch.reply_msg_id == msg_id)).first()

    def set_reply(self, batch_id: int, msg_id: int) -> None:
        with self.db.begin() as s:
            s.execute(update(Batch).where(Batch.id == batch_id).values(reply_msg_id=msg_id))

    # --- planner ------------------------------------------------------------------------

    def plannable(self) -> list[Task]:
        """Tasks the planner places or must avoid (pinned ones)."""
        with self.db() as s:
            q = select(Task).where(Task.status.in_([TaskStatus.backlog, TaskStatus.planned]))
            return list(s.scalars(q).all())

    def in_calendar_between(self, lo: datetime, hi: datetime) -> list[Task]:
        with self.db() as s:
            q = select(Task).where(
                Task.status.in_([TaskStatus.planned, TaskStatus.in_progress]),
                Task.gcal_event_id.is_not(None),
                Task.start >= lo,
                Task.start < hi,
            )
            return list(s.scalars(q).all())

    async def place(self, got: dict[int, datetime | None], minutes: dict[int, int]) -> list[int]:
        """Apply the planner's output (audited as one 'planner' batch). Returns what changed."""
        changed: list[int] = []
        bid: int | None = None
        for tid, start in got.items():
            with self.db.begin() as s:
                t = s.get(Task, tid)
                if t is None or t.pinned:
                    continue
                block = minutes[tid] if start else None
                if t.start == start and (start is None or t.block_min == block):
                    continue
                if bid is None:
                    bid = self._new_batch("(planner)")
                before = snap(t)
                t.start, t.block_min = start, block
                t.status = TaskStatus.planned if start else TaskStatus.backlog
                self._audit(s, bid, "planner", "task", t.id, None, before, snap(t))
            changed.append(tid)
            await self._sync_safe(tid)
        return changed

    def user_moved(self, task_id: int, start: datetime, end: datetime) -> None:
        """Hugo moved our event in his calendar app: keep his time, never move it again."""
        minutes = max(5, int((end - start).total_seconds() // 60))
        self._sync_edit(task_id, start=start, block_min=minutes, pinned=True)

    def user_deleted(self, task_id: int) -> None:
        """Our event was deleted by hand: out of the planner until they say (inbox + question)."""
        self._sync_edit(
            task_id,
            status=TaskStatus.inbox,
            start=None,
            pinned=False,
            gcal_event_id=None,
            gcal_ok=False,
        )

    def _sync_edit(self, task_id: int, **values: Any) -> None:
        bid = self._new_batch("(calendar edit)")
        with self.db.begin() as s:
            t = s.get(Task, task_id)
            if t is None:
                return
            before = snap(t)
            for k, v in values.items():
                setattr(t, k, v)
            self._audit(s, bid, "sync", "task", t.id, None, before, snap(t))

    async def requeue(self, task_id: int) -> int | None:
        """Back to the planner (e.g. 'replan it' after deleting its event)."""
        bid = self._new_batch("(requeue)")

        def mutate(t: Task) -> None:
            t.status, t.start, t.pinned = TaskStatus.backlog, None, False

        _, tid = await self._change(bid, task_id, None, "user", mutate)
        return bid if tid else None

    async def not_done(self, task_id: int, reason: str, now: datetime) -> int | None:
        """❌ Pas fait: free its slot, replan it later. Returns the batch (for undo)."""
        bid = self._new_batch(f"(not done: {reason})")

        def mutate(t: Task) -> None:
            t.not_before = max(now, t.end or now)
            t.postpone_count += 1
            t.not_done_reason = reason
            t.start, t.block_min, t.pinned = None, None, False
            t.status = TaskStatus.backlog

        _, tid = await self._change(bid, task_id, None, "user", mutate)
        return bid if tid else None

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

    def get_tasks(self, ids: list[int]) -> dict[int, Task]:
        with self.db() as s:
            return {t.id: t for t in s.scalars(select(Task).where(Task.id.in_(ids))).all()}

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
            t.start, t.day, t.pinned, t.block_min = a.start, None, True, None
        elif a.day and t.start and t.pinned:  # same time, other day
            t.start = datetime.combine(a.day, t.start.astimezone(TZ).time(), TZ)
        elif a.day:  # the planner finds a time that day
            t.day, t.start = a.day, None
            if t.status == TaskStatus.planned:
                t.status = TaskStatus.backlog
        if a.duration_min:
            t.block_min = None  # recomputed from the new estimate
        if t.start and t.status in UNPLANNED:
            t.status = TaskStatus.planned

    return mutate
