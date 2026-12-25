import asyncio
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import aiohttp
import structlog
from aiogram import Bot, Dispatcher
from aiogram.types import BotCommand, TelegramObject
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.bot.executor import Executor
from app.bot.handlers import router, voice_queue_forever
from app.config import Settings
from app.db.backup import backups_forever
from app.db.session import make_engine
from app.gcal.client import gcal_from_settings
from app.i18n import fr
from app.nlu.llm_router import groq_client, router_from_settings

log = structlog.get_logger()

Handler = Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]]
Middleware = Callable[[Handler, TelegramObject, dict[str, Any]], Awaitable[Any]]


def only_user(user_id: int) -> Middleware:
    """Silently drop every update that isn't from the whitelisted user."""

    async def middleware(handler: Handler, event: TelegramObject, data: dict[str, Any]) -> Any:
        user = data.get("event_from_user")
        if user is None or user.id != user_id:
            return None
        return await handler(event, data)

    return middleware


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
    structlog.configure(
        processors=[*pre_chain, structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
    )


async def main() -> None:
    setup_logging()
    settings = Settings()
    engine = make_engine(settings.database_url)
    gcal = gcal_from_settings(settings)
    ex = Executor(sessionmaker(engine, expire_on_commit=False), gcal)
    llm = router_from_settings(settings)
    stt = groq_client(settings)
    bot = Bot(settings.telegram_token.get_secret_value())

    # Injected into handlers by argument name.
    dp = Dispatcher(ex=ex, llm=llm, stt=stt)
    dp.update.outer_middleware(only_user(settings.telegram_user_id))
    dp.include_router(router)
    await bot.set_my_commands(
        [BotCommand(command=c, description=d) for c, d in fr.COMMANDS.items()]
    )

    db_file = Path(make_url(settings.database_url).database or "data/bot.db")
    uid = settings.telegram_user_id
    background = [
        asyncio.create_task(backups_forever(db_file, bot, uid)),
        asyncio.create_task(voice_queue_forever(bot, uid, ex, llm, stt)),
    ]
    if settings.healthcheck_url:
        background.append(asyncio.create_task(ping_forever(settings.healthcheck_url)))

    log.info(
        "bot_starting",
        calendar_configured=gcal is not None,
        llm=[p.name for p in llm.providers] if llm else [],
        stt=stt is not None,
    )
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
