"""Delivery sources owned by tasks; report and reminder rows stay behind the runs contract.

从 runs/delivery_sources.py 按域归还：任务提醒源与简报/回顾报告源的状态判定、
完成态迁移与 goal 引用可见性围栏都随本域记录落在这里；runs 侧 deliver_once
只消费 DeliverySourceRepository 契约。报告源引用的目标可见性经 cognition 的
GoalSourceGatePort 协议核对（消费方默认装配 CognitionGoalGate）。

**门禁定位**：投递源属承载本域记录 SQL 的 provider 实现，不进
PURE_COGNITIVE_FLOW 清单；runs 契约面（DeliverySourceRepository 协议与
DeliverySourceSnapshot DTO）不依赖本文件之外的运行时状态。
"""

import hashlib
from dataclasses import dataclass, field
from datetime import datetime
from typing import ClassVar, cast
from uuid import UUID

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.cognition.goal_delivery import CognitionGoalGate, GoalSourceGatePort
from app.db import DailyBriefRecord, DailyReviewRecord, TaskItemRecord
from app.harness.budget import BudgetDenied
from app.harness.time import utc
from app.runs.delivery_contracts import DeliverySourceSnapshot


def task_delivery_text(title: str, notes: str | None) -> str:
    return f"⏰ 提醒：{title}" + (f"\n{notes}" if notes else "")


@dataclass(frozen=True)
class TaskItemDeliverySource:
    source_id: UUID
    user_id: UUID

    def request_key(self, entry: str, run_id: UUID) -> str:
        return f"{entry}:{run_id}"

    async def lock(self, session: AsyncSession, *, pending: bool = False) -> bool:
        query = update(TaskItemRecord).where(
            TaskItemRecord.id == self.source_id, TaskItemRecord.user_id == self.user_id
        )
        if pending:
            query = query.where(TaskItemRecord.status.in_({"active", "firing"}))
        return (
            await session.scalar(
                query.values(updated_at=TaskItemRecord.updated_at).returning(TaskItemRecord)
            )
            is not None
        )

    async def inspect(
        self, session: AsyncSession, fingerprint: str, run_id: UUID
    ) -> DeliverySourceSnapshot:
        source = await session.get(TaskItemRecord, self.source_id)
        if (
            source is None
            or source.user_id != self.user_id
            or source.status not in {"active", "firing"}
            or source.source == "pnkx"
            or (source.last_delivery or {}).get("run_id") != str(run_id)
        ):
            raise BudgetDenied("delivery_source_changed")
        text = task_delivery_text(source.title, source.notes)
        if hashlib.sha256(text.encode()).hexdigest() != fingerprint:
            raise BudgetDenied("delivery_source_changed")
        return DeliverySourceSnapshot(
            privacy_level=source.privacy_level, generation=source.fire_count
        )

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
        source = await session.get(TaskItemRecord, self.source_id)
        if source is None or source.user_id != self.user_id:
            return False
        cancelled = False
        if (source.last_delivery or {}).get("run_id") == str(run_id):
            source.last_delivery = {
                "run_id": str(run_id),
                "fire_count": source.fire_count,
                "trigger_kind": entry,
                "fired_at": utc(source.last_fired_at).isoformat() if source.last_fired_at else None,
                "channels": channels,
                "outcome": state,
                "reason_code": f"deliver_error:{reason}"
                if reason and reason.endswith("Error")
                else reason,
            }
            source.updated_at = now
            cancelled = source.status == "cancelled"
            if source.status == "firing":
                source.status = "active" if source.source == "meeting" else "done"
                source.completed_at = None if source.source == "meeting" else now
                source.next_fire_at = None
        return cancelled


@dataclass(frozen=True)
class _ReportDeliverySource:
    """简报/回顾报告源共用逻辑；子类只绑定表与 goal 引用字段。"""

    source_id: UUID
    user_id: UUID
    goal_gate: GoalSourceGatePort = field(default_factory=CognitionGoalGate)

    table: ClassVar[type[DailyBriefRecord] | type[DailyReviewRecord]]
    ref_field: ClassVar[str]

    def request_key(self, entry: str, run_id: UUID) -> str:
        return f"{entry}:{run_id}"

    async def lock(self, session: AsyncSession, *, pending: bool = False) -> bool:
        query = update(self.table).where(
            self.table.id == self.source_id, self.table.user_id == self.user_id
        )
        if pending:
            query = query.where(self.table.status == "pending")
        return (
            await session.scalar(
                query.values(updated_at=self.table.updated_at).returning(self.table)
            )
            is not None
        )

    async def inspect(
        self, session: AsyncSession, fingerprint: str, run_id: UUID
    ) -> DeliverySourceSnapshot:
        source = cast(
            DailyBriefRecord | DailyReviewRecord | None,
            await session.get(self.table, self.source_id),
        )
        if source is None or source.user_id != self.user_id:
            raise BudgetDenied("delivery_source_changed")
        if hashlib.sha256(source.text.encode()).hexdigest() != fingerprint:
            raise BudgetDenied("delivery_source_changed")
        identifiers = self._goal_references(source)
        if identifiers:
            allowed = await self.goal_gate.visible_goal_ids(
                session, identifiers, user_id=source.user_id
            )
            if allowed != identifiers:
                raise BudgetDenied("delivery_source_private_or_deleted")
        return DeliverySourceSnapshot("L1")

    def _goal_references(self, source: DailyBriefRecord | DailyReviewRecord) -> frozenset[UUID]:
        identifiers: set[UUID] = set()
        for item in getattr(source, self.ref_field):
            if item.get("action") == "removed":
                continue
            reference = item.get("source", "")
            if isinstance(reference, str) and reference.startswith("goal:"):
                try:
                    identifiers.add(UUID(reference[5:]))
                except ValueError as error:
                    raise BudgetDenied("delivery_source_invalid") from error
        return frozenset(identifiers)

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
        source = cast(
            DailyBriefRecord | DailyReviewRecord | None,
            await session.get(self.table, self.source_id),
        )
        if source is None or source.user_id != self.user_id:
            return False
        if state != "not_started":
            # Compatibility: delivered historically means one terminal attempt.
            source.status, source.delivered_at, source.channels, source.updated_at = (
                "delivered",
                now,
                channels,
                now,
            )
        return False


@dataclass(frozen=True)
class BriefDeliverySource(_ReportDeliverySource):
    table: ClassVar[type[DailyBriefRecord]] = DailyBriefRecord
    ref_field: ClassVar[str] = "facts"


@dataclass(frozen=True)
class ReviewDeliverySource(_ReportDeliverySource):
    table: ClassVar[type[DailyReviewRecord]] = DailyReviewRecord
    ref_field: ClassVar[str] = "items"
