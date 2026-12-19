"""Fail-closed PolicyEngine evaluating every write/action across Web, CLI, MCP, and Device channels."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import inspect
from typing import Any, Literal

from app.ai.harness.contracts.specs import (
    OpSpec,
    PackContract,
    PolicyPrincipal,
    RequiredRole,
    ResourceKind,
    RiskTier,
    RuntimeCapabilities,
    SettingSpec,
    VALID_RISK_TIERS,
    WorkflowSpec,
)
from app.ai.harness.policy.decisions import PolicyDecision
from app.ai.harness.policy.mode_guard import is_write_mode_relaxation


@dataclass(frozen=True)
class PolicyTarget:
    """Normalized descriptor for evaluating settings, resource ops, workflows, or standalone tools."""

    name: str
    risk: RiskTier | Callable[..., RiskTier] = "T0"
    readonly: bool = False
    secret: bool = False
    required_role: RequiredRole = "any"
    required_pack_capability: str | Callable[[Mapping[str, Any]], str | None] | None = None
    required_device_capability: str | None = None
    quota_gated: bool = False
    ui_navigate: str | None = None
    secret_field: str | None = None
    confirm_phrase: Callable[[Mapping[str, Any]], str] | None = None
    undo_supported: bool = False
    target_kind: Literal["setting", "resource_op", "workflow", "tool"] = "tool"
    parent_name: str | None = None


def _resolve_risk(
    risk_spec: RiskTier | Callable[..., RiskTier],
    runtime: RuntimeCapabilities,
    payload: Mapping[str, Any],
) -> RiskTier:
    if callable(risk_spec):
        try:
            sig = inspect.signature(risk_spec)
            pos_count = sum(
                1
                for p in sig.parameters.values()
                if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
            )
            has_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values())
        except (TypeError, ValueError):
            pos_count, has_varargs = 2, False
        if has_varargs or pos_count >= 2:
            raw = risk_spec(runtime, payload)
        elif pos_count == 1:
            raw = risk_spec(runtime)
        else:
            raw = risk_spec()
    else:
        raw = risk_spec
    if raw not in VALID_RISK_TIERS:
        raise ValueError(f"Invalid resolved risk tier: {raw!r}")
    return raw


def _normalize_target(
    target: SettingSpec | OpSpec | PolicyTarget | tuple[ResourceKind | WorkflowSpec, OpSpec] | str,
    override_risk: RiskTier | Callable[..., RiskTier] | None = None,
) -> PolicyTarget:
    if isinstance(target, PolicyTarget):
        if override_risk is None:
            return target
        return PolicyTarget(
            name=target.name,
            risk=override_risk,
            readonly=target.readonly,
            secret=target.secret,
            required_role=target.required_role,
            required_pack_capability=target.required_pack_capability,
            required_device_capability=target.required_device_capability,
            quota_gated=target.quota_gated,
            ui_navigate=target.ui_navigate,
            secret_field=target.secret_field,
            confirm_phrase=target.confirm_phrase,
            undo_supported=target.undo_supported,
            target_kind=target.target_kind,
            parent_name=target.parent_name,
        )
    if isinstance(target, SettingSpec):
        return PolicyTarget(
            name=target.path,
            risk=override_risk if override_risk is not None else target.risk,
            readonly=target.readonly,
            secret=target.secret,
            required_role=target.required_role,
            required_pack_capability=target.required_pack_capability,
            required_device_capability=target.required_device_capability,
            quota_gated=target.quota_gated,
            ui_navigate=target.ui_navigate,
            secret_field=target.secret_field or target.path,
            confirm_phrase=target.confirm_phrase,
            undo_supported=(not target.readonly and not target.secret and target.setter is not None),
            target_kind="setting",
        )
    if isinstance(target, tuple) and len(target) == 2:
        parent, op = target
        if isinstance(parent, ResourceKind) and isinstance(op, OpSpec):
            return PolicyTarget(
                name=f"{parent.kind}.{op.name}",
                risk=override_risk if override_risk is not None else op.risk,
                readonly=(parent.readonly or op.readonly),
                secret=op.secret,
                required_role=op.required_role,
                required_pack_capability=op.required_pack_capability or parent.required_pack_capability,
                required_device_capability=op.required_device_capability or parent.required_device_capability,
                quota_gated=op.quota_gated,
                ui_navigate=op.ui_navigate,
                secret_field=op.secret_field,
                confirm_phrase=op.confirm_phrase,
                undo_supported=(op.undo is not None),
                target_kind="resource_op",
                parent_name=parent.kind,
            )
        if isinstance(parent, WorkflowSpec) and isinstance(op, OpSpec):
            return PolicyTarget(
                name=f"{parent.name}.{op.name}",
                risk=override_risk if override_risk is not None else op.risk,
                readonly=op.readonly,
                secret=op.secret,
                required_role=op.required_role,
                required_pack_capability=op.required_pack_capability or parent.required_pack_capability,
                required_device_capability=op.required_device_capability or parent.required_device_capability,
                quota_gated=op.quota_gated,
                ui_navigate=op.ui_navigate,
                secret_field=op.secret_field,
                confirm_phrase=op.confirm_phrase,
                undo_supported=(op.undo is not None),
                target_kind="workflow",
                parent_name=parent.name,
            )
    if isinstance(target, OpSpec):
        return PolicyTarget(
            name=target.name,
            risk=override_risk if override_risk is not None else target.risk,
            readonly=target.readonly,
            secret=target.secret,
            required_role=target.required_role,
            required_pack_capability=target.required_pack_capability,
            required_device_capability=target.required_device_capability,
            quota_gated=target.quota_gated,
            ui_navigate=target.ui_navigate,
            secret_field=target.secret_field,
            confirm_phrase=target.confirm_phrase,
            undo_supported=(target.undo is not None),
            target_kind="resource_op",
        )
    if isinstance(target, str):
        return PolicyTarget(name=target, risk=override_risk if override_risk is not None else "T0")
    raise TypeError(f"Unsupported policy target: {type(target)!r}")


def _resolve_required_pack_capability(
    cap_spec: str | Callable[[Mapping[str, Any]], str | None] | None,
    payload: Mapping[str, Any],
) -> str | None:
    if callable(cap_spec):
        resolved = cap_spec(payload)
        return str(resolved).strip() if resolved else None
    return cap_spec


def _pack_allows_target(
    pack: PackContract | None,
    norm: PolicyTarget,
    resolved_pack_capability: str | None = None,
) -> bool:
    eff_cap = resolved_pack_capability if resolved_pack_capability is not None else (
        norm.required_pack_capability if isinstance(norm.required_pack_capability, str) else None
    )
    if eff_cap is not None:
        if pack is None or not pack.allows_capability(eff_cap):
            return False
    if pack is None:
        return True
    if norm.target_kind == "setting" and pack.allowed_settings is not None:
        return norm.name in pack.allowed_settings
    if norm.target_kind == "resource_op" and pack.allowed_resources is not None:
        return norm.parent_name is not None and norm.parent_name in pack.allowed_resources
    if norm.target_kind == "workflow" and pack.allowed_workflows is not None:
        return norm.parent_name is not None and norm.parent_name in pack.allowed_workflows
    return True


def _check_device_requirement(runtime: RuntimeCapabilities, required_cap: str) -> str | None:
    if runtime.paired_devices:
        if runtime.online_devices is not None and len(runtime.online_devices) == 0:
            return "DEVICE_OFFLINE"
        if required_cap not in runtime.device_capabilities:
            return "DEVICE_CAPABILITY_REQUIRED"
        return None
    if runtime.online_devices is not None and len(runtime.online_devices) == 0 and required_cap in runtime.device_capabilities:
        return "DEVICE_OFFLINE"
    return "DEVICE_CAPABILITY_REQUIRED"


class PolicyEngine:
    """Single centralized decision point for all reads/writes/workflows across all channels."""

    def decide(
        self,
        principal: PolicyPrincipal,
        runtime: RuntimeCapabilities,
        pack: PackContract | None,
        target: SettingSpec | OpSpec | PolicyTarget | tuple[ResourceKind | WorkflowSpec, OpSpec] | str,
        payload_or_risk: Any = None,
        payload: Mapping[str, Any] | None = None,
        *,
        op_risk: RiskTier | Callable[..., RiskTier] | None = None,
    ) -> PolicyDecision:
        if isinstance(payload_or_risk, str) or callable(payload_or_risk):
            effective_risk_spec = payload_or_risk
            effective_payload: Mapping[str, Any] = payload or {}
        else:
            effective_risk_spec = op_risk
            effective_payload = payload if payload is not None else (payload_or_risk or {})

        norm = _normalize_target(target, override_risk=effective_risk_spec)
        resolved_risk = _resolve_risk(norm.risk, runtime, effective_payload)
        is_relaxing_readonly = (
            norm.name == "session.write_mode"
            and is_write_mode_relaxation(runtime.session_write_mode, effective_payload.get("value"))
        )
        if is_relaxing_readonly and resolved_risk in ("T0", "T1"):
            resolved_risk = "T2"

        # 1. Demo read-only short-circuit for any mutation or secret field
        if principal.is_demo and (resolved_risk != "T0" or norm.secret):
            return PolicyDecision(
                kind="deny",
                reason_code="DEMO_READ_ONLY",
                message="演示（Demo）工作区为只读体验模式，不支持修改配置、写入数据或提交密钥。",
                risk_tier=resolved_risk,
                can_approve=False,
                approval_channel="web",
                ui_navigate=norm.ui_navigate,
            )

        # 2. Readonly field/resource invariant (allow read-only T0 workflow/resource query ops)
        if norm.readonly and (norm.target_kind == "setting" or resolved_risk != "T0"):
            return PolicyDecision(
                kind="deny",
                reason_code="READONLY_FIELD",
                message=f"字段或资源「{norm.name}」为系统受保护只读证据，不允许直接修改。",
                risk_tier=resolved_risk,
                can_approve=False,
                approval_channel="web",
                ui_navigate=norm.ui_navigate,
            )

        # 3. Domain Pack capability gate
        resolved_pack_cap = _resolve_required_pack_capability(norm.required_pack_capability, effective_payload)
        if not _pack_allows_target(pack, norm, resolved_pack_cap):
            return PolicyDecision(
                kind="deny",
                reason_code="PACK_FORBIDDEN",
                message=f"当前行业能力包未启用「{resolved_pack_cap or norm.name}」。",
                risk_tier=resolved_risk,
                can_approve=False,
                approval_channel="web",
                ui_navigate=norm.ui_navigate,
            )

        # 4. Paired device & device capability gate
        if norm.required_device_capability is not None:
            dev_err = _check_device_requirement(runtime, norm.required_device_capability)
            if dev_err == "DEVICE_OFFLINE":
                return PolicyDecision(
                    kind="deny",
                    reason_code="DEVICE_OFFLINE",
                    message="已配对的本地设备当前离线，请先启动本地守护进程（interviewbuddy daemon start）后重试。",
                    risk_tier=resolved_risk,
                    can_approve=False,
                    approval_channel="web",
                    ui_navigate=norm.ui_navigate or "/settings?tab=devices",
                )
            if dev_err == "DEVICE_CAPABILITY_REQUIRED":
                return PolicyDecision(
                    kind="deny",
                    reason_code="DEVICE_CAPABILITY_REQUIRED",
                    message=f"该操作需要已配对且具备「{norm.required_device_capability}」能力的本地设备。",
                    risk_tier=resolved_risk,
                    can_approve=False,
                    approval_channel="web",
                    ui_navigate=norm.ui_navigate or "/settings?tab=devices",
                )

        # 5. Owner RBAC gate
        if norm.required_role == "owner" and not principal.is_owner:
            return PolicyDecision(
                kind="deny",
                reason_code="OWNER_ONLY",
                message="该操作仅限系统管理员（Owner）执行。",
                risk_tier=resolved_risk,
                can_approve=False,
                approval_channel="web",
                ui_navigate=norm.ui_navigate,
            )

        # 6. Quota / spend fuse gate
        if norm.quota_gated and runtime.spend_fuse_tripped:
            return PolicyDecision(
                kind="deny",
                reason_code="QUOTA_EXHAUSTED",
                message="当前配额或每日消费熔断已触发，暂不支持该消耗配额的操作。",
                risk_tier=resolved_risk,
                can_approve=False,
                approval_channel="web",
                ui_navigate=norm.ui_navigate,
            )

        # 7. Session readonly write_mode gate (allows toggling session.write_mode itself)
        if (
            runtime.session_write_mode == "readonly"
            and (resolved_risk != "T0" or norm.secret)
            and norm.name != "session.write_mode"
        ):
            return PolicyDecision(
                kind="deny",
                reason_code="SESSION_READONLY",
                message="当前会话处于只读模式（session.write_mode='readonly'），已阻止写入操作。",
                risk_tier=resolved_risk,
                can_approve=False,
                approval_channel="web",
                ui_navigate=norm.ui_navigate,
            )

        # 8. Secret fields always route to masked secret_form (never plaintext in chat)
        if norm.secret:
            return PolicyDecision(
                kind="secret_form",
                reason_code="SECRET_FORM_REQUIRED",
                message="密钥只能通过安全掩码表单提交，严禁在对话中传递明文密钥。",
                risk_tier=resolved_risk,
                can_approve=(principal.channel == "web"),
                approval_channel="web",
                ui_navigate=norm.ui_navigate,
                secret_field=norm.secret_field or norm.name,
                undo_supported=False,
            )

        # 9. T0 / T1 autonomous execution
        if resolved_risk in ("T0", "T1"):
            return PolicyDecision(
                kind="allow",
                reason_code="ALLOWED",
                message="允许执行。" if resolved_risk == "T0" else "允许直接执行并生成可撤销审计回执。",
                risk_tier=resolved_risk,
                can_approve=True,
                approval_channel="web",
                ui_navigate=norm.ui_navigate,
                undo_supported=(norm.undo_supported and resolved_risk == "T1"),
            )

        # 10. T2 human-in-the-loop approval (web channel only)
        can_approve = principal.channel == "web"
        if resolved_risk == "T2":
            if is_relaxing_readonly:
                return PolicyDecision(
                    kind="hitl",
                    reason_code="READONLY_RELAX_CONFIRMATION_REQUIRED",
                    message=(
                        "解除只读模式需要你在界面中明确确认后才会生效（绑定当前会话与状态版本，单次有效）。"
                        if can_approve
                        else f"当前通道（{principal.channel}）无法批准解除只读模式，请在 Web 产品界面确认。"
                    ),
                    risk_tier="T2",
                    can_approve=can_approve,
                    approval_channel="web",
                    ui_navigate=norm.ui_navigate,
                    undo_supported=norm.undo_supported,
                )
            return PolicyDecision(
                kind="hitl",
                reason_code="HITL_REQUIRED",
                message=(
                    "该变更需要你在界面中确认批准后才会生效。"
                    if can_approve
                    else f"当前通道（{principal.channel}）无法直接批准 T2 操作，请在 Web 产品界面审批。"
                ),
                risk_tier="T2",
                can_approve=can_approve,
                approval_channel="web",
                ui_navigate=norm.ui_navigate,
                undo_supported=norm.undo_supported,
            )

        # 11. T3 destructive operation requiring computed confirm_phrase (web channel only)
        if norm.confirm_phrase is None:
            return PolicyDecision(
                kind="deny",
                reason_code="MISSING_CONFIRM_PHRASE",
                message="高危操作未声明确认口令生成器，已按安全策略拒绝。",
                risk_tier="T3",
                can_approve=False,
                approval_channel="web",
                ui_navigate=norm.ui_navigate,
            )
        phrase = str(norm.confirm_phrase(dict(effective_payload))).strip()
        if not phrase:
            return PolicyDecision(
                kind="deny",
                reason_code="MISSING_CONFIRM_PHRASE",
                message="高危操作确认口令为空，已按安全策略拒绝。",
                risk_tier="T3",
                can_approve=False,
                approval_channel="web",
                ui_navigate=norm.ui_navigate,
            )
        return PolicyDecision(
            kind="confirm_phrase",
            reason_code="CONFIRM_PHRASE_REQUIRED",
            message=(
                f"高危操作需在 Web 界面准确输入确认口令「{phrase}」后方可执行。"
                if can_approve
                else f"高危操作仅限 Web 产品界面输入确认口令「{phrase}」执行，当前通道（{principal.channel}）无权批准。"
            ),
            risk_tier="T3",
            can_approve=can_approve,
            approval_channel="web",
            confirm_phrase=phrase,
            ui_navigate=norm.ui_navigate,
            undo_supported=norm.undo_supported,
        )
