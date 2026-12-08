"""Query contracts for retrieval policy; no storage or model implementation."""

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol
from uuid import UUID

from app.schemas.common import PrivacyLevel

from .consolidation_ports import MemoryConsolidationRepository
from .models import DeletionReceipt, MemoryEntry, MemoryStatus, MemorySubjectKind
from .retrieval_models import MemoryHit, RetrievalCandidate, RetrievalResult


class EmbeddingQueryPort(Protocol):
    @property
    def version(self) -> str: ...

    @property
    def dimension(self) -> int: ...

    async def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


class MemoryQueryPort(Protocol):
    """定向核对查询契约（只读，消费方 tools/memory_query 走此协议）。"""

    async def get(self, memory_id: int, *, user_id: UUID | None = None) -> MemoryEntry: ...

    async def list_memories(
        self,
        *,
        user_id: UUID | None = None,
        subject_kind: MemorySubjectKind | None = None,
        subject_key: str | None = None,
        fact_key: str | None = None,
        status: MemoryStatus | None = None,
        limit: int,
    ) -> list[MemoryEntry]: ...


class MemoryRetrievalRepository(Protocol):
    @property
    def embedding_provider(self) -> EmbeddingQueryPort: ...

    @property
    def vector_sql_enabled(self) -> bool: ...

    async def retrieval_candidates(
        self,
        user_id: UUID,
        *,
        subject_scopes: Sequence[tuple[MemorySubjectKind, str]],
        statuses: Sequence[MemoryStatus],
        privacy_levels: Sequence[PrivacyLevel],
        valid_at: datetime,
        limit: int,
        query_text: str = "",
        deep: bool = False,
    ) -> list[RetrievalCandidate]: ...

    async def fact_candidates(
        self,
        *,
        user_id: UUID,
        fact_key: str,
        subject_scopes: Sequence[tuple[MemorySubjectKind, str]],
        privacy_levels: Sequence[PrivacyLevel],
        valid_at: datetime,
    ) -> list[MemoryEntry]: ...

    async def vector_recall(
        self,
        query_vector: Sequence[float],
        *,
        user_id: UUID,
        embedding_version: str,
        privacy_levels: Sequence[str],
        subject_keys: Sequence[str],
        valid_at: datetime,
        limit: int,
    ) -> list[tuple[int, float]]: ...

    async def record_access(self, memory_ids: Sequence[int]) -> None: ...


class MemoryRetrievalPort(Protocol):
    """检索门面契约（消费方 chat 走此协议）。"""

    async def retrieve(
        self,
        query: str,
        *,
        user_id: UUID,
        privacy_level: PrivacyLevel,
        now: datetime | None = None,
        deep: bool = False,
    ) -> RetrievalResult: ...

    def grounded_hits(self, result: RetrievalResult) -> tuple[MemoryHit, ...]: ...


class MemoryStorePort(
    MemoryRetrievalRepository, MemoryConsolidationRepository, MemoryQueryPort, Protocol
):
    """会话侧存储门面契约（消费方 chat 走此协议；MemoryStore 结构化满足）。

    chat 从门面派生检索/入库实现兜底并调用维护方法；查询契约继承
    MemoryQueryPort（tools/memory_query 同源），读写面不暴露 ORM Record。
    """

    async def record_use(
        self, memory_id: int, *, user_id: UUID, turn_key: str, kind: str, timezone: str = "UTC"
    ) -> None: ...

    async def decay_memories(self) -> int: ...

    async def wake_periodic_memories(self) -> int: ...

    async def hard_delete_by_source(
        self,
        source_kind: str,
        source_ids: Sequence[str],
        *,
        entity_kind: str,
        entity_id: str,
        actor: str,
        reason: str | None = None,
        always_record: bool = False,
    ) -> DeletionReceipt: ...
