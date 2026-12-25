import asyncio
import time as time_mod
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

from app.bot import planning
from app.bot.accounts import Accounts
from app.bot.executor import Executor, Outcome
from app.config import TZ
from app.domain.models import TaskStatus
from app.domain.parse_add import parse_add
from app.gcal.mapping import event_span, task_id_of
from app.i18n import fr
from app.nlu.actions import (
    ChangeOfPlans,
    Clarify,
    CompleteTask,
    CreateFixedEvent,
    CreateTask,
    DeleteTask,
    Query,
)
from app.nlu.llm_router import AllProvidersDown, LLMRouter
from app.nlu.parser import NotUnderstood, understand
from app.notify.mail import send_mail
from app.planner.plan import HORIZON_DAYS
from app.stt.groq import transcribe

log = structlog.get_logger()
router = Router()
# Callbacks being handled (double taps). Ids are per user DB, so the user id is in the key.
_busy: set[tuple[object, ...]] = set()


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


class DoneCb(CallbackData, prefix="dn"):
    task_id: int


class NotDoneCb(CallbackData, prefix="nd"):
    task_id: int


class ReasonCb(CallbackData, prefix="rs"):
    task_id: int
    i: int


class DeletedCb(CallbackData, prefix="dl"):
    task_id: int
    keep: bool


class ChangeCb(CallbackData, prefix="cp"):
    go: bool
    start: int  # epoch minutes: stateless, survives a restart
    end: int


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
    if out.changed:
        await replan_into(bot, chat_id, ex, out)
    lines = [line for line in out.lines if line]
    if lines:
        rows = [batch_row(out.batch_id)] if out.changed else []
        msg = await send(bot, chat_id, prefix + "\n".join(lines), rows, reply_to)
        ex.set_reply(out.batch_id, msg.message_id)
    elif prefix:  # a voice question: still show what was heard
        await send(bot, chat_id, prefix.strip(), [], reply_to)
    for q in out.queries:
        await answer_query(bot, chat_id, ex, q)
    for c in out.plans:
        await propose_change(bot, chat_id, ex, c)


async def replan_into(bot: Bot, chat_id: int, ex: Executor, out: Outcome) -> None:
    """Replan, then show where the planner put this message's tasks."""
    rp = await planning.replan(ex)
    await report(bot, chat_id, ex, rp)
    horizon = datetime.now(TZ).date() + timedelta(days=HORIZON_DAYS)
    for i, tid in enumerate(out.ids):
        if tid is None or (tid not in rp.changed and tid not in rp.unplaced):
            continue
        t = ex.get_task(tid)
        if t is None or t.status in (TaskStatus.done, TaskStatus.dropped):
            continue
        no_room = t.start is None and (t.day is None or t.day < horizon)
        out.lines[i] = fr.task_line(t) + (fr.NO_ROOM if no_room else "")


async def report(bot: Bot, chat_id: int, ex: Executor, rp: planning.Replan) -> None:
    """Events deleted by hand: ask, one message each."""
    for tid in rp.deleted:
        t = ex.get_task(tid)
        if t is None:
            continue
        rows = [
            [
                btn(fr.DROP_BUTTON, DeletedCb(task_id=tid, keep=False)),
                btn(fr.REPLAN_BUTTON, DeletedCb(task_id=tid, keep=True)),
            ]
        ]
        await send(bot, chat_id, fr.deleted_question(t.title), rows, None)


async def plan_forever(bot: Bot, chat_id: int, ex: Executor) -> None:
    """Every 10 min: notice calendar edits, let time pass, keep the plan valid."""
    while True:
        try:
            await report(bot, chat_id, ex, await planning.replan(ex))
        except Exception:
            log.exception("plan_loop_failed")
        await asyncio.sleep(600)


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
        text, markup = await agenda(ex, q.day or datetime.now(TZ).date())
        await bot.send_message(chat_id, text, reply_markup=markup)
    elif q.kind == "routine":
        await bot.send_message(chat_id, await routine_text(ex))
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
    text, markup = await agenda(ex, datetime.now(TZ).date())
    await message.answer(text, reply_markup=markup)


@router.message(Command("tomorrow"))
async def tomorrow(message: Message, ex: Executor) -> None:
    text, markup = await agenda(ex, datetime.now(TZ).date() + timedelta(days=1))
    await message.answer(text, reply_markup=markup)


