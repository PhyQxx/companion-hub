<script setup lang="ts">
import { computed } from "vue";
import { PhX } from "@phosphor-icons/vue";
import type { ActionPlanProgress } from "@aria/shared";

const props = defineProps<{
  plan: ActionPlanProgress;
  stopping: boolean;
  starting?: boolean;
}>();

const emit = defineEmits<{ stop: []; dismiss: []; confirm: [] }>();

const STATUS_LABELS: Record<string, string> = {
  awaiting_confirmation: "待确认",
  ready: "就绪",
  executing: "执行中",
  completed: "已完成",
  partially_completed: "部分完成",
  failed: "失败",
  cancelled: "已取消",
  expired: "已过期",
  // 步骤状态
  skipped: "已跳过",
  unknown_outcome: "结果未知",
};

const RISK_LABELS: Record<string, string> = { A0: "只读", A1: "低风险", A2: "需确认", A3: "禁止" };

const VERIFICATION_LABELS: Record<string, string> = {
  pending: "验证中",
  verified: "已验证",
  not_required: "无需验证",
  inconclusive: "证据不足",
};

const REASON_LABELS: Record<string, string> = {
  run_trace_changed: "原任务已变化或不可用，请重新发起并确认计划。",
  budget_snapshot_missing: "计划缺少有效的任务来源，请重新发起计划。",
  mcp_tool_source_changed: "外部工具的连接或参数已变化，请重新预览并确认计划。",
  mcp_tool_source_missing: "计划缺少有效的工具信息，请重新预览并确认。",
  mcp_tool_unavailable: "外部工具当前不可用，请刷新连接后重新预览计划。",
  mcp_manager_stopped: "外部连接已停止，请恢复连接后重新预览计划。",
};

function label(map: Record<string, string>, key: string): string {
  return map[key] ?? key;
}

const pending = computed(() => ["awaiting_confirmation", "ready"].includes(props.plan.status));
const finished = computed(() => !pending.value && props.plan.status !== "executing");
const completedCount = computed(
  () => props.plan.steps.filter((step) => step.status === "completed").length,
);
const progressPercent = computed(() =>
  props.plan.steps.length === 0
    ? 0
    : Math.round((completedCount.value / props.plan.steps.length) * 100),
);
</script>

<template>
  <section class="plan-card" :class="{ finished }" role="status">
    <header class="plan-head">
      <div class="plan-title">
        <strong>⚙️ {{ plan.title ?? "动作计划" }}</strong>
        <span class="plan-status" :data-status="plan.status">{{ label(STATUS_LABELS, plan.status) }}</span>
        <span v-if="plan.cancel_requested && !finished" class="plan-stopping">正在停止…</span>
      </div>
      <template v-if="pending">
        <button class="plan-confirm" :disabled="starting || stopping" @click="emit('confirm')">
          {{ starting ? "正在处理…" : plan.status === 'ready' ? '执行计划' : '确认并执行' }}
        </button>
        <button class="plan-stop" :disabled="stopping || starting" @click="emit('stop')">取消</button>
      </template>
      <button
        v-else-if="plan.status === 'executing' && !plan.cancel_requested"
        class="plan-stop"
        :disabled="stopping"
        @click="emit('stop')"
      >
        {{ stopping ? "停止中…" : "停止" }}
      </button>
      <button v-else-if="finished" class="plan-dismiss" aria-label="关闭" @click="emit('dismiss')"><PhX /></button>
    </header>

    <p v-if="pending" class="plan-hint">请核对以下动作和参数。有效期至 {{ new Date(plan.expires_at).toLocaleTimeString() }}；确认后才会执行。</p>
    <div v-if="!pending" class="plan-progress">
      <div class="plan-bar"><i :style="{ width: `${progressPercent}%` }" /></div>
      <small>{{ completedCount }}/{{ plan.steps.length }} 步完成</small>
    </div>

    <ol class="plan-steps">
      <li v-for="step in plan.steps" :key="step.position" :data-status="step.status">
        <span class="step-pos">{{ step.position }}</span>
        <span class="step-name">{{ step.action_id }}</span>
        <span class="step-risk">{{ label(RISK_LABELS, step.risk) }}</span>
        <span class="step-verification">{{ label(VERIFICATION_LABELS, step.verification_status) }}</span>
        <span class="step-status">{{ label(STATUS_LABELS, step.status) }}</span>
        <pre v-if="pending" class="step-arguments">{{ JSON.stringify(step.arguments, null, 2) }}</pre>
      </li>
    </ol>

    <small v-if="plan.cancel_reason" class="plan-reason">{{ plan.cancel_reason === 'user_left_home' ? '已离家：计划已取消或正在停止后续步骤。' : plan.cancel_reason }}</small>
    <small v-if="plan.reason_code" class="plan-reason">原因：{{ label(REASON_LABELS, plan.reason_code) }}</small>
  </section>
