from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from app.schemas import PrivacyLevel
from app.schemas.common import StrictModel, TokenName
from app.tools.browser_form import (
    BrowserFormFillArgs,
    BrowserFormReadArgs,
    BrowserFormSubmitArgs,
    BrowserOpenTabArgs,
)
from app.tools.desktop import DesktopNotifyArgs
from app.tools.desktop_actions import (
    DesktopClipboardWriteArgs,
    DesktopOpenAppArgs,
    DesktopOpenUrlArgs,
    DesktopSetVolumeArgs,
)
from app.tools.hermes import HermesDelegateArgs, HermesStatusArgs

if TYPE_CHECKING:
    from app.cognition.action_ports import ActionRegistryPort


class ActionRisk(StrEnum):
    A0_READ = "A0"
    A1_LOW = "A1"
    A2_CONFIRM = "A2"
    A3_PROHIBITED = "A3"


class ConfirmationPolicy(StrEnum):
    NEVER = "never"
    PREAUTHORIZED = "preauthorized"
    ALWAYS = "always"
    PROHIBITED = "prohibited"


class VerificationPolicy(StrEnum):
    NONE = "none"
    RECEIPT = "receipt"
    READ_AFTER_WRITE = "read_after_write"


class ActionDefinition(StrictModel):
    schema_version: Literal[1] = 1
    action_id: TokenName
    label: Annotated[str, Field(min_length=1, max_length=160)]
    description: Annotated[str, Field(min_length=1, max_length=500)]
    risk: ActionRisk
    confirmation_policy: ConfirmationPolicy
    reversible: bool = False
    tool_name: TokenName
    arguments_schema: dict[str, JsonValue]
    bound_arguments: dict[str, JsonValue] = Field(default_factory=dict)
    timeout_seconds: Annotated[int, Field(ge=1, le=300)] = 30
    verification_policy: VerificationPolicy = VerificationPolicy.NONE
    verifier_id: TokenName | None = None
    compensation_action_id: TokenName | None = None
    max_privacy_level: PrivacyLevel = PrivacyLevel.L2
    idempotency_scope: Literal["owner_action_arguments"] = "owner_action_arguments"

    @model_validator(mode="after")
    def validate_safety_contract(self) -> ActionDefinition:
        expected_confirmation = {
            ActionRisk.A0_READ: {ConfirmationPolicy.NEVER},
            ActionRisk.A1_LOW: {
                ConfirmationPolicy.NEVER,
                ConfirmationPolicy.PREAUTHORIZED,
            },
            ActionRisk.A2_CONFIRM: {ConfirmationPolicy.ALWAYS},
            ActionRisk.A3_PROHIBITED: {ConfirmationPolicy.PROHIBITED},
        }
        if self.confirmation_policy not in expected_confirmation[self.risk]:
            raise ValueError("confirmation policy does not match action risk")
        if self.reversible and self.compensation_action_id is None:
            raise ValueError("reversible actions require a compensation action")
        if self.verification_policy == VerificationPolicy.NONE and self.verifier_id is not None:
            raise ValueError("verifier requires a verification policy")
        if self.verification_policy != VerificationPolicy.NONE and self.verifier_id is None:
            raise ValueError("verification policy requires a verifier")
        return self


@dataclass(frozen=True, slots=True)
class RegisteredAction:
    definition: ActionDefinition
    arguments_model: type[BaseModel]


class CompiledAction(StrictModel):
    definition: ActionDefinition
    arguments: dict[str, JsonValue]
    tool_arguments: dict[str, JsonValue]


