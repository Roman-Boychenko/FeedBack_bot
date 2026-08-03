from __future__ import annotations

import os
from dataclasses import dataclass
from typing import List

from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    # Telegram
    telegram_token: str

    # OpenAI
    openai_api_key: str
    openai_base_url: str
    model_classifier: str
    model_reporter: str

    # Classification
    classify_max_attempts: int

    # Anonymization
    anonymization_enabled: bool
    anonymization_profile: str
    anonymization_vault_dir: str

    # Limits
    max_reviews: int
    max_file_size_mb: int
    rate_limit_per_hour: int
    max_concurrent_per_user: int

    # Webhook
    webhook_url: str
    webhook_port: int

    # Database
    database_url: str

    # Redis
    redis_url: str

    # Admins
    admin_ids: List[int]

    # Logging
    log_level: str

    # Circuit breaker
    circuit_breaker_failure_threshold: int
    circuit_breaker_recovery_timeout: int


def _get_bool(name: str, default: str) -> bool:
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "on"}


def _get_int(name: str, default: str) -> int:
    try:
        return int(os.getenv(name, default).strip())
    except ValueError:
        raise RuntimeError(f"{name} должен быть целым числом")


def _get_list_int(name: str, default: str) -> List[int]:
    raw = os.getenv(name, default).strip()
    if not raw:
        return []
    return [int(x.strip()) for x in raw.split(",") if x.strip()]


def get_settings() -> Settings:
    telegram_token = os.getenv("TELEGRAM_TOKEN", "").strip()
    openai_api_key = os.getenv("OPENAI_API_KEY", "").strip()
    openai_base_url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").strip()
    model_classifier = os.getenv("MODEL_CLASSIFIER", "gpt-3.5-turbo").strip()
    model_reporter = os.getenv("MODEL_REPORTER", "gpt-4o-mini").strip()
    log_level = os.getenv("LOG_LEVEL", "INFO").strip().upper()

    anonymization_enabled = _get_bool("ANONYMIZATION_ENABLED", "true")
    anonymization_profile = os.getenv("ANONYMIZATION_PROFILE", "ru_152").strip()
    anonymization_vault_dir = os.getenv("ANONYMIZATION_VAULT_DIR", "data/vaults").strip()

    max_reviews = _get_int("MAX_REVIEWS", "100")
    max_file_size_mb = _get_int("MAX_FILE_SIZE_MB", "50")
    rate_limit_per_hour = _get_int("RATE_LIMIT_PER_HOUR", "10")
    max_concurrent_per_user = _get_int("MAX_CONCURRENT_PER_USER", "1")

    webhook_url = os.getenv("WEBHOOK_URL", "").strip()
    webhook_port = _get_int("WEBHOOK_PORT", "8080")

    database_url = os.getenv("DATABASE_URL", "sqlite+aiosqlite:///data/reviews.db").strip()
    redis_url = os.getenv("REDIS_URL", "redis://localhost:6379/0").strip()

    admin_ids = _get_list_int("ADMIN_IDS", "")

    classify_max_attempts = _get_int("CLASSIFY_MAX_ATTEMPTS", "3")
    if classify_max_attempts < 1:
        raise RuntimeError("CLASSIFY_MAX_ATTEMPTS должен быть не меньше 1")

    circuit_breaker_failure_threshold = _get_int("CIRCUIT_BREAKER_FAILURE_THRESHOLD", "5")
    circuit_breaker_recovery_timeout = _get_int("CIRCUIT_BREAKER_RECOVERY_TIMEOUT", "60")

    missing = [
        name
        for name, value in (
            ("TELEGRAM_TOKEN", telegram_token),
            ("OPENAI_API_KEY", openai_api_key),
            ("WEBHOOK_URL", webhook_url),
        )
        if not value
    ]
    if missing:
        raise RuntimeError(
            "Не заданы обязательные переменные окружения: "
            + ", ".join(missing)
            + ".\nСкопируйте .env.example в .env и заполните значения."
        )

    return Settings(
        telegram_token=telegram_token,
        openai_api_key=openai_api_key,
        openai_base_url=openai_base_url,
        model_classifier=model_classifier,
        model_reporter=model_reporter,
        classify_max_attempts=classify_max_attempts,
        anonymization_enabled=anonymization_enabled,
        anonymization_profile=anonymization_profile,
        anonymization_vault_dir=anonymization_vault_dir,
        max_reviews=max_reviews,
        max_file_size_mb=max_file_size_mb,
        rate_limit_per_hour=rate_limit_per_hour,
        max_concurrent_per_user=max_concurrent_per_user,
        webhook_url=webhook_url,
        webhook_port=webhook_port,
        database_url=database_url,
        redis_url=redis_url,
        admin_ids=admin_ids,
        log_level=log_level,
        circuit_breaker_failure_threshold=circuit_breaker_failure_threshold,
        circuit_breaker_recovery_timeout=circuit_breaker_recovery_timeout,
    )