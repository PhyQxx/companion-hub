"""tasks 领域对外端口协议：跨域消费方依赖此协议，而非具体存储实现。

取消路径端口由 TaskStore 结构化实现，组合根注入实例、task_cancellation_port 工厂兜底；
消费方不得直接构造具体存储类（A-01 阶段二口径，见 docs/00-产品与架构.md §157、
docs/TASKS.md 下一批计划第 2 项）。**登记例外**：端口签名携带调用方 AsyncSession，
因日历取消必须与日历事件变更同事务原子提交，事务归属不可拆分——按 TASKS 口径
登记原因并调整本批范围（端口不暴露 Session 原则在此两条方法上让位原子性）。

**门禁定位**：本文件不进 PURE_COGNITIVE_FLOW 清单——组合工厂兜底需懒导入
具体存储实现（app.tasks.store），属组合点而非纯协议模块；协议签名本身仍仅
UUID/str/datetime/dict 与 TaskMirrorView DTO，不暴露 ORM Record/Session。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import Database


class TaskCancellationPort(Protocol):
    """在调用方事务内按 source_ref 取消归属任务（含 calendar: 依赖的通勤任务展开）。"""

    async def cancel_tasks_by_source_refs_in_session(
        self,
        session: AsyncSession,
        user_id: UUID,
        source_refs: Sequence[str],
        *,
        now: datetime,
        include_dependents: bool = True,
    ) -> int: ...

    async def cancel_tasks_by_source_ref_in_session(
        self,
        session: AsyncSession,
        user_id: UUID,
        source_ref: str,
        *,
        now: datetime,
        include_dependents: bool = True,
    ) -> int: ...


def task_cancellation_port(database: Database) -> TaskCancellationPort:
    """组合点：当前唯一实现为 TaskStore；延迟导入避免端口文件顶层携带存储依赖。"""
    from app.tasks.store import TaskStore

    return TaskStore(database)


@dataclass(frozen=True, slots=True)
class TaskMirrorView:
    """pnkx 镜像行的只读投影（跨域 DTO，不携带 ORM 行）。"""

    id: UUID
    source_ref: str
    status: str
    title: str
    priority: int | None
    group_label: str | None
    next_fire_at: datetime | None
    pending_priority: int | None
    external_updated_at: datetime | None
    completed_at: datetime | None


class TaskItemMirrorPort(Protocol):
    """pnkx 镜像行的本域读写契约（todo 同步引擎消费）。

    镜像行约束（kind=task、trigger_type=time、next_fire_at 恒为 NULL、
    privacy_level=L1、source=pnkx）由实现方落地，消费方只传内容字段。
    """

    async def list_pnkx_mirrors(self, user_id: UUID) -> dict[str, TaskMirrorView]: ...
    async def list_manual_tasks(self, user_id: UUID) -> list[TaskMirrorView]: ...
    async def create_mirror(
        self,
        user_id: UUID,
        *,
        source_ref: str,
        title: str,
        status: str,
        priority: int | None,
        group_label: str | None,
        external_updated_at: datetime | None,
        completed_at: datetime | None,
        now: datetime,
    ) -> None: ...
    async def update_mirror(
        self,
        task_id: UUID,
        *,
        title: str,
        status: str,
        priority: int | None,
        group_label: str | None,
        external_updated_at: datetime | None,
        completed_at: datetime | None,
        now: datetime,
    ) -> None: ...
    async def cancel_mirror(self, task_id: UUID, *, now: datetime) -> None: ...
    async def clear_defer(self, task_id: UUID, *, now: datetime) -> None: ...
    async def clear_pending_priority(self, task_id: UUID, *, now: datetime) -> None: ...
    async def backfill_source_ref(
        self,
        task_id: UUID,
        *,
        source_ref: str,
        external_updated_at: datetime | None,
        now: datetime,
    ) -> None: ...


def task_item_mirror_port(database: Database) -> TaskItemMirrorPort:
    """组合点：当前唯一实现为 TaskItemMirrorStore；延迟导入避免端口文件顶层携带存储依赖。"""
    from app.tasks.store import TaskItemMirrorStore

    return TaskItemMirrorStore(database)
