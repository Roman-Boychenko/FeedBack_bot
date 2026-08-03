from __future__ import annotations

from prometheus_client import Counter, Histogram, Gauge


class Metrics:
    def __init__(self):
        self.analyses_total = Counter("analyses_total", "Total number of analyses processed")
        self.analyses_sentiment = Counter("analyses_sentiment", "Sentiment counts", ["sentiment"])
        self.analyses_unresolved = Counter("analyses_unresolved", "Unresolved analyses")
        self.llm_latency = Histogram("llm_latency_seconds", "LLM call latency")
        self.circuit_breaker_state = Gauge("circuit_breaker_state", "Circuit breaker state (0=closed, 1=open, 2=half-open)")

    def record_analysis(self, stats: dict):
        self.analyses_total.inc()
        self.analyses_sentiment.labels("positive").inc(stats["sentiments"]["positive"])
        self.analyses_sentiment.labels("negative").inc(stats["sentiments"]["negative"])
        self.analyses_sentiment.labels("neutral").inc(stats["sentiments"]["neutral"])
        if stats.get("unresolved"):
            self.analyses_unresolved.inc(stats["unresolved"])

    def record_llm_call(self, duration: float):
        self.llm_latency.observe(duration)

    def update_circuit_breaker(self, state: str):
        mapping = {"closed": 0, "open": 1, "half-open": 2}
        self.circuit_breaker_state.set(mapping.get(state, 0))