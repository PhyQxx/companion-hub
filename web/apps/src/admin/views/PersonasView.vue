<script setup lang="ts">
import PageHeader from "../components/ui/PageHeader.vue";
import DataTable from "../components/ui/DataTable.vue";
import { computed, inject, onMounted, reactive, ref } from "vue";
import { AdminApi } from "@aria/shared";
import { ElMessageBox } from "element-plus";
import { useRoute } from "vue-router";
import { PhStar, PhX } from "@phosphor-icons/vue";
import ProactiveTopicsView from "./ProactiveTopicsView.vue";
import StateView from "../components/ui/StateView.vue";
import StatCard from "../components/ui/StatCard.vue";

interface PersonaConfig {
  schema_version: number;
  name: string;
  identity: string;
  system_prompt: string;
  speaking_style: string;
  relationship: string;
  boundaries: string[];
  default_emotion: string;
  expression_map: Record<string, string>;
  voice_profile: string | null;
  profile?: Record<string, string>;
}
interface VersionRow {
  version: number;
  status: string;
  content_hash: string;
  created_by: string;
  created_at: string;
  rollback_from_version?: number | null;
}

// Persona 管理：人格定义表单 + 版本历史（草稿/发布/回滚）。
// 表单与后端 PersonaConfig 字段一一对应；表情映射是 JSON 编辑。
const api = inject("adminApi") as AdminApi;
const route = useRoute();
const activeTab = computed(() => String(route.query.tab ?? "profile"));
const emit = defineEmits<{ status: [text: string, error?: boolean] }>();

const current = ref<{ version: number; published_at: string; persona: PersonaConfig } | null>(null);
const loading = ref(false);
const errorText = ref<string | null>(null);
// 表单校验：名称必填；其余字段按需补充
const rules = {
  name: [{ required: true, message: "请填写角色名称", trigger: "blur" }],
};
const versions = ref<VersionRow[]>([]);
const form = reactive<PersonaConfig>({
  schema_version: 1,
  name: "",
  identity: "",
  system_prompt: "",
  speaking_style: "",
  relationship: "",
  boundaries: [],
  default_emotion: "neutral",
  expression_map: {},
  voice_profile: null,
});
const emotionLabels: Record<string, string> = {
  neutral: "平静",
  happy: "开心",
  sad: "难过",
  angry: "生气",
  surprised: "惊讶",
  thinking: "思考",
  concerned: "关切",
};
interface EmotionMeta {
  key: string;
  label: string;
  emoji: string;
  color: string;
  custom?: boolean;
}
// 情绪卡片元数据：emoji 与颜色让映射一目了然；key 必须与后端 Emotion 字面量一致
const emotionMetas: EmotionMeta[] = [
  { key: "neutral", label: "平静", emoji: "😌", color: "#8a94a6" },
  { key: "happy", label: "开心", emoji: "😄", color: "#e8a23d" },
  { key: "sad", label: "难过", emoji: "😢", color: "#5b8def" },
  { key: "angry", label: "生气", emoji: "😠", color: "#e24b54" },
  { key: "surprised", label: "惊讶", emoji: "😮", color: "#9a6df2" },
  { key: "thinking", label: "思考", emoji: "🤔", color: "#2fa6a0" },
  { key: "concerned", label: "关切", emoji: "🥺", color: "#d97b93" },
];
const mapMode = ref<"visual" | "json">("visual");
function parseExpressionMap(): Record<string, string> | null {
  try {
    const value = JSON.parse(expressionMapText.value || "{}");
    if (value && typeof value === "object" && !Array.isArray(value)) {
      return value as Record<string, string>;
    }
  } catch {
    // 落到下面的 null，由调用方提示
  }
  return null;
}
const visualMap = computed(() => parseExpressionMap() ?? {});
const emotionCards = computed<EmotionMeta[]>(() => [
  ...emotionMetas,
  ...Object.keys(visualMap.value)
    .filter((key) => !emotionMetas.some((meta) => meta.key === key))
    .map((key) => ({ key, label: key, emoji: "❓", color: "#8a94a6", custom: true })),
]);
function setMapping(key: string, value: string) {
  const current = { ...(parseExpressionMap() ?? {}) };
  if (value) current[key] = value;
  else delete current[key];
  expressionMapText.value = JSON.stringify(current, null, 2);
}
async function removeCustomEmotion(key: string) {
  try {
    await ElMessageBox.confirm(`移除自定义情绪「${key}」的映射？`, "确认移除", {
      type: "warning",
      confirmButtonText: "移除",
      cancelButtonText: "取消",
    });
  } catch {
    return;
  }
  setMapping(key, "");
}
function fillIdentityMappings() {
  const current = { ...(parseExpressionMap() ?? {}) };
  for (const meta of emotionMetas) {
    if (!current[meta.key]) current[meta.key] = meta.key;
  }
  expressionMapText.value = JSON.stringify(current, null, 2);
}
function switchMapMode(mode: "visual" | "json") {
  if (mode === "visual" && !parseExpressionMap()) {
    emit("status", "表情映射 JSON 无效，修正后才能回到可视化模式", true);
    return;
  }
  mapMode.value = mode;
}
const statusLabels: Record<string, string> = {
  published: "已发布",
  draft: "草稿",
  superseded: "已废止",
};
const boundariesText = ref("");
const expressionMapText = ref("{}");
// 档案基线：key 与记忆库助手事实 fact_key 对齐，对话中用户明确告知的值会覆盖这里
const profileFields: Array<{ key: string; label: string; placeholder: string }> = [
  { key: "profile.height", label: "身高", placeholder: "例如 165 厘米" },
  { key: "profile.weight", label: "体重", placeholder: "例如 50 公斤" },
  { key: "profile.birthday", label: "生日", placeholder: "例如 5月20日" },
  { key: "profile.name", label: "名字", placeholder: "例如 小星" },
  { key: "profile.nickname", label: "昵称", placeholder: "例如 星星" },
  { key: "profile.measurements", label: "三围", placeholder: "例如 90-60-88" },
];
const profileValues = reactive<Record<string, string>>({});

