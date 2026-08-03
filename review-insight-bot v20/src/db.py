from __future__ import annotations

import asyncio
import datetime
import json
from typing import Dict, List, Optional

from sqlalchemy import (
    Column, Integer, String, Float, DateTime, JSON, Text, select, func
)
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import declarative_base, sessionmaker

Base = declarative_base()


class Analysis(Base):
    __tablename__ = "analyses"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, nullable=False)
    file_hash = Column(String(32), nullable=False)
    total_reviews = Column(Integer, nullable=False)
    sentiments_positive = Column(Integer, default=0)
    sentiments_negative = Column(Integer, default=0)
    sentiments_neutral = Column(Integer, default=0)
    top_topics = Column(JSON, default=[])
    avg_confidence = Column(Float, default=0.0)
    unresolved = Column(Integer, default=0)
    suspicious_injection_count = Column(Integer, default=0)
    report = Column(Text)
    drafts = Column(JSON, default=[])
    dashboard_html = Column(Text)
    total_tokens = Column(Integer, default=0)
    total_cost_usd = Column(Float, default=0.0)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)


class Database:
    def __init__(self, database_url: str):
        self.engine = create_async_engine(database_url, echo=False)
        self.async_session = sessionmaker(
            self.engine, class_=AsyncSession, expire_on_commit=False
        )

    async def create_tables(self):
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def add_analysis(self, analysis_data: Dict) -> None:
        async with self.async_session() as session:
            analysis = Analysis(**analysis_data)
            session.add(analysis)
            await session.commit()

    async def get_user_analyses(self, user_id: int, limit: int = 10) -> List[Dict]:
        async with self.async_session() as session:
            result = await session.execute(
                select(Analysis)
                .where(Analysis.user_id == user_id)
                .order_by(Analysis.created_at.desc())
                .limit(limit)
            )
            rows = result.scalars().all()
            return [row.__dict__ for row in rows]

    async def get_admin_stats(self) -> Dict:
        async with self.async_session() as session:
            total = await session.execute(select(func.count()).select_from(Analysis))
            total_analyses = total.scalar()
            avg_cost = await session.execute(select(func.avg(Analysis.total_cost_usd)))
            avg_cost = avg_cost.scalar() or 0.0
            total_tokens = await session.execute(select(func.sum(Analysis.total_tokens)))
            total_tokens = total_tokens.scalar() or 0
            return {
                "total_analyses": total_analyses,
                "avg_cost_usd": round(avg_cost, 4),
                "total_tokens": total_tokens,
            }