</template>

<style scoped>
.plan-card {
  margin: 0 16px 8px;
  padding: 12px 14px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--panel);
  display: grid;
  gap: 10px;
}
.plan-head { flex-wrap: wrap; display: flex; align-items: center; gap: 10px; }
.plan-title { display: flex; align-items: center; gap: 8px; flex: 1; min-width: 180px; }
.plan-title strong { font-size: 13px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.plan-status { white-space: nowrap; font-size: 11px; padding: 1px 8px; border-radius: var(--radius-pill); background: var(--info-bg); color: var(--info-text); }
.plan-status[data-status="completed"] { background: var(--success-bg); color: var(--success-text); }
.plan-status[data-status="failed"], .plan-status[data-status="cancelled"] { background: var(--danger-bg); color: var(--danger-text); }
.plan-status[data-status="executing"] { background: var(--warning-bg); color: var(--warning-text); }
.plan-stopping { font-size: 11px; color: var(--warning-text); }
.plan-stop, .plan-dismiss {
  border: 1px solid var(--line); background: var(--panel); border-radius: var(--radius-sm);
  padding: 4px 12px; font-size: 12px; cursor: pointer;
}
.plan-stop { color: var(--danger-text); border-color: var(--danger-border); font-weight: 600; }
.plan-stop:disabled { opacity: 0.6; cursor: default; }
.plan-progress { display: flex; align-items: center; gap: 10px; }
.plan-bar { flex: 1; height: 6px; border-radius: var(--radius-pill); background: var(--panel2); overflow: hidden; }
.plan-bar i { display: block; height: 100%; background: var(--accent); transition: width 0.3s ease; }
.plan-progress small { color: var(--muted); font-size: 11px; }
.plan-steps { list-style: none; margin: 0; padding: 0; display: grid; gap: 4px; }
.plan-steps li {
  display: grid; grid-template-columns: 24px minmax(0, 1fr) auto auto auto;
  gap: 8px; align-items: center; font-size: 12px; padding: 4px 6px; border-radius: 6px;
}
.plan-steps li[data-status="executing"] { background: var(--warning-bg); }
.plan-steps li[data-status="completed"] .step-status { color: var(--success-text); }
.plan-steps li[data-status="failed"], .plan-steps li[data-status="cancelled"] { color: var(--danger-text); }
.step-pos { color: var(--muted); }
.step-name { font-family: ui-monospace, monospace; font-size: 11px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.step-risk, .step-verification, .step-status { color: var(--muted); font-size: 11px; }
.step-arguments { grid-column: 1 / -1; white-space: pre-wrap; overflow-wrap: anywhere; margin: 4px 0; }
.plan-hint { font-size: 12px; color: var(--muted); margin: 0; }
.plan-confirm { min-height: 44px; padding: 8px 12px; border-radius: 8px; cursor: pointer; }
.plan-stop { min-height: 44px; }
.plan-reason { color: var(--muted); font-size: 11px; }
</style>