class ActionRegistry:
    """Static action safety catalog layered above executable tools."""

    def __init__(self) -> None:
        self._actions: dict[str, RegisteredAction] = {}

    def register(
        self,
        definition: ActionDefinition,
        arguments_model: type[BaseModel],
    ) -> None:
        if definition.action_id in self._actions:
            raise ValueError(f"duplicate action: {definition.action_id}")
        self._validate_and_store(definition, arguments_model)

    def upsert(
        self,
        definition: ActionDefinition,
        arguments_model: type[BaseModel],
    ) -> None:
        """MCP 动态动作专用：目录刷新后同 ID 覆盖（远端 Schema 可能演进）。"""
        self._actions.pop(definition.action_id, None)
        self._validate_and_store(definition, arguments_model)

    def remove(self, action_id: str) -> bool:
        """撤销动态注册的动作；内置动作被移除视为配置错误，拒绝执行。"""
        return self._actions.pop(action_id, None) is not None

    def _validate_and_store(
        self,
        definition: ActionDefinition,
        arguments_model: type[BaseModel],
    ) -> None:
        dynamic_fields = set(arguments_model.model_fields)
        collisions = dynamic_fields.intersection(definition.bound_arguments)
        if collisions:
            raise ValueError(
                "bound arguments collide with dynamic arguments: " + ", ".join(sorted(collisions))
            )
        if definition.arguments_schema != arguments_model.model_json_schema():
            raise ValueError("action arguments schema does not match arguments model")
        self._actions[definition.action_id] = RegisteredAction(
            definition=definition,
            arguments_model=arguments_model,
        )

    def validate(self) -> None:
        for registered in self._actions.values():
            definition = registered.definition
            compensation_id = definition.compensation_action_id
            if compensation_id is None:
                continue
            compensation = self._actions.get(compensation_id)
            if compensation is None:
                raise ValueError(
                    f"unknown compensation action for {definition.action_id}: {compensation_id}"
                )
            if compensation.definition.risk == ActionRisk.A3_PROHIBITED:
                raise ValueError("compensation action cannot be prohibited")

    def get(self, action_id: str) -> RegisteredAction | None:
        return self._actions.get(action_id)

    def require(self, action_id: str) -> RegisteredAction:
        registered = self.get(action_id)
        if registered is None:
            raise LookupError(f"unknown action: {action_id}")
        return registered

    def definitions(self) -> list[ActionDefinition]:
        return [item.definition for item in self._actions.values()]

    def skill_write_definitions(self) -> list[ActionDefinition]:
        """skill.* 前缀的可提议写动作（技能中心动态注册的部分）。"""
        return sorted(
            (
                item.definition
                for item in self._actions.values()
                if item.definition.action_id.startswith("skill.")
            ),
            key=lambda definition: definition.action_id,
        )

    def compile(self, action_id: str, arguments: dict[str, object]) -> CompiledAction:
        registered = self.require(action_id)
        if registered.definition.risk == ActionRisk.A3_PROHIBITED:
            raise PermissionError("prohibited actions cannot be compiled")
        validated = registered.arguments_model.model_validate(arguments)
        dynamic = validated.model_dump(mode="json", exclude_none=True)
        tool_arguments: dict[str, JsonValue] = {
            **registered.definition.bound_arguments,
            **dynamic,
        }
        return CompiledAction(
            definition=registered.definition,
            arguments=dynamic,
            tool_arguments=tool_arguments,
        )


class HomeTargetArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    target: Annotated[str, Field(min_length=1, max_length=255)]


class HomeTemperatureArgs(HomeTargetArgs):
    temperature_c: Annotated[float, Field(ge=16, le=30)]


class HomeBrightnessArgs(HomeTargetArgs):
    brightness_pct: Annotated[int, Field(ge=1, le=100)]


class HomeVolumeArgs(HomeTargetArgs):
    volume_level: Annotated[float, Field(ge=0, le=1)]


def _home_action(
    *,
    action_id: str,
    label: str,
    description: str,
    risk: ActionRisk,
    confirmation_policy: ConfirmationPolicy,
    arguments_model: type[BaseModel],
    action: str,
    compensation_action_id: str | None = None,
) -> tuple[ActionDefinition, type[BaseModel]]:
    reversible = compensation_action_id is not None
    return (
        ActionDefinition(
            action_id=action_id,
            label=label,
            description=description,
            risk=risk,
            confirmation_policy=confirmation_policy,
            reversible=reversible,
            tool_name="home_control",
            arguments_schema=arguments_model.model_json_schema(),
            bound_arguments={"action": action},
            timeout_seconds=30,
            verification_policy=VerificationPolicy.READ_AFTER_WRITE,
            verifier_id="home.entity_state",
            compensation_action_id=compensation_action_id,
        ),
        arguments_model,
    )


