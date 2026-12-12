from __future__ import annotations

import asyncio
import hashlib
import hmac
import importlib.metadata
import importlib.util
import json
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from datetime import datetime
from time import perf_counter
from typing import Annotated, Literal
from urllib.error import HTTPError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, urlopen
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi import Request as FastAPIRequest
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import AnyHttpUrl, Field

from app.auth.service import AuthService, ChatPrincipal
from app.config import DatabaseConfigStore, DatabaseConfigVersion, HubConfig
from app.config.models import HomeAssistantConfig, MailConfig, VoiceAsrConfig, VoiceCostConfig
from app.config.store import ConfigSnapshot, hash_config
from app.db import Database
from app.harness.budget import BudgetDenied
from app.harness.joined_read import join_on_cancel
from app.home_assistant import HomeAssistantClient, HomeAssistantError
from app.home_assistant.inventory_ports import HomeAssistantInventory, HomeAssistantInventoryClient
from app.llm import EnvSecretProvider, LiteLLMProvider, ModelEndpoint
from app.llm.provider import SecretNotFound
from app.mail.client import probe_mail_connection
from app.observability import apply_observability
from app.runs.admin_amap import probe_admin_amap
from app.runs.admin_home_assistant import read_admin_inventory
from app.runs.admin_model import admin_model_probe
from app.runs.admin_operation import admin_tool_request, owned_admin_sdk_request
from app.schemas.common import StrictModel
from app.tools import AmapProvider, ToolLedger
from app.tools.amap_probe_ports import AmapProbeClient, AmapProbeFailed

_BEARER = HTTPBearer(auto_error=False)
AdminCredentials = Annotated[HTTPAuthorizationCredentials | None, Depends(_BEARER)]

logger = logging.getLogger(__name__)
# 掩码必须能通过所有被脱敏字段的长度校验（vapid 私钥 min_length=32）
_SECRET_MASK = "__ARIA_SECRET_CONFIGURED__DO_NOT_EDIT__"

_runtime_admin_token: str | None = None


def set_runtime_admin_token(token: str | None) -> None:
    """设置运行时的 admin token，覆盖构造时传入的固定值。

    用于后台管理界面中修改 admin token 后即时生效，无需重启服务。
    """
    global _runtime_admin_token
    _runtime_admin_token = token


def runtime_admin_token(fallback: str | None = None) -> str | None:
    return _runtime_admin_token if _runtime_admin_token is not None else fallback


@dataclass(frozen=True, slots=True)
class AdminAccess:
    """Admin 请求访问上下文。

    principal 为 None 表示 admin token 机器访问（user_id 语义由路由原样保留：
    显式指定或维持既有缺省）；非 None 表示聊天/SSO 会话访问，个人数据路由
    必须把查询 scope 到 principal 归属的用户。
    """

    principal: ChatPrincipal | None

    def scoped_user_id(self, user_id: UUID | None) -> UUID | None:
        """会话访问强制 scope 到本人（业主会话可显式指定他人做运维检视）；
        admin token 机器访问保留显式 user_id，None 交给路由原有缺省逻辑。"""
        if self.principal is None:
            return user_id
        if user_id is not None and self.principal.role == "owner":
            return user_id
        return self.principal.user_id


def admin_access(request: FastAPIRequest) -> AdminAccess:
    """读取 AdminTokenGuard 存入请求状态的访问上下文。

    本文件的守卫都经 router 级 dependencies 先行运行，路由体内以此读取
    访问方式（admin token 机器 / 会话 principal），避免在闭包参数注解里
    引用工厂局部变量（postponed annotations 下不可解析）。
    """
    access = getattr(request.state, "admin_access", None)
    if not isinstance(access, AdminAccess):
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="admin access context missing; guard dependency must run first",
        )
    return access


class AdminTokenGuard:
    """Admin API 鉴权：admin token（机器）或聊天/SSO 会话（人）二选一。

    min_role="owner"（默认）为全局配置/系统运维路由，仅业主会话可用；
    min_role="member" 为个人数据路由，任意活跃用户会话可用，但返回的
    AdminAccess 携带 principal，路由必须据此 scope 数据归属。
    """

    def __init__(self, token: str | None, *, min_role: str = "owner") -> None:
        self._token = token
        self._min_role = min_role
        # 首次请求时从 app.state 记住 auth_service，供长操作中途 revalidate
        # 复核会话凭据（单进程组合根，服务实例全局唯一）。
        self._auth_service: AuthService | None = None

    async def __call__(
        self, credentials: AdminCredentials, request: FastAPIRequest
    ) -> AdminAccess:
        access = await self._resolve(credentials, request)
        # 存入请求状态：路由经 admin_access(request) 读取并 scope 数据归属
        request.state.admin_access = access
        return access

    async def _resolve(
        self, credentials: AdminCredentials, request: FastAPIRequest
    ) -> AdminAccess:
        try:
            self.validate(credentials)
            return AdminAccess(principal=None)
        except HTTPException as exc:
            auth_service = getattr(request.app.state, "auth_service", None)
            if auth_service is None or credentials is None:
                raise
            self._auth_service = auth_service
            try:
                principal = await auth_service.authenticate(credentials.credentials)
            except Exception as session_error:
                raise exc from session_error
            if self._min_role == "owner" and principal.role != "owner":
                raise HTTPException(
                    status.HTTP_403_FORBIDDEN, detail="owner role required"
                ) from None
            return AdminAccess(principal=principal)

    async def revalidate(self, credentials: AdminCredentials) -> None:
        """长操作中途的管理凭据复核（source_guard）：admin token 直接校验；
        会话凭据按首次请求记住的 auth_service 复核，仍有效即通过。"""
        try:
            self.validate(credentials)
            return
        except HTTPException as exc:
            if credentials is None or self._auth_service is None:
                raise
            try:
                await self._auth_service.authenticate(credentials.credentials)
            except Exception as session_error:
                raise exc from session_error

    def validate(self, credentials: HTTPAuthorizationCredentials | None) -> None:
        token = runtime_admin_token(self._token)
        if not token:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="admin API is disabled until ARIA_ADMIN_TOKEN is configured",
            )
        if credentials is None or not hmac.compare_digest(credentials.credentials, token):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="invalid admin credential")