@router.message(Command("probleme"))
async def probleme(
    message: Message,
    command: CommandObject,
    bot: Bot,
    ex: Executor,
    llm: LLMRouter | None,
    accounts: Accounts,
) -> None:
    """A ticket to Hugo: by mail, else on Telegram. Must be a reply to the message at fault."""
    quoted = message.reply_to_message
    if quoted is None or message.from_user is None:
        await message.answer(fr.PROBLEM_HOW)
        return
    user = message.from_user
    who = f"{user.full_name} (id {user.id}, {'Hugo' if user.id == accounts.admin else 'invité'})"
    batch = (
        ex.batch_by_reply(quoted.message_id)
        if quoted.from_user and quoted.from_user.is_bot
        else None
    )
    now = time_mod.monotonic()
    providers = (
        ", ".join(
            f"{p.name}{' (en pause)' if p.down_until > now else ''}"
            for p in (llm.providers if llm else [])
        )
        or "aucune"
    )
    description = (command.args or "").strip()
    body = fr.ticket_body(
        who,
        message.date,
        description,
        quoted.text or quoted.caption or "",
        batch.text if batch else None,
        ex.batch_actions(batch.id) if batch else [],
        batch.undone if batch else None,
        providers,
    )
    subject = fr.ticket_subject(user.full_name, description)
    sent = await send_mail(accounts.s, subject, body)
    if not sent:  # never lose a ticket: Hugo gets it on Telegram
        try:
            await bot.send_message(accounts.admin, f"📨 {subject}\n\n{body}"[:4000])
            sent = True
        except Exception:
            log.exception("ticket_telegram_failed")
    log.info("ticket", sent=sent, by=user.id, has_batch=batch is not None)
    await message.answer(fr.PROBLEM_SENT if sent else fr.PROBLEM_FAILED)


@router.message(Command("routine"))
async def routine(
    message: Message, command: CommandObject, bot: Bot, ex: Executor, llm: LLMRouter | None
) -> None:
    if command.args:  # "/routine je travaille du dimanche au jeudi…": a normal message
        await handle(
            bot, message.chat.id, command.args, ex, llm, via="text", reply_to=message.message_id
        )
        return
    await message.answer(await routine_text(ex))


async def routine_text(ex: Executor) -> str:
    """Settings + the work shifts of the next 7 days (from the calendar)."""
    r = ex.routine()
    shifts: list[tuple[datetime, datetime]] = []
    if ex.gcal is not None:
        start = datetime.now(TZ)
        try:
            events = await ex.gcal.events_between(start, start + timedelta(days=7))
        except Exception:
            log.exception("gcal_list_failed")
            events = []
        spans = [(event_span(ev), ev.get("summary", "")) for ev in events]
        shifts = sorted(s for s, title in spans if s and r.is_work(title))
    return fr.routine_text(r, shifts)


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
    await report(bot, message.chat.id, ex, await planning.replan(ex))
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


STRONG_AFTER = 2  # corrections of the same message before the stronger model takes over


def pick_llm(
    text: str, llm: LLMRouter | None, strong: LLMRouter | None
) -> tuple[LLMRouter | None, str]:
    """Usual chain, or (after repeated corrections) the stronger model + a note saying so."""
    if strong and text.count(fr.CORRECTION_MARK) >= STRONG_AFTER:
        return strong, fr.STRONG_NOTE
    return llm, ""


@router.message(F.text & ~F.text.startswith("/"))
async def text_msg(
    message: Message,
    bot: Bot,
    ex: Executor,
    llm: LLMRouter | None,
    llm_strong: LLMRouter | None,
) -> None:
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
    chosen, note = pick_llm(text, llm, llm_strong)
    await handle(
        bot, message.chat.id, text, ex, chosen, via="text", reply_to=message.message_id, prefix=note
    )


# --- buttons --------------------------------------------------------------------------------


@router.callback_query(UndoCb.filter())
async def undo_cb(cb: CallbackQuery, callback_data: UndoCb, bot: Bot, ex: Executor) -> None:
    try:
        done = await ex.undo(callback_data.batch_id)
    except Exception:
        log.exception("undo_failed", batch_id=callback_data.batch_id)
        await cb.answer(fr.UNDO_FAILED, show_alert=True)
        return
    await cb.answer(None if done else fr.ALREADY_UNDONE)
    if done:
        await report(bot, cb.from_user.id, ex, await planning.replan(ex))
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


