"""One bot, several people: nobody ever reaches someone else's data or calendar."""

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.bot import accounts as acc
from app.config import Settings
from app.nlu import actions as A

HUGO, LEA, STRANGER = 1, 2, 3


@pytest.fixture
def accounts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> acc.Accounts:
    # A GCal stand-in that just shows which calendar ids it was built with.
    monkeypatch.setattr(acc, "make_gcal", lambda key, p, f=None, pr=None: (p, f, pr) if p else None)
    s = Settings(
        _env_file=None,  # type: ignore[call-arg]
        telegram_token="x",  # type: ignore[arg-type]
        telegram_user_id=HUGO,
        telegram_guest_ids=[LEA],
        database_url=f"sqlite:///{tmp_path}/bot.db",
        gcal_planning_id="hugo-planning",
        gcal_fixe_id="hugo-fixe",
    )
    return acc.Accounts(s)


async def test_each_user_has_their_own_data(accounts: acc.Accounts, tmp_path: Path) -> None:
    hugo, lea = accounts.get(HUGO), accounts.get(LEA)
    assert accounts.db_file(HUGO) == tmp_path / "bot.db"  # Hugo's files didn't move
    assert accounts.db_file(LEA) == tmp_path / "users" / str(LEA) / "bot.db"

    await hugo.apply([A.AddListItem(items=["lait"])], "…")
    await lea.apply([A.CreateTask(title="Réviser")], "…")
    assert [i.text for i in hugo.list_items("courses")] == ["lait"]
    assert lea.list_items("courses") == [] and hugo.open_tasks() == []
    with pytest.raises(PermissionError):
        accounts.get(STRANGER)


async def test_guests_never_get_hugos_calendars(accounts: acc.Accounts) -> None:
    gcal: Any = accounts.get(HUGO).gcal
    assert gcal == ("hugo-planning", "hugo-fixe", None)
    assert accounts.get(LEA).gcal is None  # until Léa runs /setup
    accounts.connect(LEA, "lea-planning", "lea-fixe")
    assert accounts.get(LEA).gcal == ("lea-planning", "lea-fixe", None)
    assert accounts.get(HUGO).gcal == ("hugo-planning", "hugo-fixe", None)


async def test_middleware_routes_by_sender(accounts: acc.Accounts) -> None:
    seen: list[Any] = []

    async def handler(event: Any, data: dict[str, Any]) -> str:
        seen.append(data["ex"])
        return "handled"

    mw = acc.per_user(accounts)

    def data(uid: int, chat: str = "private") -> Any:
        user, where = SimpleNamespace(id=uid), SimpleNamespace(type=chat)
        return {"event_from_user": user, "event_chat": where}

    assert await mw(handler, None, data(LEA)) == "handled"  # type: ignore[arg-type]
    assert await mw(handler, None, data(HUGO)) == "handled"  # type: ignore[arg-type]
    assert await mw(handler, None, data(STRANGER)) is None  # type: ignore[arg-type]
    assert await mw(handler, None, data(HUGO, "group")) is None  # type: ignore[arg-type]
    assert await mw(handler, None, {}) is None  # type: ignore[arg-type]  # e.g. channel posts
    assert seen == [accounts.get(LEA), accounts.get(HUGO)]