class ConfigVersionView(StrictModel):
    version: int
    status: str
    content_hash: str
    created_by: str
    created_at: datetime
    published_at: datetime | None
    rollback_from_version: int | None
    config: HubConfig | None = None


class CurrentConfigView(StrictModel):
    version: int
    content_hash: str
    published_at: datetime
    rollback_from_version: int | None
    config: HubConfig


class ValidationResult(StrictModel):
    valid: bool
    content_hash: str


class ModelConnectionTestRequest(StrictModel):
    endpoint_name: Annotated[str, Field(min_length=1, max_length=160)] | None = None
    endpoint: ModelEndpoint


class ModelProbeItem(StrictModel):
    key: str
    display_name: str
    type: str
    loaded_instances: int


class ModelConnectionTestResult(StrictModel):
    ok: bool
    probe_kind: str
    target_url: str
    model: str
    latency_ms: float
    message: str
    error_type: str | None = None
    model_available: bool | None = None
    model_loaded: bool | None = None
    models: list[ModelProbeItem] = Field(default_factory=list)


class VoiceAsrEnvironmentCheckRequest(StrictModel):
    asr: VoiceAsrConfig


class VoiceAsrEnvironmentCheckResult(StrictModel):
    ok: bool
    provider: str
    model: str
    runs_local: bool
    dependency_available: bool | None = None
    package_version: str | None = None
    model_load_checked: bool = False
    message: str


class AmapConnectionTestStep(StrictModel):
    name: str
    ok: bool
    latency_ms: float
    message: str
    error_type: str | None = None


class AmapConnectionTestRequest(StrictModel):
    admin_probe_cost: VoiceCostConfig | None = None
    base_url: AnyHttpUrl = AnyHttpUrl("https://restapi.amap.com")
    secret_ref: Annotated[str, Field(pattern=r"^env:[A-Z][A-Z0-9_]{2,127}$")] | None = None
    secret_value: Annotated[str, Field(max_length=1024)] | None = None
    timeout_ms: Annotated[int, Field(ge=500, le=30_000)] = 3_500
    max_retries: Annotated[int, Field(ge=0, le=2)] = 1
    max_concurrency: Annotated[int, Field(ge=1, le=16)] = 2
    requests_per_minute: Annotated[int, Field(ge=1, le=10_000)] = 30


class AmapConnectionTestResult(StrictModel):
    ok: bool
    steps: list[AmapConnectionTestStep]
    latency_ms: float
    message: str


class AmapMetricsResult(StrictModel):
    total_calls: int
    success_rate: float | None
    p50_latency_ms: float | None
    p90_latency_ms: float | None
    cache_hit_rate: float | None
    failures: dict[str, int]


class AmapLedgerEntryView(StrictModel):
    tool_name: str
    ok: bool
    provider: str | None
    latency_ms: float
    timestamp: datetime
    reason_code: str | None = None
    cache_hit: bool = False
    location_source: str | None = None
    result_count: int | None = None


class HomeAssistantConnectionTestRequest(StrictModel):
    config: HomeAssistantConfig


class HomeAssistantEntityView(StrictModel):
    entity_id: str
    friendly_name: str
    domain: str
    state: str
    device_class: str | None = None
    unit_of_measurement: str | None = None


class HomeAssistantConnectionTestResult(StrictModel):
    ok: bool
    latency_ms: float
    message: str
    error_type: str | None = None
    entities: list[HomeAssistantEntityView] = Field(default_factory=list)


class HomeAssistantEntityDetailView(StrictModel):
    entity_id: str
    friendly_name: str
    domain: str
    state: str
    device_class: str | None = None
    unit_of_measurement: str | None = None
    area: str | None = None
    device_id: str | None = None
    device_name: str | None = None
    manufacturer: str | None = None
    model: str | None = None


class HomeAssistantEntitiesResult(StrictModel):
    ok: bool
    latency_ms: float
    message: str
    error_type: str | None = None
    entities: list[HomeAssistantEntityDetailView] = Field(default_factory=list)


class HomeAssistantProactiveTestResult(StrictModel):
    ok: bool
    message: str


class MailConnectionTestStep(StrictModel):
    name: str
    ok: bool
    latency_ms: float
    message: str
    error_type: str | None = None


class MailConnectionTestRequest(StrictModel):
    config: MailConfig


class MailConnectionTestResult(StrictModel):
    ok: bool
    steps: list[MailConnectionTestStep]
    latency_ms: float
    message: str


_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+)[^\s,;]+"),
    re.compile(
        r"(?i)((?:api[_-]?key|access[_-]?token|token|secret)\s*[:=]\s*)"
        r"['\"]?[^'\"\s,;}]+"
    ),
    re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b"),
)


def _safe_probe_detail(error: BaseException) -> str:
    detail = str(error).strip() or type(error).__name__
    for pattern in _SECRET_PATTERNS:
        detail = pattern.sub(
            lambda match: f"{match.group(1) if match.lastindex else ''}<redacted>",
            detail,
        )
    return detail[:800]


def _origin_url(value: str) -> str:
    parsed = urlsplit(value)
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"{host}:{parsed.port}" if parsed.port is not None else host
    return urlunsplit((parsed.scheme, netloc, "", "", "")).rstrip("/")


