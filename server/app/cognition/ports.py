"""Application-facing cognition ports; no persistence or provider implementations."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from .models import (
    AttentionResult,
    ClaimedGoalReminder,
    CognitiveDecision,
    SemanticEvent,
    WorldState,
)

COGNITIVE_POLICY_VERSION = "cognitive-v1"


@dataclass(frozen=True, slots=True)
class DeliberationCompletionResult:
    text: str
    provider: str
    model: str


class DeliberationCompletionPort(Protocol):
    async def complete(
        self, event: SemanticEvent, state: WorldState, attention: AttentionResult
    ) -> DeliberationCompletionResult: ...


class DecisionRepository(Protocol):
    async def save_decision(
        self,
        decision: CognitiveDecision,
        *,
        event: SemanticEvent | None = None,
        state: WorldState | None = None,
        proactive_limit: int | None = None,
    ) -> CognitiveDecision | None: ...


class WorldStateSource(Protocol):
    async def build(self, event: SemanticEvent, *, now: datetime | None = None) -> WorldState: ...


class Deliberator(Protocol):
    async def deliberate(
        self, event: SemanticEvent, state: WorldState, attention: AttentionResult
    ) -> CognitiveDecision: ...


class CognitiveCyclePort(Protocol):
    async def evaluate(
        self, event: SemanticEvent, *, proactive_limit: int | None = None
    ) -> CognitiveDecision: ...

    async def suppress(self, event: SemanticEvent, *reason_codes: str) -> CognitiveDecision: ...


class GoalReminderClaimPort(Protocol):
    """目标提醒认领契约（消费方 tasks/goal_scheduler 走此协议）。"""

    async def claim_due_goal_reminders(
        self,
        *,
        now: datetime | None = None,
        limit: int = 1,
    ) -> list[ClaimedGoalReminder]: ...

    async def reminder_claim_visible(self, item: ClaimedGoalReminder) -> bool: ...
