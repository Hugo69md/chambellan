from datetime import UTC, datetime

from app.config import Settings
from app.i18n import fr
from app.notify.mail import send_mail


def test_ticket_carries_what_is_needed_to_debug() -> None:
    body = fr.ticket_body(
        "Léa (id 2, invité)",
        datetime(2026, 12, 25, 17, 40, tzinfo=UTC),
        "il a mis lundi au lieu de mardi",
        "📌 Kiné · lun. 28 déc. 18:00–19:00",
        "kiné mardi 18h",
        [{"type": "create_fixed_event", "title": "Kiné", "start": "2026-12-28T18:00:00+01:00"}],
        False,
        "groq-120b (en pause), groq-20b",
    )
    for part in ("18:40 (Paris)", "lundi au lieu de mardi", "📌 Kiné", "kiné mardi 18h",
                 "create_fixed_event", "Annulé depuis : non", "groq-120b (en pause)"):  # fmt: skip
        assert part in body, part
    bare = fr.ticket_body("Hugo", datetime.now(UTC), "", "", None, [], None, "aucune")
    assert "(aucune)" in bare and "Actions" not in bare  # not one of our summaries


async def test_no_mail_settings_means_fallback() -> None:
    s = Settings(_env_file=None, telegram_token="x", telegram_user_id=1)  # type: ignore[arg-type,call-arg]
    assert await send_mail(s, "s", "b") is False