def _lm_studio_models_url(base_url: str) -> str:
    return f"{_origin_url(base_url)}/api/v1/models"


def _fetch_json(
    url: str,
    *,
    headers: dict[str, str],
    timeout_seconds: float,
) -> object:
    request = Request(url, headers=headers, method="GET")
    with urlopen(request, timeout=timeout_seconds) as response:
        raw = response.read(2_000_000)
    return json.loads(raw.decode("utf-8"))


def _model_probe_items(payload: object) -> list[ModelProbeItem]:
    if not isinstance(payload, dict):
        raise ValueError("model list response must be a JSON object")
    rows = payload.get("models")
    if not isinstance(rows, list):
        raise ValueError("model list response is missing models[]")
    results: list[ModelProbeItem] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        key = row.get("key")
        if not isinstance(key, str) or not key:
            continue
        display_name = row.get("display_name")
        model_type = row.get("type")
        loaded_instances = row.get("loaded_instances")
        results.append(
            ModelProbeItem(
                key=key,
                display_name=display_name if isinstance(display_name, str) else key,
                type=model_type if isinstance(model_type, str) else "unknown",
                loaded_instances=len(loaded_instances) if isinstance(loaded_instances, list) else 0,
            )
        )
    return results


def _model_match(items: list[ModelProbeItem], configured_model: str) -> ModelProbeItem | None:
    expected = configured_model.strip().casefold()
    if not expected:
        return None
    for item in items:
        if expected in {item.key.casefold(), item.display_name.casefold()}:
            return item
    return None


def _authorization_headers(endpoint: ModelEndpoint) -> dict[str, str]:
    value = endpoint.secret_value
    if value is None and endpoint.secret_ref is not None:
        value = EnvSecretProvider().resolve(endpoint.secret_ref)
    return {"Authorization": f"Bearer {value}"} if value else {}


def _version_view(
    version: DatabaseConfigVersion,
    *,
    include_config: bool = False,
) -> ConfigVersionView:
    return ConfigVersionView(
        version=version.version,
        status=version.status,
        content_hash=version.content_hash,
        created_by=version.created_by,
        created_at=version.created_at,
        published_at=version.published_at,
        rollback_from_version=version.rollback_from_version,
        config=_redact_config(version.config) if include_config else None,
    )


def _current_view(snapshot: ConfigSnapshot) -> CurrentConfigView:
    return CurrentConfigView(
        version=snapshot.version,
        content_hash=snapshot.content_hash,
        published_at=snapshot.published_at,
        rollback_from_version=snapshot.rollback_from,
        config=_redact_config(snapshot.config),
    )


def _redact_config(config: HubConfig) -> HubConfig:
    data = config.model_dump(mode="python")
    xiaoai = data["integrations"]["xiaoai"]
    if xiaoai.get("xiaomi_password_secret_value"):
        xiaoai["xiaomi_password_secret_value"] = _SECRET_MASK
    if xiaoai.get("xiaomi_pass_token_secret_value"):
        xiaoai["xiaomi_pass_token_secret_value"] = _SECRET_MASK
    if xiaoai.get("gateway_token_secret_value"):
        xiaoai["gateway_token_secret_value"] = _SECRET_MASK
    push = data["integrations"]["push"]
    if push.get("vapid_private_key_secret_value"):
        push["vapid_private_key_secret_value"] = _SECRET_MASK
    pnkx = data["integrations"]["pnkx"]
    if pnkx.get("secret_value"):
        pnkx["secret_value"] = _SECRET_MASK
    mail = data["integrations"]["mail"]
    if mail.get("secret_value"):
        mail["secret_value"] = _SECRET_MASK
    for server in data["mcp"]["servers"]:
        if server.get("secret_value"):
            server["secret_value"] = _SECRET_MASK
    senseaudio = data["voice"]["senseaudio"]
    if senseaudio.get("secret_value"):
        senseaudio["secret_value"] = _SECRET_MASK
    caldav = data["integrations"]["calendar"]["caldav"]
    if caldav.get("secret_value"):
        caldav["secret_value"] = _SECRET_MASK
    google = data["integrations"]["calendar"]["google"]
    if google.get("secret_value"):
        google["secret_value"] = _SECRET_MASK
    embeddings = data["embeddings"]
    if embeddings.get("secret_value"):
        embeddings["secret_value"] = _SECRET_MASK
    return HubConfig.model_validate(data)


