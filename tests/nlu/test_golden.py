"""Golden set (CLAUDE.md §9): Hugo-style messages and the actions they must give.

CI only checks the file. Against the live providers (uses ~50 requests, paced for Groq):
    GOLDEN_LIVE=1 pytest tests/nlu/test_golden.py -s
"""

import asyncio
import json
import os
from datetime import date, datetime, time
from pathlib import Path
from typing import Any

import pytest

from app.config import TZ, Settings
from app.nlu.actions import TOOL, Action
from app.nlu.llm_router import AllProvidersDown, router_from_settings
from app.nlu.parser import understand

GOLDEN = json.loads((Path(__file__).parent / "golden" / "cases.json").read_text())
PROPS = TOOL["function"]["parameters"]["properties"]["actions"]["items"]["properties"]


def _value(a: Action, key: str) -> Any:
    v = getattr(a, key, None)
    if isinstance(v, datetime):
        return f"{v.astimezone(TZ):%Y-%m-%dT%H:%M}"
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, time):
        return f"{v:%H:%M}"
    return v


def matches(a: Action, exp: dict[str, Any]) -> bool:
    for k, v in exp.items():
        if k == "items":
            got = " ".join(getattr(a, "items", [])).lower()
            if not all(item in got for item in v) or (not v and got):  # [] = none
                return False
        elif k == "day" and getattr(a, "start", None) and not getattr(a, "day", None):
            if _value(a, "start")[:10] != v:  # a day given as a start that day is fine
                return False
        elif _value(a, k) != v:
            return False
    return True


def passes(actions: list[Action], expected: list[dict[str, Any]]) -> bool:
    if sorted(a.type for a in actions) != sorted(e["type"] for e in expected):
        return False
    left = list(actions)
    for e in expected:
        hit = next((a for a in left if matches(a, e)), None)
        if hit is None:
            return False
        left.remove(hit)
    return True


def test_golden_file_is_valid() -> None:
    assert len(GOLDEN["cases"]) >= 45
    for case in GOLDEN["cases"]:
        for exp in case["expect"]:
            assert exp["type"] in PROPS["type"]["enum"], case
            assert set(exp) <= set(PROPS), case


@pytest.mark.skipif(not os.environ.get("GOLDEN_LIVE"), reason="live LLM run: GOLDEN_LIVE=1")
async def test_golden_live() -> None:
    router = router_from_settings(Settings())
    assert router is not None
    now = datetime.fromisoformat(GOLDEN["now"]).replace(tzinfo=TZ)
    tasks = [(i, title, None) for i, title in GOLDEN["tasks"]]
    failed = []
    for i, case in enumerate(GOLDEN["cases"]):
        if i:  # Groq 120b: 10 req/min and 8K tokens/min (~1.35K per call): one call per ~10 s
            await asyncio.sleep(float(os.environ.get("GOLDEN_SLEEP", "10")))
        try:
            actions = await understand(router, case["text"], now, tasks, GOLDEN["lists"])
        except AllProvidersDown:  # a provider hiccup counts as a miss, the run goes on
            failed.append(f"{case['text']}\n    got: all providers down")
            continue
        if not passes(actions, case["expect"]):
            got = [a.model_dump(exclude_defaults=True, mode="json") for a in actions]
            failed.append(f"{case['text']}\n    got {got}")
    n = len(GOLDEN["cases"])
    print(f"\n{n - len(failed)}/{n} passed\n" + "\n".join(failed))
    assert len(failed) <= n // 10
