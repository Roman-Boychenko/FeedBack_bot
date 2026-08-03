from __future__ import annotations

import asyncio
import logging

from aiohttp import web
from aiogram import Bot, Dispatcher
from aiogram.webhook.aiohttp_server import (
    SimpleRequestHandler,
    setup_application,
)
from prometheus_client import generate_latest

from .bot import create_bot_and_dispatcher
from .config import get_settings
from .db import Database
from .cache import RedisCache
from .circuit_breaker import CircuitBreaker
from .metrics import Metrics

logger = logging.getLogger(__name__)


async def health(request: web.Request) -> web.Response:
    return web.Response(text="OK")


async def metrics(request: web.Request) -> web.Response:
    return web.Response(body=generate_latest(), content_type="text/plain")


async def on_startup(bot: Bot, settings: Settings, db: Database) -> None:
    await bot.set_webhook(
        url=settings.webhook_url,
        drop_pending_updates=True,
    )
    await db.create_tables()
    logger.info("Webhook установлен: %s", settings.webhook_url)


async def on_shutdown(bot: Bot) -> None:
    await bot.delete_webhook()
    await bot.session.close()


def main() -> None:
    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level),
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("aiogram").setLevel(logging.INFO)

    # Инициализация компонентов
    db = Database(settings.database_url)
    cache = RedisCache(settings.redis_url)
    circuit_breaker = CircuitBreaker(
        failure_threshold=settings.circuit_breaker_failure_threshold,
        recovery_timeout=settings.circuit_breaker_recovery_timeout,
    )
    metrics = Metrics()

    bot, dp = create_bot_and_dispatcher(
        settings,
        cache,
        db,
        circuit_breaker,
        metrics,
    )

    # Настройка webhook
    app = web.Application()
    webhook_handler = SimpleRequestHandler(dispatcher=dp, bot=bot)
    webhook_handler.register(app, path="/webhook")

    # Добавляем свои эндпоинты
    app.router.add_get("/health", health)
    app.router.add_get("/metrics", metrics)

    # Запуск
    setup_application(app, dp, bot=bot)

    # Добавляем стартовые/стоповые хуки
    app.on_startup.append(lambda _: on_startup(bot, settings, db))
    app.on_shutdown.append(lambda _: on_shutdown(bot))

    logger.info("Запуск сервера на порту %s", settings.webhook_port)
    web.run_app(app, host="0.0.0.0", port=settings.webhook_port)


if __name__ == "__main__":
    main()