def _restore_secret_masks(config: HubConfig, current: HubConfig) -> HubConfig:
    data = config.model_dump(mode="python")
    incoming = data["integrations"]["xiaoai"]
    existing = current.integrations.xiaoai
    if incoming.get("xiaomi_password_secret_value") == _SECRET_MASK:
        incoming["xiaomi_password_secret_value"] = existing.xiaomi_password_secret_value
    if incoming.get("xiaomi_pass_token_secret_value") == _SECRET_MASK:
        incoming["xiaomi_pass_token_secret_value"] = existing.xiaomi_pass_token_secret_value
    if incoming.get("gateway_token_secret_value") == _SECRET_MASK:
        incoming["gateway_token_secret_value"] = existing.gateway_token_secret_value
    incoming_push = data["integrations"]["push"]
    existing_push = current.integrations.push
    if incoming_push.get("vapid_private_key_secret_value") == _SECRET_MASK:
        incoming_push["vapid_private_key_secret_value"] = (
            existing_push.vapid_private_key_secret_value
        )
    incoming_pnkx = data["integrations"]["pnkx"]
    if incoming_pnkx.get("secret_value") == _SECRET_MASK:
        incoming_pnkx["secret_value"] = current.integrations.pnkx.secret_value
    incoming_mail = data["integrations"]["mail"]
    if incoming_mail.get("secret_value") == _SECRET_MASK:
        incoming_mail["secret_value"] = current.integrations.mail.secret_value
    existing_mcp = {server.server_id: server for server in current.mcp.servers}
    for server in data["mcp"]["servers"]:
        if server.get("secret_value") == _SECRET_MASK:
            previous = existing_mcp.get(server.get("server_id"))
            server["secret_value"] = previous.secret_value if previous else None
    if data["voice"]["senseaudio"].get("secret_value") == _SECRET_MASK:
        data["voice"]["senseaudio"]["secret_value"] = current.voice.senseaudio.secret_value
    incoming_caldav = data["integrations"]["calendar"]["caldav"]
    if incoming_caldav.get("secret_value") == _SECRET_MASK:
        incoming_caldav["secret_value"] = current.integrations.calendar.caldav.secret_value
    incoming_google = data["integrations"]["calendar"]["google"]
    if incoming_google.get("secret_value") == _SECRET_MASK:
        incoming_google["secret_value"] = current.integrations.calendar.google.secret_value
    if data["embeddings"].get("secret_value") == _SECRET_MASK:
        data["embeddings"]["secret_value"] = current.embeddings.secret_value
    return HubConfig.model_validate(data)


