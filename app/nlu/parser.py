"""Message → validated actions. The LLM only proposes; nothing here touches the DB."""

from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from app.config import TZ
from app.domain.when import resolve_when
from app.nlu.actions import TOOL, Action, CreateFixedEvent, CreateTask, Submission, UpdateTask
from app.nlu.llm_router import LLMRouter

PROMPT = (Path(__file__).parent / "prompts" / "v1.md").read_text()
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
JOURS = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")
OpenTask = tuple[int, str, datetime | date | None]


class NotUnderstood(Exception):
    pass


def system_prompt(now: datetime, tasks: list[OpenTask], lists: list[str]) -> str:
    now = now.astimezone(TZ)

    def when(w: datetime | date | None) -> str:
        if isinstance(w, datetime):
            return f" ({w.astimezone(TZ):%Y-%m-%d %H:%M})"
        return f" ({w:%Y-%m-%d})" if w else ""

    # LLMs are bad at weekday arithmetic: hand them the next days.
    coming = [now.date() + timedelta(days=i) for i in range(1, 8)]
    return PROMPT.format(
        now=f"{now:%Y-%m-%dT%H:%M}",
        weekday=WEEKDAYS[now.weekday()],
        days=", ".join(f"{JOURS[d.weekday()]}/{WEEKDAYS[d.weekday()]} = {d}" for d in coming),
        tasks="\n".join(f"#{i} {t}{when(w)}" for i, t, w in tasks) or "(none)",
        lists=", ".join(lists) or "courses",
    )


def fix_dates(a: Action, now: datetime) -> Action:
    """Python reads Hugo's date words; the LLM's own date is only the fallback."""
    if not isinstance(a, CreateTask | CreateFixedEvent | UpdateTask) or not a.when:
        return a
    r = resolve_when(a.when, now)
    if isinstance(r, datetime):
        upd: dict[str, Any] = {"start": r}
    elif r is not None and a.start:  # words had a day but no time: keep the LLM's time
        upd = {"start": datetime.combine(r, a.start.astimezone(TZ).timetz())}
    elif r is not None:
        upd = {"day": r}
    else:
        return a
    if not isinstance(a, CreateFixedEvent):
        upd.setdefault("day", None)
    return a.model_copy(update=upd)


def _actions(msg: Any) -> list[Action]:
    calls = msg.tool_calls or []
    if not calls:
        raise ValueError("no submit call")
    actions: list[Action] = []
    for call in calls:  # some models split one message over several calls
        actions += Submission.model_validate_json(call.function.arguments).actions
    return actions


async def understand(
    router: LLMRouter, text: str, now: datetime, tasks: list[OpenTask], lists: list[str]
) -> list[Action]:
    """One repair retry with the validation error, then NotUnderstood (CLAUDE.md §9)."""
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_prompt(now, tasks, lists)},
        {"role": "user", "content": text},
    ]
    for _ in range(2):
        msg = await router.chat(messages, [TOOL])
        try:
            return [fix_dates(a, now) for a in _actions(msg)]
        except (ValueError, ValidationError) as e:
            sent = [c.function.arguments for c in msg.tool_calls or []] or [msg.content or ""]
            messages += [
                {"role": "assistant", "content": "submit(" + ", ".join(sent) + ")"},
                {"role": "user", "content": f"Invalid: {str(e)[:600]}\nCall submit again, fixed."},
            ]
    raise NotUnderstood