def build_builtin_action_registry() -> ActionRegistry:
    registry = ActionRegistry()
    registrations: list[tuple[ActionDefinition, type[BaseModel]]] = [
        _home_action(
            action_id="home.light.turn_on",
            label="打开灯光",
            description="打开后台已授权控制的 Home Assistant 灯光。",
            risk=ActionRisk.A1_LOW,
            confirmation_policy=ConfirmationPolicy.PREAUTHORIZED,
            arguments_model=HomeTargetArgs,
            action="turn_on",
            compensation_action_id="home.light.turn_off",
        ),
        _home_action(
            action_id="home.light.turn_off",
            label="关闭灯光",
            description="关闭后台已授权控制的 Home Assistant 灯光。",
            risk=ActionRisk.A1_LOW,
            confirmation_policy=ConfirmationPolicy.PREAUTHORIZED,
            arguments_model=HomeTargetArgs,
            action="turn_off",
            compensation_action_id="home.light.turn_on",
        ),
        _home_action(
            action_id="home.switch.turn_on",
            label="打开开关",
            description="打开后台已授权控制的 Home Assistant 开关。",
            risk=ActionRisk.A1_LOW,
            confirmation_policy=ConfirmationPolicy.PREAUTHORIZED,
            arguments_model=HomeTargetArgs,
            action="turn_on",
            compensation_action_id="home.switch.turn_off",
        ),
        _home_action(
            action_id="home.switch.turn_off",
            label="关闭开关",
            description="关闭后台已授权控制的 Home Assistant 开关。",
            risk=ActionRisk.A1_LOW,
            confirmation_policy=ConfirmationPolicy.PREAUTHORIZED,
            arguments_model=HomeTargetArgs,
            action="turn_off",
            compensation_action_id="home.switch.turn_on",
        ),
        _home_action(
            action_id="home.climate.set_temperature",
            label="设置空调温度",
            description="设置后台已授权空调的目标温度，每次执行都需要用户确认。",
            risk=ActionRisk.A2_CONFIRM,
            confirmation_policy=ConfirmationPolicy.ALWAYS,
            arguments_model=HomeTemperatureArgs,
            action="set_temperature",
        ),
        _home_action(
            action_id="home.light.set_brightness",
            label="设置灯光亮度",
            description="把后台已授权灯光设置为指定百分比亮度。",
            risk=ActionRisk.A1_LOW,
            confirmation_policy=ConfirmationPolicy.PREAUTHORIZED,
            arguments_model=HomeBrightnessArgs,
            action="set_brightness",
        ),
        _home_action(
            action_id="home.media.play",
            label="播放媒体",
            description="让后台已授权的媒体播放器继续播放。",
            risk=ActionRisk.A1_LOW,
            confirmation_policy=ConfirmationPolicy.PREAUTHORIZED,
            arguments_model=HomeTargetArgs,
            action="play",
        ),
        _home_action(
            action_id="home.media.pause",
            label="暂停媒体",
            description="暂停后台已授权的媒体播放器。",
            risk=ActionRisk.A1_LOW,
            confirmation_policy=ConfirmationPolicy.PREAUTHORIZED,
            arguments_model=HomeTargetArgs,
            action="pause",
        ),
        _home_action(
            action_id="home.media.set_volume",
            label="设置媒体音量",
            description="设置后台已授权媒体播放器的音量，每次执行都需要用户确认。",
            risk=ActionRisk.A2_CONFIRM,
            confirmation_policy=ConfirmationPolicy.ALWAYS,
            arguments_model=HomeVolumeArgs,
            action="volume_set",
        ),
        (
            ActionDefinition(
                action_id="desktop.app.open",
                label="打开桌面应用",
                description="打开白名单（tools.desktop_actions.allowed_apps）里的应用。",
                risk=ActionRisk.A1_LOW,
                confirmation_policy=ConfirmationPolicy.PREAUTHORIZED,
                reversible=False,
                tool_name="desktop_open_app",
                arguments_schema=DesktopOpenAppArgs.model_json_schema(),
                timeout_seconds=12,
                verification_policy=VerificationPolicy.RECEIPT,
                verifier_id="device.command_receipt",
                max_privacy_level=PrivacyLevel.L1,
            ),
            DesktopOpenAppArgs,
        ),
        (
            ActionDefinition(
                action_id="desktop.url.open",
                label="打开网页",
                description="在桌面默认浏览器打开白名单 scheme/主机的 URL。",
                risk=ActionRisk.A1_LOW,
                confirmation_policy=ConfirmationPolicy.PREAUTHORIZED,
                reversible=False,
                tool_name="desktop_open_url",
                arguments_schema=DesktopOpenUrlArgs.model_json_schema(),
                timeout_seconds=12,
                verification_policy=VerificationPolicy.RECEIPT,
                verifier_id="device.command_receipt",
                max_privacy_level=PrivacyLevel.L1,
            ),
            DesktopOpenUrlArgs,
        ),
        (
            ActionDefinition(
                action_id="system.volume.set",
                label="设置桌面音量",
                description="设置桌面设备系统输出音量（0-100），需 allow_volume 开关。",
                risk=ActionRisk.A1_LOW,
                confirmation_policy=ConfirmationPolicy.PREAUTHORIZED,
                reversible=False,
                tool_name="desktop_set_volume",
                arguments_schema=DesktopSetVolumeArgs.model_json_schema(),
                timeout_seconds=12,
                verification_policy=VerificationPolicy.RECEIPT,
                verifier_id="device.command_receipt",
                max_privacy_level=PrivacyLevel.L1,
            ),
            DesktopSetVolumeArgs,
        ),
        (
            ActionDefinition(
                action_id="desktop.clipboard.write",
                label="写入桌面剪贴板",
                description="把文本写入桌面剪贴板（≤5000 字符），需 allow_clipboard 开关。",
                risk=ActionRisk.A2_CONFIRM,
                confirmation_policy=ConfirmationPolicy.ALWAYS,
                reversible=False,
                tool_name="desktop_clipboard_write",
                arguments_schema=DesktopClipboardWriteArgs.model_json_schema(),
                timeout_seconds=12,
                verification_policy=VerificationPolicy.RECEIPT,
                verifier_id="device.command_receipt",
                max_privacy_level=PrivacyLevel.L1,
            ),
            DesktopClipboardWriteArgs,
        ),
        (
            ActionDefinition(
                action_id="browser.tab.open",
                label="打开浏览器页面",
                description="在用户浏览器设备上新开标签页并导航到 http/https URL。",
                risk=ActionRisk.A1_LOW,
                confirmation_policy=ConfirmationPolicy.PREAUTHORIZED,
                reversible=False,
                tool_name="browser_open_tab",
                arguments_schema=BrowserOpenTabArgs.model_json_schema(),
                timeout_seconds=15,
                verification_policy=VerificationPolicy.RECEIPT,
                verifier_id="device.command_receipt",
                max_privacy_level=PrivacyLevel.L1,
            ),
            BrowserOpenTabArgs,
        ),
        (
            ActionDefinition(
                action_id="browser.form.read",
                label="读取页面表单",
                description="读取当前页面可见表单控件（顺序 ref 与标签），纯读操作。",
                risk=ActionRisk.A0_READ,
                confirmation_policy=ConfirmationPolicy.NEVER,
                reversible=False,
                tool_name="browser_form_read",
                arguments_schema=BrowserFormReadArgs.model_json_schema(),
                timeout_seconds=15,
                verification_policy=VerificationPolicy.RECEIPT,
                verifier_id="device.command_receipt",
                max_privacy_level=PrivacyLevel.L1,
            ),
            BrowserFormReadArgs,
        ),
        (
            ActionDefinition(
                action_id="browser.form.fill",
                label="填写页面表单",
                description="向页面表单写入字段值，绝不提交；密码框被设备端跳过。",
                risk=ActionRisk.A1_LOW,
                confirmation_policy=ConfirmationPolicy.PREAUTHORIZED,
                reversible=False,
                tool_name="browser_form_fill",
                arguments_schema=BrowserFormFillArgs.model_json_schema(),
                timeout_seconds=15,
                verification_policy=VerificationPolicy.RECEIPT,
                verifier_id="device.command_receipt",
                max_privacy_level=PrivacyLevel.L1,
            ),
            BrowserFormFillArgs,
        ),
        (
            ActionDefinition(
                action_id="browser.form.submit",
                label="提交页面表单",
                description="对外发送：提交页面表单前必须向用户展示目标站点、"
                "全部字段值与填写后证据，每次都需确认。",
                risk=ActionRisk.A2_CONFIRM,
                confirmation_policy=ConfirmationPolicy.ALWAYS,
                reversible=False,
                tool_name="browser_form_submit",
                arguments_schema=BrowserFormSubmitArgs.model_json_schema(),
                timeout_seconds=15,
                verification_policy=VerificationPolicy.RECEIPT,
                verifier_id="device.command_receipt",
                max_privacy_level=PrivacyLevel.L1,
            ),
            BrowserFormSubmitArgs,
        ),
        (
            ActionDefinition(
                action_id="desktop.notification.show",
                label="发送桌面通知",
                description="向用户已授权的在线桌面设备发送 L0/L1 系统通知。",
                risk=ActionRisk.A1_LOW,
                confirmation_policy=ConfirmationPolicy.PREAUTHORIZED,
                reversible=False,
                tool_name="desktop_notify",
                arguments_schema=DesktopNotifyArgs.model_json_schema(),
                timeout_seconds=12,
                verification_policy=VerificationPolicy.RECEIPT,
                verifier_id="device.command_receipt",
                max_privacy_level=PrivacyLevel.L1,
            ),
            DesktopNotifyArgs,
        ),
        (
            ActionDefinition(
                action_id="hermes.query",
                label="查询 hermes 服务器代理状态",
                description="查询 NAS 上 hermes 服务器代理的连接、版本与今日任务额度，纯读操作。",
                risk=ActionRisk.A0_READ,
                confirmation_policy=ConfirmationPolicy.NEVER,
                reversible=False,
                tool_name="hermes_status",
                arguments_schema=HermesStatusArgs.model_json_schema(),
                timeout_seconds=20,
                verification_policy=VerificationPolicy.NONE,
                max_privacy_level=PrivacyLevel.L1,
            ),
            HermesStatusArgs,
        ),
        (
            ActionDefinition(
                action_id="hermes.task",
                label="委派 hermes 执行服务器任务",
                description=(
                    "把自然语言任务委派给 NAS 上的 hermes 服务器代理后台执行"
                    "（终端/文件/浏览器等，受限用户权限）。确认预览即完整出站指令；"
                    "任务完成或失败都会主动汇报。"
                ),
                risk=ActionRisk.A2_CONFIRM,
                confirmation_policy=ConfirmationPolicy.ALWAYS,
                reversible=False,
                tool_name="hermes_delegate",
                arguments_schema=HermesDelegateArgs.model_json_schema(),
                timeout_seconds=30,
                verification_policy=VerificationPolicy.RECEIPT,
                verifier_id="hermes.run_receipt",
                max_privacy_level=PrivacyLevel.L1,
            ),
            HermesDelegateArgs,
        ),
    ]
    for definition, arguments_model in registrations:
        registry.register(definition, arguments_model)
    registry.validate()
    return registry


