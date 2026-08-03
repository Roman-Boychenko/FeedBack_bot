from __future__ import annotations

from aiogram import Bot, Dispatcher
from aiogram.filters import Command
from aiogram.types import BotCommand

from .cache import RedisCache
from .config import Settings
from .db import Database
from .handlers import register_handlers
from .middleware import ThrottlingMiddleware, ConcurrentLockMiddleware
from .metrics import Metrics
from .circuit_breaker import CircuitBreaker


def create_bot_and_dispatcher(
    settings: Settings,
    cache: RedisCache,
    db: Database,
    circuit_breaker: CircuitBreaker,
    metrics: Metrics,
) -> tuple[Bot, Dispatcher]:
    bot = Bot(token=settings.telegram_token)
    dp = Dispatcher()

    # Регистрируем middleware
    dp.message.middleware(ThrottlingMiddleware(cache._redis, settings.rate_limit_per_hour))
    dp.message.middleware(ConcurrentLockMiddleware(cache._redis, settings.max_concurrent_per_user))

    # Регистрируем хендлеры
    register_handlers(dp, bot, settings, cache, db, metrics, circuit_breaker)

    # Устанавливаем команды бота
    async def set_commands():
        await bot.set_my_commands([
            BotCommand(command="/start", description="Запустить бота"),
            BotCommand(command="/help", description="Справка"),
            BotCommand(command="/agree", description="Подтвердить согласие на обработку данных"),
        ])
    dp.startup.register(set_commands)

    return bot, dp