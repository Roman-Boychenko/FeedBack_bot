from __future__ import annotations

import json
import pickle
from typing import Any, Optional

import redis.asyncio as redis


class RedisCache:
    """Кэш с TTL на базе Redis."""

    def __init__(self, redis_url: str, ttl_seconds: int = 86400):  # 24 часа
        self._redis = redis.from_url(redis_url, decode_responses=False)
        self._ttl = ttl_seconds

    async def get(self, key: str) -> Optional[Any]:
        data = await self._redis.get(key)
        if data is None:
            return None
        try:
            return pickle.loads(data)
        except Exception:
            return None

    async def set(self, key: str, value: Any) -> None:
        data = pickle.dumps(value)
        await self._redis.setex(key, self._ttl, data)

    async def __contains__(self, key: str) -> bool:
        return await self._redis.exists(key) == 1