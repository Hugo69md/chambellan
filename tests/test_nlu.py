import json
import typing
from datetime import date, datetime
from types import SimpleNamespace
from typing import Any

import httpx
import openai
import pytest

from app.config import TZ
from app.nlu import actions as A
from app.nlu.llm_router import AllProvidersDown, LLMRouter, Provider
from app.nlu.parser import NotUnderstood, understand

SAT = datetime(2026, 12, 19, 10, 0, tzinfo=TZ)


def test_tool_schema_matches_the_models() -> None:
    props = A.TOOL["function"]["parameters"]["properties"]["actions"]["items"]["properties"]
    models = typing.get_args(typing.get_args(A.Action)[0])
    assert set(props["type"]["enum"]) == {m.model_fields["type"].default for m in models}
    fields = {f for m in models for f in m.model_fields} - {"type"}
    assert fields == set(props) - {"type"}


def test_nulls_are_absent_and_naive_times_are_paris() -> None:
    sub = A.Submission.model_validate(
        {
            "actions": [
                {
                    "type": "create_task",
                    "title": "X",
                    "start": "2026-12-25T10:00",
                    "urgent": None,
                    "day": "",
                    "context": None,
                }
            ]
        }  # fmt: skip
    )
    t = sub.actions[0]
    assert isinstance(t, A.CreateTask) and t.urgent is False and t.day is None
    assert t.start == datetime(2026, 12, 25, 10, 0, tzinfo=TZ)


def call(args: dict[str, Any] | str) -> SimpleNamespace:
    raw = args if isinstance(args, str) else json.dumps(args)
    return SimpleNamespace(
        tool_calls=[SimpleNamespace(function=SimpleNamespace(arguments=raw))], content=None
    )


class FakeRouter:
    def __init__(self, *replies: SimpleNamespace) -> None:
        self.replies = list(replies)
        self.seen: list[list[dict[str, Any]]] = []

    async def chat(self, messages: list[dict[str, Any]], tools: list[Any]) -> SimpleNamespace:
        self.seen.append(list(messages))
        return self.replies.pop(0)


async def test_python_decides_the_date_from_the_words() -> None:
    def task(when: str, **kw: str) -> dict[str, str]:
        return {"type": "create_task", "title": "X", "when": when, **kw}

    llm_says_wednesday = {
        "actions": [
            {**task("vendredi 10h", start="2026-12-23T10:00"), "type": "create_fixed_event"},
            task("demain", day="2026-12-21"),
            task("demain matin", start="2026-12-20T08:00"),
            task("samedi prochain", day="2026-12-26"),
        ]
    }
    router: Any = FakeRouter(call(llm_says_wednesday))
    got = await understand(router, "…", SAT, [], [])
    assert got[0].start == datetime(2026, 12, 25, 10, 0, tzinfo=TZ)  # type: ignore[union-attr]
    assert got[1].day == date(2026, 12, 20)  # type: ignore[union-attr]
    assert got[2].start == datetime(2026, 12, 20, 8, 0, tzinfo=TZ)  # type: ignore[union-attr]
    assert got[3].day == date(2026, 12, 26)  # type: ignore[union-attr]  (unsure: LLM's)


async def test_one_repair_retry_then_not_understood() -> None:
    ok = {"actions": [{"type": "add_list_item", "items": ["savon"]}]}
    router: Any = FakeRouter(call({"actions": [{"type": "fly"}]}), call(ok))
    assert isinstance((await understand(router, "savon", SAT, [], []))[0], A.AddListItem)
    assert "Invalid" in router.seen[1][-1]["content"]  # the error went back to the model

    router = FakeRouter(call("not json"), SimpleNamespace(tool_calls=None, content="hi"))
    with pytest.raises(NotUnderstood):
        await understand(router, "…", SAT, [], [])


def err(status: int) -> openai.APIStatusError:
    resp = httpx.Response(
        status, request=httpx.Request("POST", "http://x"), headers={"retry-after": "7"}
    )
    cls = openai.RateLimitError if status == 429 else openai.InternalServerError
    return cls("boom", response=resp, body=None)


class FakeClient:
    def __init__(self, outcome: Exception | str) -> None:
        self.outcome = outcome
        self.calls = 0
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    async def create(self, **_: Any) -> SimpleNamespace:
        self.calls += 1
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return SimpleNamespace(choices=[SimpleNamespace(message=self.outcome)])


async def test_router_falls_back_and_rests_a_limited_provider() -> None:
    groq, backup = FakeClient(err(429)), FakeClient("from backup")
    r = LLMRouter([Provider("groq", groq, "m"), Provider("or", backup, "m")])
    assert await r.chat([], []) == "from backup"
    assert await r.chat([], []) == "from backup"
    assert groq.calls == 1  # resting for its retry-after, not hammered


async def test_all_down_raises() -> None:
    r = LLMRouter(
        [Provider("a", FakeClient(err(500)), "m"), Provider("b", FakeClient(err(429)), "m")]
    )
    with pytest.raises(AllProvidersDown):
        await r.chat([], [])
