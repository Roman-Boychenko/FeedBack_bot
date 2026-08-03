import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from unittest.mock import AsyncMock, patch
from src.analyzer import ReviewAnalyzer
from src.circuit_breaker import CircuitBreaker


@pytest.mark.asyncio
async def test_golden_set_classification():
    # Пример золотого набора: (текст, ожидаемый sentiment)
    golden = [
        ("Товар отличный, доставка быстрая", "positive"),
        ("Сломалось через день, качество ужасное", "negative"),
        ("Обычный заказ, ничего особенного", "neutral"),
    ]
    # Мокаем OpenAI ответ
    mock_client = AsyncMock()
    mock_client.chat.completions.create.side_effect = [
        AsyncMock(
            choices=[AsyncMock(message=AsyncMock(content='{"sentiment": "positive", "topics": ["качество"], "confidence": 0.95}'))],
            usage=AsyncMock(total_tokens=10)
        ),
        AsyncMock(
            choices=[AsyncMock(message=AsyncMock(content='{"sentiment": "negative", "topics": ["качество"], "confidence": 0.9}'))],
            usage=AsyncMock(total_tokens=10)
        ),
        AsyncMock(
            choices=[AsyncMock(message=AsyncMock(content='{"sentiment": "neutral", "topics": [], "confidence": 0.5}'))],
            usage=AsyncMock(total_tokens=10)
        ),
    ]

    cb = CircuitBreaker(5, 60)
    analyzer = ReviewAnalyzer(
        api_key="test",
        base_url="http://test",
        model_clf="test",
        model_rep="test",
        classify_max_attempts=3,
        circuit_breaker=cb,
    )
    analyzer.client = mock_client

    results = []
    for text, expected in golden:
        result = await analyzer.classify_review_with_retry(text)
        assert result["sentiment"] == expected
        results.append(result)

    # Проверяем, что токены считаются
    assert sum(r.get("tokens", 0) for r in results) == 30