from __future__ import annotations

import time
from typing import Awaitable, Callable, Dict, Optional

from aiogram import BaseMiddleware
from aiogram.types import Message, TelegramObject
from redis.asyncio import Redis


class ThrottlingMiddleware(BaseMiddleware):
    def __init__(self, redis: Redis, rate_limit_per_hour: int):
        self.redis = redis
        self.rate_limit = rate_limit_per_hour

    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Optional[Any]:
        if not isinstance(event, Message):
            return await handler(event, data)

        user_id = event.from_user.id
        key = f"throttle:{user_id}"

        # Проверяем количество файлов за последний час
        now = time.time()
        hour_ago = now - 3600
        count = await self.redis.zcount(key, hour_ago, now)
        if count >= self.rate_limit:
            await event.answer(
                f"Вы превысили лимит ({self.rate_limit} файлов в час). "
                f"Пожалуйста, подождите."
            )
            return None

        # Добавляем текущий запрос и устанавливаем TTL на 1 час
        await self.redis.zadd(key, {str(now): now})
        await self.redis.expire(key, 3600)

        return await handler(event, data)


class ConcurrentLockMiddleware(BaseMiddleware):
    def __init__(self, redis: Redis, max_concurrent: int):
        self.redis = redis
        self.max_concurrent = max_concurrent

    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Optional[Any]:
        if not isinstance(event, Message) or not event.document:
            return await handler(event, data)

        user_id = event.from_user.id
        lock_key = f"concurrent:{user_id}"
        # Используем Redis для учёта активных обработок
        count = await self.redis.incr(lock_key)
        await self.redis.expire(lock_key, 300)  # авто-очистка через 5 минут

        try:
            if count > self.max_concurrent:
                await event.answer(
                    "У вас уже есть активная обработка файла. "
                    "Дождитесь её завершения."
                )
                return None
            return await handler(event, data)
        finally:
            await self.redis.decr(lock_key)