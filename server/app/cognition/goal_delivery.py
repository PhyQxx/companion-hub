"""Goal delivery source owned by cognition; domain rows stay behind the runs contract.

从 runs/delivery_sources.py 按域归还：目标投递源的状态判定、可见性围栏
（goal_visibility L1 过滤）与到期文案都随 CognitiveGoalRecord 落在本域；
runs 侧 deliver_once 只消费 DeliverySourceRepository 契约。

**门禁定位**：投递源属承载本域记录 SQL 的 provider 实现（含 goal 可见性
门禁查询），不进 PURE_COGNITIVE_FLOW 清单；runs 契约面（DeliverySourceRepository
协议与 DeliverySourceSnapshot DTO）不依赖本文件之外的运行时状态。
"""

import hashlib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import CognitiveGoalRecord
from app.harness.budget import BudgetDenied
from app.harness.time import utc
from app.runs.delivery_contracts import (
    DeliverySourceSnapshot,
    GoalDeliveryClaim,
)
from app.schemas.common import PrivacyLevel

from .goal_sources import goal_visibility


def goal_delivery_text(title: str, due_at: datetime, claim: GoalDeliveryClaim) -> str:
    due_text = utc(due_at).astimezone(ZoneInfo(claim.timezone)).strftime("%m-%d %H:%M")
    if claim.phase == "pre_due":
        return f"📌 你有一个目标临近：{title}（预计 {due_text} 到期）"
    return f"⏰ 目标已到期：{title}（{due_text}）"


class GoalSourceGatePort(Protocol):
    """目标来源可见性围栏契约（消费方 tasks 投递源走此协议）。"""

    async def visible_goal_ids(
        self,
        session: AsyncSession,
        identifiers: frozenset[UUID],
        *,
        user_id: UUID,
    ) -> frozenset[UUID]: ...


class CognitionGoalGate:
    async def visible_goal_ids(
        self,
        session: AsyncSession,
        identifiers: frozenset[UUID],
        *,
        user_id: UUID,
    ) -> frozenset[UUID]:
        if not identifiers:
            return frozenset()
        if len(identifiers) > 1000:
            raise BudgetDenied("delivery_source_invalid")
        return frozenset(
            await session.scalars(
                select(CognitiveGoalRecord.id).where(
                    CognitiveGoalRecord.id.in_(identifiers),
                    CognitiveGoalRecord.user_id == user_id,
                    goal_visibility(PrivacyLevel.L1),
                )
            )
        )


@dataclass(frozen=True)
class GoalDeliverySource:
    source_id: UUID
    user_id: UUID
    goal_claim: GoalDeliveryClaim
    goal_gate: GoalSourceGatePort = field(default_factory=CognitionGoalGate)

    def __post_init__(self) -> None:
        if self.goal_claim.phase not in {"due", "pre_due"}:
            raise BudgetDenied("delivery_source_invalid")

    def request_key(self, entry: str, run_id: UUID) -> str:
        return f"{entry}:{self.source_id}:{utc(self.goal_claim.claimed_at).isoformat()}"

    async def lock(self, session: AsyncSession, *, pending: bool = False) -> bool:
        query = update(CognitiveGoalRecord).where(
            CognitiveGoalRecord.id == self.source_id,
            CognitiveGoalRecord.user_id == self.user_id,
        )
        if pending:
            query = query.where(CognitiveGoalRecord.status == "active")
        return (
            await session.scalar(
                query.values(updated_at=CognitiveGoalRecord.updated_at).returning(
                    CognitiveGoalRecord
                )
            )
            is not None
        )

    async def inspect(
        self,
        session: AsyncSession,
        fingerprint: str,
        run_id: UUID,
    ) -> DeliverySourceSnapshot:
        source = await session.get(CognitiveGoalRecord, self.source_id)
        if (
            source is None
            or source.user_id != self.user_id
            or not self._matches(source, fingerprint)
        ):
            raise BudgetDenied("delivery_source_changed")
        allowed = await self.goal_gate.visible_goal_ids(
            session, frozenset({source.id}), user_id=source.user_id
        )
        if allowed != frozenset({source.id}):
            raise BudgetDenied("delivery_source_private_or_deleted")
        return DeliverySourceSnapshot("L1", goal_claim=self.goal_claim)

    def _matches(self, source: CognitiveGoalRecord, fingerprint: str) -> bool:
        claim = self.goal_claim
        if source.status != "active" or source.due_at is None:
            return False
        stamp = source.due_reminded_at if claim.phase == "due" else source.pre_due_reminded_at
        if stamp is None or utc(stamp) != utc(claim.claimed_at):
            return False
        if source.reminder_defer_until and utc(source.reminder_defer_until) > utc(claim.claimed_at):
            return False
        if source.expires_at and utc(source.expires_at) <= datetime.now(UTC):
            return False
        text = goal_delivery_text(source.title, source.due_at, claim)
        return hashlib.sha256(text.encode()).hexdigest() == fingerprint

    async def finish(
        self,
        session: AsyncSession,
        *,
        run_id: UUID,
        entry: str,
        channels: list[str],
        reason: str | None,
        state: str,
        now: datetime,
    ) -> bool:
        # 目标行无完成态迁移：原适配器目标分支在此恒返回 False。
        return False
