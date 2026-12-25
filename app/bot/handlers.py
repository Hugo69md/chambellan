import asyncio
from contextlib import suppress
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import structlog
from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.filters.callback_data import CallbackData
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    ReplyParameters,
)
from aiogram.utils.chat_action import ChatActionSender

from app.bot.executor import Executor
from app.config import TZ
from app.domain.models import TaskStatus
from app.domain.parse_add import parse_add
from app.gcal.mapping import event_span
from app.i18n import fr
from app.nlu.actions import Clarify, CreateTask, Query
from app.nlu.llm_router import AllProvidersDown, LLMRouter
from app.nlu.parser import NotUnderstood, understand
from app.stt.groq import transcribe

log = structlog.get_logger()
router = Router()
# (user id, task id): question placeholders being answered (double taps). Task ids are per
# user DB, so the user id is part of the key.
_busy: set[tuple[int, int]] = set()


class UndoCb(CallbackData, prefix="ub"):
    batch_id: int


class EditCb(CallbackData, prefix="ed"):
    batch_id: int


class AnswerCb(CallbackData, prefix="ans"):
    task_id: int
    i: int


class CheckCb(CallbackData, prefix="ck"):
    item_id: int


class ClearCb(CallbackData, prefix="cl"):
    list_name: str


Rows = list[list[InlineKeyboardButton]]


def btn(text: str, data: CallbackData) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data.pack())


def batch_row(batch_id: int) -> list[InlineKeyboardButton]:
    return [
        btn(fr.EDIT_BUTTON, EditCb(batch_id=batch_id)),
        btn(fr.UNDO_BUTTON, UndoCb(batch_id=batch_id)),
    ]


async def send(bot: Bot, chat_id: int, text: str, rows: Rows, reply_to: int | None) -> Message:
    return await bot.send_message(
        chat_id,
        text,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows) if rows else None,
        reply_parameters=(
            ReplyParameters(message_id=reply_to, allow_sending_without_reply=True)
            if reply_to
            else None
        ),
    )


# --- the pipeline: text → NLU → executor → one compact summary (CLAUDE.md §7.1) ----------


async def handle(
    bot: Bot,
    chat_id: int,
    text: str,
    ex: Executor,
    llm: LLMRouter | None,
    *,
    via: str,
    reply_to: int | None = None,
    prefix: str = "",
    drop: int | None = None,
    can_ask: bool = True,
) -> None:
    """`drop`: an inbox placeholder this text answers. `can_ask`: one question at most."""
    try:
        if llm is None:
            raise AllProvidersDown
        async with ChatActionSender.typing(bot=bot, chat_id=chat_id):
            actions = await understand(
                llm, text, datetime.now(TZ), ex.open_tasks(), ex.list_names()
            )
    except AllProvidersDown:
        return await keep_raw(bot, chat_id, ex, text, via, reply_to, prefix + fr.AI_DOWN, drop)
    except NotUnderstood:
        return await keep_raw(
            bot, chat_id, ex, text, via, reply_to, prefix + fr.NOT_UNDERSTOOD, drop
        )

    ask = next((a for a in actions if isinstance(a, Clarify)), None)
    actions = [a for a in actions if not isinstance(a, Clarify)]
    if ask and can_ask and drop is None:
        out = await ex.capture(text, via)  # saved first, then asked (CLAUDE.md §1.1)
        tid = out.ids[0]
        assert tid is not None
        rows = [[btn(o[:60], AnswerCb(task_id=tid, i=i))] for i, o in enumerate(ask.options)]
        rows.append([btn(fr.UNDO_BUTTON, UndoCb(batch_id=out.batch_id))])
        msg = await send(bot, chat_id, prefix + fr.question(ask.question), rows, reply_to)
        ex.set_reply(out.batch_id, msg.message_id)
        return
    if not actions:
        return await keep_raw(
            bot, chat_id, ex, text, via, reply_to, prefix + fr.NOT_UNDERSTOOD, drop
        )

    out = await ex.apply(actions, text, via=via, drop=drop)
    lines = [line for line in out.lines if line]
    if lines:
        rows = [batch_row(out.batch_id)] if out.changed else []
        msg = await send(bot, chat_id, prefix + "\n".join(lines), rows, reply_to)
        ex.set_reply(out.batch_id, msg.message_id)
    elif prefix:  # a voice question: still show what was heard
        await send(bot, chat_id, prefix.strip(), [], reply_to)
    for q in out.queries:
        await answer_query(bot, chat_id, ex, q)


async def keep_raw(
    bot: Bot,
    chat_id: int,
    ex: Executor,
    text: str,
    via: str,
    reply_to: int | None,
    reply: str,
    drop: int | None,
) -> None:
    """Degraded mode / not understood: the raw text goes to the inbox, nothing is lost."""
    if drop is not None:  # an answer to our question: the original is already in the inbox
        await send(bot, chat_id, reply, [], reply_to)
        return
    out = await ex.capture(text, via)
    msg = await send(
        bot, chat_id, reply, [[btn(fr.UNDO_BUTTON, UndoCb(batch_id=out.batch_id))]], reply_to
    )
    ex.set_reply(out.batch_id, msg.message_id)