# --- agenda ---------------------------------------------------------------------------------


async def agenda(ex: Executor, day: date) -> tuple[str, InlineKeyboardMarkup | None]:
    """The day's calendar; ✅ / ❌ under each of our tasks still to do."""
    if ex.gcal is None:
        return fr.CALENDAR_NOT_CONFIGURED, None
    start = datetime.combine(day, time.min, TZ)
    try:
        events = await ex.gcal.events_between(start, start + timedelta(days=1))
    except Exception:
        log.exception("gcal_list_failed")
        return fr.CALENDAR_ERROR, None
    tasks = ex.get_tasks([tid for ev in events if (tid := task_id_of(ev)) is not None])

    def sort_key(ev: dict[str, Any]) -> float:
        span = event_span(ev)
        return 0.0 if span is None else span[0].timestamp()  # all-day first

    lines, rows = [], []
    for ev in sorted(events, key=sort_key):
        span = event_span(ev)
        when = (
            fr.ALL_DAY
            if span is None
            else f"{span[0].astimezone(TZ):%H:%M}–{span[1].astimezone(TZ):%H:%M}"
        )
        t = tasks.get(task_id_of(ev) or 0)
        done = "✅ " if t and t.status == TaskStatus.done else ""
        lines.append(f"{when}  {done}{ev.get('summary', fr.NO_TITLE)}")
        if t and t.status in (TaskStatus.planned, TaskStatus.in_progress):
            rows.append(
                [
                    btn(f"✅ {t.title[:28]}", DoneCb(task_id=t.id)),
                    btn("❌", NotDoneCb(task_id=t.id)),
                ]
            )
    text = fr.agenda(datetime.now(TZ).date(), day, lines, ex.todo_on(day))
    return text, InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


async def refresh_agenda(cb: CallbackQuery, ex: Executor, day: date) -> None:
    if isinstance(cb.message, Message):
        text, markup = await agenda(ex, day)
        with suppress(TelegramBadRequest):
            await cb.message.edit_text(text, reply_markup=markup)


def day_of(start: datetime | None) -> date:
    return (start or datetime.now(TZ)).astimezone(TZ).date()


# --- ✅ / ❌ (CLAUDE.md §7.5) -------------------------------------------------------------


@router.callback_query(DoneCb.filter())
async def done_cb(cb: CallbackQuery, callback_data: DoneCb, bot: Bot, ex: Executor) -> None:
    t = ex.get_task(callback_data.task_id)
    key = ("dn", cb.from_user.id, callback_data.task_id)
    if t is None or t.status in (TaskStatus.done, TaskStatus.dropped) or key in _busy:
        await cb.answer(fr.EXPIRED)
        return
    _busy.add(key)
    try:
        await ex.apply([CompleteTask(task_id=t.id)], f"✅ {t.title}", source="user")
        await cb.answer(fr.done_line(t.title))
        await report(bot, cb.from_user.id, ex, await planning.replan(ex))
        await refresh_agenda(cb, ex, day_of(t.start))
    finally:
        _busy.discard(key)


@router.callback_query(NotDoneCb.filter())
async def not_done_cb(cb: CallbackQuery, callback_data: NotDoneCb) -> None:
    await cb.answer()
    if isinstance(cb.message, Message):
        tid = callback_data.task_id
        rows = [
            [btn(fr.REASONS[i], ReasonCb(task_id=tid, i=i)) for i in pair]
            for pair in ((0, 1), (2, 3))
        ]
        with suppress(TelegramBadRequest):
            await cb.message.edit_reply_markup(
                reply_markup=InlineKeyboardMarkup(inline_keyboard=rows)
            )