async function load() {
  loading.value = true;
  errorText.value = null;
  try {
    const [snapshot, history] = await Promise.all([
      api.request<typeof current.value>("/api/v1/admin/personas/current"),
      api.request<VersionRow[]>("/api/v1/admin/personas/versions"),
    ]);
    current.value = snapshot;
    versions.value = history;
    Object.assign(form, snapshot?.persona);
    boundariesText.value = form.boundaries.join("\n");
    expressionMapText.value = JSON.stringify(form.expression_map ?? {}, null, 2);
    for (const field of profileFields) {
      profileValues[field.key] = snapshot?.persona?.profile?.[field.key] ?? "";
    }
  } catch (error) {
    const message = error instanceof Error ? error.message : "加载失败";
    errorText.value = message;
    emit("status", message, true);
  } finally {
    loading.value = false;
  }
}

function collect(): PersonaConfig {
  let expressionMap: Record<string, string>;
  try {
    expressionMap = JSON.parse(expressionMapText.value || "{}") as Record<string, string>;
  } catch {
    throw new Error("表情映射必须是有效 JSON");
  }
  const profile: Record<string, string> = {};
  for (const field of profileFields) {
    const value = (profileValues[field.key] ?? "").trim();
    if (value) profile[field.key] = value;
  }
  for (const [key, value] of Object.entries(form.profile ?? {})) {
    // 保留非预设槽位的自定义档案键
    if (!profileFields.some((field) => field.key === key) && value) profile[key] = value;
  }
  return {
    ...form,
    boundaries: boundariesText.value.split("\n").map((line) => line.trim()).filter(Boolean),
    expression_map: expressionMap,
    voice_profile: form.voice_profile || null,
    profile,
  };
}

