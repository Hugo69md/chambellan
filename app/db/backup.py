import asyncio
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import structlog
from aiogram import Bot
from aiogram.types import FSInputFile

from app.i18n import fr

log = structlog.get_logger()
DAY_S = 86400


def backup_once(db_file: Path, folder: Path, now: datetime, keep: int = 14) -> Path:
    """Consistent online copy (sqlite backup API), then keep only the newest `keep`."""
    folder.mkdir(exist_ok=True)
    dest = folder / f"bot-{now:%Y%m%d-%H%M%S}.db"
    with closing(sqlite3.connect(db_file)) as src, closing(sqlite3.connect(dest)) as dst:
        src.backup(dst)
    for old in sorted(folder.glob("bot-*.db"))[:-keep]:
        old.unlink()
    return dest


async def backups_forever(db_file: Path, bot: Bot, user_id: int) -> None:
    """Daily backup next to the DB, weekly copy to Hugo on Telegram (off-VPS).

    Driven by file times, so restarts and deploys don't reset the schedule.
    """
    folder = db_file.parent / "backups"
    sent = folder / ".last_sent"
    while True:
        try:
            backups = sorted(folder.glob("bot-*.db"))
            if not backups or time.time() - backups[-1].stat().st_mtime > DAY_S:
                now = datetime.now(UTC)
                backups.append(await asyncio.to_thread(backup_once, db_file, folder, now))
            if not sent.exists() or time.time() - sent.stat().st_mtime > 7 * DAY_S:
                await bot.send_document(
                    user_id,
                    FSInputFile(backups[-1]),
                    caption=fr.BACKUP_CAPTION,
                    disable_notification=True,
                )
                sent.touch()
        except Exception:
            log.exception("backup_failed")
        await asyncio.sleep(3600)