@router.callback_query(ReasonCb.filter())
async def reason_cb(cb: CallbackQuery, callback_data: ReasonCb, bot: Bot, ex: Executor) -> None:
    t = ex.get_task(callback_data.task_id)
    key = ("rs", cb.from_user.id, callback_data.task_id)
    if t is None or t.status not in (TaskStatus.planned, TaskStatus.in_progress) or key in _busy:
        await cb.answer(fr.EXPIRED)
        return
    _busy.add(key)
    try:
        reason = fr.REASON_KEYS[callback_data.i % len(fr.REASON_KEYS)]
        bid = await ex.not_done(t.id, reason, datetime.now(TZ))
        await cb.answer()
        await report(bot, cb.from_user.id, ex, await planning.replan(ex))
        moved = ex.get_task(t.id)
        if bid is not None and moved is not None:
            rows = [[btn(fr.UNDO_BUTTON, UndoCb(batch_id=bid))]]
            await send(bot, cb.from_user.id, fr.replaced_line(moved), rows, None)
        await refresh_agenda(cb, ex, day_of(t.start))
    finally:
        _busy.discard(key)


@router.callback_query(DeletedCb.filter())
async def deleted_cb(cb: CallbackQuery, callback_data: DeletedCb, bot: Bot, ex: Executor) -> None:
    t = ex.get_task(callback_data.task_id)
    if t is None or t.status != TaskStatus.inbox or not isinstance(cb.message, Message):
        await cb.answer(fr.EXPIRED)
        return
    await cb.answer()
    if callback_data.keep:
        await ex.requeue(t.id)
        await report(bot, cb.from_user.id, ex, await planning.replan(ex))
        moved = ex.get_task(t.id)
        text = fr.replaced_line(moved) if moved else fr.EXPIRED
    else:
        await ex.apply([DeleteTask(task_id=t.id)], f"🗑️ {t.title}", source="user")
        text = fr.dropped_line(t.title)
    with suppress(TelegramBadRequest):
        await cb.message.edit_text(text)


# --- change of plans (CLAUDE.md §7.7): preview, then apply on ✅ -------------------------------


async def propose_change(bot: Bot, chat_id: int, ex: Executor, c: ChangeOfPlans) -> None:
    start, end = c.start, c.end()
    try:
        pv = await planning.preview_block(ex, start, end)
    except Exception:
        log.exception("preview_failed")
        await send(bot, chat_id, fr.CALENDAR_ERROR, [], None)
        return
    if pv is None:
        await send(bot, chat_id, fr.CALENDAR_NOT_CONFIGURED, [], None)
        return

    def data(go: bool) -> ChangeCb:
        return ChangeCb(go=go, start=int(start.timestamp() // 60), end=int(end.timestamp() // 60))

    rows = [[btn(fr.VALIDATE_BUTTON, data(True)), btn(fr.UNDO_BUTTON, data(False))]]
    await send(bot, chat_id, fr.change_preview(start, end, pv.moved, pv.kept), rows, None)


@router.callback_query(ChangeCb.filter())
async def change_cb(cb: CallbackQuery, callback_data: ChangeCb, bot: Bot, ex: Executor) -> None:
    msg = cb.message
    key = ("cp", cb.from_user.id, callback_data.start, callback_data.end)
    if not isinstance(msg, Message) or key in _busy:
        await cb.answer()
        return
    _busy.add(key)
    try:
        await cb.answer()
        with suppress(TelegramBadRequest):
            await msg.edit_reply_markup(reply_markup=None)  # a second tap does nothing
        if not callback_data.go:
            with suppress(TelegramBadRequest):
                await msg.edit_text(fr.NOTHING_CHANGED)
            return
        start = datetime.fromtimestamp(callback_data.start * 60, TZ)
        minutes = callback_data.end - callback_data.start
        block = CreateFixedEvent(title=fr.BLOCK_TITLE, start=start, duration_min=minutes)
        out = await ex.apply([block], fr.BLOCK_TITLE, source="user")
        rp = await planning.replan(ex)
        await report(bot, cb.from_user.id, ex, rp)
        moved = [t for t in ex.get_tasks(rp.changed).values()]
        rows = [[btn(fr.UNDO_BUTTON, UndoCb(batch_id=out.batch_id))]]
        with suppress(TelegramBadRequest):
            await msg.edit_text(
                fr.change_done(start, datetime.fromtimestamp(callback_data.end * 60, TZ), moved),
                reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
            )
    finally:
        _busy.discard(key)


# Last: handlers match in order, this one takes any button nobody else knows.
@router.callback_query()
async def stale_cb(cb: CallbackQuery) -> None:
    """Buttons from an older version (e.g. Phase 1 undo): answer instead of spinning."""
    await cb.answer(fr.EXPIRED)