async def answer_query(bot: Bot, chat_id: int, ex: Executor, q: Query) -> None:
    if q.kind == "agenda":
        await bot.send_message(chat_id, await agenda(ex, q.day or datetime.now(TZ).date()))
    elif q.kind == "list":
        text, markup = list_view(ex, q.list_name or "courses")
        await bot.send_message(chat_id, text, reply_markup=markup)
    else:
        await bot.send_message(chat_id, fr.task_list(q.kind, ex.tasks(TaskStatus(q.kind))))


# --- messages -------------------------------------------------------------------------------


@router.message(Command("help"))
async def help_(message: Message) -> None:
    await message.answer(fr.HELP)


@router.message(Command("add"))
async def add(message: Message, command: CommandObject, ex: Executor) -> None:
    """Structured, no LLM: still works in degraded mode."""
    p = parse_add(command.args or "", datetime.now(TZ))
    if not p.title:
        await message.answer(fr.ADD_USAGE)
        return
    action = CreateTask(
        title=p.title, start=p.start, duration_min=p.duration_min if p.start else None
    )
    out = await ex.apply([action], message.text or p.title, source="user")
    msg = await message.answer(
        out.lines[0] or "",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[batch_row(out.batch_id)]),
    )
    ex.set_reply(out.batch_id, msg.message_id)


@router.message(Command("today"))
async def today(message: Message, ex: Executor) -> None:
    await message.answer(await agenda(ex, datetime.now(TZ).date()))


@router.message(Command("tomorrow"))
async def tomorrow(message: Message, ex: Executor) -> None:
    await message.answer(await agenda(ex, datetime.now(TZ).date() + timedelta(days=1)))


@router.message(Command("inbox", "backlog"))
async def task_lists(message: Message, command: CommandObject, ex: Executor) -> None:
    await message.answer(fr.task_list(command.command, ex.tasks(TaskStatus(command.command))))


@router.message(Command("lists"))
async def lists(message: Message, ex: Executor) -> None:
    await message.answer(fr.lists_overview(ex.lists_overview()))


@router.message(Command("list"))
async def one_list(message: Message, command: CommandObject, ex: Executor) -> None:
    text, markup = list_view(ex, command.args or "courses")
    await message.answer(text, reply_markup=markup)


@router.message(Command("undo"))
async def undo_last(message: Message, bot: Bot, ex: Executor) -> None:
    batch = ex.last_batch()
    if batch is None:
        await message.answer(fr.NOTHING_TO_UNDO)
        return
    try:
        await ex.undo(batch.id)
    except Exception:
        log.exception("undo_failed", batch_id=batch.id)
        await message.answer(fr.UNDO_FAILED)
        return
    if batch.reply_msg_id:
        with suppress(TelegramBadRequest):
            await bot.edit_message_text(
                fr.UNDONE, chat_id=message.chat.id, message_id=batch.reply_msg_id
            )
    await message.answer(fr.undone(batch.text))


@router.message(F.voice | F.audio | F.video_note)
async def voice(
    message: Message, bot: Bot, ex: Executor, llm: LLMRouter | None, stt: Any, home: Path
) -> None:
    media = message.voice or message.audio or message.video_note
    assert media is not None
    if message.video_note:
        ext = ".mp4"
    elif message.audio:
        ext = Path(message.audio.file_name or "a.mp3").suffix or ".mp3"
    else:
        ext = ".ogg"
    voice_dir = home / "voice"  # audio kept only while Groq is unavailable
    voice_dir.mkdir(parents=True, exist_ok=True)
    tmp = voice_dir / f"tmp-{message.message_id}{ext}"
    queued = voice_dir / f"{message.message_id}{ext}"
    await bot.download(media, destination=tmp)
    async with ChatActionSender.typing(bot=bot, chat_id=message.chat.id):
        text = await transcribe(stt, tmp)
    if text is None:
        tmp.rename(queued)  # voice_queue_forever retries it
        await message.reply(fr.VOICE_LATER)
        return
    try:
        await voice_text(bot, message.chat.id, ex, llm, text, message.message_id)
    except Exception:
        tmp.rename(queued)  # not handled yet: keep the audio rather than lose it
        raise
    tmp.unlink()  # privacy: audio is deleted once handled (CLAUDE.md §8)


async def voice_text(
    bot: Bot, chat_id: int, ex: Executor, llm: LLMRouter | None, text: str, msg_id: int
) -> None:
    if not text:
        await send(bot, chat_id, fr.VOICE_EMPTY, [], msg_id)
        return
    await handle(bot, chat_id, text, ex, llm, via="voice", reply_to=msg_id, prefix=fr.heard(text))


async def voice_queue_forever(
    bot: Bot, chat_id: int, ex: Executor, llm: LLMRouter | None, stt: Any, voice_dir: Path
) -> None:
    """Voice notes kept while Groq was down: transcribe and handle them once it is back."""
    voice_dir.mkdir(parents=True, exist_ok=True)
    while True:
        for path in sorted(voice_dir.glob("[0-9]*"), key=lambda p: p.stat().st_mtime):
            text = await transcribe(stt, path)
            if text is None:
                break  # still down
            try:
                await voice_text(bot, chat_id, ex, llm, text, int(path.stem))
            except Exception:
                log.exception("voice_queue_failed")
                break
            path.unlink()
        await asyncio.sleep(300)


