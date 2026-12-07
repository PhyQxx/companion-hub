"""CAL-01 外部日历镜像引擎：CalDAV / Google 共用的 upsert 与删除联动。

镜像语义（与 TODO-01 pnkx 镜像同构，只读不回写）：
- 按 source_ref upsert，etag 未变跳过；
- 远端取消/删除/窗口滑出 → 本地镜像取消；
- 镜像不创建本地提醒任务（外部日历自带通知）；
- 本地（source 不是外部源）事件永不触碰。
"""

from __future__ import annotations

import logging
from contextlib import nullcontext
from copy import deepcopy
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import AppUserRecord, CalendarEventRecord, Database
from app.harness.time import utc
from app.ids import uuid7
from app.tasks.ports import TaskCancellationPort, task_cancellation_port

from .sync_sources import CalendarSyncSource

logger = logging.getLogger("app.calendar.mirror")


class MirrorOccurrence:
    """一次具体出现的外部事件投影（周期事件已按次展开）。"""

    __slots__ = (
        "all_day",
        "calendar_id",
        "cancelled",
        "description",
        "ends_at",
        "etag",
        "location",
        "ref",
        "starts_at",
        "summary",
    )

    def __init__(
        self,
        *,
        ref: str,
        summary: str,
        starts_at: datetime,
        ends_at: datetime,
        all_day: bool = False,
        location: str | None = None,
        description: str | None = None,
        cancelled: bool = False,
        etag: str = "",
        calendar_id: str | None = None,
    ) -> None:
        self.ref = ref
        self.summary = summary
        self.starts_at = starts_at
        self.ends_at = ends_at
        self.all_day = all_day
        self.location = location
        self.description = description
        self.cancelled = cancelled
        self.etag = etag
        self.calendar_id = calendar_id


def merge_calendar_occurrences(
    target: dict[str, MirrorOccurrence],
    fetched: list[MirrorOccurrence],
    *,
    calendar_id: str,
    ambiguous_refs: set[str],
) -> bool:
    """Ambiguous legacy references preserve their current mirror until resolved."""
    ambiguous = False
    for occurrence in fetched:
        occurrence.calendar_id = calendar_id
        if occurrence.ref in ambiguous_refs:
            continue
        existing = target.get(occurrence.ref)
        if existing is not None and existing.calendar_id != calendar_id:
            ambiguous_refs.add(occurrence.ref)
            target.pop(occurrence.ref)
            ambiguous = True
            continue
        target[occurrence.ref] = occurrence
    return ambiguous


class CalendarMirrorStats:
    __slots__ = ("mirrors_cancelled", "mirrors_created", "mirrors_updated")

    def __init__(self) -> None:
        self.mirrors_created = 0
        self.mirrors_updated = 0
        self.mirrors_cancelled = 0

    def merge_into(self, target: Any) -> None:
        """把本计数并入同步服务的 SyncStats（字段名一致）。"""
        target.mirrors_created += self.mirrors_created
        target.mirrors_updated += self.mirrors_updated
        target.mirrors_cancelled += self.mirrors_cancelled


