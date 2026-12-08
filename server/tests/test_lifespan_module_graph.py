"""A-02 生命周期分离：组合根启停责任模块化后的图序与失败回滚语义。

钉住四类语义（迁移自 wiring/lifespan.py 手工序列）：
- 模块图拓扑序：config 引导在客户端启动后、memory 在 config 后、
  内置资产在 memory 后、会话恢复在资产后、回填挂 memory；
- config 引导失败回滚：已启动的数据库/技能/pnkx 客户端按逆序释放；
- 内置资产装载失败中止启动（critical 语义保持）；
- memory-reembed 惰性依赖在启动门控产生服务后仍被注册并可停机
  （原实现构造期读取必为 None，模块永不注册，回填任务 stop 永不调用）。

技能目录种子刻意不在模块图内（create→set_enabled 两步写不能与并行启动项
竞争共享连接），钉住其失败中止启动与动作目录同步失败仅告警两条语义。
"""

from __future__ import annotations

from typing import cast

import pytest
from fastapi import FastAPI

from app.wiring.lifespan import LifespanDeps, _core_modules, build_lifespan


async def test_module_graph_pins_startup_order() -> None:
    registry = _core_modules(LifespanDeps())
    order = {name: index for index, name in enumerate(registry.order)}
    for earlier, later in [
        ("skills", "config-bootstrap"),
        ("pnkx-client", "config-bootstrap"),
        ("config-bootstrap", "memory"),
        ("memory", "builtin-assets"),
        ("memory", "memory-reembed"),
        ("builtin-assets", "conversation"),
    ]:
        assert order[earlier] < order[later], (earlier, later)
    assert "skill-catalog" not in order


async def test_config_failure_rolls_back_clients_and_database() -> None:
    calls: list[str] = []

    class Config:
        async def load(self) -> None:
            raise RuntimeError("startup")

    class SkillClient:
        async def close(self) -> None:
            calls.append("client")

    class PnkxClient:
        async def close(self) -> None:
            calls.append("pnkx")

    class OwnedDatabase:
        async def close(self) -> None:
            calls.append("database")

    from app.config import ConfigStore
    from app.db import Database
    from app.pnkx import PnkxLifeClient
    from app.skills.connections import SkillHttpClient

    app = FastAPI()
    deps = LifespanDeps(
        runtime_config=cast(ConfigStore, Config()),
        skill_http_client=cast(SkillHttpClient, SkillClient()),
        pnkx_life_client=cast(PnkxLifeClient, PnkxClient()),
        runtime_database=cast(Database, OwnedDatabase()),
        owns_database=True,
    )
    with pytest.raises(RuntimeError):
        async with build_lifespan(deps)(app):
            pass
    assert calls == ["database", "pnkx", "client"]
    states = app.state.module_registry.states
    assert states["config-bootstrap"] == "degraded"
    assert not {"ready", "blocked"} & set(states.values())


async def test_builtin_assets_failure_aborts_startup_and_rolls_back() -> None:
    calls: list[str] = []

    class Assets:
        async def load_builtin_packs(self) -> None:
            raise RuntimeError("assets")

    class SkillClient:
        async def close(self) -> None:
            calls.append("client")

    from app.avatar import AvatarStore
    from app.skills.connections import SkillHttpClient

    app = FastAPI()
    deps = LifespanDeps(
        avatar_store=cast(AvatarStore, Assets()),
        skill_http_client=cast(SkillHttpClient, SkillClient()),
    )
    with pytest.raises(RuntimeError):
        async with build_lifespan(deps)(app):
            pass
    assert calls == ["client"]
    states = app.state.module_registry.states
    assert states["builtin-assets"] == "degraded"
    assert not {"ready", "blocked"} & set(states.values())


async def test_memory_reembed_lifecycle_is_wired_lazily() -> None:
    calls: list[str] = []

    class Backfill:
        async def start(self) -> None:
            calls.append("start")

        async def stop(self) -> None:
            calls.append("stop")

    from app.memory.embedding_backfill import EmbeddingBackfillService

    # 生产流：门控在 memory 模块启动时才产生回填服务；注册表构造时必须读不到。
    deps = LifespanDeps()
    registry = _core_modules(deps)
    deps.embedding_backfill = cast(EmbeddingBackfillService, Backfill())
    await registry.start("memory-reembed")
    assert registry.states["memory-reembed"] == "ready"
    await registry.stop_all()
    assert calls == ["start", "stop"]


async def test_skill_catalog_failure_aborts_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class SkillStore:
        async def list(self) -> list[object]:
            return []

    from app.skills.store import SkillStore as SkillStoreType

    async def broken_ensure(store: object) -> None:
        raise RuntimeError("skill catalog")

    monkeypatch.setattr(
        "app.skills.conversation_memory.ensure_conversation_memory_skill", broken_ensure
    )

    app = FastAPI()
    deps = LifespanDeps(skill_store=cast(SkillStoreType, SkillStore()))
    with pytest.raises(RuntimeError):
        async with build_lifespan(deps)(app):
            pass
    # 模块图本身全部就绪；种子失败发生在 start_all 收敛之后，仍中止启动。
    states = app.state.module_registry.states
    assert not {"degraded", "blocked"} & set(states.values())


async def test_skill_action_sync_failure_does_not_block_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class SkillStore:
        async def get_by_name(self, name: str) -> object:
            return object()

        async def list(self) -> list[object]:
            return []

    class Registry:
        pass

    from app.cognition import ActionRegistry
    from app.skills.store import SkillStore as SkillStoreType

    def broken_sync(registry: object, skills: list[object]) -> None:
        raise RuntimeError("sync")

    monkeypatch.setattr("app.wiring.lifespan.sync_skill_actions", broken_sync)

    app = FastAPI()
    deps = LifespanDeps(
        skill_store=cast(SkillStoreType, SkillStore()),
        action_registry=cast(ActionRegistry, Registry()),
    )
    async with build_lifespan(deps)(app):
        assert app.state.module_registry.states["conversation"] == "ready"