@router.message(F.text & ~F.text.startswith("/"))
async def text_msg(message: Message, bot: Bot, ex: Executor, llm: LLMRouter | None) -> None:
    text = message.text or ""
    reply = message.reply_to_message
    batch = (
        ex.batch_by_reply(reply.message_id)
        if reply and reply.from_user and reply.from_user.is_bot
        else None
    )
    if reply and batch:  # a reply to one of our summaries corrects it
        try:
            await ex.undo(batch.id)
        except Exception:
            log.exception("undo_failed", batch_id=batch.id)
            await message.answer(fr.UNDO_FAILED)
            return
        with suppress(TelegramBadRequest):
            await bot.edit_message_text(
                fr.CORRECTED, chat_id=message.chat.id, message_id=reply.message_id
            )
        text = fr.correction(batch.text, text)
    await handle(bot, message.chat.id, text, ex, llm, via="text", reply_to=message.message_id)


# --- buttons --------------------------------------------------------------------------------


@router.callback_query(UndoCb.filter())
async def undo_cb(cb: CallbackQuery, callback_data: UndoCb, ex: Executor) -> None:
    try:
        done = await ex.undo(callback_data.batch_id)
    except Exception:
        log.exception("undo_failed", batch_id=callback_data.batch_id)
        await cb.answer(fr.UNDO_FAILED, show_alert=True)
        return
    await cb.answer(None if done else fr.ALREADY_UNDONE)
    if isinstance(cb.message, Message):
        with suppress(TelegramBadRequest):  # double tap: already edited
            await cb.message.edit_text(fr.UNDONE)


@router.callback_query(EditCb.filter())
async def edit_cb(cb: CallbackQuery) -> None:
    await cb.answer(fr.EDIT_HOW, show_alert=True)


@router.callback_query(AnswerCb.filter())
async def answer_cb(
    cb: CallbackQuery, callback_data: AnswerCb, bot: Bot, ex: Executor, llm: LLMRouter | None
) -> None:
    t = ex.get_task(callback_data.task_id)
    msg = cb.message
    key = (cb.from_user.id, callback_data.task_id)
    if t is None or t.status != TaskStatus.inbox or not isinstance(msg, Message) or key in _busy:
        await cb.answer(fr.EXPIRED)
        return
    _busy.add(key)
    try:
        rows = msg.reply_markup.inline_keyboard if msg.reply_markup else []
        options = [b.text for row in rows for b in row]
        choice = options[callback_data.i] if callback_data.i < len(options) else ""
        await cb.answer()
        with suppress(TelegramBadRequest):
            await msg.edit_text(f"{msg.text}\n→ {choice}")
        text = fr.answered(t.title, msg.text or "", choice)
        await handle(bot, msg.chat.id, text, ex, llm, via=t.created_via, drop=t.id, can_ask=False)
    finally:
        _busy.discard(key)


def list_view(ex: Executor, name: str) -> tuple[str, InlineKeyboardMarkup | None]:
    items = ex.list_items(name)
    rows: Rows = [
        [btn(("✅ " if it.checked else "⬜ ") + it.text[:50], CheckCb(item_id=it.id))]
        for it in items
    ]
    if any(it.checked for it in items):
        rows.append([btn(fr.CLEAR_CHECKED, ClearCb(list_name=items[0].list_name))])
    title = fr.list_title(items[0].list_name if items else name.strip().lower(), items)
    return title, InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


@router.callback_query(CheckCb.filter())
async def check_cb(cb: CallbackQuery, callback_data: CheckCb, ex: Executor) -> None:
    name = ex.toggle_item(callback_data.item_id)
    await cb.answer()
    if name and isinstance(cb.message, Message):
        _, markup = list_view(ex, name)
        with suppress(TelegramBadRequest):
            await cb.message.edit_reply_markup(reply_markup=markup)


@router.callback_query(ClearCb.filter())
async def clear_cb(cb: CallbackQuery, callback_data: ClearCb, ex: Executor) -> None:
    ex.clear_checked(callback_data.list_name)
    await cb.answer()
    if isinstance(cb.message, Message):
        text, markup = list_view(ex, callback_data.list_name)
        with suppress(TelegramBadRequest):
            await cb.message.edit_text(text, reply_markup=markup)


@router.callback_query()
async def stale_cb(cb: CallbackQuery) -> None:
    """Buttons from an older version (e.g. Phase 1 undo): answer instead of spinning."""
    await cb.answer(fr.EXPIRED)


# --- agenda ---------------------------------------------------------------------------------


async def agenda(ex: Executor, day: date) -> str:
    if ex.gcal is None:
        return fr.CALENDAR_NOT_CONFIGURED
    start = datetime.combine(day, time.min, TZ)
    try:
        events = await ex.gcal.events_between(start, start + timedelta(days=1))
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
    return fr.agenda(datetime.now(TZ).date(), day, lines, ex.todo_on(day))
