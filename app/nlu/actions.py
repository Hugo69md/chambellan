"""What the LLM may propose (CLAUDE.md §9). Validated here; only the executor applies them.

ponytail: Phase 2 subset. ChangeOfPlans/SetDND/SetLocation/AddNote arrive with the features
they drive (Phases 3-5).
"""

from datetime import date, datetime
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


class CreateFixedEvent(_Action):
    type: Literal["create_fixed_event"] = "create_fixed_event"
    title: str = Field(min_length=1)
    start: Local
    when: str | None = None
    duration_min: Minutes | None = None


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


class Query(_Action):
    type: Literal["query"] = "query"
    kind: Literal["agenda", "inbox", "backlog", "list"]
    day: date | None = None  # agenda: None means today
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
                                    "query",
                                    "clarify",
                                ]
                            ),
                            "title": _s(),
                            "start": _s("YYYY-MM-DDTHH:MM, only with a precise time"),
                            "day": _s("YYYY-MM-DD, a day without a time"),
                            "when": _s("date/time words copied from the message"),
                            "duration_min": {"type": "integer"},
                            "deadline": _s("YYYY-MM-DD"),
                            "urgent": {"type": "boolean"},
                            "important": {"type": "boolean"},
                            "context": _s(enum=["home_pc", "home", "errand", "phone", "anywhere"]),
                            "someday": {"type": "boolean"},
                            "list_name": _s(),
                            "items": {"type": "array", "items": _s()},
                            "task_id": {"type": "integer"},
                            "kind": _s(enum=["agenda", "inbox", "backlog", "list"]),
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
