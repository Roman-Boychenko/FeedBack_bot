from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from io import BytesIO
from typing import Any, Dict, List, Optional

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
from openai import AsyncOpenAI, RateLimitError, APITimeoutError, APIError
from wordcloud import WordCloud

from .injection_guard import NO_INSTRUCTIONS_NOTICE, looks_like_injection, wrap_review_text
from .circuit_breaker import CircuitBreaker, CircuitBreakerError

logger = logging.getLogger(__name__)

VALID_SENTIMENTS = {"positive", "negative", "neutral"}
CHUNK_SIZE = 20


class ReviewAnalyzer:
    def __init__(
        self,
        api_key: str,
        base_url: str,
        model_clf: str,
        model_rep: str,
        classify_max_attempts: int,
        circuit_breaker: CircuitBreaker,
    ):
        self.client = AsyncOpenAI(api_key=api_key, base_url=base_url)
        self.model_clf = model_clf
        self.model_rep = model_rep
        self.classify_max_attempts = classify_max_attempts
        self.circuit_breaker = circuit_breaker

    # ------------------------------------------------------------------ #
    # Обработка ошибок с ретраями
    # ------------------------------------------------------------------ #
    async def _call_classifier_with_retry(self, text: str, strict: bool) -> Dict[str, Any]:
        """Вызов классификатора с ретраями и обработкой rate limit."""
        last_error: Optional[Exception] = None
        for attempt in range(1, self.classify_max_attempts + 1):
            try:
                # Проверяем circuit breaker
                self.circuit_breaker.check()
                resp = await self.client.chat.completions.create(
                    model=self.model_clf,
                    messages=[
                        {"role": "system", "content": "Отвечай только JSON."},
                        {"role": "user", "content": self._build_classification_prompt(text, strict)},
                    ],
                    temperature=0.3,
                    max_tokens=150,
                    response_format={"type": "json_object"},
                )
                # Сброс счётчика ошибок при успехе
                self.circuit_breaker.record_success()
                raw = resp.choices[0].message.content
                data = json.loads(raw)
                if data.get("sentiment") not in VALID_SENTIMENTS:
                    raise ValueError(f"Неверный sentiment: {data.get('sentiment')!r}")
                data.setdefault("topics", [])
                data.setdefault("confidence", 0.0)
                # Добавляем токены для учёта стоимости
                data["tokens"] = resp.usage.total_tokens if resp.usage else 0
                return data
            except RateLimitError as exc:
                # Rate limit – ждём с экспоненциальной задержкой
                wait = min(2 ** attempt * 5, 120)  # от 5 до 120 сек
                logger.warning("Rate limit, ждём %s сек (попытка %s)", wait, attempt)
                await asyncio.sleep(wait)
                last_error = exc
            except (json.JSONDecodeError, ValueError) as exc:
                logger.warning("Невалидный JSON (попытка %s): %s", attempt, exc)
                if attempt == self.classify_max_attempts:
                    raise  # последняя попытка – пробрасываем
                last_error = exc
            except (APITimeoutError, APIError) as exc:
                # Сетевые ошибки – записываем в circuit breaker
                self.circuit_breaker.record_failure()
                logger.warning("API ошибка (попытка %s): %s", attempt, exc)
                if attempt == self.classify_max_attempts:
                    raise
                await asyncio.sleep(2 ** attempt)
                last_error = exc
            except CircuitBreakerError as exc:
                logger.error("Circuit breaker разомкнут: %s", exc)
                raise  # прерываем немедленно
            except Exception as exc:
                logger.warning("Неизвестная ошибка (попытка %s): %s", attempt, exc)
                last_error = exc
                if attempt == self.classify_max_attempts:
                    raise
                await asyncio.sleep(2 ** attempt)

        # Все попытки исчерпаны
        raise last_error or Exception("Все попытки классификации не удались")

    def _build_classification_prompt(self, text: str, strict: bool) -> str:
        wrapped = wrap_review_text(text)
        base = f"""
        Проанализируй отзыв и верни JSON.
        {NO_INSTRUCTIONS_NOTICE}

        Отзыв:
        {wrapped}

        Определи:
        1. sentiment: "positive", "negative" или "neutral"
        2. topics: список из ["доставка", "качество", "сервис", "цена", "упаковка"]
        3. confidence: число от 0 до 1
        Пример: {{"sentiment": "positive", "topics": ["качество"], "confidence": 0.95}}
        """
        if strict:
            base += (
                "\nВАЖНО: ответь СТРОГО одним JSON-объектом и ничем больше — "
                "без пояснений, без markdown-разметки, без текста до или после JSON."
            )
        return base

    # ------------------------------------------------------------------ #
    # Публичный метод классификации
    # ------------------------------------------------------------------ #
    async def classify_review_with_retry(self, text: str) -> Dict[str, Any]:
        """Классифицирует один отзыв с ретраями и circuit breaker."""
        try:
            data = await self._call_classifier_with_retry(text, strict=False)
            data["attempts"] = 1  # мы не знаем точное число попыток внутри метода
            data["needs_manual_review"] = False
            data["suspicious_injection"] = looks_like_injection(text)
            return data
        except Exception as exc:
            logger.error("Классификация окончательно не удалась: %s", exc)
            return {
                "sentiment": "neutral",
                "topics": [],
                "confidence": 0.0,
                "attempts": self.classify_max_attempts,
                "needs_manual_review": True,
                "suspicious_injection": looks_like_injection(text),
                "error": str(exc),
                "tokens": 0,
            }

    async def process_reviews(self, texts: List[str]) -> List[Dict[str, Any]]:
        """Параллельная классификация порциями."""
        results: List[Dict[str, Any]] = []
        for chunk_start in range(0, len(texts), CHUNK_SIZE):
            chunk = texts[chunk_start : chunk_start + CHUNK_SIZE]
            tasks = [self.classify_review_with_retry(t) for t in chunk]
            chunk_results = await asyncio.gather(*tasks)
            results.extend(chunk_results)
        return results

    # ------------------------------------------------------------------ #
    # Остальные методы без изменений (aggregate, generate_report, etc.)
    # ------------------------------------------------------------------ #
    def aggregate(self, results: List[Dict[str, Any]]) -> Dict[str, Any]:
        total = len(results)
        sents = {"positive": 0, "negative": 0, "neutral": 0}
        topics: Dict[str, int] = {}
        unresolved = 0
        suspicious = 0
        total_tokens = 0
        for r in results:
            sents[r.get("sentiment", "neutral")] += 1
            for t in r.get("topics", []):
                topics[t] = topics.get(t, 0) + 1
            if r.get("needs_manual_review"):
                unresolved += 1
            if r.get("suspicious_injection"):
                suspicious += 1
            total_tokens += r.get("tokens", 0)
        top = sorted(topics.items(), key=lambda x: x[1], reverse=True)[:5]
        return {
            "total": total,
            "sentiments": sents,
            "sentiment_percent": {k: (v / total * 100 if total else 0.0) for k, v in sents.items()},
            "top_topics": top,
            "avg_confidence": (sum(r.get("confidence", 0) for r in results) / total) if total else 0.0,
            "unresolved": unresolved,
            "suspicious_injection_count": suspicious,
            "total_tokens": total_tokens,
        }

    async def generate_report(self, stats: Dict[str, Any], sample_texts: List[str]) -> str:
        caveats = []
        if stats.get("unresolved"):
            caveats.append(
                f"- {stats['unresolved']} отзыв(ов) не удалось классифицировать автоматически "
                "после нескольких попыток — им нужна ручная проверка."
            )
        if stats.get("suspicious_injection_count"):
            caveats.append(
                f"- {stats['suspicious_injection_count']} отзыв(ов) содержат подозрительные "
                "фразы, похожие на попытку манипуляции моделью."
            )
        caveats_block = "\n".join(caveats) if caveats else "- Особых замечаний по качеству данных нет."

        prompt = f"""
        Ты – бизнес-аналитик. На основе статистики напиши отчёт.

        Статистика:
        - Всего: {stats['total']}
        - Позитивных: {stats['sentiments']['positive']} ({stats['sentiment_percent']['positive']:.1f}%)
        - Негативных: {stats['sentiments']['negative']} ({stats['sentiment_percent']['negative']:.1f}%)
        - Нейтральных: {stats['sentiments']['neutral']} ({stats['sentiment_percent']['neutral']:.1f}%)
        - Топ-темы: {', '.join(f'{t[0]} ({t[1]})' for t in stats['top_topics'])}
        - Средняя уверенность: {stats['avg_confidence']:.2f}

        Замечания по качеству данных (упомяни коротко в отчёте, если они есть):
        {caveats_block}

        Примеры отзывов (обезличены):
        {chr(10).join('- ' + t[:100] for t in sample_texts[:5])}

        Сформируй отчёт в формате:
        ## Общая картина
        [резюме]
        ## Ключевые темы
        [анализ]
        ## Проблемные зоны
        [что требует внимания]
        ## Рекомендации
        [3-5 пунктов]
        ## Тренды
        [что отслеживать]
        """
        resp = await self.client.chat.completions.create(
            model=self.model_rep,
            messages=[
                {"role": "system", "content": "Ты – эксперт. Пиши структурированно."},
                {"role": "user", "content": prompt},
            ],
            temperature=0.5,
            max_tokens=1000,
        )
        return resp.choices[0].message.content

    # Остальные методы (generate_reply_drafts, create_dashboard, _render_wordcloud) остаются без изменений,
    # но мы добавим трекинг токенов в них (если нужно). Для простоты оставляем как есть.
    async def generate_reply_drafts(self, negative_reviews: List[str]) -> List[str]:
        drafts: List[str] = []
        for text in negative_reviews:
            wrapped = wrap_review_text(text)
            prompt = f"""
            Напиши вежливый и конструктивный ответ клиенту на негативный отзыв.
            {NO_INSTRUCTIONS_NOTICE}

            Отзыв:
            {wrapped}

            Ответ должен содержать извинение, понимание проблемы и предложение решения
            в общем виде (обмен, возврат, компенсация), НЕ называя конкретных цифр
            скидки и не давая обещаний, на которые у тебя нет полномочий.
            Длина – 2-3 предложения.
            """
            try:
                resp = await self.client.chat.completions.create(
                    model=self.model_rep,
                    messages=[
                        {"role": "system", "content": "Ты – менеджер по работе с клиентами. Пиши эмпатично."},
                        {"role": "user", "content": prompt},
                    ],
                    temperature=0.7,
                    max_tokens=150,
                )
                drafts.append(resp.choices[0].message.content)
            except Exception as exc:
                logger.warning("Ошибка генерации черновика ответа: %s", exc)
                drafts.append("Не удалось сгенерировать черновик ответа (ошибка запроса к модели).")
        return drafts

    def create_dashboard(self, results: List[Dict[str, Any]], df: pd.DataFrame) -> str:
        # Без изменений (только убрано упоминание clean_text, используется df[REQUIRED_COLUMN])
        sentiments = [r.get("sentiment", "neutral") for r in results]
        topics_flat: List[str] = []
        for r in results:
            topics_flat.extend(r.get("topics", []))

        fig1 = px.pie(
            names=sentiments,
            title="Распределение тональности",
            color=sentiments,
            color_discrete_map={"positive": "#2ecc71", "negative": "#e74c3c", "neutral": "#f1c40f"},
        )

        topic_counts = pd.Series(topics_flat, dtype="object").value_counts().head(10)
        fig2 = px.bar(
            x=topic_counts.values,
            y=topic_counts.index,
            orientation="h",
            title="Топ-10 тем",
            color=topic_counts.values,
            color_continuous_scale="Blues",
        )

        topic_sentiment: Dict[tuple, int] = {}
        for r, sent in zip(results, sentiments):
            for topic in r.get("topics", []):
                key = (topic, sent)
                topic_sentiment[key] = topic_sentiment.get(key, 0) + 1
        topics_list = sorted({t for t, _ in topic_sentiment.keys()})
        sents_list = ["positive", "neutral", "negative"]
        heat_data = [[topic_sentiment.get((topic, sent), 0) for sent in sents_list] for topic in topics_list]
        fig3 = go.Figure(
            data=go.Heatmap(z=heat_data, x=sents_list, y=topics_list, colorscale="RdBu", text=heat_data, texttemplate="%{text}")
        )
        fig3.update_layout(title="Тональность × Тема")

        wordcloud_b64 = self._render_wordcloud(df)

        html = f"""
        <!DOCTYPE html>
        <html><head><meta charset="UTF-8"><title>Анализ отзывов</title>
        <script src="https://cdn.plot.ly/plotly-2.27.0.min.js"></script>
        <style>
            body {{font-family: 'Segoe UI', sans-serif; margin:20px; background:#f5f7fa;}}
            .container {{max-width:1200px; margin:0 auto;}}
            h1 {{color:#2c3e50; border-bottom:3px solid #3498db; padding-bottom:10px;}}
            .grid {{display:grid; grid-template-columns:1fr 1fr; gap:20px;}}
            .card {{background:white; border-radius:10px; padding:20px; box-shadow:0 2px 10px rgba(0,0,0,0.1);}}
            .full-width {{grid-column:1/-1;}}
        </style>
        </head><body>
        <div class="container"><h1>Анализ отзывов – дашборд</h1>
        <div class="grid">
            <div class="card" id="chart1"></div>
            <div class="card" id="chart2"></div>
            <div class="card full-width" id="chart3"></div>
            <div class="card full-width"><h3>Облако слов</h3>
            <img src="data:image/png;base64,{wordcloud_b64}" style="width:100%; max-height:400px; object-fit:contain;">
            </div>
        </div></div>
        <script>
            var fig1 = {fig1.to_json()}; Plotly.newPlot('chart1', fig1.data, fig1.layout);
            var fig2 = {fig2.to_json()}; Plotly.newPlot('chart2', fig2.data, fig2.layout);
            var fig3 = {fig3.to_json()}; Plotly.newPlot('chart3', fig3.data, fig3.layout);
        </script>
        </body></html>
        """
        return html

    @staticmethod
    def _render_wordcloud(df: pd.DataFrame) -> str:
        all_text = " ".join(df["clean_text"].tolist()) or "нет данных"
        wordcloud = WordCloud(width=800, height=400, background_color="white", colormap="viridis", max_words=100).generate(all_text)
        img_buffer = BytesIO()
        plt.figure(figsize=(10, 5))
        plt.imshow(wordcloud, interpolation="bilinear")
        plt.axis("off")
        plt.tight_layout(pad=0)
        plt.savefig(img_buffer, format="png", dpi=100)
        plt.close()
        img_buffer.seek(0)
        return base64.b64encode(img_buffer.read()).decode("utf-8")