const savingDraft = ref(false);
async function saveDraft() {
  if (savingDraft.value) return;
  savingDraft.value = true;
  try {
    const candidate = collect();
    await api.request("/api/v1/admin/personas/validate", {
      method: "POST",
      body: JSON.stringify(candidate),
    });
    const draft = await api.request<VersionRow & { persona: PersonaConfig }>(
      "/api/v1/admin/personas/versions",
      {
        method: "POST",
        body: JSON.stringify(candidate),
      },
    );
    emit("status", `草稿 v${draft.version} 已保存，发布后生效`);
    // 草稿尚未发布，/current 仍指向旧发布版；表单必须保持刚保存的草稿
    // 内容，只刷新版本列表，否则编辑内容会被旧发布版覆盖回默认值。
    Object.assign(form, draft.persona);
    boundariesText.value = draft.persona.boundaries.join("\n");
    expressionMapText.value = JSON.stringify(draft.persona.expression_map ?? {}, null, 2);
    for (const field of profileFields) {
      profileValues[field.key] = draft.persona.profile?.[field.key] ?? "";
    }
    versions.value = await api.request<VersionRow[]>("/api/v1/admin/personas/versions");
  } catch (error) {
    emit("status", error instanceof Error ? error.message : "保存失败", true);
  } finally { savingDraft.value = false; }
}

async function publish(version: number) {
  try {
    await ElMessageBox.confirm(`发布人格草稿 v${version}？`, "确认发布", { type: "warning", confirmButtonText: "发布", cancelButtonText: "取消" });
  } catch {
    return;
  }
  try {
    await api.request(`/api/v1/admin/personas/versions/${version}/publish`, { method: "POST" });
    emit("status", `人格 v${version} 已发布`);
    await load();
  } catch (error) {
    emit("status", error instanceof Error ? error.message : "发布失败", true);
  }
}

async function rollback(version: number) {
  try {
    await ElMessageBox.confirm(`回滚到人格 v${version}？`, "确认回滚", { type: "warning", confirmButtonText: "回滚", cancelButtonText: "取消" });
  } catch {
    return;
  }
  try {
    const result = await api.request<{ version: number }>(
      `/api/v1/admin/personas/versions/${version}/rollback`,
      { method: "POST" },
    );
    emit("status", `已创建回滚版本 v${result.version}`);
    await load();
  } catch (error) {
    emit("status", error instanceof Error ? error.message : "回滚失败", true);
  }
}

onMounted(load);
</script>

