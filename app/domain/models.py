from datetime import UTC, date, datetime, timedelta
from enum import StrEnum, auto
from typing import Any

from sqlalchemy import JSON, Enum, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base, UTCDateTime

DEFAULT_TASK_MIN = 30


def _now() -> datetime:
    return datetime.now(UTC)


class TaskStatus(StrEnum):
    inbox = auto()
    backlog = auto()
    planned = auto()
    in_progress = auto()
    done = auto()
    dropped = auto()
    someday = auto()


class Task(Base):
    # ponytail: only the spec's Task fields in use so far; the rest arrive with their phase.
    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str]
    status: Mapped[TaskStatus] = mapped_column(Enum(TaskStatus, native_enum=False, length=16))
    created_via: Mapped[str] = mapped_column(String(16))
    estimate_min: Mapped[int | None]
    gcal_event_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now)
    start: Mapped[datetime | None] = mapped_column(UTCDateTime)  # precise time: in the calendar
    day: Mapped[date | None]  # a day but no time yet: the Phase 3 planner picks the slot
    deadline: Mapped[date | None]
    urgent: Mapped[bool] = mapped_column(default=False)
    important: Mapped[bool] = mapped_column(default=False)
    context: Mapped[str | None] = mapped_column(String(16))
    # Phase 3 planner
    pinned: Mapped[bool] = mapped_column(default=False)  # time set by the user: never moved
    block_min: Mapped[int | None]  # length in the calendar (planner's or the user's edit)
    not_before: Mapped[datetime | None] = mapped_column(UTCDateTime)
    postpone_count: Mapped[int] = mapped_column(default=0)
    not_done_reason: Mapped[str | None] = mapped_column(String(16))
    gcal_ok: Mapped[bool] = mapped_column(default=False)  # its event was written at least once

    @property
    def end(self) -> datetime | None:
        if self.start is None:
            return None
        minutes = self.block_min or self.estimate_min or DEFAULT_TASK_MIN
        return self.start.astimezone(UTC) + timedelta(minutes=minutes)  # UTC: DST-safe


class ListItem(Base):
    # ponytail: a list is just a name on its items; a List table when lists get settings.
    __tablename__ = "list_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    list_name: Mapped[str] = mapped_column(String(32), index=True)
    text: Mapped[str]
    checked: Mapped[bool] = mapped_column(default=False)
    added_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now)


class Batch(Base):
    """Everything one message changed. Undo works per batch."""

    __tablename__ = "batches"

    id: Mapped[int] = mapped_column(primary_key=True)
    text: Mapped[str]  # what Hugo said (transcript for voice), re-read on corrections
    reply_msg_id: Mapped[int | None] = mapped_column(index=True)  # our summary message
    undone: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now)


class Setting(Base):
    """Per-user settings (calendar ids now, the routine from Phase 3). One DB per user."""

    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON)


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(UTCDateTime, default=_now)
    batch_id: Mapped[int] = mapped_column(ForeignKey("batches.id"), index=True)
    source: Mapped[str] = mapped_column(String(16))  # user | llm
    entity: Mapped[str] = mapped_column(String(16))  # task | list_item | fixed_event
    entity_id: Mapped[str] = mapped_column(String(64))
    action: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    before: Mapped[dict[str, Any] | None] = mapped_column(JSON)  # None: it was created
    after: Mapped[dict[str, Any] | None] = mapped_column(JSON)