class CalendarMirrorService:
    def __init__(
        self,
        database: Database,
        *,
        source: str,
        task_cancel: TaskCancellationPort | None = None,
    ) -> None:
        self._database = database
        self._source = source
        self._task_cancel = (
            task_cancel if task_cancel is not None else task_cancellation_port(database)
        )

    async def _local_rows(
        self, session: AsyncSession, user_id: UUID, *, lock: bool = False
    ) -> list[CalendarEventRecord]:
        records: list[CalendarEventRecord] = []
        cursor: UUID | None = None
        while True:
            query = select(CalendarEventRecord).where(
                CalendarEventRecord.user_id == user_id,
                CalendarEventRecord.source == self._source,
                CalendarEventRecord.source_ref.is_not(None),
            )
            if cursor is not None:
                query = query.where(CalendarEventRecord.id > cursor)
            query = query.order_by(CalendarEventRecord.id).limit(500)
            if lock:
                query = query.with_for_update().execution_options(populate_existing=True)
            page = list(await session.scalars(query))
            records.extend(page)
            if len(page) < 500:
                return records
            cursor = page[-1].id

    async def local_mirrors(self, user_id: UUID) -> dict[str, CalendarEventRecord]:
        async with self._database.sessions() as session:
            records = await self._local_rows(session, user_id)
        return _canonical_records(records)[0]

    async def cancel_local_mirrors(self, user_id: UUID) -> int:
        """来源断开后软取消全部活动镜像（与权威扫描"远端消失"同口径）。

        断开后无 token 同步必失败，镜像行不会再有权威扫描来取消；
        同步联动取消出发提醒任务（commute 依赖随 calendar: ref 一并处理）。
        """
        moment = datetime.now(UTC)
        cancelled_refs: list[str] = []
        async with self._database.sessions.begin() as session:
            for local in await self._local_rows(session, user_id, lock=True):
                if local.status != "active":
                    continue
                local.status = "cancelled"
                local.updated_at = moment
                cancelled_refs.append(f"calendar:{local.id}")
            if cancelled_refs:
                await self._task_cancel.cancel_tasks_by_source_refs_in_session(
                    session,
                    user_id,
                    cancelled_refs,
                    now=moment,
                )
        return len(cancelled_refs)

    def _cancel_local(
        self,
        local: CalendarEventRecord,
        counter: CalendarMirrorStats,
        moment: datetime,
    ) -> str:
        if local.status == "active":
            local.status = "cancelled"
            local.updated_at = moment
            counter.mirrors_cancelled += 1
        return f"calendar:{local.id}"

    async def apply(
        self,
        user_id: UUID,
        calendar_id: str,
        occurrences_by_ref: dict[str, MirrorOccurrence],
        *,
        stats: Any,
        now: datetime | None = None,
        authoritative: bool = True,
        source: CalendarSyncSource | None = None,
    ) -> None:
        async with self._database.sessions() as session:
            with source.commit_fence(session) if source is not None else nullcontext():
                async with session.begin():
                    counter = await self.apply_in_session(
                        session,
                        user_id,
                        calendar_id,
                        occurrences_by_ref,
                        now=now,
                        authoritative=authoritative,
                        source=source,
                    )
        counter.merge_into(stats)

    async def apply_in_session(
        self,
        session: AsyncSession,
        user_id: UUID,
        calendar_id: str,
        occurrences_by_ref: dict[str, MirrorOccurrence],
        *,
        now: datetime | None = None,
        authoritative: bool = True,
        source: CalendarSyncSource | None = None,
    ) -> CalendarMirrorStats:
        """Stage mirrors and reminder cleanup inside the caller's fenced transaction."""
        occurrences_by_ref = deepcopy(occurrences_by_ref)
        if any(
            ref != occurrence.ref or not ref or len(ref) > 160
            for ref, occurrence in occurrences_by_ref.items()
        ):
            raise ValueError("calendar_mirror_reference_invalid")
        calendar_id = calendar_id[:64]
        moment = now or datetime.now(UTC)
        counter = CalendarMirrorStats()
        owner = await session.scalar(
            update(AppUserRecord)
            .where(AppUserRecord.id == user_id, AppUserRecord.status == "active")
            .values(status=AppUserRecord.status)
            .returning(AppUserRecord.id)
        )
        if owner is None:
            raise PermissionError("calendar_mirror_owner_inactive")
        if source is not None:
            await source.validate(session, lock=True)
        records = await self._local_rows(session, user_id, lock=True)
        local_by_ref, duplicates = _canonical_records(records)
        cleanup_refs: set[str] = set()
        for duplicate in duplicates:
            cleanup_refs.add(self._cancel_local(duplicate, counter, moment))
        for ref, occurrence in sorted(occurrences_by_ref.items()):
            occurrence_calendar = (occurrence.calendar_id or calendar_id)[:64]
            local = local_by_ref.get(ref)
            if occurrence.cancelled:
                if local is not None:
                    cleanup_refs.add(self._cancel_local(local, counter, moment))
                continue
            if local is None:
                session.add(
                    _mirror_record(user_id, self._source, occurrence_calendar, occurrence, moment)
                )
                counter.mirrors_created += 1
                continue
            if _same_occurrence(local, occurrence, occurrence_calendar):
                continue
            local.title = occurrence.summary
            local.starts_at = occurrence.starts_at
            local.ends_at = occurrence.ends_at
            local.all_day = occurrence.all_day
            local.location = occurrence.location
            local.notes = occurrence.description
            local.status = "active"
            local.calendar_id = occurrence_calendar
            local.external_etag = occurrence.etag[:128] or None
            local.updated_at = moment
            cleanup_refs.add(f"calendar:{local.id}")
            counter.mirrors_updated += 1
        for ref, local in local_by_ref.items():
            if authoritative and ref not in occurrences_by_ref:
                cleanup_refs.add(self._cancel_local(local, counter, moment))
        if cleanup_refs:
            await self._task_cancel.cancel_tasks_by_source_refs_in_session(
                session, user_id, sorted(cleanup_refs), now=moment
            )
        await session.flush()
        if source is not None:
            await source.validate(session, lock=True)
        return counter


def _canonical_records(
    records: list[CalendarEventRecord],
) -> tuple[dict[str, CalendarEventRecord], list[CalendarEventRecord]]:
    canonical: dict[str, CalendarEventRecord] = {}
    duplicates: list[CalendarEventRecord] = []
    for record in records:
        if record.source_ref is None:
            continue
        existing = canonical.get(record.source_ref)
        if existing is None:
            canonical[record.source_ref] = record
        elif (utc(record.updated_at), record.id) > (utc(existing.updated_at), existing.id):
            duplicates.append(existing)
            canonical[record.source_ref] = record
        else:
            duplicates.append(record)
    return canonical, sorted(duplicates, key=lambda record: record.id)


def _same_occurrence(
    local: CalendarEventRecord, occurrence: MirrorOccurrence, calendar_id: str
) -> bool:
    return (
        local.status == "active"
        and local.calendar_id == calendar_id
        and local.title == occurrence.summary
        and utc(local.starts_at) == utc(occurrence.starts_at)
        and utc(local.ends_at) == utc(occurrence.ends_at)
        and local.all_day == occurrence.all_day
        and local.location == occurrence.location
        and local.notes == occurrence.description
        and local.external_etag == (occurrence.etag[:128] or None)
    )


def _mirror_record(
    user_id: UUID,
    source: str,
    calendar_id: str,
    occurrence: MirrorOccurrence,
    now: datetime,
) -> CalendarEventRecord:
    return CalendarEventRecord(
        id=uuid7(),
        user_id=user_id,
        calendar_id=calendar_id[:64],
        title=occurrence.summary,
        notes=occurrence.description,
        starts_at=occurrence.starts_at,
        ends_at=occurrence.ends_at,
        all_day=occurrence.all_day,
        location=occurrence.location,
        participants=[],
        status="cancelled" if occurrence.cancelled else "active",
        source=source,
        source_ref=occurrence.ref[:160],
        external_etag=(occurrence.etag[:128] if occurrence.etag else None),
        created_at=now,
        updated_at=now,
    )


__all__ = ["CalendarMirrorService", "MirrorOccurrence"]