<template>
  <section class="content admin-page">
    <PageHeader>
      <template v-if="activeTab !== 'versions'" #actions><el-button type="primary" :loading="savingDraft" :disabled="loading" @click="saveDraft">校验并保存草稿</el-button></template>
    </PageHeader>
    <StateView :loading="loading" :error="errorText" empty-text="暂无人格配置，请先保存草稿" @retry="load">
      <template v-if="current">
    <div class="stats">
      <StatCard label="当前版本" :value="`v${current.version}`" />
      <StatCard label="角色名称" :value="form.name || '—'" />
      <StatCard label="默认情绪" :value="emotionLabels[form.default_emotion] ?? form.default_emotion" />
    </div>

    <div v-if="activeTab !== 'versions'" class="panel">
      <h2>人格定义</h2>
      <p class="hint">保存只产生草稿，发布后才会用于新对话轮次。</p>
      <div class="fields">
        <el-form :model="form" :rules="rules" label-position="top" class="fields-form" @submit.prevent>
          <el-form-item v-if="activeTab === 'profile'" label="名称" prop="name"><el-input v-model="form.name" maxlength="80" show-word-limit /></el-form-item>
          <el-form-item v-if="activeTab === 'profile'" label="身份定位" class="wide"><el-input v-model="form.identity" type="textarea" :rows="3" /></el-form-item>
          <el-form-item v-if="activeTab === 'style'" label="核心提示词" class="wide"><el-input v-model="form.system_prompt" type="textarea" :rows="6" /></el-form-item>
          <el-form-item v-if="activeTab === 'style'" label="表达风格"><el-input v-model="form.speaking_style" type="textarea" :rows="3" /></el-form-item>
          <el-form-item v-if="activeTab === 'profile'" label="与用户的关系"><el-input v-model="form.relationship" type="textarea" :rows="3" /></el-form-item>
          <el-form-item v-if="activeTab === 'boundaries'" label="行为边界（每行一条）" class="wide"><el-input v-model="boundariesText" type="textarea" :rows="8" /></el-form-item>
          <el-form-item v-if="activeTab === 'style' || activeTab === 'motion'" label="声音配置标识"><el-input v-model="form.voice_profile" placeholder="可选" /></el-form-item>
        </el-form>
      </div>
      <div v-if="activeTab === 'motion'" class="motion-section">
        <div class="motion-head">
          <h3>情绪 → 表情映射</h3>
          <div class="motion-actions">
            <el-button size="small" @click="fillIdentityMappings">一键同名映射</el-button>
            <el-radio-group :model-value="mapMode" size="small" @update:model-value="switchMapMode($event as 'visual' | 'json')">
              <el-radio-button value="visual">可视化</el-radio-button>
              <el-radio-button value="json">JSON</el-radio-button>
            </el-radio-group>
          </div>
        </div>
        <p class="hint">对话判定为某种情绪时触发表情切换；未映射的情绪不切换表情。点击 ★ 设置默认情绪，模型无法判断情绪时使用。</p>
        <div v-if="mapMode === 'visual'" class="emotion-grid">
          <article
            v-for="meta in emotionCards"
            :key="meta.key"
            class="emotion-card"
            :class="{ 'is-default': form.default_emotion === meta.key, 'is-unmapped': !visualMap[meta.key], 'is-custom': meta.custom }"
            :style="{ '--emotion-color': meta.color }"
          >
            <header class="emotion-head">
              <span class="emotion-emoji">{{ meta.emoji }}</span>
              <span class="emotion-names">
                <strong>{{ meta.label }}</strong>
                <small>{{ meta.key }}</small>
              </span>
              <button
                type="button"
                class="emotion-star"
                :aria-label="form.default_emotion === meta.key ? '当前默认情绪' : '设为默认情绪'"
                :title="form.default_emotion === meta.key ? '当前默认情绪' : '设为默认情绪'"
                @click="form.default_emotion = meta.key"
              ><PhStar :weight="form.default_emotion === meta.key ? 'fill' : 'regular'" /></button>
            </header>
            <el-input
              :model-value="visualMap[meta.key] ?? ''"
              size="small"
              clearable
              placeholder="未映射"
              @update:model-value="setMapping(meta.key, $event)"
            />
            <footer class="emotion-flow">
              <span class="arrow">→</span>
              <span v-if="visualMap[meta.key]" class="flow-chip">{{ visualMap[meta.key] }}</span>
              <span v-else class="flow-none">对话中不切换表情</span>
            </footer>
            <button
              v-if="meta.custom"
              type="button"
              class="emotion-remove"
              aria-label="移除该自定义情绪"
              title="移除该自定义情绪"
              @click="removeCustomEmotion(meta.key)"
            ><PhX /></button>
          </article>
        </div>
        <template v-else>
          <el-input v-model="expressionMapText" type="textarea" :rows="8" spellcheck="false" />
          <el-alert v-if="!parseExpressionMap()" title="JSON 格式无效，无法保存" type="error" :closable="false" />
        </template>
      </div>
      <div v-if="activeTab === 'profile'" class="profile-section">
        <h3>档案基线</h3>
        <p class="hint">身高、生日等稳定属性的默认值；对话中用户明确告知的新值会自动覆盖这里（进记忆库）。</p>
        <div class="profile-grid">
          <label v-for="field in profileFields" :key="field.key">{{ field.label }}<el-input v-model="profileValues[field.key]" :placeholder="field.placeholder" clearable /></label>
        </div>
      </div>

    </div>

    <ProactiveTopicsView v-if="activeTab === 'boundaries'" @status="(text: string, error?: boolean) => emit('status', text, error)" />

    <div v-if="activeTab === 'versions'" class="panel">
      <h2>版本历史</h2>
      <DataTable :data="versions" style="width:100%">
        <el-table-column label="版本" width="120">
          <template #default="{ row }"><strong>v{{ row.version }}</strong><small v-if="row.rollback_from_version">↩ v{{ row.rollback_from_version }}</small></template>
        </el-table-column>
        <el-table-column label="状态" width="120">
          <template #default="{ row }"><el-tag :type="row.status === 'published' ? 'success' : row.status === 'draft' ? 'warning' : 'info'">{{ statusLabels[row.status] ?? row.status }}</el-tag></template>
        </el-table-column>
        <el-table-column prop="created_by" label="创建人" min-width="140" />
        <el-table-column label="时间" min-width="180"><template #default="{ row }">{{ new Date(row.created_at).toLocaleString() }}</template></el-table-column>
        <el-table-column label="操作" width="150"><template #default="{ row }"><el-button v-if="row.status === 'draft'" type="primary" size="small" @click="publish(row.version)">发布</el-button><el-button v-else size="small" @click="rollback(row.version)">回滚到此版</el-button></template></el-table-column>
      </DataTable>
    </div>
      </template>
    </StateView>
  </section>
