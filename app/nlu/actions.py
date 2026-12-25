"""What the LLM may propose (CLAUDE.md §9). Validated here; only the executor applies them.

ponytail: Phase 2 subset. ChangeOfPlans/SetDND/SetLocation/AddNote arrive with the features
they drive (Phases 3-5).
"""

from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from app.config import TZ


def _paris(dt: datetime) -> datetime:
    return dt.replace(tzinfo=TZ) if dt.tzinfo is None else dt.astimezone(TZ)


Local = Annotated[datetime, AfterValidator(_paris)]
Minutes = Annotated[int, Field(gt=0, le=24 * 60)]
Context = Literal["home_pc", "home", "errand", "phone", "anywhere"]


class _Action(BaseModel):
    model_config = ConfigDict(extra="ignore")

    @model_validator(mode="before")
    @classmethod
    def _drop_empty(cls, data: Any) -> Any:
        # Models often send null/"" for fields that don't apply: treat them as absent.
        if isinstance(data, dict):
            return {k: v for k, v in data.items() if v is not None and v != ""}
        return data


class CreateTask(_Action):
    type: Literal["create_task"] = "create_task"
    title: str = Field(min_length=1)
    start: Local | None = None
    day: date | None = None
    when: str | None = None  # Hugo's date words: app/domain/when.py turns them into the date
    duration_min: Minutes | None = None
    deadline: date | None = None
    urgent: bool = False
    important: bool = False
    context: Context | None = None
    someday: bool = False


def _until(start: datetime, end_time: time) -> datetime:
    """The first `end_time` after `start` (21:00 → 05:30 is the next morning). DST-safe."""
    local = start.astimezone(TZ)
    end = datetime.combine(local.date(), end_time, TZ)
    return end if end > local else datetime.combine(local.date() + timedelta(days=1), end_time, TZ)


class CreateFixedEvent(_Action):
    type: Literal["create_fixed_event"] = "create_fixed_event"
    title: str = Field(min_length=1)
    start: Local
    when: str | None = None
    duration_min: Minutes | None = None
    end_time: time | None = None
    weekly: bool = False

    def end(self) -> datetime:
        if self.end_time:
            return _until(self.start, self.end_time)
        # In UTC: aware + timedelta is wall-clock arithmetic, an hour off on DST nights.
        later = self.start.astimezone(UTC) + timedelta(minutes=self.duration_min or 60)
        return later.astimezone(TZ)


class AddListItem(_Action):
    type: Literal["add_list_item"] = "add_list_item"
    list_name: str = "courses"
    items: list[str] = Field(min_length=1)


class RemoveFromList(_Action):
    type: Literal["remove_from_list"] = "remove_from_list"
    list_name: str = "courses"
    items: list[str] = Field(default_factory=list)  # empty: the whole list


class CompleteTask(_Action):
    type: Literal["complete_task"] = "complete_task"
    task_id: int


class DeleteTask(_Action):
    type: Literal["delete_task"] = "delete_task"
    task_id: int


class UpdateTask(_Action):
    type: Literal["update_task"] = "update_task"
    task_id: int
    title: str | None = None
    start: Local | None = None
    day: date | None = None
    when: str | None = None
    duration_min: Minutes | None = None
    deadline: date | None = None


class CancelFixedEvent(_Action):
    """Remove the bot's 📌 Fixe events whose title contains `title`: on `day` only, or all
    from now on (a weekly one: the whole series)."""

    type: Literal["cancel_fixed_event"] = "cancel_fixed_event"
    title: str = Field(min_length=1)
    day: date | None = None
    when: str | None = None


class SetRoutine(_Action):
    type: Literal["set_routine"] = "set_routine"
    commute_min: int | None = None
    sleep_hours: float | None = None
    sleep_from: time | None = None
    sleep_to: time | None = None
    max_tasks: int | None = None


class ChangeOfPlans(_Action):
    """Unavailable from start to end_time: the planner moves what's in the way (after ✅)."""

    type: Literal["change_of_plans"] = "change_of_plans"
    start: Local
    when: str | None = None
    end_time: time

    def end(self) -> datetime:
        return _until(self.start, self.end_time)


class Query(_Action):
    type: Literal["query"] = "query"
    kind: Literal["agenda", "inbox", "backlog", "list", "routine"]
    day: date | None = None  # agenda: None means today
    when: str | None = None
    list_name: str | None = None


class Clarify(_Action):
    type: Literal["clarify"] = "clarify"
    question: str = Field(min_length=1)
    options: list[str] = Field(min_length=2, max_length=4)


Action = Annotated[
    CreateTask
    | CreateFixedEvent
    | AddListItem
    | RemoveFromList
    | CompleteTask
    | DeleteTask
    | UpdateTask
    | CancelFixedEvent
    | SetRoutine
    | ChangeOfPlans
    | Query
    | Clarify,
    Field(discriminator="type"),
]


class Submission(BaseModel):
    actions: list[Action] = Field(min_length=1)


def _s(desc: str | None = None, **kw: Any) -> dict[str, Any]:
    return {"type": "string", **({"description": desc} if desc else {}), **kw}


# Hand-written and flat (one object, `type` picks the meaning): far fewer tokens than
# pydantic's oneOf/$defs, and weak free models handle it. test_actions keeps it in sync.
TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "submit",
        "description": "Submit every action understood from the user's message.",
        "parameters": {
            "type": "object",
            "properties": {
                "actions": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "type": _s(
                                enum=[
                                    "create_task",
                                    "create_fixed_event",
                                    "add_list_item",
                                    "remove_from_list",
                                    "complete_task",
                                    "delete_task",
                                    "update_task",
                                    "cancel_fixed_event",
                                    "set_routine",
                                    "change_of_plans",
                                    "query",
                                    "clarify",
                                ]
                            ),
                            "title": _s(),
                            "start": _s("YYYY-MM-DDTHH:MM, only with a precise time"),
                            "day": _s("YYYY-MM-DD, a day without a time"),
                            "when": _s("date/time words copied from the message"),
                            "duration_min": {"type": "integer"},
                            "end_time": _s("HH:MM"),
                            "weekly": {"type": "boolean"},
                            "deadline": _s("YYYY-MM-DD"),
                            "urgent": {"type": "boolean"},
                            "important": {"type": "boolean"},
                            "context": _s(enum=["home_pc", "home", "errand", "phone", "anywhere"]),
                            "someday": {"type": "boolean"},
                            "list_name": _s(),
                            "items": {"type": "array", "items": _s()},
                            "task_id": {"type": "integer"},
                            "kind": _s(enum=["agenda", "inbox", "backlog", "list", "routine"]),
                            "commute_min": {"type": "integer"},
                            "sleep_hours": {"type": "number"},
                            "sleep_from": _s("HH:MM"),
                            "sleep_to": _s("HH:MM"),
                            "max_tasks": {"type": "integer"},
                            "question": _s(),
                            "options": {"type": "array", "items": _s()},
                        },
                        "required": ["type"],
                    },
                }
            },
            "required": ["actions"],
        },
    },
}
