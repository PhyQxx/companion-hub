"""tasks 领域对外端口协议：跨域消费方依赖此协议，而非具体存储实现。

取消路径端口由 TaskStore 结构化实现，组合根注入实例、task_cancellation_port 工厂兜底；
消费方不得直接构造具体存储类（A-01 阶段二口径，见 docs/00-产品与架构.md §157、
docs/TASKS.md 下一批计划第 2 项）。**登记例外**：端口签名携带调用方 AsyncSession，
因日历取消必须与日历事件变更同事务原子提交，事务归属不可拆分——按 TASKS 口径
登记原因并调整本批范围（端口不暴露 Session 原则在此两条方法上让位原子性）。
"""

from __future__ import annotations

from collections.abc import Sequence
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
