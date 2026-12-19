from contextlib import suppress
from datetime import datetime, time, timedelta
from typing import Any
from uuid import uuid4

import structlog
from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.filters.callback_data import CallbackData
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import delete
from sqlalchemy.orm import Session, sessionmaker

from app.config import TZ
from app.domain.models import Task, TaskStatus
from app.domain.parse_add import parse_add
from app.gcal.client import GCal
from app.gcal.mapping import event_span, task_event
from app.i18n import fr

log = structlog.get_logger()
router = Router()
Db = sessionmaker[Session]


class Undo(CallbackData, prefix="undo"):
    task_id: int


def undo_kb(task_id: int) -> InlineKeyboardMarkup:
    button = InlineKeyboardButton(text=fr.UNDO_BUTTON, callback_data=Undo(task_id=task_id).pack())
    return InlineKeyboardMarkup(inline_keyboard=[[button]])


def save_task(db: Db, **fields: Any) -> Task:
    with db.begin() as s:
        task = Task(**fields)
        s.add(task)
    return task


@router.message(CommandStart())
async def start(message: Message) -> None:
    await message.answer(fr.START)


@router.message(Command("help"))
async def help_(message: Message) -> None:
    await message.answer(fr.HELP)


@router.message(Command("add"))
async def add(message: Message, command: CommandObject, db: Db, gcal: GCal | None) -> None:
    p = parse_add(command.args or "", datetime.now(TZ))
    if not p.title:
        await message.answer(fr.ADD_USAGE)
        return
    if p.start is None:
        task = save_task(db, title=p.title, status=TaskStatus.backlog, created_via="text")
        await message.answer(fr.added_backlog(p.title), reply_markup=undo_kb(task.id))
        return

    end = p.start + timedelta(minutes=p.duration_min)
    event_id = uuid4().hex  # saved before the API call, so a retry reuses it
    task = save_task(
        db,
        title=p.title,
        status=TaskStatus.planned,
        created_via="text",
        estimate_min=p.duration_min,
        gcal_event_id=event_id,
    )
    try:
        if gcal is None:
            raise RuntimeError("calendar not configured")
        await gcal.insert(task_event(event_id, task.id, p.title, p.start, end))
    except Exception:
        # ponytail: no automatic retry yet; the id is idempotent, so Phase 3 sync can re-insert.
        log.exception("gcal_insert_failed", task_id=task.id)
        await message.answer(fr.added_no_calendar(p.title), reply_markup=undo_kb(task.id))
        return
    await message.answer(fr.added_planned(p.title, p.start, end), reply_markup=undo_kb(task.id))


@router.message(Command("today"))
async def today(message: Message, gcal: GCal | None) -> None:
    await message.answer(await agenda(gcal, tomorrow=False))


@router.message(Command("tomorrow"))
async def tomorrow(message: Message, gcal: GCal | None) -> None:
    await message.answer(await agenda(gcal, tomorrow=True))


async def agenda(gcal: GCal | None, tomorrow: bool) -> str:
    if gcal is None:
        return fr.CALENDAR_NOT_CONFIGURED
    day = datetime.now(TZ).date() + timedelta(days=int(tomorrow))
    start = datetime.combine(day, time.min, TZ)
    end = datetime.combine(day + timedelta(days=1), time.min, TZ)
    try:
        events = await gcal.events_between(start, end)
    except Exception:
        log.exception("gcal_list_failed")
        return fr.CALENDAR_ERROR

    def sort_key(ev: dict[str, Any]) -> float:
        span = event_span(ev)
        return 0.0 if span is None else span[0].timestamp()  # all-day first

    lines = []
    for ev in sorted(events, key=sort_key):
        span = event_span(ev)
        when = (
            fr.ALL_DAY
            if span is None
            else f"{span[0].astimezone(TZ):%H:%M}–{span[1].astimezone(TZ):%H:%M}"
        )
        lines.append(f"{when}  {ev.get('summary', fr.NO_TITLE)}")
    return fr.agenda(tomorrow, day, lines)


@router.message(F.voice | F.audio | F.video_note)
async def voice(message: Message) -> None:
    await message.answer(fr.VOICE_SOON)


@router.message(F.text & ~F.text.startswith("/"))
async def capture(message: Message, db: Db) -> None:
    task = save_task(db, title=message.text, status=TaskStatus.inbox, created_via="text")
    await message.answer(fr.CAPTURED, reply_markup=undo_kb(task.id))


@router.callback_query(Undo.filter())
async def undo(cb: CallbackQuery, callback_data: Undo, db: Db, gcal: GCal | None) -> None:
    with db() as s:
        task = s.get(Task, callback_data.task_id)
    if task is None:
        await cb.answer(fr.ALREADY_UNDONE)
        return
    if task.gcal_event_id and gcal is not None:
        try:
            await gcal.delete_ours(task.gcal_event_id)
        except Exception:
            log.exception("gcal_delete_failed", task_id=task.id)
            await cb.answer(fr.UNDO_FAILED, show_alert=True)
            return
    with db.begin() as s:
        s.execute(delete(Task).where(Task.id == task.id))
    await cb.answer()
    if isinstance(cb.message, Message):
        with suppress(TelegramBadRequest):  # double tap: already edited
            await cb.message.edit_text(fr.UNDONE)
