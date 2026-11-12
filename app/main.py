import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

import aiohttp
import structlog
from aiogram import Bot, Dispatcher
from aiogram.filters import CommandStart
from aiogram.types import Message, TelegramObject

from app.config import Settings
from app.i18n import fr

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


async def start(message: Message) -> None:
    await message.answer(fr.START)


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

    dp = Dispatcher()
    dp.update.outer_middleware(only_user(settings.telegram_user_id))
    dp.message.register(start, CommandStart())

    if settings.healthcheck_url:
        _ping = asyncio.create_task(ping_forever(settings.healthcheck_url))  # keep a reference

    log.info("bot_starting")
    await dp.start_polling(Bot(settings.telegram_token.get_secret_value()))


if __name__ == "__main__":
    asyncio.run(main())
