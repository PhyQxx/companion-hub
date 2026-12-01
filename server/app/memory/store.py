"""MemoryStore：记忆的持久化、纠错、硬删除与台账。

所有写入都在事务内完成；嵌入向量同时写入 JSON 列（通用）与
PostgreSQL 的 vector 列（迁移 0009，双写），检索按方言自动选择
pgvector ANN 或进程内余弦。删除操作只经 hard_delete* 入口进入，
保证台账语义一致；重放工具走无台账的 purge_* 变体避免台账自我膨胀。
"""

from __future__ import annotations

import hashlib
import logging
import os
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import cast
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    Select,
    bindparam,
    case,
    column,
    delete,
    func,
    literal,
    or_,
    select,
    text,
    update,
)
from sqlalchemy import (
    table as sql_table,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import (
    ConversationRecord,
    Database,
    DeletionLedgerRecord,
    MemoryLifecycleRecord,
    MemoryRecord,
    MemorySourceRecord,
    MessageRecord,
)
from app.db.claims import assert_current_claim
from app.privacy.deletion_journal import DeletionIntent, DeletionJournal
from app.schemas.common import PrivacyLevel

from .embeddings import EmbeddingProvider, HashingEmbeddingProvider, cosine_similarity
from .lifecycle_policy import (
    POLICY_VERSION,
    MemoryTier,
    clamp_initial_tier,
    periodic_wake_at,
    resolve_ai_initial_tier,
)
from .models import (
    DeletionLedgerEntry,
    DeletionReceipt,
    MemoryCandidate,
    MemoryEntry,
    MemoryOriginKind,
    MemorySourceEntry,
    MemorySourceKind,
    MemorySourceRef,
    MemoryStatus,
    MemorySubjectKind,
    MemoryType,
    SimilarMemory,
)
from .retrieval_models import RetrievalCandidate as RetrievalCandidate

logger = logging.getLogger(__name__)

# 查重兜底窗口上限：SQLite 无向量 ANN，按"同类型同主体最近新增"取窗（方案 A1）。
DEDUP_WINDOW = 2000


def _env_gate(name: str, default: float) -> float:
    """读取 AI 初始定级门禁阈值；非法或越界值回落默认（B3 校准入口）。"""
    try:
        value = float(os.getenv(name, str(default)))
    except ValueError:
        return default
    return min(1.0, max(0.5, value))


def _wake_ahead_days() -> int:
    """周期事实提前唤醒天数（B4）；非法值回落默认 7 天。"""
    try:
        return min(60, max(0, int(os.getenv("ARIA_MEMORY_WAKE_AHEAD_DAYS", "7"))))
    except ValueError:
        return 7


def _list_filter(
    *,
    user_id: UUID | None,
    subject_kind: MemorySubjectKind | None,
    subject_key: str | None,
    fact_key: str | None,
    origin_kind: MemoryOriginKind | None,
    type: MemoryType | None,
    status: MemoryStatus | None,
    min_importance: float | None,
    tier: str | None = None,
) -> Select[tuple[MemoryRecord]]:
    query = select(MemoryRecord)
    if tier is not None:
        query = query.where(MemoryRecord.tier == tier)
    if user_id is not None:
        query = query.where(MemoryRecord.user_id == user_id)
    if subject_kind is not None:
        query = query.where(MemoryRecord.subject_kind == MemorySubjectKind(subject_kind).value)
    if subject_key is not None:
        query = query.where(MemoryRecord.subject_key == subject_key)
    if fact_key is not None:
        query = query.where(MemoryRecord.fact_key == fact_key)
    if origin_kind is not None:
        query = query.where(MemoryRecord.origin_kind == MemoryOriginKind(origin_kind).value)
    if type is not None:
        query = query.where(MemoryRecord.type == type.value)
    if status is not None:
        query = query.where(MemoryRecord.status == status.value)
    if min_importance is not None:
        query = query.where(MemoryRecord.importance >= min_importance)
    return query


class MemoryStore:
    def __init__(
        self,
        database: Database,
        *,
        embedding_provider: EmbeddingProvider | None = None,
        deletion_journal: DeletionJournal | None = None,
    ) -> None:
        self._database = database
        self.deletion_journal = deletion_journal
        self._embedding_provider: EmbeddingProvider = (
            embedding_provider or HashingEmbeddingProvider()
        )
        # 嵌入换版观测缓存（方案 A2）：启动门控写入、回填任务随批刷新；
        # stale_rows 是"落后于目标/当前版本的行数"，None 表示尚未统计。
        # 仅进程内诊断用，不作为并发状态。
        self.embedding_stale_rows: int | None = None
        self.pending_embedding_version: str | None = None
        # 词法索引可用性（方案 B1）：SQLite 首次探测后缓存；
        # None=未探测。非 SQLite 方言恒 False（预筛走 OR-LIKE）。
        self._lex_index_available: bool | None = None

    @property
    def database(self) -> Database:
        return self._database

    @property
    def vector_sql_enabled(self) -> bool:
        """当前数据库是否可用 pgvector 通道（PostgreSQL 且已应用迁移 0009）。"""
        return self._database.engine.dialect.name == "postgresql"

    @property
    def embedding_provider(self) -> EmbeddingProvider:
        return self._embedding_provider

    def set_embedding_provider(self, provider: EmbeddingProvider) -> None:
        """启动期切换嵌入 provider（SEMB 探测成功后换入语义嵌入）。

        仅允许在 lifespan 启动、尚未对外服务时调用；运行中切换会造
        成同回合内 add/retrieve 的向量版本不一致。
        """
        self._embedding_provider = provider

    async def add(
        self,
        candidate: MemoryCandidate,
        *,
        user_id: UUID,
        actor: str = "system",
        status: MemoryStatus = MemoryStatus.ACTIVE,
        conflict_with: int | None = None,
        enforce_sources: bool = False,
        tier_reason: str = "ai_initial",
    ) -> MemoryEntry:
        privacy = PrivacyLevel(candidate.privacy_level)
        # L3（原始传感器遥测）在任何路径下都禁止成为持久记忆
        if privacy is PrivacyLevel.L3:
            raise ValueError("L3 content must never become a durable memory")
        vector = (await self._embedding_provider.embed([candidate.content]))[0]
        now = datetime.now(UTC)
        # 初始等级围栏：候选可建议从中级向上定级。显式（manual）只钳制合法值；
        # AI 建议受开关与置信度/重要性门禁约束；待决冲突与非法值一律落回中级。
        # 门禁阈值可经环境校准（B3）：只影响 AI 建议，不影响显式定级。
        initial_tier = MemoryTier.MEDIUM
        if candidate.initial_tier and status is MemoryStatus.ACTIVE:
            if tier_reason == "manual":
                initial_tier = clamp_initial_tier(candidate.initial_tier)
            elif os.getenv("ARIA_MEMORY_AI_INITIAL_TIER", "1") != "0":
                initial_tier = resolve_ai_initial_tier(
                    candidate.initial_tier,
                    importance=min(1.0, max(0.0, candidate.importance)),
                    confidence=candidate.confidence,
                    core_gate=_env_gate("ARIA_MEMORY_AI_TIER_CORE_GATE", 0.8),
                    important_gate=_env_gate("ARIA_MEMORY_AI_TIER_IMPORTANT_GATE", 0.6),
                )
                if clamp_initial_tier(candidate.initial_tier) is not initial_tier:
                    # 建议被围栏降级：只记等级与原因，不落内容（B3 校准数据）。
                    logger.info(
                        "memory.initial_tier_gate suggested=%s resolved=medium"
                        " confidence=%s importance=%.2f",
                        candidate.initial_tier,
                        "none" if candidate.confidence is None else f"{candidate.confidence:.2f}",
                        min(1.0, max(0.0, candidate.importance)),
                    )
        async with self._database.sessions.begin() as session:
            if enforce_sources:
                await self._guard_sources(session, candidate.sources, user_id=user_id)
                # A replay of the same extracted fact/source cannot create a
                # second episodic record or count as independent support.
                message_ids = [
                    source.source_id
                    for source in candidate.sources
                    if source.source_kind == "message"
                ]
                if message_ids:
                    existing = await session.scalar(
                        select(MemoryRecord)
                        .join(
                            MemorySourceRecord,
                            MemorySourceRecord.memory_id == MemoryRecord.id,
                        )
                        .where(
                            MemoryRecord.user_id == user_id,
                            MemoryRecord.content == candidate.content,
                            MemoryRecord.type == str(candidate.type),
                            MemoryRecord.subject_key == candidate.subject_key,
                            MemorySourceRecord.source_kind == "message",
                            MemorySourceRecord.source_id.in_(message_ids),
                        )
                        .limit(1)
                    )
                    if existing is not None:
                        return self._entry(existing)

            await assert_current_claim(session)
            record = MemoryRecord(
                user_id=user_id,
                subject_kind=MemorySubjectKind(candidate.subject_kind).value,
                subject_key=candidate.subject_key,
                fact_key=candidate.fact_key,
                origin_kind=MemoryOriginKind(candidate.origin_kind).value,
                type=MemoryType(candidate.type).value,
                content=candidate.content,
                summary=candidate.summary,
                privacy_level=privacy.value,
                embedding=vector,
                embedding_model=self._embedding_provider.model_name,
                embedding_dimension=self._embedding_provider.dimension,
                embedding_version=self._embedding_provider.version,
                importance=min(1.0, max(0.0, candidate.importance)),
                pin=candidate.pin,
                tier_locked=candidate.pin,
                tier=initial_tier.value,
                next_relevant_at=periodic_wake_at(
                    candidate.content,
                    candidate.fact_key,
                    now=now,
                    ahead_days=_wake_ahead_days(),
                ),
                status=status.value,
                confidence=candidate.confidence,
                valid_from=candidate.valid_from or now,
                valid_to=candidate.valid_to,
                conflict_with=conflict_with,
                extractor_version=candidate.extractor_version,
                created_by=actor,
                created_at=now,
                updated_at=now,
            )
            session.add(record)
            await session.flush()
            await self._lex_index_put(session, record.id, record.content)
            if initial_tier is not MemoryTier.MEDIUM:
                # 初始定级与记忆同事务落审计，保证等级历史可回溯。
                session.add(
                    MemoryLifecycleRecord(
                        memory_id=record.id,
                        user_id=user_id,
                        old_tier=MemoryTier.MEDIUM.value,
                        new_tier=initial_tier.value,
                        reason=tier_reason,
                        policy_version=POLICY_VERSION,
                        occurred_at=now,
                    )
                )
            await self._write_sources(session, record.id, candidate.sources)
            await self._sync_vector_column(session, record.id, vector)
            await session.refresh(record)
        return self._entry(record)

    async def record_use(
        self, memory_id: int, *, user_id: UUID, turn_key: str, kind: str, timezone: str = "UTC"
    ) -> None:
        import os

        from .lifecycle import MemoryLifecycle

        if os.getenv("ARIA_MEMORY_COLLECT_USAGE", "1") == "1":
            await MemoryLifecycle(self._database).use(
                memory_id, user_id=user_id, turn_key=turn_key, kind=kind, timezone=timezone
            )

    async def decay_memories(self) -> int:
        import os

        from .lifecycle import MemoryLifecycle

        if os.getenv("ARIA_MEMORY_AUTO_DECAY", "1") != "1":
            return 0
        return await MemoryLifecycle(self._database).decay_batch()

    async def wake_periodic_memories(self) -> int:
        """周期事实临近唤醒入口（方案 B4）；开关 ARIA_MEMORY_PERIODIC_WAKE。"""
        import os

        from .lifecycle import MemoryLifecycle

        if os.getenv("ARIA_MEMORY_PERIODIC_WAKE", "1") != "1":
            return 0
        return await MemoryLifecycle(self._database).wake_due_batch()

    async def get(self, memory_id: int, *, user_id: UUID | None = None) -> MemoryEntry:
        async with self._database.sessions() as session:
            record = await session.get(MemoryRecord, memory_id)
        if record is None or (user_id is not None and record.user_id != user_id):
            raise LookupError(f"memory not found: {memory_id}")
        return self._entry(record)

    async def get_sources(self, memory_id: int) -> list[MemorySourceEntry]:
        async with self._database.sessions() as session:
            records = list(
                await session.scalars(
                    select(MemorySourceRecord)
                    .where(MemorySourceRecord.memory_id == memory_id)
                    .order_by(MemorySourceRecord.created_at, MemorySourceRecord.source_id)
                )
            )
        return [
            MemorySourceEntry(
                source_kind=record.source_kind,
                source_id=record.source_id,
                excerpt_hash=record.excerpt_hash,
            )
            for record in records
        ]

    async def list_memories(
        self,
        *,
        user_id: UUID | None = None,
        subject_kind: MemorySubjectKind | None = None,
        subject_key: str | None = None,
        fact_key: str | None = None,
        origin_kind: MemoryOriginKind | None = None,
        type: MemoryType | None = None,
        status: MemoryStatus | None = None,
        min_importance: float | None = None,
        tier: str | None = None,
        limit: int = 100,
        offset: int = 0,
        newest: bool = False,
    ) -> list[MemoryEntry]:
        query = _list_filter(
            user_id=user_id,
            subject_kind=subject_kind,
            subject_key=subject_key,
            fact_key=fact_key,
            origin_kind=origin_kind,
            type=type,
            status=status,
            min_importance=min_importance,
            tier=tier,
        ).order_by(MemoryRecord.importance.desc(), MemoryRecord.id.desc())
        if newest:
            query = query.order_by(None).order_by(
                MemoryRecord.created_at.desc(), MemoryRecord.id.desc()
            )
        query = query.limit(limit).offset(offset)
        async with self._database.sessions() as session:
            records = list(await session.scalars(query))
        return [self._entry(record) for record in records]

    async def count_memories(
        self,
        *,
        user_id: UUID | None = None,
        subject_kind: MemorySubjectKind | None = None,
        subject_key: str | None = None,
        fact_key: str | None = None,
        origin_kind: MemoryOriginKind | None = None,
        type: MemoryType | None = None,
        status: MemoryStatus | None = None,
        min_importance: float | None = None,
        tier: str | None = None,
    ) -> int:
        """与 list_memories 同过滤条件的精确总数，供管理端分页。"""
        statement = select(func.count()).select_from(
            _list_filter(
                user_id=user_id,
                subject_kind=subject_kind,
                subject_key=subject_key,
                fact_key=fact_key,
                origin_kind=origin_kind,
                type=type,
                status=status,
                min_importance=min_importance,
                tier=tier,
            ).subquery()
        )
        async with self._database.sessions() as session:
            return int(await session.scalar(statement) or 0)

    async def count_by_tier(self, *, status: MemoryStatus = MemoryStatus.ACTIVE) -> dict[str, int]:
        """按等级聚合计数（B3 校准观测；含全部主体，不落内容）。"""
        statement = (
            select(MemoryRecord.tier, func.count())
            .where(MemoryRecord.status == status.value)
            .group_by(MemoryRecord.tier)
        )
        async with self._database.sessions() as session:
            rows = (await session.execute(statement)).all()
        return {tier: int(count) for tier, count in rows}

    async def retrieval_candidates(
        self,
        user_id: UUID,
        *,
        subject_kind: MemorySubjectKind | None = None,
        subject_key: str | None = None,
        subject_scopes: Sequence[tuple[MemorySubjectKind, str]] | None = None,
        types: Sequence[MemoryType] | None = None,
        statuses: Sequence[MemoryStatus] = (MemoryStatus.ACTIVE,),
        privacy_levels: Sequence[PrivacyLevel] | None = None,
        valid_at: datetime | None = None,
        limit: int = 500,
        query_text: str = "",
        deep: bool = False,
    ) -> list[RetrievalCandidate]:
        query = select(MemoryRecord)
        if subject_kind is not None:
            query = query.where(MemoryRecord.subject_kind == MemorySubjectKind(subject_kind).value)
        if subject_key is not None:
            query = query.where(MemoryRecord.subject_key == subject_key)
        if subject_scopes:
            query = query.where(
                or_(
                    *[
                        (MemoryRecord.subject_kind == MemorySubjectKind(kind).value)
                        & (MemoryRecord.subject_key == key)
                        for kind, key in subject_scopes
                    ]
                )
            )
        if types:
            query = query.where(MemoryRecord.type.in_([item.value for item in types]))
        query = query.where(
            MemoryRecord.status.in_([item.value for item in statuses]),
            MemoryRecord.user_id == user_id,
        )
        if privacy_levels:
            query = query.where(
                MemoryRecord.privacy_level.in_([item.value for item in privacy_levels])
            )
        if valid_at is not None:
            query = query.where(
                (MemoryRecord.valid_from.is_(None) | (MemoryRecord.valid_from <= valid_at)),
                (MemoryRecord.valid_to.is_(None) | (MemoryRecord.valid_to > valid_at)),
            )
        import os

        from .similarity import text_tokens

        if query_text and os.getenv("ARIA_MEMORY_TIERED_RETRIEVAL", "1") == "1":
            tokens = list(text_tokens(query_text))[:24]
            matches = sum(
                (
                    case((MemoryRecord.content.contains(token, autoescape=True), 1), else_=0)
                    for token in tokens
                ),
                start=literal(0),
            )
            if tokens and os.getenv("ARIA_MEMORY_LEXICAL_INDEX", "1") == "1":
                records = await self._indexed_lexical_candidates(
                    query, tokens=tokens, matches=matches, limit=limit, deep=deep
                )
                return [
                    RetrievalCandidate(entry=self._entry(record), embedding=record.embedding)
                    for record in records
                ]
            query = query.order_by(
                matches.desc() if tokens else MemoryRecord.id.desc(),
                MemoryRecord.importance.desc(),
                MemoryRecord.id.desc(),
            )
            async with self._database.sessions() as session:
                hot = (
                    []
                    if deep
                    else list(
                        await session.scalars(
                            query.where(
                                MemoryRecord.tier.in_(["core", "important", "medium"])
                            ).limit(limit // 2)
                        )
                    )
                )
                rest = list(
                    await session.scalars(
                        query.where(MemoryRecord.id.not_in([item.id for item in hot])).limit(
                            limit - len(hot)
                        )
                    )
                )
                records = hot + rest
        else:
            query = query.order_by(MemoryRecord.importance.desc()).limit(limit)
            async with self._database.sessions() as session:
                records = list(await session.scalars(query))
        return [
            RetrievalCandidate(entry=self._entry(record), embedding=record.embedding)
            for record in records
        ]

    async def _indexed_lexical_candidates(
        self,
        query: Select[tuple[MemoryRecord]],
        *,
        tokens: list[str],
        matches: ColumnElement[int],
        limit: int,
        deep: bool,
    ) -> list[MemoryRecord]:
        """两段式词法候选（方案 B1）：索引预筛命中行，再补零命中行。

        与旧单趟排序语义严格等价：命中行（matches>0）按
        (matches, importance, id) 排满名额；名额未满时余下必为零命中行，
        按 (importance, id) 补齐——若命中行已排满名额，补齐段不会执行，
        因此不存在"未取到的命中行应排在零命中行之前"的缺口。
        SQLite 用 FTS5 表 memory_lex 预筛；PostgreSQL 用 OR-LIKE
        （pg_trgm GIN 索引可合并为 BitmapOr）；其余方言退化为纯 SQL。
        """
        lex_ready = await self._lex_index_ready()
        if lex_ready:
            lex = sql_table("memory_lex", column("rowid"), column("grams"))
            pattern = " OR ".join(f'"{token}"' for token in tokens)
        else:
            pattern = ""
        ranked_order = (matches.desc(), MemoryRecord.importance.desc(), MemoryRecord.id.desc())
        fill_order = (MemoryRecord.importance.desc(), MemoryRecord.id.desc())

        def stage1(base: Select[tuple[MemoryRecord]]) -> Select[tuple[MemoryRecord]]:
            if lex_ready:
                return base.join(lex, lex.c.rowid == MemoryRecord.id).where(
                    lex.c.grams.match(pattern)
                )
            return base.where(
                or_(*[MemoryRecord.content.contains(token, autoescape=True) for token in tokens])
            )

        async def take(statement: Select[tuple[MemoryRecord]]) -> list[MemoryRecord]:
            return list(await session.scalars(statement))

        async with self._database.sessions() as session:
            hot: list[MemoryRecord] = []
            if not deep:
                hot_cap = limit // 2
                hot = await take(
                    stage1(query)
                    .where(MemoryRecord.tier.in_(["core", "important", "medium"]))
                    .order_by(*ranked_order)
                    .limit(hot_cap)
                )
                if len(hot) < hot_cap:
                    hot += await take(
                        query.where(
                            MemoryRecord.tier.in_(["core", "important", "medium"]),
                            MemoryRecord.id.not_in([item.id for item in hot]),
                        )
                        .order_by(*fill_order)
                        .limit(hot_cap - len(hot))
                    )
            rest_cap = limit - len(hot)
            excluded = [item.id for item in hot]
            rest = await take(
                stage1(query.where(MemoryRecord.id.not_in(excluded)))
                .order_by(*ranked_order)
                .limit(rest_cap)
            )
            excluded += [item.id for item in rest]
            if len(rest) < rest_cap:
                rest += await take(
                    query.where(MemoryRecord.id.not_in(excluded))
                    .order_by(*fill_order)
                    .limit(rest_cap - len(rest))
                )
            return hot + rest

    async def _lex_index_ready(self, session: AsyncSession | None = None) -> bool:
        """SQLite 且迁移 0073 的 FTS 表存在时启用 FTS 预筛（按实例缓存）。

        事务内调用必须传入当前 session：另开连接查 sqlite_master 会与
        持写锁的事务在 SQLite 回滚日志模式下互锁。
        """
        if self._database.engine.dialect.name != "sqlite":
            return False
        if self._lex_index_available is None:
            if session is not None:
                row = await session.execute(
                    text("SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_lex'")
                )
                self._lex_index_available = row.first() is not None
            else:
                async with self._database.sessions() as probe:
                    row = await probe.execute(
                        text("SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_lex'")
                    )
                    self._lex_index_available = row.first() is not None
        return self._lex_index_available

    async def _lex_index_put(self, session: AsyncSession, memory_id: int, content: str) -> None:
        """写入路径同事务维护 FTS 行（SQLite；迁移前库自动跳过）。"""
        if not await self._lex_index_ready(session):
            return
        from .similarity import text_tokens

        await session.execute(
            text("INSERT OR REPLACE INTO memory_lex(rowid, grams) VALUES (:id, :grams)"),
            {"id": memory_id, "grams": " ".join(text_tokens(content))},
        )

    async def _lex_index_drop(self, session: AsyncSession, memory_ids: Sequence[int]) -> None:
        """删除路径同事务清理 FTS 行（SQLite；迁移前库自动跳过）。"""
        if not memory_ids or not await self._lex_index_ready(session):
            return
        await session.execute(
            text("DELETE FROM memory_lex WHERE rowid IN :ids").bindparams(
                bindparam("ids", expanding=True)
            ),
            {"ids": list(memory_ids)},
        )

    async def fact_candidates(
        self,
        *,
        user_id: UUID,
        fact_key: str,
        subject_scopes: Sequence[tuple[MemorySubjectKind, str]],
        privacy_levels: Sequence[PrivacyLevel],
        valid_at: datetime,
        limit: int = 20,
    ) -> list[MemoryEntry]:
        """按稳定事实槽位直接召回 active 记忆，不依赖 embedding 排名。"""

        query = select(MemoryRecord).where(
            MemoryRecord.user_id == user_id,
            MemoryRecord.fact_key == fact_key,
            MemoryRecord.status == MemoryStatus.ACTIVE.value,
            MemoryRecord.privacy_level.in_([item.value for item in privacy_levels]),
            (MemoryRecord.valid_from.is_(None) | (MemoryRecord.valid_from <= valid_at)),
            (MemoryRecord.valid_to.is_(None) | (MemoryRecord.valid_to > valid_at)),
            or_(
                *[
                    (MemoryRecord.subject_kind == kind.value) & (MemoryRecord.subject_key == key)
                    for kind, key in subject_scopes
                ]
            ),
        )
        query = query.order_by(
            MemoryRecord.pin.desc(), MemoryRecord.importance.desc(), MemoryRecord.id.desc()
        ).limit(limit)
        async with self._database.sessions() as session:
            records = list(await session.scalars(query))
        return [self._entry(record) for record in records]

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
    ) -> list[tuple[int, float]]:
        """pgvector ANN 召回：按余弦距离取 Top-K，非 PostgreSQL 方言返回空。"""
        if not self.vector_sql_enabled or not privacy_levels:
            return []
        statement = text(
            """
            SELECT id, 1 - (embedding_vec <=> CAST(:qv AS vector)) AS similarity
            FROM memory
            WHERE user_id = :uid
              AND status = 'active'
              AND embedding_version = :version
              AND privacy_level IN :levels
              AND subject_key IN :subject_keys
              AND (valid_from IS NULL OR valid_from <= :now)
              AND (valid_to IS NULL OR valid_to > :now)
              AND embedding_vec IS NOT NULL
            ORDER BY embedding_vec <=> CAST(:qv AS vector)
            LIMIT :lim
            """
        ).bindparams(
            bindparam("levels", expanding=True),
            bindparam("subject_keys", expanding=True),
        )
        async with self._database.sessions() as session:
            rows = (
                await session.execute(
                    statement,
                    {
                        "qv": _vector_literal(query_vector),
                        "uid": user_id,
                        "version": embedding_version,
                        "levels": list(privacy_levels),
                        "subject_keys": list(subject_keys),
                        "now": valid_at,
                        "lim": limit,
                    },
                )
            ).all()
        return [(int(row[0]), float(row[1])) for row in rows]

    async def find_similar(
        self,
        content: str,
        *,
        user_id: UUID,
        type: MemoryType,
        subject_kind: MemorySubjectKind = MemorySubjectKind.USER,
        subject_key: str = "user:self",
        statuses: Sequence[MemoryStatus] = (MemoryStatus.ACTIVE,),
        limit: int = 5,
    ) -> list[SimilarMemory]:
        """查重相似检索（沉淀判定）：不按重要性截窗。

        PostgreSQL 走 pgvector ANN 精确取同类型近邻；SQLite 无向量索引时退化为
        同类型同主体"最近新增优先"窗口（上限 DEDUP_WINDOW）。两条路径都不再按
        重要性排序截窗，避免低重要性重复事实漏出查重窗口（方案 A1）。
        """
        if not statuses:
            return []
        vector = (await self._embedding_provider.embed([content]))[0]
        version = self._embedding_provider.version
        if self.vector_sql_enabled:
            recall = await self._vector_dedup_recall(
                vector,
                user_id=user_id,
                embedding_version=version,
                type=type,
                subject_kind=subject_kind,
                subject_key=subject_key,
                statuses=statuses,
                limit=max(limit * 10, 50),
            )
            scored: list[SimilarMemory] = []
            if recall:
                ids = [memory_id for memory_id, _ in recall]
                async with self._database.sessions() as session:
                    records = list(
                        await session.scalars(select(MemoryRecord).where(MemoryRecord.id.in_(ids)))
                    )
                entries = {record.id: self._entry(record) for record in records}
                scored = [
                    SimilarMemory(entry=entries[memory_id], similarity=similarity)
                    for memory_id, similarity in recall
                    if memory_id in entries
                ]
            examined = len(recall)
            path = "pg_ann"
        else:
            candidates = await self._dedup_window_candidates(
                user_id=user_id,
                subject_kind=subject_kind,
                subject_key=subject_key,
                type=type,
                statuses=statuses,
            )
            scored = [
                SimilarMemory(
                    entry=item.entry, similarity=cosine_similarity(vector, item.embedding)
                )
                for item in candidates
                if item.embedding is not None and item.entry.embedding_version == version
            ]
            examined = len(candidates)
            path = "recent_window"
        scored.sort(key=lambda item: item.similarity, reverse=True)
        trimmed = scored[:limit]
        logger.info(
            "memory.dedup_recall path=%s examined=%d returned=%d",
            path,
            examined,
            len(trimmed),
        )
        return trimmed

    async def _dedup_window_candidates(
        self,
        *,
        user_id: UUID,
        subject_kind: MemorySubjectKind,
        subject_key: str,
        type: MemoryType,
        statuses: Sequence[MemoryStatus],
        limit: int = DEDUP_WINDOW,
    ) -> list[RetrievalCandidate]:
        """SQLite 查重兜底窗口：同类型同主体、最近新增优先，不按重要性截窗。"""
        query = (
            select(MemoryRecord)
            .where(
                MemoryRecord.user_id == user_id,
                MemoryRecord.subject_kind == MemorySubjectKind(subject_kind).value,
                MemoryRecord.subject_key == subject_key,
                MemoryRecord.type == type.value,
                MemoryRecord.status.in_([item.value for item in statuses]),
            )
            .order_by(MemoryRecord.id.desc())
            .limit(limit)
        )
        async with self._database.sessions() as session:
            records = list(await session.scalars(query))
        return [
            RetrievalCandidate(entry=self._entry(record), embedding=record.embedding)
            for record in records
        ]

    async def _vector_dedup_recall(
        self,
        query_vector: Sequence[float],
        *,
        user_id: UUID,
        embedding_version: str,
        type: MemoryType,
        subject_kind: MemorySubjectKind,
        subject_key: str,
        statuses: Sequence[MemoryStatus],
        limit: int,
    ) -> list[tuple[int, float]]:
        """pgvector 查重召回：同用户同类型同主体的近邻，多状态可用。"""
        if not self.vector_sql_enabled:
            return []
        statement = text(
            """
            SELECT id, 1 - (embedding_vec <=> CAST(:qv AS vector)) AS similarity
            FROM memory
            WHERE user_id = :uid
              AND status IN :statuses
              AND type = :mtype
              AND subject_kind = :skind
              AND subject_key = :skey
              AND embedding_version = :version
              AND embedding_vec IS NOT NULL
            ORDER BY embedding_vec <=> CAST(:qv AS vector)
            LIMIT :lim
            """
        ).bindparams(bindparam("statuses", expanding=True))
        async with self._database.sessions() as session:
            rows = (
                await session.execute(
                    statement,
                    {
                        "qv": _vector_literal(query_vector),
                        "uid": user_id,
                        "version": embedding_version,
                        "statuses": [item.value for item in statuses],
                        "mtype": type.value,
                        "skind": MemorySubjectKind(subject_kind).value,
                        "skey": subject_key,
                        "lim": limit,
                    },
                )
            ).all()
        return [(int(row[0]), float(row[1])) for row in rows]

    async def count_embedding_mismatch(self, *, version: str) -> int:
        """统计嵌入版本落后（含历史空版本）的记忆行数（换版门控/回填进度）。"""
        query = (
            select(func.count())
            .select_from(MemoryRecord)
            .where(
                or_(
                    MemoryRecord.embedding_version.is_(None),
                    MemoryRecord.embedding_version != version,
                )
            )
        )
        async with self._database.sessions() as session:
            return int(await session.scalar(query) or 0)

    async def reembed_stale_batch(self, *, provider: EmbeddingProvider, limit: int = 100) -> int:
        """把嵌入版本落后于 provider 的记忆重算一批（方案 A2 回填）。

        每批一个事务：按内容重算嵌入并同步 JSON 向量列与 pgvector 列；
        中断后重扫剩余行即可续跑，已更新行不会被重复计算。
        语义字段与等级/使用统计不受影响。
        """
        target_version = provider.version
        query = (
            select(MemoryRecord)
            .where(
                or_(
                    MemoryRecord.embedding_version.is_(None),
                    MemoryRecord.embedding_version != target_version,
                )
            )
            .order_by(MemoryRecord.id.asc())
            .limit(limit)
        )
        async with self._database.sessions.begin() as session:
            records = list(await session.scalars(query))
            if not records:
                return 0
            vectors = await provider.embed([record.content for record in records])
            for record, vector in zip(records, vectors, strict=True):
                record.embedding = list(vector)
                record.embedding_model = provider.model_name
                record.embedding_dimension = provider.dimension
                record.embedding_version = target_version
                await self._sync_vector_column(session, record.id, vector)
        return len(records)

    async def register_support(
        self,
        memory_id: int,
        *,
        sources: Sequence[MemorySourceRef],
        importance_step: float,
        source_owner_id: UUID | None = None,
        user_id: UUID | None = None,
    ) -> MemoryEntry:
        if user_id is not None and source_owner_id is not None and user_id != source_owner_id:
            raise ValueError("source_owner_mismatch")
        owner = user_id if user_id is not None else source_owner_id
        sources = tuple(source.model_copy(deep=True) for source in sources)
        async with self._database.sessions.begin() as session:
            if source_owner_id is not None:
                await self._guard_sources(session, sources, user_id=source_owner_id)
            await assert_current_claim(session)

            query = update(MemoryRecord).where(MemoryRecord.id == memory_id)
            if owner is not None:
                query = query.where(MemoryRecord.user_id == owner)
            # A real write fence precedes reads even on SQLite; preserve the
            # content revision until independent evidence is actually added.
            record = await session.scalar(
                query.values(updated_at=MemoryRecord.updated_at)
                .returning(MemoryRecord)
                .execution_options(populate_existing=True)
            )
            if record is None:
                raise LookupError(f"memory not found: {memory_id}")
            if record.status != MemoryStatus.ACTIVE.value:
                raise ValueError("memory_not_active")
            if source_owner_id is not None:
                old_sources = {
                    (row.source_kind, row.source_id)
                    for row in await session.scalars(
                        select(MemorySourceRecord).where(MemorySourceRecord.memory_id == memory_id)
                    )
                }
                if all(
                    (str(source.source_kind), source.source_id) in old_sources for source in sources
                ):
                    return self._entry(record)
            now = datetime.now(UTC)
            record.importance = min(1.0, record.importance + importance_step)
            record.access_count += 1
            record.last_accessed_at = now
            record.updated_at = now
            await self._write_sources(session, record.id, sources)
        return self._entry(record)

    async def record_access(self, memory_ids: Sequence[int]) -> None:
        if not memory_ids:
            return
        now = datetime.now(UTC)
        async with self._database.sessions.begin() as session:
            # Access telemetry must not advance the content revision used by
            # context snapshots; explicit assignment suppresses ORM onupdate.
            await session.execute(
                update(MemoryRecord)
                .where(MemoryRecord.id.in_(list(memory_ids)))
                .values(
                    access_count=MemoryRecord.access_count + 1,
                    last_accessed_at=now,
                    updated_at=MemoryRecord.updated_at,
                )
            )

    async def set_status(
        self,
        memory_id: int,
        status: MemoryStatus,
        *,
        user_id: UUID | None = None,
        reason: str | None = None,
    ) -> MemoryEntry:
        now = datetime.now(UTC)
        async with self._database.sessions.begin() as session:
            record = await session.get(MemoryRecord, memory_id, with_for_update=True)
            if record is None or (user_id is not None and record.user_id != user_id):
                raise LookupError(f"memory not found: {memory_id}")
            if record.status == MemoryStatus.SUPERSEDED.value:
                raise ValueError("a superseded memory cannot change status")
            record.status = status.value
            record.updated_at = now
            if status is MemoryStatus.ARCHIVED and reason:
                record.supersede_reason = reason
        return self._entry(record)

    async def edit(
        self,
        memory_id: int,
        *,
        user_id: UUID | None = None,
        content: str | None = None,
        summary: str | None = None,
        importance: float | None = None,
        pin: bool | None = None,
        valid_to: datetime | None = None,
        actor: str,
        reason: str,
    ) -> MemoryEntry:
        """纠错编辑：生成替代版本，旧版本转入 superseded 并保留溯源。

        原行不会被删除或覆盖：它保留原内容与来源，状态变为 superseded
        并通过 superseded_by 指向新版本。未显式提供的字段沿用当前值。
        """
        current = await self.get(memory_id, user_id=user_id)
        if current.status == MemoryStatus.SUPERSEDED.value:
            raise ValueError("a superseded memory cannot be edited")
        new_content = content if content is not None else current.content
        if not new_content.strip():
            raise ValueError("memory content must not be empty")
        now = datetime.now(UTC)
        vector = (await self._embedding_provider.embed([new_content]))[0]
        async with self._database.sessions.begin() as session:
            old = await session.get(MemoryRecord, memory_id, with_for_update=True)
            if old is None or old.status == MemoryStatus.SUPERSEDED.value:
                raise LookupError(f"memory not found: {memory_id}")
            replacement = MemoryRecord(
                user_id=old.user_id,
                subject_kind=old.subject_kind,
                subject_key=old.subject_key,
                fact_key=old.fact_key,
                origin_kind=old.origin_kind,
                type=old.type,
                content=new_content,
                summary=summary
                if summary is not None or new_content != old.content
                else old.summary,
                privacy_level=old.privacy_level,
                embedding=vector,
                embedding_model=self._embedding_provider.model_name,
                embedding_dimension=self._embedding_provider.dimension,
                embedding_version=self._embedding_provider.version,
                importance=importance if importance is not None else old.importance,
                pin=pin if pin is not None else old.pin,
                tier_locked=pin if pin is not None else old.tier_locked,
                next_relevant_at=periodic_wake_at(
                    new_content,
                    old.fact_key,
                    now=now,
                    ahead_days=_wake_ahead_days(),
                ),
                status=MemoryStatus.ACTIVE.value,
                confidence=old.confidence,
                valid_from=old.valid_from or now,
                valid_to=valid_to if valid_to is not None else old.valid_to,
                extractor_version=old.extractor_version or "manual",
                created_by=actor,
                created_at=now,
                updated_at=now,
            )
            session.add(replacement)
            await session.flush()
            await self._lex_index_put(session, replacement.id, replacement.content)
            old_sources = list(
                await session.scalars(
                    select(MemorySourceRecord).where(MemorySourceRecord.memory_id == memory_id)
                )
            )
            await self._sync_vector_column(session, replacement.id, vector)
            for source in old_sources:
                session.add(
                    MemorySourceRecord(
                        memory_id=replacement.id,
                        source_kind=source.source_kind,
                        source_id=source.source_id,
                        excerpt_hash=source.excerpt_hash,
                    )
                )
            session.add(
                MemorySourceRecord(
                    memory_id=replacement.id,
                    source_kind="memory",
                    source_id=str(memory_id),
                )
            )
            old.status = MemoryStatus.SUPERSEDED.value
            old.superseded_by = replacement.id
            old.supersede_reason = reason
            old.updated_at = now
        return self._entry(replacement)

    async def resolve_conflict(self, memory_id: int, *, adopt: bool, actor: str) -> MemoryEntry:
        now = datetime.now(UTC)
        async with self._database.sessions.begin() as session:
            record = await session.get(MemoryRecord, memory_id, with_for_update=True)
            if record is None:
                raise LookupError(f"memory not found: {memory_id}")
            if record.status != MemoryStatus.CONFLICT.value:
                raise ValueError("only a conflicted memory can be resolved")
            target = (
                await session.get(MemoryRecord, record.conflict_with or -1, with_for_update=True)
                if record.conflict_with is not None
                else None
            )
            if adopt:
                record.status = MemoryStatus.ACTIVE.value
                record.conflict_with = None
                record.updated_at = now
                if target is not None:
                    target.status = MemoryStatus.SUPERSEDED.value
                    target.superseded_by = record.id
                    target.supersede_reason = f"conflict resolved by {actor}: adopted new"
                    target.updated_at = now
            else:
                record.status = MemoryStatus.ARCHIVED.value
                record.conflict_with = None
                record.supersede_reason = f"conflict resolved by {actor}: kept existing"
                record.updated_at = now
        return self._entry(record)

    async def hard_delete(
        self, memory_id: int, *, actor: str, reason: str | None = None
    ) -> DeletionReceipt:
        """硬删除整条版本链并写入删除台账。

        删除范围始终是该记忆的完整 supersede 链（前驱 + 后继）及其全部
        来源行；其他存活记忆上指向被删版本的引用（衍生 memory 来源、
        conflict_with 指针）在同一事务内摘除。台账行只保存标识符。
        """
        now = datetime.now(UTC)
        async with self._database.sessions.begin() as session:
            record = await session.get(MemoryRecord, memory_id)
            if record is None:
                raise LookupError(f"memory not found: {memory_id}")
            deleted_ids = await self._collect_lineage_ids(session, [record.id])
            await self._purge_memory_ids(session, deleted_ids)
            ledger_id = await self._record_ledger(
                session, "memory", str(memory_id), deleted_ids, actor, reason, now
            )
        return DeletionReceipt(
            ledger_id=ledger_id,
            entity_id=str(memory_id),
            deleted_ids=tuple(deleted_ids),
        )

    async def memory_ids_by_source(self, source_kind: str, source_ids: Sequence[str]) -> list[int]:
        source_id_list = list(source_ids)
        if not source_id_list:
            return []
        async with self._database.sessions() as session:
            return [
                row
                for row in await session.scalars(
                    select(MemorySourceRecord.memory_id).where(
                        MemorySourceRecord.source_kind == source_kind,
                        MemorySourceRecord.source_id.in_(source_id_list),
                    )
                )
            ]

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
    ) -> DeletionReceipt:
        """按来源引用删除所有相关记忆链并记录台账。

        会话删除的入口：entity_kind='message' + 会话 ID 作为台账实体，
        即使该会话从未沉淀过记忆也会留下一行，保证备份重放句柄稳定。
        """
        now = datetime.now(UTC)
        async with self._database.sessions.begin() as session:
            if entity_kind == "message":
                try:
                    conversation_id = UUID(entity_id)
                except ValueError:
                    conversation_id = None
                if conversation_id is not None:
                    await session.scalar(
                        select(ConversationRecord.id)
                        .where(ConversationRecord.id == conversation_id)
                        .with_for_update()
                    )
            seed_ids = list(
                await session.scalars(
                    select(MemorySourceRecord.memory_id)
                    .where(
                        MemorySourceRecord.source_kind == source_kind,
                        MemorySourceRecord.source_id.in_(list(source_ids)),
                    )
                    .distinct()
                )
            )
            deleted_ids = await self._collect_lineage_ids(session, seed_ids) if seed_ids else []
            if deleted_ids:
                await self._purge_memory_ids(session, deleted_ids)
            if not deleted_ids and not always_record:
                return DeletionReceipt(ledger_id=0, entity_id=entity_id, deleted_ids=())
            ledger_id = await self._record_ledger(
                session, entity_kind, entity_id, deleted_ids, actor, reason, now
            )
        return DeletionReceipt(
            ledger_id=ledger_id,
            entity_id=entity_id,
            deleted_ids=tuple(deleted_ids),
        )

    async def purge_by_source(self, source_kind: str, source_ids: Sequence[str]) -> int:
        """无台账变体：按来源引用清除记忆链，供台账重放工具使用。"""
        source_id_list = list(source_ids)
        if not source_id_list:
            return 0
        async with self._database.sessions.begin() as session:
            seed_ids = [
                row
                for row in await session.scalars(
                    select(MemorySourceRecord.memory_id).where(
                        MemorySourceRecord.source_kind == source_kind,
                        MemorySourceRecord.source_id.in_(source_id_list),
                    )
                )
            ]
            if not seed_ids:
                return 0
            deleted_ids = await self._collect_lineage_ids(session, seed_ids)
            await self._purge_memory_ids(session, deleted_ids)
            return len(deleted_ids)

    async def purge_by_ids(self, memory_ids: Sequence[int]) -> int:
        """无台账变体：按记忆 ID 直接清除整条版本链（重放工具使用）。"""
        if not memory_ids:
            return 0
        async with self._database.sessions.begin() as session:
            deleted_ids = await self._collect_lineage_ids(session, list(memory_ids))
            await self._purge_memory_ids(session, deleted_ids)
            return len(deleted_ids)

    async def existing_ids(self, memory_ids: Sequence[int]) -> list[int]:
        if not memory_ids:
            return []
        async with self._database.sessions() as session:
            return [
                row
                for row in await session.scalars(
                    select(MemoryRecord.id).where(MemoryRecord.id.in_(list(memory_ids)))
                )
            ]

    async def list_deletion_ledger(
        self, *, limit: int = 50, offset: int = 0
    ) -> list[DeletionLedgerEntry]:
        async with self._database.sessions() as session:
            records = list(
                await session.scalars(
                    select(DeletionLedgerRecord)
                    .order_by(DeletionLedgerRecord.id.desc())
                    .limit(limit)
                    .offset(offset)
                )
            )
        return [
            DeletionLedgerEntry(
                id=item.id,
                entity_kind=item.entity_kind,
                entity_id=item.entity_id,
                deleted_ids=tuple(item.deleted_ids),
                requested_by=item.requested_by,
                reason=item.reason,
                created_at=cast(datetime, _aware(item.created_at)),
            )
            for item in records
        ]

    async def count_deletion_ledger(self) -> int:
        async with self._database.sessions() as session:
            return int(
                await session.scalar(select(func.count()).select_from(DeletionLedgerRecord)) or 0
            )

    async def _collect_lineage_ids(
        self, session: AsyncSession, seed_ids: Sequence[int]
    ) -> list[int]:
        """从种子 ID 出发沿 supersede 链双向遍历，收集整条版本链的 ID。"""
        related: dict[int, MemoryRecord] = {}
        frontier: list[MemoryRecord] = []
        for seed_id in dict.fromkeys(seed_ids):
            record = await session.get(MemoryRecord, seed_id)
            if record is not None:
                frontier.append(record)
        while frontier:
            successors: list[MemoryRecord] = []
            for item in frontier:
                if item.id in related:
                    continue
                related[item.id] = item
                if item.superseded_by is not None:
                    successor = await session.get(MemoryRecord, item.superseded_by)
                    if successor is not None:
                        successors.append(successor)
                successors.extend(
                    await session.scalars(
                        select(MemoryRecord).where(MemoryRecord.superseded_by == item.id)
                    )
                )
            frontier = successors
        return sorted(related)

    async def _purge_memory_ids(self, session: AsyncSession, deleted_ids: Sequence[int]) -> None:
        """物理删除记忆行：自身来源、衍生链接、冲突指针与行本体。

        注意必须显式删除 memory_source 行：sqlite 测试环境不强制外键
        级联，依赖 CASCADE 会导致孤儿来源行残留。
        """
        deleted_id_strings = [str(item) for item in deleted_ids]
        await session.execute(
            delete(MemorySourceRecord).where(
                MemorySourceRecord.source_kind == "memory",
                MemorySourceRecord.source_id.in_(deleted_id_strings),
            )
        )
        await session.execute(
            delete(MemorySourceRecord).where(MemorySourceRecord.memory_id.in_(deleted_ids))
        )
        await session.execute(
            update(MemoryRecord)
            .where(MemoryRecord.conflict_with.in_(deleted_ids))
            .values(conflict_with=None)
        )
        from .persistence import MemoryLifecycleRecord, MemoryUsageRecord

        for model in (MemoryUsageRecord, MemoryLifecycleRecord):
            await session.execute(delete(model).where(model.memory_id.in_(deleted_ids)))
        await self._lex_index_drop(session, deleted_ids)
        await session.execute(delete(MemoryRecord).where(MemoryRecord.id.in_(deleted_ids)))

    async def _record_ledger(
        self,
        session: AsyncSession,
        entity_kind: str,
        entity_id: str,
        deleted_ids: Sequence[int],
        actor: str,
        reason: str | None,
        now: datetime,
    ) -> int:
        ledger = DeletionLedgerRecord(
            entity_kind=entity_kind,
            entity_id=entity_id,
            deleted_ids=list(deleted_ids),
            requested_by=actor,
            reason=reason,
            created_at=now,
        )
        session.add(ledger)
        await session.flush()
        if self.deletion_journal is not None:
            await self.deletion_journal.append(
                DeletionIntent(
                    entity_kind=entity_kind,
                    entity_id=entity_id,
                    deleted_ids=list(deleted_ids),
                    created_at=now,
                )
            )
        return ledger.id

    async def lineage(self, memory_id: int) -> list[MemoryEntry]:
        async with self._database.sessions() as session:
            record = await session.get(MemoryRecord, memory_id)
            if record is None:
                raise LookupError(f"memory not found: {memory_id}")
            related: dict[int, MemoryRecord] = {}
            frontier: list[MemoryRecord] = [record]
            while frontier:
                successors: list[MemoryRecord] = []
                for item in frontier:
                    if item.id in related:
                        continue
                    related[item.id] = item
                    if item.superseded_by is not None:
                        successor = await session.get(MemoryRecord, item.superseded_by)
                        if successor is not None:
                            successors.append(successor)
                    successors.extend(
                        await session.scalars(
                            select(MemoryRecord).where(MemoryRecord.superseded_by == item.id)
                        )
                    )
                frontier = successors
        return [self._entry(related[key]) for key in sorted(related)]

    async def _sync_vector_column(
        self, session: AsyncSession, memory_id: int, vector: Sequence[float]
    ) -> None:
        if not self.vector_sql_enabled:
            return
        await session.execute(
            text("UPDATE memory SET embedding_vec = CAST(:vec AS vector) WHERE id = :mid"),
            {"vec": _vector_literal(vector), "mid": memory_id},
        )

    async def _guard_sources(
        self,
        session: AsyncSession,
        sources: Sequence[MemorySourceRef],
        *,
        user_id: UUID,
    ) -> None:
        message_ids = [
            UUID(source.source_id) for source in sources if source.source_kind == "message"
        ]
        if not message_ids:
            raise ValueError("durable_turn_requires_message_sources")
        # Lock the first owned source conversation before any read, then acquire
        # all source locks in the same ID order as deletion. An empty match still
        # establishes SQLite's write transaction before source lookups.
        first_conversation = (
            select(MessageRecord.conversation_id)
            .join(ConversationRecord, ConversationRecord.id == MessageRecord.conversation_id)
            .where(MessageRecord.id.in_(message_ids), ConversationRecord.user_id == user_id)
            .order_by(MessageRecord.conversation_id)
            .limit(1)
            .scalar_subquery()
        )
        await session.execute(
            update(ConversationRecord)
            .where(
                ConversationRecord.id == first_conversation, ConversationRecord.user_id == user_id
            )
            .values(last_active_at=ConversationRecord.last_active_at)
            .execution_options(synchronize_session=False)
        )
        conversation_ids = list(
            await session.scalars(
                select(MessageRecord.conversation_id)
                .where(MessageRecord.id.in_(message_ids))
                .distinct()
            )
        )
        conversations = list(
            await session.scalars(
                select(ConversationRecord)
                .where(
                    ConversationRecord.id.in_(conversation_ids),
                    ConversationRecord.user_id == user_id,
                )
                .order_by(ConversationRecord.id)
                .with_for_update()
            )
        )
        if len(conversations) != len(conversation_ids):
            raise ValueError("source_owner_mismatch")
        live_ids = set(
            await session.scalars(
                select(MessageRecord.id).where(
                    MessageRecord.id.in_(message_ids),
                    MessageRecord.conversation_id.in_(conversation_ids),
                )
            )
        )
        if live_ids != set(message_ids):
            raise ValueError("source_deleted")
        deleted = await session.scalar(
            select(DeletionLedgerRecord.id)
            .where(
                DeletionLedgerRecord.entity_kind == "message",
                DeletionLedgerRecord.entity_id.in_([str(item) for item in conversation_ids]),
            )
            .limit(1)
        )
        if deleted is not None:
            raise ValueError("source_deleted")

    async def _write_sources(
        self,
        session: AsyncSession,
        memory_id: int,
        sources: Sequence[MemorySourceRef],
    ) -> None:
        existing = {
            (row[0], row[1])
            for row in await session.execute(
                select(MemorySourceRecord.source_kind, MemorySourceRecord.source_id).where(
                    MemorySourceRecord.memory_id == memory_id
                )
            )
        }
        added = False
        for source in sources:
            key = (MemorySourceKind(source.source_kind).value, source.source_id)
            if key in existing:
                continue
            existing.add(key)
            added = True
            session.add(
                MemorySourceRecord(
                    memory_id=memory_id,
                    source_kind=MemorySourceKind(source.source_kind).value,
                    source_id=source.source_id,
                    excerpt_hash=_excerpt_hash(source.excerpt),
                )
            )
        if added:
            # sessions 使用 autoflush=False。来源引用属于删除/审计正确性的关键数据，
            # 必须在调用事务内立即落库，不能依赖 context exit 的隐式 commit flush。
            await session.flush()

    @staticmethod
    def _entry(record: MemoryRecord) -> MemoryEntry:
        return MemoryEntry(
            id=record.id,
            user_id=record.user_id,
            subject_kind=record.subject_kind,
            subject_key=record.subject_key,
            fact_key=record.fact_key,
            origin_kind=record.origin_kind,
            type=record.type,
            content=record.content,
            summary=record.summary,
            privacy_level=record.privacy_level,
            importance=record.importance,
            pin=record.pin,
            status=record.status,
            confidence=record.confidence,
            valid_from=_aware(record.valid_from),
            valid_to=_aware(record.valid_to),
            superseded_by=record.superseded_by,
            supersede_reason=record.supersede_reason,
            conflict_with=record.conflict_with,
            extractor_version=record.extractor_version,
            created_by=record.created_by,
            created_at=cast(datetime, _aware(record.created_at)),
            updated_at=cast(datetime, _aware(record.updated_at)),
            last_accessed_at=_aware(record.last_accessed_at),
            access_count=record.access_count,
            tier=record.tier,
            tier_locked=record.tier_locked,
            tier_changed_at=_aware(record.tier_changed_at),
            last_used_at=_aware(record.last_used_at),
            next_decay_at=_aware(record.next_decay_at),
            next_relevant_at=_aware(record.next_relevant_at),
            use_count=record.use_count,
            lifecycle_version=record.lifecycle_version,
            embedding_model=record.embedding_model,
            embedding_dimension=record.embedding_dimension,
            embedding_version=record.embedding_version,
        )


def _vector_literal(vector: Sequence[float]) -> str:
    return "[" + ",".join(f"{value:.6f}" for value in vector) + "]"


def _excerpt_hash(excerpt: str | None) -> str | None:
    if excerpt is None:
        return None
    digest = hashlib.sha256(excerpt.encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
