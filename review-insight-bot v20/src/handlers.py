from __future__ import annotations

import hashlib
import json
import logging
from io import BytesIO
from typing import Any, Dict

import pandas as pd
from aiogram import Bot, Dispatcher, types
from aiogram.filters import Command
from aiogram.types import Message, BufferedInputFile

from .analyzer import ReviewAnalyzer
from .anonymizer import Anonymizer
from .cache import RedisCache
from .config import Settings
from .db import Database
from .circuit_breaker import CircuitBreaker
from .metrics import Metrics

logger = logging.getLogger(__name__)

REQUIRED_COLUMN = "review_text"
MAX_TELEGRAM_MESSAGE = 4000

PRIVACY_DISCLAIMER = (
    "🔒 Обработка данных: перед отправкой в LLM тексты отзывов обезличиваются "
    "(email, телефоны, ИНН и т.п. заменяются токенами) – модель работает "
    "с обезличенным текстом. Соответствия «токен → оригинал» хранятся только "
    "на время обработки одного файла и удаляются сразу после отправки "
    "результатов.\n\n"
    "Для продолжения отправки файла необходимо ваше явное согласие на обработку "
    "персональных данных в соответствии с Политикой конфиденциальности. "
    "Нажмите /agree, чтобы подтвердить согласие."
)