</template>

<style scoped>
.content { padding: 20px 24px; display: grid; gap: 16px; align-content: start; overflow-y: auto; }
.stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 12px; }
.panel { background: var(--panel); border: 1px solid var(--line); border-radius: 12px; padding: 16px; display: grid; gap: 12px; }
.panel h2 { margin: 0; font-size: 15px; }
.hint { color: var(--muted); font-size: 12px; margin: 0; }
.fields { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
.fields-form { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
.fields-form :deep(.el-form-item.wide) { grid-column: 1 / -1; }
.fields-form :deep(.el-form-item) { margin-bottom: 0; }
.fields-form :deep(.el-form-item__label) { color: var(--muted); font-size: var(--font-body-sm); }
.profile-section { display: grid; gap: 8px; padding-top: 4px; border-top: 1px dashed var(--line); }
.profile-section h3 { margin: 0; font-size: 13px; }
.profile-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 12px; }
.profile-grid label { display: grid; gap: 6px; font-size: 12px; color: var(--muted); }
.row { display: flex; gap: 10px; }
.motion-section { display: grid; gap: 10px; padding-top: 4px; border-top: 1px dashed var(--line); }
.motion-head { display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap; }
.motion-head h3 { margin: 0; font-size: 13px; }
.motion-actions { display: flex; gap: 8px; align-items: center; }
.emotion-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(190px, 1fr)); gap: 10px; }
.emotion-card {
  position: relative;
  display: grid;
  gap: 8px;
  align-content: start;
  padding: 10px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: linear-gradient(180deg, color-mix(in srgb, var(--emotion-color) 8%, var(--panel)), var(--panel));
}
.emotion-card.is-default { border-color: var(--emotion-color); box-shadow: inset 0 0 0 1px var(--emotion-color); }
.emotion-card.is-unmapped { border-style: dashed; opacity: 0.78; }
.emotion-head { display: flex; align-items: center; gap: 8px; }
.emotion-emoji { font-size: 22px; line-height: 1; }
.emotion-names { flex: 1; display: grid; line-height: 1.25; }
.emotion-names strong { font-size: 13px; }
.emotion-names small { color: var(--muted); font-size: 10px; font-family: ui-monospace, monospace; }
.emotion-star { display: grid; place-items: center; border: none; background: none; cursor: pointer; padding: 2px; font-size: 15px; color: var(--line); }
.emotion-star:hover { color: var(--el-color-warning); }
.emotion-card.is-default .emotion-star { color: var(--el-color-warning); }
.emotion-remove {
  position: absolute;
  top: 6px;
  right: 6px;
  width: 18px;
  height: 18px;
  border: none;
  border-radius: 50%;
  background: var(--line);
  color: var(--muted);
  display: grid;
  place-items: center;
  font-size: 11px;
  cursor: pointer;
}
.emotion-remove:hover { background: var(--danger); color: #fff; }
.emotion-card.is-custom .emotion-star { display: none; }
.emotion-flow { display: flex; align-items: center; gap: 6px; min-height: 18px; font-size: 11px; }
.emotion-flow .arrow { color: var(--emotion-color); font-weight: 600; }
.flow-chip {
  padding: 1px 8px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--emotion-color) 14%, var(--panel));
  color: color-mix(in srgb, var(--emotion-color) 70%, var(--text));
  font-family: ui-monospace, monospace;
  font-size: 11px;
  word-break: break-all;
}
.flow-none { color: var(--muted); }
small { color: var(--muted); display: block; font-size: var(--font-caption); }
@media (max-width: 720px) { .fields, .fields-form { grid-template-columns: 1fr; } .profile-grid { grid-template-columns: 1fr; } }
</style>
