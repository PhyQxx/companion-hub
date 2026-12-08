"""Detached timeline queries used by history and activity policies."""

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol
from uuid import UUID

from app.schemas.common import PrivacyLevel

from .models import (
    BrowserActivityRecallResult,
    HistoryRecallResult,
    ScreenActivityRecallResult,
    TimelineActor,
    TimelineEvent,
    TimelineEvidence,
    TimelineSearchResult,
    TimelineSourceType,
)


class TimelineSearchRepository(Protocol):
    async def search(
        self,
        *,
        user_id: UUID,
        query: str = "",
        start_at: datetime | None = None,
        end_at: datetime | None = None,
        actors: Sequence[TimelineActor] | None = None,
        source_types: Sequence[TimelineSourceType] | None = None,
        event_types: Sequence[str] | None = None,
        conversation_id: UUID | None = None,
        privacy_levels: Sequence[PrivacyLevel] = (PrivacyLevel.L0, PrivacyLevel.L1),
        limit: int = 20,
        offset: int = 0,
        candidate_limit: int = 300,
    ) -> TimelineSearchResult: ...


class TimelineRecallRepository(TimelineSearchRepository, Protocol):
    async def expand_sources(
        self,
        events: Sequence[TimelineEvent],
        *,
        user_id: UUID,
        privacy_level: PrivacyLevel,
        limit: int = 8,
    ) -> tuple[TimelineEvidence, ...]: ...


class TimelineStorePort(TimelineRecallRepository, Protocol):
    """会话侧时间线存储门面契约（消费方 chat 走此协议）。"""

    async def purge_conversation(self, conversation_id: UUID) -> int: ...

    async def index_completed_turn(
        self,
        *,
        user_id: UUID,
        conversation_id: UUID,
        user_message_id: UUID,
        user_text: str,
        user_occurred_at: datetime,
        assistant_message_id: UUID,
        assistant_text: str,
        assistant_occurred_at: datetime,
        privacy_level: PrivacyLevel,
        enforce_sources: bool = False,
    ) -> tuple[TimelineEvent, ...]: ...


class HistoryRecallPort(Protocol):
    """历史召回门面契约（消费方 chat 走此协议）。"""

    async def recall(
        self,
        query: str,
        *,
        user_id: UUID,
        privacy_level: PrivacyLevel,
        now: datetime | None = None,
        timezone_name: str | None = None,
    ) -> HistoryRecallResult: ...


class ScreenActivityRecallPort(Protocol):
    """屏幕活动召回门面契约（消费方 chat 走此协议）。"""

    async def recall(
        self,
        query: str,
        *,
        user_id: UUID,
        privacy_level: PrivacyLevel,
        now: datetime,
        timezone_name: str,
    ) -> ScreenActivityRecallResult | None: ...


class BrowserActivityRecallPort(Protocol):
    """浏览活动召回门面契约（消费方 chat 走此协议）。"""

    async def recall(
        self,
        query: str,
        *,
        user_id: UUID,
        privacy_level: PrivacyLevel,
        now: datetime,
        timezone_name: str,
    ) -> BrowserActivityRecallResult | None: ...
