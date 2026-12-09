<script setup lang="ts">
import { inject, onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { AdminApi, type VoiceLatencySummary } from "@aria/shared";
import { PhArrowRight } from "@phosphor-icons/vue";
import PageHeader from "../components/ui/PageHeader.vue";
import StatCard from "../components/ui/StatCard.vue";
import StateView from "../components/ui/StateView.vue";

const api = inject("adminApi") as AdminApi;
const router = useRouter();
const emit = defineEmits<{ status: [text: string, error?: boolean] }>();

const loading = ref(false);
const errorText = ref<string | null>(null);
const config = ref<{ version: number; content_hash: string; config?: unknown } | null>(null);
const personas = ref<{ version: number; persona: { name?: string } } | null>(null);
const memories = ref<number | null>(null);
const ledger = ref<number | null>(null);
const voiceLatency = ref<VoiceLatencySummary | null>(null);
const devices = ref<Array<{ online: boolean; revoked_at: string | null }> | null>(null);

const onlineDevices = () =>
  devices.value?.filter((item) => item.online && !item.revoked_at).length ?? "—";
const activeDevices = () =>
  devices.value?.filter((item) => !item.revoked_at).length ?? "—";

function latencyText(value: number | null) {
  return value === null ? "—" : `${value} ms`;
}

async function refreshVoiceLatency() {
  voiceLatency.value = await api.request<VoiceLatencySummary>("/api/v1/meta/voice/latency");
}

async function resetVoiceLatency() {
  voiceLatency.value = await api.request<VoiceLatencySummary>("/api/v1/meta/voice/latency/reset", {
    method: "POST",
  });
}

// 首屏统一加载：任一接口失败进入错误态并支持重试，不再让统计卡停在"—"。
async function load() {
  loading.value = true;
  errorText.value = null;
  try {
    config.value = await api.request("/api/v1/admin/config/current");
    personas.value = await api.request("/api/v1/admin/personas/current");
    memories.value = (
      await api.request<{ total: number }>("/api/v1/admin/memories?status=active&limit=1")
    ).total;
    ledger.value = (
      await api.request<{ total: number }>("/api/v1/admin/deletion-ledger?limit=1")
    ).total;
    devices.value = await api.request<Array<{ online: boolean; revoked_at: string | null }>>(
      "/api/v1/admin/devices",
    );
    await refreshVoiceLatency();
  } catch (error) {
    const message = error instanceof Error ? error.message : "加载失败";
    errorText.value = message;
    emit("status", message, true);
  } finally {
    loading.value = false;
  }
}

onMounted(load);
</script>

<template>
  <section class="content admin-page">
    <PageHeader
      title="运行概览"
      description="当前配置、人格、记忆、删除台账与语音链路的整体状态。"
    />
    <StateView :loading="loading" :error="errorText" @retry="load">
      <div class="stats">
        <StatCard label="模型配置" :value="`v${config?.version ?? '—'}`" :hint="config?.content_hash?.slice(0, 12) ?? ''" />
        <StatCard label="当前人格" :value="personas?.persona?.name ?? '—'" :hint="`v${personas?.version ?? '—'}`" />
        <StatCard label="活跃记忆" :value="memories ?? '—'" hint="参与检索" />
        <StatCard label="删除台账" :value="ledger ?? '—'" hint="硬删除记录" />
        <StatCard label="在线设备" :value="onlineDevices()" :hint="`活跃 ${activeDevices()} 台`" />
      </div>

      <el-card shadow="never" class="voice-latency-card">
        <template #header>
          <div class="section-head">
            <div>
              <strong>语音延迟</strong>
              <small>最近 {{ voiceLatency?.window_size ?? 200 }} 个完成回合 · 当前 {{ voiceLatency?.count ?? 0 }} 个样本</small>
            </div>
            <div class="section-actions">
              <el-button size="small" :loading="loading" @click="refreshVoiceLatency">刷新</el-button>
              <el-button size="small" type="danger" plain @click="resetVoiceLatency">清空样本</el-button>
            </div>
          </div>
        </template>
        <div class="latency-grid">
          <div><span>ASR</span><strong>P90 {{ latencyText(voiceLatency?.asr_ms.p90 ?? null) }}</strong><small>P50 {{ latencyText(voiceLatency?.asr_ms.p50 ?? null) }}</small></div>
          <div><span>首 token</span><strong>P90 {{ latencyText(voiceLatency?.first_token_ms.p90 ?? null) }}</strong><small>P50 {{ latencyText(voiceLatency?.first_token_ms.p50 ?? null) }}</small></div>
          <div><span>首音频</span><strong>P90 {{ latencyText(voiceLatency?.first_audio_ms.p90 ?? null) }}</strong><small>目标 ≤ {{ voiceLatency?.targets.first_audio_p90_ms ?? 1800 }} ms</small></div>
          <div><span>打断</span><strong>P90 {{ latencyText(voiceLatency?.interrupt_ms.p90 ?? null) }}</strong><small>目标 ≤ {{ voiceLatency?.targets.interrupt_p90_ms ?? 300 }} ms</small></div>
          <div><span>总耗时</span><strong>P90 {{ latencyText(voiceLatency?.total_ms.p90 ?? null) }}</strong><small>P50 {{ latencyText(voiceLatency?.total_ms.p50 ?? null) }}</small></div>
        </div>
        <div class="acceptance-row">
          <el-tag :type="voiceLatency?.acceptance.completed_turns_ready ? 'success' : 'info'">
            完成回合 {{ voiceLatency?.count ?? 0 }}/{{ voiceLatency?.targets.completed_turns ?? 20 }}
          </el-tag>
          <el-tag type="info">ASR 预取 {{ voiceLatency?.asr_prefetched_count ?? 0 }} 次</el-tag>
          <el-tag :type="voiceLatency?.acceptance.first_audio_samples_ready ? 'success' : 'info'">
            首音频样本 {{ voiceLatency?.first_audio_ms.count ?? 0 }}/{{ voiceLatency?.targets.first_audio_samples ?? 20 }}
          </el-tag>
          <el-tag :type="voiceLatency?.acceptance.first_audio_p90_pass ? 'success' : 'warning'">首音频 P90</el-tag>
          <el-tag :type="voiceLatency?.acceptance.interrupt_samples_ready ? 'success' : 'info'">
            打断样本 {{ voiceLatency?.interrupt_ms.count ?? 0 }}/{{ voiceLatency?.targets.interrupt_samples ?? 20 }}
          </el-tag>
          <el-tag :type="voiceLatency?.acceptance.interrupt_p90_pass ? 'success' : 'warning'">打断 P90</el-tag>
          <el-tag :type="voiceLatency?.acceptance.overall_pass ? 'success' : 'danger'">M2 总判定</el-tag>
        </div>
      </el-card>

      <div class="links">
        <el-button link type="primary" @click="router.push({ path: '/models', query: { tab: 'services' } })">
          管理模型与路由<el-icon class="link-arrow"><PhArrowRight /></el-icon>
        </el-button>
        <el-button link type="primary" @click="router.push({ path: '/personas', query: { tab: 'profile' } })">
          编辑人格<el-icon class="link-arrow"><PhArrowRight /></el-icon>
        </el-button>
        <el-button link type="primary" @click="router.push({ path: '/memory', query: { tab: 'library' } })">
          记忆库治理<el-icon class="link-arrow"><PhArrowRight /></el-icon>
        </el-button>
        <el-button link type="primary" @click="router.push({ path: '/memory', query: { tab: 'timeline' } })">
          历史时间线<el-icon class="link-arrow"><PhArrowRight /></el-icon>
        </el-button>
        <el-button link type="primary" @click="router.push({ path: '/devices', query: { tab: 'registry' } })">
          设备与现实能力<el-icon class="link-arrow"><PhArrowRight /></el-icon>
        </el-button>
      </div>
    </StateView>
  </section>
</template>

<style scoped>
.content { padding: var(--space-5) var(--space-6); display: grid; gap: var(--space-5); align-content: start; overflow-y: auto; }
.stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: var(--space-3); }
.voice-latency-card { border-radius: var(--radius-md); }
.links { display: grid; gap: var(--space-2); justify-items: start; }
.section-head { display: flex; justify-content: space-between; align-items: center; gap: var(--space-3); }
.section-head > div { display: grid; gap: 3px; }
.section-actions { display: flex; gap: var(--space-2); }
.section-head small { color: var(--muted); font-weight: 400; }
.latency-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: var(--space-3); }
.latency-grid > div { display: grid; gap: var(--space-1); padding: 10px; border: 1px solid var(--line); border-radius: var(--radius-md); }
.latency-grid span, .latency-grid small { color: var(--muted); font-size: var(--font-body-sm); }
.latency-grid strong { font-size: var(--font-h4); }
.acceptance-row { display: flex; flex-wrap: wrap; gap: var(--space-2); margin-top: var(--space-3); }
.link-arrow { vertical-align: -2px; margin-left: 2px; }
@media (max-width: 768px) {
  .content { padding: var(--space-4) var(--space-4) var(--space-6); }
}
</style>
