"""Welcome + connecting a Google Calendar, all inside Telegram (for Hugo's guests)."""

import html

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.filters.callback_data import CallbackData
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from aiogram.utils.chat_action import ChatActionSender

from app.bot.accounts import Accounts
from app.bot.executor import Executor
from app.gcal.client import can_write, service_email
from app.i18n import fr

router = Router()
NOT_COMMAND = ~F.text.startswith("/")


class Setup(StatesGroup):
    planning = State()
    fixe = State()


class SetupCb(CallbackData, prefix="su"):
    go: bool


def buttons(*rows: tuple[str, bool]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=t, callback_data=SetupCb(go=go).pack())] for t, go in rows
        ]
    )


LATER = buttons((fr.SETUP_LATER_BUTTON, False))


@router.message(CommandStart())
async def start(message: Message, ex: Executor, accounts: Accounts) -> None:
    if ex.gcal is None and accounts.key:
        markup = buttons((fr.SETUP_BUTTON, True), (fr.SETUP_LATER_BUTTON, False))
        await message.answer(f"{fr.START}\n\n{fr.HELP}\n\n{fr.SETUP_OFFER}", reply_markup=markup)
    else:
        await message.answer(f"{fr.START}\n\n{fr.HELP}")


async def ask_planning(message: Message, state: FSMContext, accounts: Accounts) -> None:
    if not accounts.key:
        await message.answer(fr.CALENDAR_NOT_CONFIGURED)
        return
    await state.set_state(Setup.planning)
    email = html.escape(service_email(accounts.key))
    await message.answer(fr.setup_steps(email), parse_mode="HTML", reply_markup=LATER)


@router.message(Command("setup"))
async def setup_cmd(message: Message, state: FSMContext, accounts: Accounts) -> None:
    await ask_planning(message, state, accounts)


@router.callback_query(SetupCb.filter())
async def setup_cb(
    cb: CallbackQuery, callback_data: SetupCb, state: FSMContext, accounts: Accounts
) -> None:
    await cb.answer()
    if not isinstance(cb.message, Message):
        return
    if callback_data.go:
        await ask_planning(cb.message, state, accounts)
    else:
        await state.clear()
        await cb.message.answer(fr.SETUP_LATER)


async def checked_id(message: Message, accounts: Accounts) -> str | None:
    """The calendar id in the message, if we can write to it; else explain and return None."""
    cal = (message.text or "").split()[0]
    async with ChatActionSender.typing(bot=message.bot, chat_id=message.chat.id):  # type: ignore[arg-type]
        ok = await can_write(accounts.key, cal)
    if not ok:
        email = html.escape(service_email(accounts.key))
        await message.answer(fr.setup_no_access(email), parse_mode="HTML", reply_markup=LATER)
        return None
    return cal


# Only text with an "@" counts as a calendar id: anything else is a normal message (a task,
# a question) and goes through the usual pipeline while setup waits.
@router.message(Setup.planning, F.text.contains("@"), NOT_COMMAND)
async def got_planning(message: Message, state: FSMContext, accounts: Accounts) -> None:
    cal = await checked_id(message, accounts)
    if cal:
        await state.update_data(planning=cal)
        await state.set_state(Setup.fixe)
        await message.answer(fr.SETUP_FIXE, reply_markup=LATER)


@router.message(Setup.fixe, F.text.contains("@"), NOT_COMMAND)
async def got_fixe(message: Message, state: FSMContext, accounts: Accounts) -> None:
    cal = await checked_id(message, accounts)
    if cal and message.from_user:
        planning = (await state.get_data())["planning"]
        accounts.connect(message.from_user.id, planning, cal)
        await state.clear()
        await message.answer(fr.SETUP_DONE)
