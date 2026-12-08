"""回合级记忆沉淀端口：chat 跨域消费契约。

ExtractionBackend 的 complete 签名依赖 llm 契约类型，本文件无法进入
PURE_COGNITIVE_FLOW 门禁清单；签名仍仅 UUID/str/datetime 与 memory DTO，
不暴露 ORM Record/Session。
"""

from __future__ import annotations

from datetime import datetime
from typing import Protocol
from uuid import UUID

from app.schemas.common import PrivacyLevel

from .consolidation_ports import ChunkCursor, MemoryIngestionPort
from .extraction import ExtractionBackend
from .models import ConsolidateOutcome, MemoryEntry


class MemoryTurnIngestionPort(MemoryIngestionPort, Protocol):
    """完整回合沉淀契约（消费方 chat 走此协议；含单条候选 ingest 兜底面）。"""

    async def ingest_turn(
        self,
        *,
        user_id: UUID,
        user_message_id: UUID,
        user_text: str,
        user_occurred_at: datetime,
        assistant_message_id: UUID,
        assistant_text: str,
        assistant_occurred_at: datetime,
        privacy_level: PrivacyLevel,
        retrieved_memories: tuple[MemoryEntry, ...] = (),
        backend: ExtractionBackend | None = None,
        enforce_sources: bool = False,
        done_offsets: frozenset[int] = frozenset(),
        chunk_cursor: ChunkCursor | None = None,
    ) -> list[ConsolidateOutcome]: ...
