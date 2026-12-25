import asyncio
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import aiohttp
import structlog
from aiogram import Bot, Dispatcher
from aiogram.types import BotCommand

from app.bot import setup
from app.bot.accounts import Accounts, per_user
from app.bot.executor import Executor
from app.bot.handlers import plan_forever, router, voice_queue_forever
from app.config import Settings
from app.db.backup import backups_forever
from app.i18n import fr
from app.nlu.llm_router import (
    groq_client,
    low_balance,
    openrouter_credit,
    router_from_settings,
    strong_router,
)

log = structlog.get_logger()
DAY = timedelta(days=1)


async def ping_forever(url: str) -> None:
    # ponytail: pings while the event loop is alive, not proof polling works; tie to
    # last successful getUpdates if that ever matters.
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
        while True:
            try:
                async with session.get(url):
                    pass
            except (aiohttp.ClientError, TimeoutError):
                log.warning("healthcheck_ping_failed")
            await asyncio.sleep(300)


async def credit_forever(bot: Bot, ex: Executor, s: Settings) -> None:
    """Every 6 h: OpenRouter balance under the threshold → tell Hugo, at most once a day."""
    assert s.openrouter_api_key is not None
    key = s.openrouter_api_key.get_secret_value()
    while True:
        got = await openrouter_credit(key)
        balance = low_balance(*got, s.openrouter_low_balance_usd) if got else None
        last = ex.setting("credit_alert_at")
        now = datetime.now(UTC)
        if balance is not None and (last is None or now - datetime.fromisoformat(last) > DAY):
            try:
                await bot.send_message(s.telegram_user_id, fr.low_credit(balance))
                ex.set_setting("credit_alert_at", now.isoformat())
            except Exception:
                log.exception("credit_alert_failed")
        await asyncio.sleep(6 * 3600)


def setup_logging() -> None:
    """JSON logs for our code and for libraries using stdlib logging (aiogram)."""
    pre_chain: list[Any] = [
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso"),
    ]
    handler = logging.StreamHandler()
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            foreign_pre_chain=pre_chain,
            processors=[
                structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                structlog.processors.JSONRenderer(),
            ],
        )
    )
    logging.basicConfig(handlers=[handler], level=logging.INFO)
    logging.getLogger("alembic").setLevel(logging.WARNING)  # plugin chatter at each start
    logging.getLogger("alembic.runtime.migration").setLevel(logging.INFO)  # "Running upgrade"
    structlog.configure(
        processors=[*pre_chain, structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
    )


async def main() -> None:
    setup_logging()
    settings = Settings()
    llm = router_from_settings(settings)
    stt = groq_client(settings)
    bot = Bot(settings.telegram_token.get_secret_value())
    background: list[asyncio.Task[Any]] = []

    def start_jobs(uid: int, home: Path, ex: Executor) -> None:
        """Per user: daily DB backup (weekly copy to them), voice queue, planner loop."""
        background.append(asyncio.create_task(backups_forever(accounts.db_file(uid), bot, uid)))
        background.append(
            asyncio.create_task(voice_queue_forever(bot, uid, ex, llm, stt, home / "voice"))
        )
        background.append(asyncio.create_task(plan_forever(bot, uid, ex)))

    accounts = Accounts(settings, start_jobs)
    for uid in accounts.known():  # migrates each DB, restarts their jobs
        accounts.get(uid)

    # Injected into handlers by argument name; `ex`, `home`, `accounts` by `per_user`.
    dp = Dispatcher(llm=llm, llm_strong=strong_router(settings, llm), stt=stt)
    dp.update.outer_middleware(per_user(accounts))
    dp.include_router(setup.router)  # first: /start, /setup and pasted calendar ids
    dp.include_router(router)
    await bot.set_my_commands(
        [BotCommand(command=c, description=d) for c, d in fr.COMMANDS.items()]
    )
    if settings.healthcheck_url:
        background.append(asyncio.create_task(ping_forever(settings.healthcheck_url)))
    if settings.openrouter_api_key and settings.openrouter_paid_model:
        admin = accounts.get(accounts.admin)  # Hugo pays, Hugo is told
        background.append(asyncio.create_task(credit_forever(bot, admin, settings)))

    log.info(
        "bot_starting",
        users=len(accounts.known()),
        guests_allowed=len(settings.telegram_guest_ids),
        hugo_calendar=accounts.get(accounts.admin).gcal is not None,
        llm=[p.name for p in llm.providers] if llm else [],
        stt=stt is not None,
    )
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