def create_admin_config_router(
    store: DatabaseConfigStore,
    *,
    admin_token: str | None,
    database: Database | None = None,
    on_publish: Callable[[], Awaitable[None]] | None = None,
    on_proactive_test: Callable[[], Awaitable[bool]] | None = None,
    on_calendar_sync: Callable[[str, Callable[[], None]], Awaitable[dict[str, object]]]
    | None = None,
) -> APIRouter:
    token_guard = AdminTokenGuard(admin_token)
    router = APIRouter(
        prefix="/api/v1/admin/config",
        tags=["admin-config"],
        dependencies=[Depends(token_guard)],
    )

    async def ha_request(
        config: HomeAssistantConfig,
        credentials: AdminCredentials,
        operation: Literal["connection", "inventory"],
    ) -> HomeAssistantInventory:
        if database is None:
            raise HTTPException(409, detail="管理请求需要运行数据库及已初始化的聊天账户")
        live = store.current.config.integrations.home_assistant
        config = config.model_copy(deep=True)
        if config.secret_value == _SECRET_MASK:
            if config.base_url != live.base_url:
                raise HTTPException(409, detail="修改连接地址后，请重新填写令牌再测试")
            config = config.model_copy(update={"secret_value": live.secret_value})

        def resolve(settings: HomeAssistantConfig) -> str | None:
            return settings.secret_value or (
                EnvSecretProvider().resolve(settings.secret_ref) if settings.secret_ref else None
            )

        token = resolve(config)
        if not token:
            raise HomeAssistantError("ha_secret_unavailable")

        def identity(settings: HomeAssistantConfig) -> str:
            try:
                resolved = resolve(settings)
            except SecretNotFound:
                resolved = (
                    None  # A dormant saved reference need not be configured to test new input.
                )
            return hashlib.sha256(
                json.dumps(
                    [settings.model_dump(mode="json"), resolved],
                    sort_keys=True,
                ).encode()
            ).hexdigest()

        live_identity, request_identity = identity(live), identity(config)
        price = config.admin_operation_costs.get(operation)
        origin = urlsplit(str(config.base_url))
        public_identity = hashlib.sha256(
            json.dumps(
                [
                    origin.scheme,
                    origin.hostname,
                    origin.port,
                    operation,
                    price.model_dump(mode="json") if price else None,
                ],
                sort_keys=True,
            ).encode()
        ).hexdigest()

        async def guard() -> None:
            await token_guard.revalidate(credentials)
            try:
                changed = (
                    identity(store.current.config.integrations.home_assistant) != live_identity
                    or identity(config) != request_identity
                )
            except SecretNotFound as error:
                raise BudgetDenied("admin_connection_changed") from error
            if changed:
                raise BudgetDenied("admin_connection_changed")

        def client_factory() -> HomeAssistantInventoryClient:
            return HomeAssistantClient(
                str(config.base_url).rstrip("/"),
                token,
                verify_tls=config.verify_tls,
                connect_timeout_ms=config.connect_timeout_ms,
                request_timeout_ms=config.request_timeout_ms,
            )

        try:
            return await read_admin_inventory(
                database,
                store,
                operation=operation,
                price=price,
                endpoint=f"admin.home_assistant.{operation}:{public_identity}",
                client_factory=client_factory,
                source_guard=guard,
            )
        except BudgetDenied as error:
            explanation = {
                "admin_account_setup_required": "请先完成聊天账户初始化，以归属任务和费用",
                "admin_cost_estimate_unavailable": "金额预算需要完整管理请求费用上限，请先配置报价",
                "admin_connection_changed": "执行期间连接或报价已变更，请重新核对",
            }.get(error.reason_code, "管理请求已停止")
            raise HTTPException(409, detail=f"{explanation}（{error.reason_code}）") from error

    @router.get("/current", response_model=CurrentConfigView)
    async def current() -> CurrentConfigView:
        return _current_view(store.current)

    @router.put("/current", response_model=CurrentConfigView)
    async def update_current(config: HubConfig) -> CurrentConfigView:
        """Validate, persist and immediately activate the supplied configuration.

        The store keeps immutable revisions internally for auditability, but the
        admin UI treats model/routing configuration as a single live document.
        """
        try:
            config = _restore_secret_masks(config, store.current.config)
            draft = await store.create_draft(config, actor="admin")
            snapshot = await store.publish(draft.version, actor="admin")
        except ValueError as error:
            raise HTTPException(status.HTTP_409_CONFLICT, detail=str(error)) from error
        apply_observability(snapshot.config)
        if on_publish is not None:
            await on_publish()
        return _current_view(snapshot)

    @router.get("/versions", response_model=list[ConfigVersionView])
    async def versions() -> list[ConfigVersionView]:
        return [_version_view(version) for version in await store.list_versions()]

    @router.get("/versions/{version}", response_model=ConfigVersionView)
    async def version_detail(version: int) -> ConfigVersionView:
        try:
            result = await store.get_version(version)
        except LookupError as error:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(error)) from error
        return _version_view(result, include_config=True)

    @router.post("/validate", response_model=ValidationResult)
    async def validate(config: HubConfig) -> ValidationResult:
        await store.validate(config)
        return ValidationResult(valid=True, content_hash=hash_config(config))

    @router.post("/models/test", response_model=ModelConnectionTestResult)
    async def test_model_connection(
        body: ModelConnectionTestRequest,
        credentials: AdminCredentials,
    ) -> ModelConnectionTestResult:
        endpoint = body.endpoint.model_copy(deep=True)
        saved = store.current.config.models.get(body.endpoint_name or "")
        if endpoint.secret_value == _SECRET_MASK:
            if saved is None or (saved.base_url, saved.provider) != (
                endpoint.base_url,
                endpoint.provider,
            ):
                raise HTTPException(
                    status_code=409, detail="模型地址或提供方已改变，请重新填写 Key"
                )
            endpoint = endpoint.model_copy(
                update={"secret_value": saved.secret_value, "secret_ref": saved.secret_ref}
            )

        def key() -> str | None:
            if endpoint.secret_value:
                return endpoint.secret_value
            if endpoint.secret_ref:
                return EnvSecretProvider().resolve(endpoint.secret_ref)
            return None

        def identity() -> str:
            try:
                actual_key = key()
            except SecretNotFound:
                actual_key = None
            return hashlib.sha256(
                json.dumps(
                    {
                        "models": {
                            name: value.model_dump(mode="json")
                            for name, value in store.current.config.models.items()
                        },
                        "request": endpoint.model_dump(mode="json"),
                        "key": actual_key,
                    },
                    sort_keys=True,
                ).encode()
            ).hexdigest()

        accepted_identity = identity()

        async def guard() -> None:
            await token_guard.revalidate(credentials)
            if identity() != accepted_identity:
                raise BudgetDenied("admin_model_config_changed")

        started = perf_counter()
        target_url = (
            _lm_studio_models_url(str(endpoint.base_url))
            if endpoint.runs_local
            else str(endpoint.base_url)
        )
        probe_kind = (
            "lm_studio_native_v1"
            if endpoint.runs_local
            else "zhipu_account_probe"
            if endpoint.provider == "zhipu_native"
            else "provider_probe"
        )
        if database is None:
            raise HTTPException(status_code=409, detail="模型自检需要账户运行台账")
        try:
            actual_key = key()
            probe_endpoint = endpoint.model_copy(
                update={"secret_value": actual_key, "secret_ref": None, "max_retries": 0}
            )
            if endpoint.provider == "zhipu_native":
                # The account probe uses text inference, with its own quote.
                probe_endpoint = ModelEndpoint(
                    provider="openai_compatible",
                    model="glm-4.7-flash",
                    thinking_mode="disabled",
                    base_url=endpoint.base_url,
                    secret_value=actual_key,
                    runs_local=False,
                    max_privacy_level=endpoint.max_privacy_level,
                    timeout_ms=endpoint.timeout_ms,
                    max_retries=0,
                    max_context_tokens=204_800,
                )
            price = VoiceCostConfig(
                cost_currency=endpoint.admin_probe_cost_currency,
                request_cost_ceiling=endpoint.admin_probe_request_cost_ceiling,
            )
            address = urlsplit(str(endpoint.base_url))
            fingerprint = hashlib.sha256(
                json.dumps(
                    {
                        "scheme": address.scheme,
                        "host": address.hostname,
                        "port": address.port,
                        "price": price.model_dump(mode="json"),
                    },
                    sort_keys=True,
                ).encode()
            ).hexdigest()

            async def invoke(
                owner: UUID, mark_started: Callable[[], Awaitable[None]]
            ) -> ModelConnectionTestResult:
                nonlocal probe_kind, target_url
                if endpoint.runs_local:

                    async def catalogue() -> object:
                        return await join_on_cancel(
                            asyncio.to_thread(
                                _fetch_json,
                                target_url,
                                headers=_authorization_headers(probe_endpoint),
                                timeout_seconds=max(endpoint.timeout_ms / 1000, 0.1),
                            ),
                            name="admin-model-catalogue",
                        )

                    try:
                        payload = await admin_tool_request(
                            owner=owner,
                            tool_name="admin.models.catalogue",
                            invoke=catalogue,
                            source_guard=guard,
                            before_start=mark_started,
                        )
                    except HTTPError as error:
                        if error.code != 404:
                            raise
                    else:
                        items = _model_probe_items(payload)
                        matched = _model_match(items, endpoint.model)
                        available = matched is not None
                        loaded = matched.loaded_instances > 0 if matched is not None else False
                        return ModelConnectionTestResult(
                            ok=True,
                            probe_kind=probe_kind,
                            target_url=target_url,
                            model=endpoint.model,
                            latency_ms=(perf_counter() - started) * 1000,
                            message="连接成功，配置模型已加载"
                            if loaded
                            else "连接成功，配置模型已存在但尚未加载"
                            if available
                            else "连接成功，但未在本地模型列表中找到配置模型",
                            model_available=available,
                            model_loaded=loaded,
                            models=items,
                        )
                    probe_kind = "provider_probe"
                    target_url = str(endpoint.base_url)
                await admin_model_probe(
                    owner=owner,
                    endpoint=probe_endpoint,
                    provider_factory=lambda: LiteLLMProvider(
                        "admin_connection_test", probe_endpoint, EnvSecretProvider()
                    ),
                    mark_started=mark_started,
                    source_guard=guard,
                )
                return ModelConnectionTestResult(
                    ok=True,
                    probe_kind=probe_kind,
                    target_url=target_url,
                    model=endpoint.model,
                    latency_ms=(perf_counter() - started) * 1000,
                    message="智谱账号连接正常；该能力模型将在实际调用时使用对应接口"
                    if endpoint.provider == "zhipu_native"
                    else "模型连接测试成功",
                )

            return await owned_admin_sdk_request(
                database,
                store,
                entry="admin.models.probe",
                price=price,
                endpoint=f"admin-model:{fingerprint}",
                invoke=invoke,
                source_guard=guard,
                require_quote=True,
            )
        except BudgetDenied as error:
            raise HTTPException(
                status_code=409, detail=f"模型自检未完成：{error.reason_code}"
            ) from error
        except HTTPException:
            raise
        except Exception as error:
            return ModelConnectionTestResult(
                ok=False,
                probe_kind=probe_kind,
                target_url=target_url,
                model=endpoint.model,
                latency_ms=(perf_counter() - started) * 1000,
                message=f"连接自检失败（{type(error).__name__}）",
                error_type=type(error).__name__,
            )

    @router.post("/voice/asr/check", response_model=VoiceAsrEnvironmentCheckResult)
    async def check_voice_asr_environment(
        body: VoiceAsrEnvironmentCheckRequest,
    ) -> VoiceAsrEnvironmentCheckResult:
        """检查 ASR 本地运行前置条件。不下载/加载模型。不发送音频。"""
        asr = body.asr
        if asr.provider != "faster_whisper":
            return VoiceAsrEnvironmentCheckResult(
                ok=True,
                provider=asr.provider,
                model=asr.model,
                runs_local=asr.runs_local,
                message="MiMo 为云端 ASR，本地依赖自检不适用；请使用语音真连验证。",
            )

        available = importlib.util.find_spec("faster_whisper") is not None
        package_version: str | None = None
        if available:
            try:
                package_version = importlib.metadata.version("faster-whisper")
            except importlib.metadata.PackageNotFoundError:
                package_version = None
        return VoiceAsrEnvironmentCheckResult(
            ok=available,
            provider=asr.provider,
            model=asr.model,
            runs_local=asr.runs_local,
            dependency_available=available,
            package_version=package_version,
            model_load_checked=False,
            message=(
                "faster-whisper 已安装，可以继续做模型加载/真实转写验收"
                if available
                else "当前 Hub Python 环境未安装 faster-whisper"
            ),
        )

    @router.post("/tools/amap/test", response_model=AmapConnectionTestResult)
    async def test_amap_connection(
        body: AmapConnectionTestRequest,
        credentials: AdminCredentials,
    ) -> AmapConnectionTestResult:
        """验证高德 Key 是否有效、配额是否正常、核心接口能否返回合法数据。"""
        started = perf_counter()
        steps: list[AmapConnectionTestStep] = []

        live = store.current.config.tools.amap
        if body.secret_value == _SECRET_MASK:
            if str(body.base_url).rstrip("/") != str(live.base_url).rstrip("/"):
                raise HTTPException(409, detail="修改连接地址后，请重新填写 Key 再测试")
            body = body.model_copy(update={"secret_value": live.secret_value})

        def resolve(value: str | None, ref: str | None) -> str | None:
            return value or (EnvSecretProvider().resolve(ref) if ref else None)

        key_started = perf_counter()
        try:
            api_key = resolve(body.secret_value, body.secret_ref)
        except SecretNotFound:
            api_key = None
        if not api_key:
            steps.append(
                AmapConnectionTestStep(
                    name="key_resolve",
                    ok=False,
                    latency_ms=(perf_counter() - key_started) * 1000,
                    message="未配置可用的高德 Key",
                    error_type="key_unavailable",
                )
            )
            return AmapConnectionTestResult(
                ok=False,
                steps=steps,
                latency_ms=(perf_counter() - started) * 1000,
                message="Key 未配置",
            )
        steps.append(
            AmapConnectionTestStep(
                name="key_resolve",
                ok=True,
                latency_ms=(perf_counter() - key_started) * 1000,
                message="Key 已解析",
            )
        )
        if database is None:
            raise HTTPException(409, detail="管理请求需要运行数据库及已初始化的聊天账户")

        def identity(data: dict[str, object], value: str | None, ref: str | None) -> str:
            try:
                resolved = resolve(value, ref)
            except SecretNotFound:
                resolved = None
            return hashlib.sha256(json.dumps([data, resolved], sort_keys=True).encode()).hexdigest()

        def saved_identity() -> str:
            current = store.current.config.tools.amap
            return identity(
                current.model_dump(mode="json"), current.secret_value, current.secret_ref
            )

        saved = saved_identity()
        requested = identity(body.model_dump(mode="json"), body.secret_value, body.secret_ref)

        async def guard() -> None:
            await token_guard.revalidate(credentials)
            if (
                saved_identity() != saved
                or identity(body.model_dump(mode="json"), body.secret_value, body.secret_ref)
                != requested
            ):
                raise BudgetDenied("admin_connection_changed")

        origin = urlsplit(str(body.base_url))
        public = hashlib.sha256(
            json.dumps(
                [
                    origin.scheme,
                    origin.hostname,
                    origin.port,
                    body.admin_probe_cost.model_dump(mode="json")
                    if body.admin_probe_cost
                    else None,
                ],
                sort_keys=True,
            ).encode()
        ).hexdigest()

        def client_factory() -> AmapProbeClient:
            return AmapProvider(
                api_key,
                base_url=str(body.base_url).rstrip("/"),
                timeout_ms=body.timeout_ms,
                max_retries=0,
                max_concurrency=body.max_concurrency,
                requests_per_minute=body.requests_per_minute,
            )

        try:
            result = await probe_admin_amap(
                database,
                store,
                price=body.admin_probe_cost,
                endpoint=f"admin.amap.connection:{public}",
                client_factory=client_factory,
                source_guard=guard,
            )
        except AmapProbeFailed as error:
            result = error.steps
        except BudgetDenied as error:
            raise HTTPException(
                409, detail=f"高德自检已停止（{error.reason_code}）；请核对账户、额度与完整请求报价"
            ) from error
        steps.extend(AmapConnectionTestStep(**asdict(step)) for step in result)

        all_ok = all(step.ok for step in steps)
        failed = [step.name for step in steps if not step.ok]
        return AmapConnectionTestResult(
            ok=all_ok,
            steps=steps,
            latency_ms=(perf_counter() - started) * 1_000,
            message="全部通过" if all_ok else f"失败项: {', '.join(failed)}",
        )

    @router.post(
        "/integrations/home-assistant/test",
        response_model=HomeAssistantConnectionTestResult,
    )
    async def test_home_assistant_connection(
        body: HomeAssistantConnectionTestRequest,
        credentials: AdminCredentials,
    ) -> HomeAssistantConnectionTestResult:
        """Validate HA credentials and return a safe entity inventory for allowlisting."""
        config = body.config
        started = perf_counter()
        if config.base_url is None:
            return HomeAssistantConnectionTestResult(
                ok=False,
                latency_ms=0,
                message="请先填写 Home Assistant 地址",
                error_type="ha_config_invalid",
            )
        try:
            inventory = await ha_request(config, credentials, "connection")
            states = inventory.states
        except HTTPException:
            raise
        except Exception as error:
            reason = (
                error.reason_code if isinstance(error, HomeAssistantError) else type(error).__name__
            )
            return HomeAssistantConnectionTestResult(
                ok=False,
                latency_ms=(perf_counter() - started) * 1_000,
                message=f"连接失败：{reason}",
                error_type=reason,
            )
        entities = [
            HomeAssistantEntityView(
                entity_id=state.entity_id,
                friendly_name=str(state.attributes.get("friendly_name") or state.entity_id),
                domain=state.entity_id.split(".", 1)[0],
                state=state.state,
                device_class=(
                    str(state.attributes["device_class"])
                    if state.attributes.get("device_class") is not None
                    else None
                ),
                unit_of_measurement=(
                    str(state.attributes["unit_of_measurement"])
                    if state.attributes.get("unit_of_measurement") is not None
                    else None
                ),
            )
            for state in sorted(states, key=lambda item: item.entity_id)
        ]
        return HomeAssistantConnectionTestResult(
            ok=True,
            latency_ms=(perf_counter() - started) * 1_000,
            message=f"连接成功，发现 {len(entities)} 个实体",
            entities=entities,
        )

    @router.post(
        "/integrations/home-assistant/entities",
        response_model=HomeAssistantEntitiesResult,
    )
    async def list_home_assistant_entities(
        credentials: AdminCredentials,
    ) -> HomeAssistantEntitiesResult:
        """拉取当前配置下 Home Assistant 的所有实体，包含区域信息。"""
        config = store.current.config.integrations.home_assistant
        started = perf_counter()
        if not config.enabled or config.base_url is None:
            return HomeAssistantEntitiesResult(
                ok=False,
                latency_ms=0,
                message="Home Assistant 未启用或未配置地址",
                error_type="ha_config_invalid",
            )
        try:
            inventory = await ha_request(config, credentials, "inventory")
            states, areas, devices = inventory.states, inventory.areas, inventory.devices
        except HTTPException:
            raise
        except Exception as error:
            reason = (
                error.reason_code if isinstance(error, HomeAssistantError) else type(error).__name__
            )
            return HomeAssistantEntitiesResult(
                ok=False,
                latency_ms=(perf_counter() - started) * 1_000,
                message=f"连接失败：{reason}",
                error_type=reason,
            )
        entities = []
        for state in sorted(states, key=lambda item: item.entity_id):
            device = devices.get(state.entity_id, {})
            entities.append(
                HomeAssistantEntityDetailView(
                    entity_id=state.entity_id,
                    friendly_name=str(state.attributes.get("friendly_name") or state.entity_id),
                    domain=state.entity_id.split(".", 1)[0],
                    state=state.state,
                    device_class=(
                        str(state.attributes["device_class"])
                        if state.attributes.get("device_class") is not None
                        else None
                    ),
                    unit_of_measurement=(
                        str(state.attributes["unit_of_measurement"])
                        if state.attributes.get("unit_of_measurement") is not None
                        else None
                    ),
                    area=areas.get(state.entity_id) or None,
                    device_id=device.get("device_id"),
                    device_name=device.get("name"),
                    manufacturer=device.get("manufacturer"),
                    model=device.get("model"),
                )
            )
        return HomeAssistantEntitiesResult(
            ok=True,
            latency_ms=(perf_counter() - started) * 1_000,
            message=f"连接成功，发现 {len(entities)} 个实体",
            entities=entities,
        )

    @router.post(
        "/integrations/home-assistant/proactive/test",
        response_model=HomeAssistantProactiveTestResult,
    )
    async def test_home_assistant_proactive() -> HomeAssistantProactiveTestResult:
        if on_proactive_test is None:
            return HomeAssistantProactiveTestResult(ok=False, message="主动感知服务尚未启动")
        delivered = await on_proactive_test()
        return HomeAssistantProactiveTestResult(
            ok=delivered,
            message=(
                "测试提醒已发送到最近使用的聊天" if delivered else "没有可接收测试提醒的活动聊天"
            ),
        )

    @router.post("/integrations/mail/test", response_model=MailConnectionTestResult)
    async def test_mail_connection(body: MailConnectionTestRequest) -> MailConnectionTestResult:
        """验证邮箱 SMTP/IMAP 连接与授权码：仅登录探测，不发送、不读取邮件。

        接受表单里未保存的草稿配置；授权码只在连接时使用，不进入日志与结果。
        已保存的授权码在 GET 时被脱敏，草稿带回掩码时按当前配置还原后再探测。
        """
        started = perf_counter()
        draft = body.config
        if draft.secret_value == _SECRET_MASK:
            draft = draft.model_copy(
                update={"secret_value": store.current.config.integrations.mail.secret_value}
            )
        raw_steps = await asyncio.to_thread(probe_mail_connection, draft)
        steps = [MailConnectionTestStep(**asdict(step)) for step in raw_steps]
        all_ok = all(step.ok for step in steps)
        failed = [step.name for step in steps if not step.ok]
        return MailConnectionTestResult(
            ok=all_ok,
            steps=steps,
            latency_ms=(perf_counter() - started) * 1_000,
            message="SMTP/IMAP 连接正常" if all_ok else f"失败项: {', '.join(failed)}",
        )

    @router.post("/integrations/calendar/{provider}/sync")
    async def sync_calendar(provider: str, credentials: AdminCredentials) -> dict[str, object]:
        """Admin 手动触发一次外部日历镜像同步（caldav / google）。"""
        if on_calendar_sync is None:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE, detail="calendar sync service 未启动"
            )
        if provider not in ("caldav", "google"):
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="unknown calendar provider")

        def check_actor() -> None:
            try:
                token_guard.validate(credentials)
            except HTTPException as error:
                raise PermissionError("calendar_sync_actor_invalid") from error

        try:
            return await on_calendar_sync(provider, check_actor)
        except BudgetDenied as error:
            raise HTTPException(status.HTTP_409_CONFLICT, error.reason_code) from error
        except PermissionError as error:
            raise HTTPException(status.HTTP_409_CONFLICT, "calendar_sync_source_changed") from error

    @router.get("/tools/amap/metrics", response_model=AmapMetricsResult)
    async def amap_metrics() -> AmapMetricsResult:
        """基于最近 200 次工具调用台账聚合延迟报告。"""
        raw = ToolLedger().metrics()
        return AmapMetricsResult(
            total_calls=raw["total_calls"],
            success_rate=raw["success_rate"],
            p50_latency_ms=raw["p50_latency_ms"],
            p90_latency_ms=raw["p90_latency_ms"],
            cache_hit_rate=raw["cache_hit_rate"],
            failures=raw["failures"],
        )

    @router.get("/tools/amap/ledger", response_model=list[AmapLedgerEntryView])
    async def amap_ledger(limit: int = 50) -> list[AmapLedgerEntryView]:
        """返回最近工具调用台账(脱敏)。"""
        entries = ToolLedger().snapshot()
        return [
            AmapLedgerEntryView(
                tool_name=e.tool_name,
                ok=e.ok,
                provider=e.provider,
                latency_ms=e.latency_ms,
                timestamp=e.timestamp,
                reason_code=e.reason_code,
                cache_hit=e.cache_hit,
                location_source=e.location_source,
                result_count=e.result_count,
            )
            for e in entries[:limit]
        ]

    @router.get(
        "/integrations/home-assistant/ledger",
        response_model=list[AmapLedgerEntryView],
    )
    async def home_assistant_ledger(limit: int = 50) -> list[AmapLedgerEntryView]:
        """返回最近 Home Assistant 查询与控制调用的脱敏台账。"""
        entries = ToolLedger().snapshot(provider="home_assistant")
        return [
            AmapLedgerEntryView(
                tool_name=e.tool_name,
                ok=e.ok,
                provider=e.provider,
                latency_ms=e.latency_ms,
                timestamp=e.timestamp,
                reason_code=e.reason_code,
                cache_hit=e.cache_hit,
                location_source=e.location_source,
                result_count=e.result_count,
            )
            for e in entries[:limit]
        ]

    @router.post(
        "/versions",
        response_model=ConfigVersionView,
        status_code=status.HTTP_201_CREATED,
    )
    async def create_draft(config: HubConfig) -> ConfigVersionView:
        config = _restore_secret_masks(config, store.current.config)
        result = await store.create_draft(config, actor="admin")
        return _version_view(result, include_config=True)

    @router.post("/versions/{version}/publish", response_model=CurrentConfigView)
    async def publish(version: int) -> CurrentConfigView:
        try:
            snapshot = await store.publish(version, actor="admin")
        except LookupError as error:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status.HTTP_409_CONFLICT, detail=str(error)) from error
        apply_observability(snapshot.config)
        if on_publish is not None:
            await on_publish()
        return _current_view(snapshot)

    @router.post("/versions/{version}/rollback", response_model=CurrentConfigView)
    async def rollback(version: int) -> CurrentConfigView:
        try:
            snapshot = await store.rollback(version, actor="admin")
        except LookupError as error:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status.HTTP_409_CONFLICT, detail=str(error)) from error
        apply_observability(snapshot.config)
        if on_publish is not None:
            await on_publish()
        return _current_view(snapshot)

    return router
