from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, cast
from uuid import UUID

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from app.context.repository import ContextSourceInvalidated, validate_references
from app.db import (
    ActionResultRecord,
    AppUserRecord,
    CognitiveDecisionRecord,
    CognitiveFeedbackRecord,
    CognitiveGoalRecord,
    ConversationRecord,
    Database,
    DeletionLedgerRecord,
    MemoryRecord,
    MessageRecord,
    ProactiveQuotaEntryRecord,
    ReflectionCandidateRecord,
    SemanticEventAuditRecord,
    TaskRunRecord,
)
from app.db.claims import assert_current_claim
from app.harness.budget import BudgetDenied
from app.ids import uuid7
from app.runs.store import transition_run
from app.schemas.common import PrivacyLevel

from .goal_sources import goal_visibility
from .models import (
    ActionResult,
    ClaimedGoalReminder,
    CognitiveDecision,
    CognitiveDecisionView,
    DecisionKind,
    FeedbackKind,
    GoalKind,
    GoalStatus,
    GoalView,
    ReflectionCandidate,
    SemanticEvent,
    WorldState,
)
from .proactive import CRITICAL_EVENTS, VISIBLE_DECISIONS, daily_window
from .quota import proactive_count
from .reflection import FeedbackSummary


def _aware_or_none(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.astimezone(UTC) if value.tzinfo is not None else value.replace(tzinfo=UTC)


class CognitiveStore:
    def __init__(self, database: Database) -> None:
        self.database = database

    async def save_decision(
        self,
        decision: CognitiveDecision,
        *,
        event: SemanticEvent | None = None,
        state: WorldState | None = None,
        proactive_limit: int | None = None,
    ) -> CognitiveDecision:
        decision = decision.model_copy(deep=True)
        event = event.model_copy(deep=True) if event is not None else None
        state = state.model_copy(deep=True) if state is not None else None
        if proactive_limit is not None and (
            event is None or isinstance(proactive_limit, bool) or not 1 <= proactive_limit <= 50
        ):
            raise ValueError("proactive_acceptance_policy_invalid")
        if state is not None and event is None:
            raise ValueError("decision_event_required")
        if event is not None and (
            decision.user_id != event.user_id
            or decision.event_id != event.event_id
            or decision.conversation_id != event.conversation_id
            or decision.trigger_kind != event.kind
            or decision.evidence_ids != event.evidence_ids
            or _aware_or_none(decision.expires_at) != _aware_or_none(event.expires_at)
        ):
            raise BudgetDenied("decision_source_mismatch")
        if event is not None and event.privacy_level == PrivacyLevel.L3:
            raise BudgetDenied("decision_privacy_denied")
        async with self.database.sessions.begin() as session:
            if decision.conversation_id is not None:
                # Match deletion's source -> Job order. The no-op write also
                # fences SQLite, where SELECT FOR UPDATE does not lock rows.
                source = await session.scalar(
                    update(ConversationRecord)
                    .where(
                        ConversationRecord.id == decision.conversation_id,
                        ConversationRecord.user_id == decision.user_id,
                    )
                    .values(id=ConversationRecord.id)
                    .returning(ConversationRecord.id)
                )
                if source is None:
                    raise BudgetDenied("decision_source_missing")
                deleted = await session.scalar(
                    select(DeletionLedgerRecord.id)
                    .where(
                        DeletionLedgerRecord.entity_kind == "message",
                        func.lower(func.replace(DeletionLedgerRecord.entity_id, "-", ""))
                        == source.hex,
                    )
                    .limit(1)
                )
                if deleted is not None:
                    raise BudgetDenied("decision_source_changed")
            await assert_current_claim(session)
            owner = await session.scalar(
                update(AppUserRecord)
                .where(AppUserRecord.id == decision.user_id, AppUserRecord.status == "active")
                .values(status=AppUserRecord.status)
                .returning(AppUserRecord.id)
                .execution_options(synchronize_session=False)
            )
            if owner is None:
                raise BudgetDenied("budget_owner_invalid")
            if state is not None and event is not None:
                expiry = _aware_or_none(event.expires_at)
                if expiry is not None and expiry <= datetime.now(UTC):
                    raise BudgetDenied("decision_expired")
                await self.validate_world_snapshot(session, event, state, lock=True)
            if (
                proactive_limit is not None
                and event is not None
                and str(decision.decision) in VISIBLE_DECISIONS
            ):
                accepted_at = datetime.now(UTC)
                timezone = await session.scalar(
                    select(AppUserRecord.timezone).where(AppUserRecord.id == decision.user_id)
                )
                start, end = daily_window(accepted_at, timezone or "Asia/Shanghai")
                spent = await proactive_count(session, decision.user_id, start, end)
                if spent >= proactive_limit and event.kind not in CRITICAL_EVENTS:
                    decision = decision.model_copy(
                        update={
                            "decision": DecisionKind.IGNORE,
                            "reason_codes": [*decision.reason_codes, "daily_limit"],
                            "message": None,
                            "approval_required": False,
                        }
                    )
                else:
                    session.add(
                        ProactiveQuotaEntryRecord(
                            decision_id=decision.id,
                            user_id=decision.user_id,
                            accepted_at=accepted_at,
                        )
                    )
            session.add(
                CognitiveDecisionRecord(
                    id=decision.id,
                    user_id=decision.user_id,
                    conversation_id=decision.conversation_id,
                    event_id=decision.event_id,
                    trigger_kind=decision.trigger_kind,
                    decision=str(decision.decision),
                    reason_codes=decision.reason_codes,
                    evidence_ids=decision.evidence_ids,
                    confidence=decision.confidence,
                    urgency=str(decision.urgency),
                    attention_score=decision.attention_score,
                    policy_version=decision.policy_version,
                    model_provider=decision.model_provider,
                    model_name=decision.model_name,
                    expires_at=decision.expires_at,
                    created_at=decision.created_at,
                )
            )
        return decision

    async def recent_decisions(
        self,
        user_id: UUID,
        *,
        limit: int = 100,
    ) -> list[CognitiveDecisionView]:
        async with self.database.sessions() as session:
            rows = list(
                await session.scalars(
                    select(CognitiveDecisionRecord)
                    .where(CognitiveDecisionRecord.user_id == user_id)
                    .order_by(CognitiveDecisionRecord.created_at.desc())
                    .limit(limit)
                )
            )
        return [
            CognitiveDecisionView(
                id=row.id,
                event_id=row.event_id,
                conversation_id=row.conversation_id,
                trigger_kind=row.trigger_kind,
                decision=row.decision,
                reason_codes=row.reason_codes,
                evidence_ids=row.evidence_ids,
                confidence=row.confidence,
                urgency=row.urgency,
                attention_score=row.attention_score,
                policy_version=row.policy_version,
                model_provider=row.model_provider,
                model_name=row.model_name,
                expires_at=row.expires_at,
                created_at=row.created_at,
            )
            for row in rows
        ]

    async def brief_quiet_counts(
        self, user_id: UUID, start: datetime, end: datetime
    ) -> tuple[int, int]:
        """Aggregate suppressions without exposing any private event or its payload."""
        event = SemanticEventAuditRecord
        decision = CognitiveDecisionRecord
        query = (
            select(event.disposition, func.count())
            .outerjoin(
                decision, (event.decision_id == decision.id) & (event.user_id == decision.user_id)
            )
            .where(
                event.user_id == user_id,
                event.privacy_level.in_(("L0", "L1")),
                event.occurred_at >= start,
                event.occurred_at < end,
                or_(
                    event.disposition.in_(("merged", "suppressed")),
                    (event.disposition == "processed")
                    & (decision.decision == "ignore")
                    & (decision.urgency == "low"),
                ),
            )
            .group_by(event.disposition)
        )
        async with self.database.sessions() as session:
            totals = dict((await session.execute(query)).tuples().all())
        return totals.get("merged", 0), totals.get("processed", 0) + totals.get("suppressed", 0)

    async def create_goal(
        self,
        *,
        user_id: UUID,
        kind: GoalKind,
        title: str,
        source_kind: str,
        source_id: str,
        due_at: datetime | None = None,
        expires_at: datetime | None = None,
        privacy_level: PrivacyLevel | None = None,
        now: datetime | None = None,
    ) -> GoalView:
        if privacy_level == PrivacyLevel.L3:
            raise ValueError("L3 goals cannot be persisted")
        if kind in {GoalKind.USER, GoalKind.SHARED} and source_kind not in {
            "message",
            "manual",
        }:
            raise ValueError("user/shared goals require explicit user or manual evidence")
        if source_kind == "message":
            try:
                message_id = UUID(source_id)
                source_id = str(message_id)
            except ValueError as error:
                raise ValueError("goal message evidence must be a valid message id") from error
        moment = now or datetime.now(UTC)
        record = CognitiveGoalRecord(
            id=uuid7(),
            user_id=user_id,
            kind=kind.value,
            title=title.strip(),
            status=GoalStatus.ACTIVE.value,
            source_kind=source_kind,
            source_id=source_id,
            due_at=_aware_or_none(due_at),
            expires_at=_aware_or_none(expires_at),
            privacy_level=str(privacy_level or PrivacyLevel.L1),
            created_at=moment,
            updated_at=moment,
        )
        async with self.database.sessions.begin() as session:
            if source_kind == "message":
                source_conversation_id = await session.scalar(
                    update(ConversationRecord)
                    .where(
                        ConversationRecord.id.in_(
                            select(MessageRecord.conversation_id).where(
                                MessageRecord.id == message_id
                            )
                        ),
                        ConversationRecord.user_id == user_id,
                    )
                    .values(id=ConversationRecord.id)
                    .returning(ConversationRecord.id)
                    .execution_options(synchronize_session=False)
                )
                if source_conversation_id is None:
                    raise ValueError("goal message evidence does not belong to the user")
            # Preserve source -> claim -> owner -> evidence lock ordering.
            # Both sourced and manual acceptance require an active account.
            await assert_current_claim(session)
            owner = await session.scalar(
                update(AppUserRecord)
                .where(AppUserRecord.id == user_id, AppUserRecord.status == "active")
                .values(status=AppUserRecord.status)
                .returning(AppUserRecord.id)
                .execution_options(synchronize_session=False)
            )
            if owner is None:
                raise ValueError("goal owner is inactive or missing")
            if source_kind == "message":
                assert source_conversation_id is not None
                evidence = await session.scalar(
                    update(MessageRecord)
                    .where(
                        MessageRecord.id == message_id,
                        MessageRecord.conversation_id == source_conversation_id,
                    )
                    .values(id=MessageRecord.id)
                    .returning(MessageRecord)
                    .execution_options(synchronize_session=False, populate_existing=True)
                )
                deleted = await session.scalar(
                    select(DeletionLedgerRecord.id)
                    .where(
                        DeletionLedgerRecord.entity_kind == "message",
                        func.lower(func.replace(DeletionLedgerRecord.entity_id, "-", "")).in_(
                            [source_conversation_id.hex, message_id.hex]
                        ),
                    )
                    .limit(1)
                )
                if evidence is None or deleted is not None:
                    raise ValueError("goal message evidence does not belong to the user")
                ranks = {"L0": 0, "L1": 1, "L2": 2}
                requested = (
                    str(privacy_level) if privacy_level is not None else evidence.privacy_level
                )
                record.privacy_level = max(
                    (requested, evidence.privacy_level), key=ranks.__getitem__
                )
                existing = await session.scalar(
                    select(CognitiveGoalRecord)
                    .where(
                        CognitiveGoalRecord.user_id == user_id,
                        CognitiveGoalRecord.source_kind == source_kind,
                        CognitiveGoalRecord.source_id == source_id,
                    )
                    .limit(1)
                )
                if existing is not None:
                    effective = existing.privacy_level or evidence.privacy_level
                    inherited = record.privacy_level or evidence.privacy_level
                    next_level = max((effective, inherited), key=ranks.__getitem__)
                    if existing.privacy_level != next_level:
                        existing.privacy_level = next_level
                        existing.updated_at = moment
                    return _goal(existing)
            session.add(record)
        return _goal(record)

    async def goal_by_source(
        self,
        user_id: UUID,
        *,
        source_kind: str,
        source_id: str,
    ) -> GoalView | None:
        """按证据定位目标；承诺提取用它做同一消息的幂等去重。"""
        async with self.database.sessions() as session:
            record = await session.scalar(
                select(CognitiveGoalRecord).where(
                    CognitiveGoalRecord.user_id == user_id,
                    CognitiveGoalRecord.source_kind == source_kind,
                    CognitiveGoalRecord.source_id == source_id,
                )
            )
        return _goal(record) if record is not None else None

    async def goals_created_between(
        self,
        user_id: UUID,
        *,
        start: datetime,
        end: datetime,
        limit: int = 50,
        max_privacy_level: PrivacyLevel | None = None,
    ) -> list[GoalView]:
        """REVIEW-01 晚间回顾用：某时间窗内新建的承诺（含已完成/取消）。"""
        async with self.database.sessions() as session:
            rows = list(
                await session.scalars(
                    select(CognitiveGoalRecord)
                    .where(
                        CognitiveGoalRecord.user_id == user_id,
                        goal_visibility(max_privacy_level),
                        CognitiveGoalRecord.created_at >= start,
                        CognitiveGoalRecord.created_at < end,
                    )
                    .order_by(CognitiveGoalRecord.created_at)
                    .limit(limit)
                )
            )
        return [_goal(row) for row in rows]

    async def goals_completed_between(
        self,
        user_id: UUID,
        *,
        start: datetime,
        end: datetime,
        limit: int = 50,
        max_privacy_level: PrivacyLevel | None = None,
    ) -> list[GoalView]:
        """REVIEW-01 晚间回顾用：某时间窗内完成的承诺（按状态转移时间近似）。"""
        async with self.database.sessions() as session:
            rows = list(
                await session.scalars(
                    select(CognitiveGoalRecord)
                    .where(
                        CognitiveGoalRecord.user_id == user_id,
                        goal_visibility(max_privacy_level),
                        CognitiveGoalRecord.status == GoalStatus.COMPLETED.value,
                        CognitiveGoalRecord.updated_at >= start,
                        CognitiveGoalRecord.updated_at < end,
                    )
                    .order_by(CognitiveGoalRecord.updated_at)
                    .limit(limit)
                )
            )
        return [_goal(row) for row in rows]

    async def set_goal_status(
        self,
        *,
        user_id: UUID,
        goal_id: UUID,
        status: GoalStatus,
        now: datetime | None = None,
    ) -> GoalView:
        if status not in {GoalStatus.COMPLETED, GoalStatus.CANCELLED}:
            raise ValueError("goal status can only be completed or cancelled explicitly")
        moment = now or datetime.now(UTC)
        async with self.database.sessions.begin() as session:
            record = await session.scalar(
                update(CognitiveGoalRecord)
                .where(
                    CognitiveGoalRecord.id == goal_id,
                    CognitiveGoalRecord.user_id == user_id,
                )
                .values(updated_at=CognitiveGoalRecord.updated_at)
                .returning(CognitiveGoalRecord)
            )
            if record is None or record.user_id != user_id:
                raise LookupError("cognitive goal not found")
            if record.status != GoalStatus.ACTIVE.value:
                raise ValueError("only active goals can change status")
            await self._stop_goal_deliveries(session, user_id, goal_id)
            record.status = status.value
            record.updated_at = moment
        return _goal(record)

    async def active_goals(
        self, user_id: UUID, *, now: datetime, max_privacy_level: PrivacyLevel | None = None
    ) -> list[GoalView]:
        expiry_conditions = (
            CognitiveGoalRecord.user_id == user_id,
            goal_visibility(max_privacy_level),
            CognitiveGoalRecord.status == GoalStatus.ACTIVE.value,
            CognitiveGoalRecord.expires_at.is_not(None),
            CognitiveGoalRecord.expires_at <= now,
        )
        # Finish the idle read before any write. Actual expiry rechecks all
        # predicates after a concurrent terminal/privacy/schedule change.
        async with self.database.sessions.begin() as session:
            expired = await session.scalar(
                select(CognitiveGoalRecord.id).where(*expiry_conditions).limit(1)
            )
        async with self.database.sessions.begin() as session:
            if expired is not None:
                await session.execute(
                    update(CognitiveGoalRecord)
                    .where(*expiry_conditions)
                    .values(status=GoalStatus.EXPIRED.value, updated_at=now)
                    .execution_options(synchronize_session=False)
                )
            rows = list(
                await session.scalars(
                    select(CognitiveGoalRecord)
                    .where(
                        CognitiveGoalRecord.user_id == user_id,
                        goal_visibility(max_privacy_level),
                        CognitiveGoalRecord.status == GoalStatus.ACTIVE.value,
                        or_(
                            CognitiveGoalRecord.expires_at.is_(None),
                            CognitiveGoalRecord.expires_at > now,
                        ),
                    )
                    .order_by(CognitiveGoalRecord.due_at, CognitiveGoalRecord.created_at)
                    .limit(16)
                )
            )
        return [_goal(row) for row in rows]

    async def validate_goal_snapshots(
        self,
        user_id: UUID,
        goals: list[GoalView],
        *,
        privacy_level: PrivacyLevel,
        session: AsyncSession | None = None,
        lock: bool = False,
    ) -> None:
        identifiers = {goal.id for goal in goals}
        if len(identifiers) != len(goals) or len(goals) > 16:
            raise BudgetDenied("model_source_changed")
        if not identifiers:
            return
        if session is None:
            async with self.database.sessions.begin() as own_session:
                await self.validate_goal_snapshots(
                    user_id, goals, privacy_level=privacy_level, session=own_session, lock=lock
                )
            return
        conditions = (
            CognitiveGoalRecord.user_id == user_id,
            CognitiveGoalRecord.status == GoalStatus.ACTIVE.value,
            goal_visibility(privacy_level),
            or_(
                CognitiveGoalRecord.expires_at.is_(None),
                CognitiveGoalRecord.expires_at > datetime.now(UTC),
            ),
        )
        if lock:
            records = []
            for identifier in sorted(identifiers):
                record = await session.scalar(
                    update(CognitiveGoalRecord)
                    .where(CognitiveGoalRecord.id == identifier, *conditions)
                    .values(updated_at=CognitiveGoalRecord.updated_at)
                    .returning(CognitiveGoalRecord)
                    .execution_options(synchronize_session=False, populate_existing=True)
                )
                if record is not None:
                    records.append(record)
        else:
            records = list(
                await session.scalars(
                    select(CognitiveGoalRecord)
                    .where(CognitiveGoalRecord.id.in_(identifiers), *conditions)
                    .execution_options(populate_existing=True)
                )
            )
        snapshots = {goal.id: goal for goal in goals}
        if len(records) != len(goals) or any(
            _goal(record) != snapshots[record.id] for record in records
        ):
            raise BudgetDenied("model_source_changed")

    async def validate_world_snapshot(
        self,
        session: AsyncSession,
        event: SemanticEvent,
        state: WorldState,
        *,
        lock: bool = False,
    ) -> None:
        refs = state.context_references
        expected = {("memory", value) for value in state.memory_evidence_ids} | {
            ("timeline", value) for value in state.timeline_evidence_ids
        }
        if (
            len(refs) > 8
            or len(refs) != len(expected)
            or any(not ref.included or ref.kind not in {"memory", "timeline"} for ref in refs)
            or {(ref.kind, ref.source_id) for ref in refs} != expected
        ):
            raise BudgetDenied("model_source_changed")
        try:
            await validate_references(
                session,
                refs,
                owner_id=event.user_id,
                privacy_level=str(event.privacy_level),
                lock=lock,
            )
        except ContextSourceInvalidated as error:
            raise BudgetDenied("model_source_changed") from error
        await self.validate_goal_snapshots(
            event.user_id,
            state.active_goals,
            privacy_level=event.privacy_level,
            session=session,
            lock=lock,
        )

    async def _stop_goal_deliveries(
        self, session: AsyncSession, user_id: UUID, goal_id: UUID
    ) -> None:
        rows = list(
            await session.scalars(
                select(TaskRunRecord)
                .where(
                    TaskRunRecord.user_id == user_id,
                    TaskRunRecord.status.in_({"accepted", "running"}),
                    TaskRunRecord.contract["source_id"].as_string() == str(goal_id),
                    TaskRunRecord.contract["entry"].as_string().in_({"goal.due", "goal.pre_due"}),
                    TaskRunRecord.contract["criterion"].as_string() == "delivery_channels_returned",
                )
                .order_by(TaskRunRecord.id)
                .with_for_update()
            )
        )
        for run in rows:
            await transition_run(session, run.id, "cancelled")

    async def reminder_claim_visible(self, item: ClaimedGoalReminder) -> bool:
        async with self.database.sessions() as session:
            column = (
                CognitiveGoalRecord.due_reminded_at
                if item.phase == "due"
                else CognitiveGoalRecord.pre_due_reminded_at
            )
            row = await session.scalar(
                select(CognitiveGoalRecord.id).where(
                    CognitiveGoalRecord.id == item.goal.id,
                    CognitiveGoalRecord.user_id == item.user_id,
                    CognitiveGoalRecord.status == GoalStatus.ACTIVE.value,
                    CognitiveGoalRecord.title == item.goal.title,
                    CognitiveGoalRecord.due_at == item.due_at,
                    column == item.claimed_at if item.claimed_at else column.is_not(None),
                    goal_visibility(PrivacyLevel.L1),
                    CognitiveGoalRecord.user_id.in_(
                        select(AppUserRecord.id).where(AppUserRecord.status == "active")
                    ),
                )
            )
        return row is not None

    async def claim_due_goal_reminders(
        self,
        *,
        now: datetime | None = None,
        pre_due_window: timedelta = timedelta(hours=24),
        limit: int = 20,
    ) -> list[ClaimedGoalReminder]:
        """认领到期的目标提醒（跨用户，全局调度）。

        pre_due：到期前窗口内提醒一次；due：到期后提醒一次。两者都受
        reminder_defer_until 推迟闸门约束。时间戳列即乐观守卫——并发
        认领只有一方能把 NULL 更新为非空。
        """
        moment = _aware_or_none(now) or datetime.now(UTC)
        eligible = and_(
            or_(
                CognitiveGoalRecord.reminder_defer_until.is_(None),
                CognitiveGoalRecord.reminder_defer_until <= moment,
            ),
            or_(CognitiveGoalRecord.expires_at.is_(None), CognitiveGoalRecord.expires_at > moment),
            or_(
                and_(
                    CognitiveGoalRecord.due_at <= moment,
                    CognitiveGoalRecord.due_reminded_at.is_(None),
                ),
                and_(
                    CognitiveGoalRecord.due_at > moment,
                    CognitiveGoalRecord.due_at <= moment + pre_due_window,
                    CognitiveGoalRecord.pre_due_reminded_at.is_(None),
                ),
            ),
        )
        claimed: list[ClaimedGoalReminder] = []
        async with self.database.sessions() as session:
            rows = list(
                await session.scalars(
                    select(CognitiveGoalRecord)
                    .where(
                        CognitiveGoalRecord.status == GoalStatus.ACTIVE.value,
                        goal_visibility(PrivacyLevel.L1),
                        CognitiveGoalRecord.user_id.in_(
                            select(AppUserRecord.id).where(AppUserRecord.status == "active")
                        ),
                        CognitiveGoalRecord.due_at.is_not(None),
                        eligible,
                    )
                    .order_by(CognitiveGoalRecord.due_at)
                    .limit(limit)
                )
            )
        for record in rows:
            defer_until = _aware_or_none(record.reminder_defer_until)
            if defer_until is not None and defer_until > moment:
                continue
            due_at = _aware_or_none(record.due_at)
            assert due_at is not None  # 上面已过滤非空
            if due_at <= moment:
                phase: Literal["pre_due", "due"] = "due"
            elif moment >= due_at - pre_due_window:
                phase = "pre_due"
            else:
                continue
            column = (
                CognitiveGoalRecord.due_reminded_at
                if phase == "due"
                else CognitiveGoalRecord.pre_due_reminded_at
            )
            async with self.database.sessions.begin() as write:
                result = await write.execute(
                    update(CognitiveGoalRecord)
                    .where(
                        CognitiveGoalRecord.id == record.id,
                        eligible,
                        CognitiveGoalRecord.status == GoalStatus.ACTIVE.value,
                        goal_visibility(PrivacyLevel.L1),
                        column.is_(None),
                        CognitiveGoalRecord.due_at == record.due_at,
                        CognitiveGoalRecord.title == record.title,
                        CognitiveGoalRecord.source_kind == record.source_kind,
                        CognitiveGoalRecord.source_id == record.source_id,
                        CognitiveGoalRecord.user_id.in_(
                            select(AppUserRecord.id).where(AppUserRecord.status == "active")
                        ),
                    )
                    .values({column: moment, "updated_at": moment})
                )
                if not int(cast(CursorResult[Any], result).rowcount or 0):
                    continue
            claimed.append(
                ClaimedGoalReminder(
                    user_id=record.user_id,
                    goal=_goal(record),
                    phase=phase,
                    due_at=due_at,
                    claimed_at=moment,
                )
            )
        return claimed

    async def defer_goal_reminders(
        self,
        user_id: UUID,
        goal_id: UUID,
        *,
        until: datetime,
        now: datetime | None = None,
    ) -> GoalView:
        """稍后提醒：推迟该目标的全部未发提醒。"""
        moment = now or datetime.now(UTC)
        if until <= moment:
            raise ValueError("推迟时间必须在未来")
        async with self.database.sessions.begin() as session:
            record = await session.scalar(
                update(CognitiveGoalRecord)
                .where(
                    CognitiveGoalRecord.id == goal_id,
                    CognitiveGoalRecord.user_id == user_id,
                )
                .values(updated_at=CognitiveGoalRecord.updated_at)
                .returning(CognitiveGoalRecord)
            )
            if record is None or record.user_id != user_id:
                raise LookupError("cognitive goal not found")
            if record.status != GoalStatus.ACTIVE.value:
                raise ValueError("only active goals can defer reminders")
            await self._stop_goal_deliveries(session, user_id, goal_id)
            record.reminder_defer_until = until
            record.updated_at = moment
        return _goal(record)

    async def ignore_goal_reminder(
        self,
        user_id: UUID,
        goal_id: UUID,
        *,
        now: datetime | None = None,
    ) -> GoalView:
        """忽略降频：记录忽略并顺延一天，重复忽略保持每天最多打扰一次。"""
        moment = now or datetime.now(UTC)
        async with self.database.sessions.begin() as session:
            record = await session.scalar(
                update(CognitiveGoalRecord)
                .where(
                    CognitiveGoalRecord.id == goal_id,
                    CognitiveGoalRecord.user_id == user_id,
                )
                .values(updated_at=CognitiveGoalRecord.updated_at)
                .returning(CognitiveGoalRecord)
            )
            if record is None or record.user_id != user_id:
                raise LookupError("cognitive goal not found")
            if record.status != GoalStatus.ACTIVE.value:
                raise ValueError("only active goals can ignore reminders")
            await self._stop_goal_deliveries(session, user_id, goal_id)
            record.ignored_count += 1
            record.reminder_defer_until = moment + timedelta(days=1)
            record.updated_at = moment
        return _goal(record)

    async def add_feedback(
        self,
        *,
        user_id: UUID,
        decision_id: UUID,
        kind: FeedbackKind,
    ) -> UUID:
        async with self.database.sessions() as session:
            decision = await session.get(CognitiveDecisionRecord, decision_id)
        if decision is None or decision.user_id != user_id:
            raise LookupError("cognitive decision not found")
        feedback_id = uuid7()
        async with self.database.sessions.begin() as session:
            session.add(
                CognitiveFeedbackRecord(
                    id=feedback_id,
                    user_id=user_id,
                    decision_id=decision_id,
                    kind=kind.value,
                    metadata_json={},
                    created_at=datetime.now(UTC),
                )
            )
        return feedback_id

    async def reflection_candidate(
        self, *, user_id: UUID, trigger_kind: str
    ) -> ReflectionCandidate | None:
        async with self.database.sessions() as session:
            rows = list(
                await session.scalars(
                    select(CognitiveFeedbackRecord)
                    .join(
                        CognitiveDecisionRecord,
                        CognitiveDecisionRecord.id == CognitiveFeedbackRecord.decision_id,
                    )
                    .where(
                        CognitiveFeedbackRecord.user_id == user_id,
                        CognitiveDecisionRecord.trigger_kind == trigger_kind,
                        CognitiveFeedbackRecord.kind.in_(
                            [FeedbackKind.IGNORED.value, FeedbackKind.FORBIDDEN.value]
                        ),
                    )
                    .order_by(CognitiveFeedbackRecord.created_at.desc())
                    .limit(3)
                )
            )
        if len(rows) < 3:
            return None
        return ReflectionCandidate(
            content=f"用户对 {trigger_kind} 类主动提醒的接受度较低，应降低频率。",
            evidence_ids=[str(item.id) for item in rows],
            confidence=0.8,
            requires_confirmation=True,
        )

    # ----- Action Results -----

    async def save_action_result(self, result: ActionResult, *, user_id: UUID) -> None:
        async with self.database.sessions.begin() as session:
            session.add(
                ActionResultRecord(
                    id=uuid7(),
                    user_id=user_id,
                    decision_id=result.decision_id,
                    level="A0",  # simplified; caller should derive from plan if needed
                    outcome=str(result.outcome),
                    reason_code=result.reason_code,
                    verified=result.verified,
                    observed_state=result.observed_state,
                    created_at=datetime.now(UTC),
                )
            )

    async def recent_action_results(self, user_id: UUID, *, limit: int = 100) -> list[ActionResult]:
        async with self.database.sessions() as session:
            rows = list(
                await session.scalars(
                    select(ActionResultRecord)
                    .where(ActionResultRecord.user_id == user_id)
                    .order_by(ActionResultRecord.created_at.desc())
                    .limit(limit)
                )
            )
        return [
            ActionResult(
                decision_id=row.decision_id,
                outcome=row.outcome,
                reason_code=row.reason_code,
                verified=row.verified,
                observed_state=row.observed_state,
            )
            for row in rows
        ]

    # ----- Reflection Store Protocol -----

    async def distinct_trigger_kinds(self, user_id: UUID, *, since: datetime) -> list[str]:
        async with self.database.sessions() as session:
            rows = list(
                await session.scalars(
                    select(CognitiveDecisionRecord.trigger_kind)
                    .join(
                        CognitiveFeedbackRecord,
                        CognitiveFeedbackRecord.decision_id == CognitiveDecisionRecord.id,
                    )
                    .where(
                        CognitiveDecisionRecord.user_id == user_id,
                        CognitiveFeedbackRecord.created_at >= since,
                    )
                    .distinct()
                )
            )
        return [str(r) for r in rows]

    async def feedback_summary(
        self,
        *,
        user_id: UUID,
        trigger_kind: str,
        since: datetime,
    ) -> FeedbackSummary:
        async with self.database.sessions() as session:
            rows = list(
                await session.scalars(
                    select(CognitiveFeedbackRecord)
                    .join(
                        CognitiveDecisionRecord,
                        CognitiveDecisionRecord.id == CognitiveFeedbackRecord.decision_id,
                    )
                    .where(
                        CognitiveDecisionRecord.user_id == user_id,
                        CognitiveDecisionRecord.trigger_kind == trigger_kind,
                        CognitiveFeedbackRecord.created_at >= since,
                    )
                )
            )
        counts: dict[str, int] = {"accepted": 0, "ignored": 0, "snoozed": 0, "forbidden": 0}
        for row in rows:
            kind = row.kind
            if kind in counts:
                counts[kind] += 1
        total = len(rows)
        acceptance_rate = counts["accepted"] / total if total else 0.0
        return FeedbackSummary(
            total=total,
            accepted=counts["accepted"],
            ignored=counts["ignored"],
            snoozed=counts["snoozed"],
            forbidden=counts["forbidden"],
            acceptance_rate=acceptance_rate,
        )

    async def save_candidate(
        self,
        *,
        user_id: UUID,
        candidate: ReflectionCandidate,
    ) -> UUID:
        candidate_id = uuid7()
        async with self.database.sessions.begin() as session:
            session.add(
                ReflectionCandidateRecord(
                    id=candidate_id,
                    user_id=user_id,
                    content=candidate.content,
                    evidence_ids=candidate.evidence_ids,
                    confidence=candidate.confidence,
                    requires_confirmation=candidate.requires_confirmation,
                    status="pending",
                    created_at=datetime.now(UTC),
                )
            )
        return candidate_id

    async def pending_candidates(
        self, user_id: UUID, *, limit: int = 50
    ) -> list[ReflectionCandidate]:
        async with self.database.sessions() as session:
            rows = list(
                await session.scalars(
                    select(ReflectionCandidateRecord)
                    .where(
                        ReflectionCandidateRecord.user_id == user_id,
                        ReflectionCandidateRecord.status == "pending",
                    )
                    .order_by(ReflectionCandidateRecord.created_at.desc())
                    .limit(limit)
                )
            )
            parseable, live_ids = await self._live_evidence_ids(
                session, [row for row in rows if row.evidence_ids]
            )
        return [
            ReflectionCandidate(
                content=row.content,
                evidence_ids=row.evidence_ids,
                confidence=row.confidence,
                requires_confirmation=row.requires_confirmation,
            )
            for row in rows
            # 证据围栏：UUID 形证据指向的行已随源删除（消息/记忆不复存在）
            # 的候选不再挂出；非 UUID 证据无格式合同，保持透传。
            if not any(eid in parseable and eid not in live_ids for eid in row.evidence_ids)
        ]

    async def _live_evidence_ids(
        self, session: AsyncSession, rows: Sequence[ReflectionCandidateRecord]
    ) -> tuple[set[str], set[str]]:
        """返回（可校验的 UUID 形证据, 其中仍存活的消息/记忆 id）。"""
        parseable: dict[str, UUID] = {}
        for row in rows:
            for raw in row.evidence_ids:
                try:
                    parseable.setdefault(raw, UUID(str(raw)))
                except ValueError:
                    continue
        if not parseable:
            return set(), set()
        ids = set(parseable.values())
        live = set(await session.scalars(select(MessageRecord.id).where(MessageRecord.id.in_(ids))))
        live.update(await session.scalars(select(MemoryRecord.id).where(MemoryRecord.id.in_(ids))))
        return set(parseable), {str(item) for item in live}


def _goal(record: CognitiveGoalRecord) -> GoalView:
    return GoalView(
        id=record.id,
        kind=record.kind,
        title=record.title,
        status=record.status,
        source_kind=record.source_kind,
        source_id=record.source_id,
        privacy_level=record.privacy_level,
        due_at=_aware_or_none(record.due_at),
        expires_at=_aware_or_none(record.expires_at),
        pre_due_reminded_at=_aware_or_none(record.pre_due_reminded_at),
        due_reminded_at=_aware_or_none(record.due_reminded_at),
        reminder_defer_until=_aware_or_none(record.reminder_defer_until),
        ignored_count=record.ignored_count,
    )
