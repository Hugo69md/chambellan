from datetime import UTC, datetime
from enum import StrEnum, auto

from sqlalchemy import Enum, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base, UTCDateTime


class TaskStatus(StrEnum):
    inbox = auto()
    backlog = auto()
    planned = auto()
    in_progress = auto()
    done = auto()
    dropped = auto()
    someday = auto()


class Task(Base):
    # ponytail: Phase 1 columns only; the rest of the spec's Task fields come with the
    # phases that use them (one Alembic migration each).
    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str]
    status: Mapped[TaskStatus] = mapped_column(Enum(TaskStatus, native_enum=False, length=16))
    created_via: Mapped[str] = mapped_column(String(16))
    estimate_min: Mapped[int | None]
    gcal_event_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=lambda: datetime.now(UTC))
