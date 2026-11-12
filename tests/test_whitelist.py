from types import SimpleNamespace
from typing import Any

from app.main import only_user


async def test_only_owner_gets_through() -> None:
    seen: list[int] = []

    async def handler(event: Any, data: dict[str, Any]) -> str:
        seen.append(data["event_from_user"].id)
        return "handled"

    mw = only_user(42)
    assert await mw(handler, None, {"event_from_user": SimpleNamespace(id=42)}) == "handled"  # type: ignore[arg-type]
    assert await mw(handler, None, {"event_from_user": SimpleNamespace(id=7)}) is None  # type: ignore[arg-type]
    assert await mw(handler, None, {}) is None  # type: ignore[arg-type]  # e.g. channel posts
    assert seen == [42]