def register_handlers(
    dp: Dispatcher,
    bot: Bot,
    settings: Settings,
    cache: RedisCache,
    db: Database,
    metrics: Metrics,
    circuit_breaker: CircuitBreaker,
) -> None:
    """Регистрирует все хендлеры."""

    anonymizer = Anonymizer(
        enabled=settings.anonymization_enabled,
        profile=settings.anonymization_profile,
        vault_dir=settings.anonymization_vault_dir,
    )

    # Хранилище согласий пользователей (в Redis с TTL 1 год)
    async def user_agreed(user_id: int) -> bool:
        key = f"agreement:{user_id}"
        return await cache._redis.exists(key) == 1

    async def set_user_agreed(user_id: int) -> None:
        key = f"agreement:{user_id}"
        await cache._redis.setex(key, 31536000, "agreed")  # 1 год

    @dp.message(Command("agree"))
    async def cmd_agree(message: Message) -> None:
        await set_user_agreed(message.from_user.id)
        await message.answer(
            "✅ Спасибо! Ваше согласие на обработку персональных данных получено. "
            "Теперь вы можете отправлять файлы с отзывами."
        )

    @dp.message(Command("start"))
    async def cmd_start(message: Message) -> None:
        await message.answer(
            "Привет! Я – нейро-ассистент для анализа отзывов.\n"
            "Отправь мне Excel-файл (.xlsx или .xls) с колонкой 'review_text'.\n"
            "Я определю тональность, темы, сгенерирую отчёт и даже напишу "
            "черновики ответов на негативные отзывы! 🚀\n\n" + PRIVACY_DISCLAIMER
        )

    @dp.message(Command("help"))
    async def cmd_help(message: Message) -> None:
        await message.answer(
            "Инструкция:\n"
            "1. Подготовь Excel-файл с колонкой 'review_text'.\n"
            "2. Отправь его мне (как файл).\n"
            f"3. Подожди несколько секунд – я обработаю до {settings.max_reviews} отзывов.\n"
            "4. Получишь текстовый отчёт, HTML-дашборд и черновики ответов на негатив.\n"
            "Также я покажу примеры JSON-ответов модели.\n"
            "Для повторного анализа отправь новый файл.\n\n" + PRIVACY_DISCLAIMER
        )

    @dp.message(Command("admin_stats"))
    async def cmd_admin_stats(message: Message) -> None:
        if message.from_user.id not in settings.admin_ids:
            await message.answer("⛔ Эта команда доступна только администраторам.")
            return
        stats = await db.get_admin_stats()
        text = (
            f"**Статистика сервера:**\n"
            f"Всего анализов: {stats['total_analyses']}\n"
            f"Всего токенов: {stats['total_tokens']}\n"
            f"Средняя стоимость за анализ: ${stats['avg_cost_usd']:.4f}\n"
        )
        await message.answer(text)

    @dp.message(Command("admin_pause"))
    async def cmd_admin_pause(message: Message) -> None:
        if message.from_user.id not in settings.admin_ids:
            await message.answer("⛔ Эта команда доступна только администраторам.")
            return
        # Устанавливаем флаг в Redis
        await cache._redis.set("maintenance_mode", "1")
        await message.answer("🔧 Бот переведён в режим обслуживания. Новые файлы не принимаются.")

    @dp.message(Command("admin_resume"))
    async def cmd_admin_resume(message: Message) -> None:
        if message.from_user.id not in settings.admin_ids:
            await message.answer("⛔ Эта команда доступна только администраторам.")
            return
        await cache._redis.delete("maintenance_mode")
        await message.answer("✅ Бот снова активен.")

    @dp.message(lambda msg: msg.document is not None)
    async def handle_document(message: Message) -> None:
        # Проверка режима обслуживания
        if await cache._redis.exists("maintenance_mode"):
            await message.answer("🔧 Бот временно на обслуживании. Попробуйте позже.")
            return

        # Проверка согласия
        if not await user_agreed(message.from_user.id):
            await message.answer(
                "❌ Для обработки персональных данных требуется ваше согласие.\n"
                "Нажмите /agree, чтобы подтвердить."
            )
            return

        file_ext = message.document.file_name.split(".")[-1].lower()
        if file_ext not in ("xlsx", "xls"):
            await message.answer("Пожалуйста, отправь Excel-файл (.xlsx или .xls).")
            return

        # Проверка размера файла
        if message.document.file_size > settings.max_file_size_mb * 1024 * 1024:
            await message.answer(
                f"Файл слишком большой (макс. {settings.max_file_size_mb} МБ)."
            )
            return

        processing_msg = await message.answer("⏳ Принимаю файл. Начинаю обработку...")
        vault_path = None

        try:
            file_info = await bot.get_file(message.document.file_id)
            file_bytes = await bot.download_file(file_info.file_path)
            file_data = file_bytes.read()
            file_hash = hashlib.md5(file_data).hexdigest()

            # Проверяем кэш
            cached = await cache.get(file_hash)
            if cached is not None:
                await processing_msg.edit_text("Нашёл кэшированный результат, отправляю...")
                await send_results(message, cached)
                metrics.record_analysis(cached["stats"])
                return

            # Читаем Excel
            df = pd.read_excel(BytesIO(file_data))
            if REQUIRED_COLUMN not in df.columns:
                await message.answer(f"В файле нет колонки '{REQUIRED_COLUMN}'. Проверь структуру.")
                await processing_msg.delete()
                return

            df["clean_text"] = df[REQUIRED_COLUMN].astype(str).str.lower()
            df["clean_text"] = df["clean_text"].str.replace(r"[^\w\s]", "", regex=True)
            df = df[df["clean_text"].str.len() > 3].reset_index(drop=True)

            if len(df) == 0:
                await message.answer("После очистки не осталось отзывов. Проверь содержимое.")
                await processing_msg.delete()
                return

            truncated = len(df) > settings.max_reviews
            if truncated:
                df = df.head(settings.max_reviews)

            note = f" (обработаю первые {settings.max_reviews})" if truncated else ""
            await processing_msg.edit_text(
                f"🔒 Обезличиваю {len(df)} отзывов перед отправкой в LLM{note}..."
            )

            vault_path = anonymizer.new_vault_path(batch_id=file_hash)
            anonymized_texts = anonymizer.sanitize_batch(df["clean_text"].tolist(), vault_path)

            await processing_msg.edit_text(
                f"Начинаю анализ {len(anonymized_texts)} отзывов{note}..."
            )

            analyzer = ReviewAnalyzer(
                api_key=settings.openai_api_key,
                base_url=settings.openai_base_url,
                model_clf=settings.model_classifier,
                model_rep=settings.model_reporter,
                classify_max_attempts=settings.classify_max_attempts,
                circuit_breaker=circuit_breaker,
            )

            results = await analyzer.process_reviews(anonymized_texts)
            stats = analyzer.aggregate(results)

            anonymized_originals = anonymizer.sanitize_batch(df[REQUIRED_COLUMN].astype(str).tolist(), vault_path)
            report = await analyzer.generate_report(stats, anonymized_originals)

            negative_indices = [i for i, r in enumerate(results) if r.get("sentiment") == "negative"]
            drafts = []
            if negative_indices:
                await processing_msg.edit_text(
                    f"Генерирую черновики ответов для {len(negative_indices)} негативных отзывов..."
                )
                negative_texts_anon = [anonymized_originals[i] for i in negative_indices]
                drafts = await analyzer.generate_reply_drafts(negative_texts_anon)

            await processing_msg.edit_text("Строю интерактивный дашборд...")
            html_dashboard = analyzer.create_dashboard(results, df)

            total_tokens = stats.get("total_tokens", 0)
            # Примерная стоимость (считаем по $0.0015 за 1000 токенов для gpt-3.5 и т.д.)
            cost_usd = (total_tokens / 1000) * 0.002  # усреднённо

            result_package = {
                "stats": stats,
                "report": report,
                "drafts": drafts,
                "negative_texts": [df.iloc[i][REQUIRED_COLUMN] for i in negative_indices] if negative_indices else [],
                "html": html_dashboard,
                "sample_results": results[:5],
            }

            # Сохраняем в кэш
            await cache.set(file_hash, result_package)

            # Сохраняем в БД
            await db.add_analysis({
                "user_id": message.from_user.id,
                "file_hash": file_hash,
                "total_reviews": stats["total"],
                "sentiments_positive": stats["sentiments"]["positive"],
                "sentiments_negative": stats["sentiments"]["negative"],
                "sentiments_neutral": stats["sentiments"]["neutral"],
                "top_topics": stats["top_topics"],
                "avg_confidence": stats["avg_confidence"],
                "unresolved": stats["unresolved"],
                "suspicious_injection_count": stats["suspicious_injection_count"],
                "report": report,
                "drafts": drafts,
                "dashboard_html": html_dashboard,
                "total_tokens": total_tokens,
                "total_cost_usd": cost_usd,
            })

            metrics.record_analysis(stats)

            await processing_msg.delete()
            await send_results(message, result_package)

        except Exception as exc:
            logger.exception("Ошибка обработки файла от пользователя %s", message.from_user.id)
            await message.answer(f"❌ Ошибка: {exc}")
            try:
                await processing_msg.delete()
            except Exception:
                pass
        finally:
            if vault_path is not None:
                anonymizer.clear_vault(vault_path)

    async def send_results(message: Message, package: Dict[str, Any]) -> None:
        stats = package["stats"]
        report = package["report"]

        stat_text = (
            f"**Статистика по {stats['total']} отзывам:**\n"
            f"Позитив: {stats['sentiments']['positive']} ({stats['sentiment_percent']['positive']:.1f}%)\n"
            f"Негатив: {stats['sentiments']['negative']} ({stats['sentiment_percent']['negative']:.1f}%)\n"
            f"Нейтрал: {stats['sentiments']['neutral']} ({stats['sentiment_percent']['neutral']:.1f}%)\n"
            f"Топ-темы: {', '.join(f'{t[0]} ({t[1]})' for t in stats['top_topics'])}"
        )
        if stats.get("unresolved"):
            stat_text += f"\n⚠️ Не удалось классифицировать автоматически: {stats['unresolved']} (нужна ручная проверка)"
        if stats.get("suspicious_injection_count"):
            stat_text += f"\n🛡️ Подозрение на манипуляцию промптом: {stats['suspicious_injection_count']} отзыв(ов)"
        await message.answer(stat_text)
        await message.answer(f"**Аналитический отчёт:**\n\n{report}")

        if package["drafts"]:
            draft_text = "**Черновики ответов на негативные отзывы (фишка!)**\n"
            for i, (neg, draft) in enumerate(zip(package["negative_texts"], package["drafts"])):
                draft_text += f"\n{i + 1}. Отзыв: {neg[:100]}...\n    {draft}\n"
            await message.answer(draft_text[:MAX_TELEGRAM_MESSAGE])

        sample_json = "**Примеры JSON-ответов от модели-классификатора (на обезличенном тексте):**\n"
        for i, r in enumerate(package["sample_results"]):
            sample_json += f"\n{i + 1}. {json.dumps(r, ensure_ascii=False)}"
        await message.answer(sample_json[:MAX_TELEGRAM_MESSAGE])

        html_bytes = package["html"].encode("utf-8")
        html_io = BytesIO(html_bytes)
        await message.answer_document(
            BufferedInputFile(html_io.getvalue(), filename="review_dashboard.html"),
            caption="📊 Интерактивный дашборд (скачай и открой в браузере)",
        )
        await message.answer("Готово! Если нужен анализ другого файла – просто отправь его.")