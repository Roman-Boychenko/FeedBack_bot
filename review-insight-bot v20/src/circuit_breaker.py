from __future__ import annotations

import time
import logging

logger = logging.getLogger(__name__)


class CircuitBreakerError(Exception):
    pass


class CircuitBreaker:
    """Простой circuit breaker для защиты от сбоев API."""

    def __init__(self, failure_threshold: int, recovery_timeout: int):
        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout
        self.failure_count = 0
        self.last_failure_time = 0.0
        self.state = "closed"  # closed, open, half-open

    def check(self) -> None:
        """Проверяет состояние, может выбросить CircuitBreakerError."""
        if self.state == "open":
            if time.time() - self.last_failure_time > self.recovery_timeout:
                self.state = "half-open"
                logger.info("Circuit breaker переходит в half-open")
            else:
                raise CircuitBreakerError("Сервис временно недоступен (circuit breaker open)")
        elif self.state == "half-open":
            # В half-open пропускаем один запрос
            pass

    def record_success(self) -> None:
        """Запись успешного вызова."""
        if self.state == "half-open":
            self.state = "closed"
            self.failure_count = 0
            logger.info("Circuit breaker возвращён в closed")
        elif self.state == "closed":
            self.failure_count = 0

    def record_failure(self) -> None:
        """Запись неудачного вызова."""
        self.failure_count += 1
        self.last_failure_time = time.time()
        if self.state == "closed" and self.failure_count >= self.failure_threshold:
            self.state = "open"
            logger.warning("Circuit breaker переходит в open (порог ошибок достигнут)")
        elif self.state == "half-open":
            # Ошибка в half-open – сразу возвращаем в open
            self.state = "open"
            logger.warning("Circuit breaker возвращён в open (ошибка в half-open)")