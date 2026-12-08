"""动作面端口：注册表与计划服务的跨域消费契约。

ActionPlanService 依赖持久层，其 DTO 无法迁入纯模型模块，故本文件不进
PURE_COGNITIVE_FLOW 门禁清单；签名仍只暴露 UUID/str/dict 与领域 DTO。
"""

from __future__ import annotations

from typing import Protocol
from uuid import UUID

from pydantic import BaseModel

from .action_plan import ActionInvocation, ActionPlanView
from .action_registry import ActionDefinition, CompiledAction


class ActionRegistryPort(Protocol):
    """动作注册表契约（消费方 workflows/skills/mcp/home_scene 走此协议）。"""

    def upsert(self, definition: ActionDefinition, arguments_model: type[BaseModel]) -> None: ...

    def remove(self, action_id: str) -> bool: ...

    def validate(self) -> None: ...

    def definitions(self) -> list[ActionDefinition]: ...

    def skill_write_definitions(self) -> list[ActionDefinition]: ...

    def compile(self, action_id: str, arguments: dict[str, object]) -> CompiledAction: ...


class ActionPlanningPort(Protocol):
    """动作计划契约（消费方 workflows/home_scene 走此协议）。"""

    async def create_plan(
        self,
        *,
        user_id: UUID,
        invocations: list[ActionInvocation],
        title: str | None = None,
        ttl_seconds: int = 300,
        idempotency_key: str | None = None,
        plan_kind: str = "standard",
        source_plan_id: UUID | None = None,
        compensates_step_ids: list[UUID] | None = None,
        source_turn_id: UUID | None = None,
    ) -> ActionPlanView: ...

    async def list_plans(
        self,
        *,
        user_id: UUID,
        active_only: bool = False,
        before_id: UUID | None = None,
        limit: int = 100,
    ) -> list[ActionPlanView]: ...

    async def cancel_plan(
        self,
        *,
        user_id: UUID,
        plan_id: UUID,
        reason: str = "user_cancelled",
    ) -> ActionPlanView: ...