def render_action_catalog(registry: ActionRegistryPort, *, max_entries: int = 40) -> str:
    """把注册表中 skill.* 写动作渲染成紧凑目录（自描述能力清单）。

    技能说明是手写文案，会与注册表事实漂移（2026-09-30 连续多轮：说明自称
    只读而动作已注册、参数缺失、模型抄错 id）。目录每轮从注册表现读，是
    「现在真正能做什么」的唯一事实源；与说明冲突时以目录为准。
    """
    definitions = registry.skill_write_definitions()
    if not definitions:
        return ""
    lines: list[str] = []
    for definition in definitions[:max_entries]:
        schema = definition.arguments_schema
        properties = schema.get("properties") if isinstance(schema, dict) else None
        required_raw = schema.get("required") if isinstance(schema, dict) else None
        required = {str(name) for name in required_raw} if isinstance(required_raw, list) else set()
        if isinstance(properties, dict) and properties:
            args = " ".join(f"{name}*" if name in required else str(name) for name in properties)
        else:
            args = "无参数"
        summary = definition.description.split("。", 1)[0][:60]
        lines.append(f"- {definition.action_id} | {summary} | 参数: {args}")
    remaining = len(definitions) - len(lines)
    if remaining > 0:
        lines.append(f"…（其余 {remaining} 个动作略）")
    return (
        "【可提议的写操作】（来自 Action Registry 实时快照；起草待确认操作时从这里"
        "选择 action_id，带 * 的参数必填，均为需用户在计划卡片确认后执行的写动作。"
        "此清单是当前真实可用的能力，与任何技能说明冲突时以本清单为准）\n" + "\n".join(lines)
    )
