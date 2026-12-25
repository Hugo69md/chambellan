"""Several people, one bot, no crossover.

Each user has their own folder: SQLite DB (tasks, lists, settings, calendar ids), backups and
queued voice notes. The folder is picked from the sender's Telegram user id, which Telegram
guarantees: nothing in a message or a button can point at someone else's data.
"""

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from aiogram.types import TelegramObject
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.bot.executor import Executor
from app.config import Settings
from app.db.session import make_engine, migrate
from app.gcal.client import GCal, make_gcal

Handler = Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]]
Middleware = Callable[[Handler, TelegramObject, dict[str, Any]], Awaitable[Any]]
OnNew = Callable[[int, Path, Executor], None]


class Accounts:
    def __init__(self, s: Settings, on_new: OnNew | None = None) -> None:
        self.s = s
        self.admin = s.telegram_user_id
        self.allowed = {s.telegram_user_id, *s.telegram_guest_ids}
        self.key = (
            s.google_service_account_b64.get_secret_value() if s.google_service_account_b64 else ""
        )
        self._admin_db = Path(make_url(s.database_url).database or "data/bot.db")
        self._on_new = on_new
        self._ex: dict[int, Executor] = {}

    def home(self, uid: int) -> Path:
        # Hugo's files stay where they were before there were guests.
        root = self._admin_db.parent
        return root if uid == self.admin else root / "users" / str(uid)

    def db_file(self, uid: int) -> Path:
        return self._admin_db if uid == self.admin else self.home(uid) / "bot.db"

    def get(self, uid: int) -> Executor:
        """This user's executor; their DB is created/migrated on first use."""
        if uid not in self.allowed:
            raise PermissionError(uid)
        if uid not in self._ex:
            self.home(uid).mkdir(parents=True, exist_ok=True)
            url = self.s.database_url if uid == self.admin else f"sqlite:///{self.db_file(uid)}"
            migrate(url)
            ex = Executor(sessionmaker(make_engine(url), expire_on_commit=False), None)
            ex.gcal = self.calendars(uid, ex)
            self._ex[uid] = ex
            if self._on_new:
                self._on_new(uid, self.home(uid), ex)
        return self._ex[uid]

    def calendars(self, uid: int, ex: Executor) -> GCal | None:
        """Ids saved by /setup, else (Hugo only) the ones in .env. Guests never get Hugo's."""
        admin = uid == self.admin
        planning = ex.setting("gcal_planning_id") or (self.s.gcal_planning_id if admin else None)
        fixe = ex.setting("gcal_fixe_id") or (self.s.gcal_fixe_id if admin else None)
        return make_gcal(self.key, planning, fixe, self.s.gcal_primary_id if admin else None)

    def connect(self, uid: int, planning: str, fixe: str) -> None:
        ex = self.get(uid)
        ex.set_setting("gcal_planning_id", planning)
        ex.set_setting("gcal_fixe_id", fixe)
        ex.gcal = self.calendars(uid, ex)

    def known(self) -> list[int]:
        """Users who already have a DB (restart their background jobs at startup)."""
        return [u for u in self.allowed if u == self.admin or self.db_file(u).exists()]


def per_user(accounts: Accounts) -> Middleware:
    """Drop strangers silently; hand every handler the sender's own executor."""

    async def middleware(handler: Handler, event: TelegramObject, data: dict[str, Any]) -> Any:
        user = data.get("event_from_user")
        chat = data.get("event_chat")
        if user is None or user.id not in accounts.allowed:
            return None
        if chat is not None and chat.type != "private":  # replies go to chat = one person
            return None
        data["ex"] = accounts.get(user.id)
        data["home"] = accounts.home(user.id)
        data["accounts"] = accounts
        return await handler(event, data)

    return middleware
