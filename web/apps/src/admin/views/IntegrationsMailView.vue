<script setup lang="ts">
import { useDraftGuard } from "../composables/useDraftGuard";
import PageHeader from "../components/ui/PageHeader.vue";
import { computed, inject, onMounted, ref } from "vue";
import { AdminApi } from "@aria/shared";
import { ElMessage } from "element-plus";

// 后端 GET 会把已保存的授权码替换成该掩码；提交时原样带回，由后端按当前配置还原。
const SECRET_MASK = "__ARIA_SECRET_CONFIGURED__DO_NOT_EDIT__";

interface MailConfig {
  enabled: boolean;
  smtp_host: string;
  smtp_port: number;
  smtp_use_ssl: boolean;
  imap_host: string;
  imap_port: number;
  address: string | null;
  display_name: string | null;
  secret_mode: "value" | "ref" | "none";
  secret_ref?: string | null;
  secret_value?: string | null;
  timeout_seconds: number;
  fetch_limit: number;
  [key: string]: unknown;
}

interface HubConfig {
  integrations?: { mail?: MailConfig };
  [key: string]: unknown;
}

const api = inject("adminApi") as AdminApi;
const emit = defineEmits<{ status: [text: string, error?: boolean] }>();

const current = ref<{ version: number; config: HubConfig } | null>(null);
const mail = ref<MailConfig | null>(null);
const loading = ref(false);
const saving = ref(false);
const testing = ref(false);

interface MailTestStep {
  name: string;
  ok: boolean;
  latency_ms: number;
  message: string;
  error_type: string | null;
}

interface MailTestResult {
  ok: boolean;
  steps: MailTestStep[];
  latency_ms: number;
  message: string;
}

const testResult = ref<MailTestResult | null>(null);
// 服务端是否已保存授权码：是则输入框留空表示"不修改"，只显示占位提示。
const secretStored = ref(false);
const stepLabels: Record<string, string> = {
  address: "邮箱地址",
  secret: "授权码解析",
  smtp_login: "SMTP 登录",
  imap_login: "IMAP 登录",
};

const authHint = computed(() => {
  const result = testResult.value;
  if (!result || result.ok) return "";
  const failed = result.steps.filter(step => !step.ok);
  if (!failed.length) return "";
  // 地址/授权码本身没填好时不必给账号侧的排查建议
  if (failed.every(step => step.error_type === "address_invalid" || step.error_type === "secret_unavailable")) return "";
  return "常见原因：QQ 邮箱未开启 IMAP/SMTP 服务、授权码错误或已失效、同一账号短时间内多次登录被限频。请到 QQ 邮箱「设置 → 账号」开启 IMAP/SMTP 并重新生成授权码，粘贴时不要带空格；刚连续失败多次的话，等几分钟再测。";
});

function defaultMail(): MailConfig {
  return {
    enabled: false,
    smtp_host: "smtp.qq.com",
    smtp_port: 465,
    smtp_use_ssl: true,
    imap_host: "imap.qq.com",
    imap_port: 993,
    address: null,
    display_name: null,
    secret_mode: "none",
    secret_ref: null,
    secret_value: null,
    timeout_seconds: 15,
    fetch_limit: 10,
  };
}

function normalize(config: MailConfig | undefined): MailConfig {
  const merged = { ...defaultMail(), ...config };
  const stored = merged.secret_value === SECRET_MASK || Boolean(merged.secret_ref);
  return {
    ...merged,
    // 掩码只在提交时回传，输入框保持空白，避免把占位符当成授权码显示
    secret_value: merged.secret_value === SECRET_MASK ? null : merged.secret_value,
    secret_mode: merged.secret_ref ? "ref" : stored ? "value" : "none",
  };
}

function rememberSecretState(config: MailConfig | undefined) {
  secretStored.value = config?.secret_value === SECRET_MASK || Boolean(config?.secret_ref);
}

function clonePlain<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

const savedInput = ref("");
const readInput = () => JSON.stringify({ mail: mail.value });
const { dirty, markSaved, confirmDiscard } = useDraftGuard(readInput, () => {
  const restored = JSON.parse(savedInput.value); mail.value = restored.mail;
}, to => to.path === "/admin/integrations" && to.query.tab === "mail");
function rememberDraft() { savedInput.value = readInput(); markSaved(); }
async function discardDraft() { await confirmDiscard(false); }
async function load() {
  loading.value = true;
  try {
    current.value = await api.request<{ version: number; config: HubConfig }>("/api/v1/admin/config/current");
    rememberSecretState(current.value.config.integrations?.mail);
    mail.value = normalize(clonePlain(current.value.config.integrations?.mail));
    rememberDraft();
  } catch (error) {
    emit("status", error instanceof Error ? error.message : "邮件配置加载失败", true);
  } finally {
    loading.value = false;
  }
}

async function save() {
  if (saving.value) return;
  if (!mail.value || !current.value) return;
  if (mail.value.enabled) {
    if (!mail.value.address?.trim()) {
      ElMessage.warning("启用邮件助手前必须填写邮箱地址");
      return;
    }
    const secretReady =
      (mail.value.secret_mode === "value" && (mail.value.secret_value?.trim() || secretStored.value)) ||
      (mail.value.secret_mode === "ref" && mail.value.secret_ref);
    if (!secretReady) {
      ElMessage.warning("启用邮件助手前必须配置授权码");
      return;
    }
  }
  saving.value = true;
  try {
    const cleaned = cleanedMail();
    if (!cleaned) return;
    const config = clonePlain(current.value.config);
    if (!config.integrations) config.integrations = {};
    config.integrations.mail = cleaned;
    current.value = await api.request<{ version: number; config: HubConfig }>("/api/v1/admin/config/current", {
      method: "PUT",
      body: JSON.stringify(config),
    });
    mail.value = normalize(clonePlain(current.value.config.integrations?.mail));
    rememberSecretState(current.value.config.integrations?.mail);
    rememberDraft();
    emit("status", `邮件配置已保存，配置版本 ${current.value.version}`);
    ElMessage.success("保存成功，已即时生效");
  } catch (error) {
    emit("status", error instanceof Error ? error.message : "保存失败", true);
  } finally {
    saving.value = false;
  }
}

function cleanedMail(): MailConfig | null {
  if (!mail.value) return null;
  const { secret_mode, ...rest } = mail.value;
  const cleaned = JSON.parse(JSON.stringify(rest)) as MailConfig;
  if (secret_mode === "value") {
    cleaned.secret_ref = null;
    const typed = cleaned.secret_value?.trim();
    // 留空且服务端已有授权码时回传掩码，后端按当前配置还原，避免误清空
    cleaned.secret_value = typed ? typed : secretStored.value ? SECRET_MASK : null;
  } else if (secret_mode === "ref" && cleaned.secret_ref) {
    cleaned.secret_value = null;
  } else {
    cleaned.secret_value = null;
    cleaned.secret_ref = null;
  }
  return cleaned;
}

async function testConnection() {
  if (testing.value) return;
  if (!mail.value) return;
  if (!mail.value.address?.trim()) {
    ElMessage.warning("请先填写邮箱地址");
    return;
  }
  testing.value = true;
  testResult.value = null;
  try {
    const config = cleanedMail();
    if (!config) return;
    testResult.value = await api.request<MailTestResult>("/api/v1/admin/config/integrations/mail/test", {
      method: "POST",
      body: JSON.stringify({ config }),
    });
    if (testResult.value.ok) ElMessage.success(testResult.value.message);
    else ElMessage.error(testResult.value.message);
  } catch (error) {
    emit("status", error instanceof Error ? error.message : "邮件连接测试失败", true);
  } finally {
    testing.value = false;
  }
}

onMounted(load);
</script>

<template>
  <section v-loading="loading" class="content admin-page">
    <PageHeader>
      <template #description>SMTP 发送与 IMAP 收取。授权码（非登录密码）走 secret 双模式；发送必须经 Chat 卡片用户确认，模型无法自行发出邮件。</template>
      <template #actions><div class="hero-actions">
        <el-tag v-if="dirty" type="warning" effect="plain">有未保存修改</el-tag><el-button v-if="dirty" :disabled="saving" @click="discardDraft">放弃修改</el-button><el-button :disabled="saving" :loading="testing" @click="testConnection">测试连接</el-button><el-button type="primary" :disabled="!dirty" :loading="saving" @click="save">保存并生效</el-button>
        <el-switch v-if="mail" v-model="mail.enabled" active-text="启用" />
      </div></template>
    </PageHeader>

    <div v-if="mail" class="panel">
      <div class="panel-head"><div><h2>账号与协议</h2><p>QQ 邮箱等需要在邮箱设置中开启 SMTP/IMAP 并生成授权码。</p></div></div>
      <div class="form-grid">
        <label><span>邮箱地址</span><el-input v-model="mail.address" placeholder="you@example.com" autocomplete="off" /></label>
        <label><span>发件显示名</span><el-input v-model="mail.display_name" placeholder="Aria" /></label>
        <label><span>SMTP 服务器</span><el-input v-model="mail.smtp_host" placeholder="smtp.qq.com" /></label>
        <label><span>SMTP 端口</span><el-input-number v-model="mail.smtp_port" :min="1" :max="65535" /></label>
        <label><span>SMTP SSL</span><el-switch v-model="mail.smtp_use_ssl" /></label>
        <label><span>IMAP 服务器</span><el-input v-model="mail.imap_host" placeholder="imap.qq.com" /></label>
        <label><span>IMAP 端口</span><el-input-number v-model="mail.imap_port" :min="1" :max="65535" /></label>
        <label><span>授权码保存方式</span><el-select v-model="mail.secret_mode"><el-option label="后台直接保存" value="value" /><el-option label="环境变量引用" value="ref" /><el-option label="暂不配置" value="none" /></el-select></label>
        <label v-if="mail.secret_mode === 'value'"><span>授权码</span><el-input v-model="mail.secret_value" type="password" show-password autocomplete="new-password" :placeholder="secretStored ? '已保存，留空表示不修改' : 'QQ 邮箱授权码（16 位，非登录密码）'" /></label>
        <label v-else-if="mail.secret_mode === 'ref'"><span>环境变量引用</span><el-input v-model="mail.secret_ref" placeholder="env:ARIA_MAIL_SECRET" /></label>
        <label><span>超时（秒）</span><el-input-number v-model="mail.timeout_seconds" :min="3" :max="60" /></label>
        <label><span>收取摘要条数</span><el-input-number v-model="mail.fetch_limit" :min="1" :max="50" /></label>
      </div>
      <div class="panel-note">邮件读取与发送均为云端操作，聊天工具仅在 L1 会话挂载；L2 私密会话不外发。发送前必须经用户在完整预览卡片上点击确认。</div>
      <div v-if="testResult" class="test-result">
        <div v-for="step in testResult.steps" :key="step.name" class="test-step">
          <el-tag :type="step.ok ? 'success' : 'danger'" size="small" effect="plain">{{ step.ok ? "通过" : "失败" }}</el-tag>
          <span class="test-step-name">{{ stepLabels[step.name] ?? step.name }}</span>
          <span class="test-step-message">{{ step.message }}（{{ Math.round(step.latency_ms) }} ms）</span>
        </div>
        <div class="test-summary" :class="testResult.ok ? 'ok' : 'bad'">{{ testResult.message }} · 总耗时 {{ Math.round(testResult.latency_ms) }} ms</div>
        <div v-if="authHint" class="test-hint">{{ authHint }}</div>
      </div>
    </div>
  </section>
</template>

<style scoped>
.content { padding: 20px 24px 28px; display: grid; gap: 16px; align-content: start; overflow-y: auto; }
.panel { background: var(--panel); border: 1px solid var(--line); border-radius: 14px; padding: 18px; display: grid; gap: 14px; }
.panel-note { margin: 0; }
.test-result { display: grid; gap: 8px; border-top: 1px dashed var(--line); padding-top: 12px; }
.test-step { display: flex; align-items: center; gap: 10px; font-size: 12px; }
.test-step-name { color: var(--muted); min-width: 72px; }
.test-step-message { color: var(--text, inherit); }
.test-summary { font-size: 12px; font-weight: 600; }
.test-summary.ok { color: var(--el-color-success, #67c23a); }
.test-summary.bad { color: var(--el-color-danger, #f56c6c); }
.test-hint { font-size: 12px; line-height: 1.6; color: var(--muted); background: var(--el-color-warning-light-9, rgba(230, 162, 60, 0.08)); border-radius: 8px; padding: 8px 10px; }
.panel-head h2 { font-size: 15px; }
.form-grid { display: grid; grid-template-columns: repeat(3, minmax(180px, 1fr)); gap: 14px; }
.form-grid label { display: grid; gap: 6px; color: var(--muted); font-size: 11px; }
@media (max-width: 1000px) { .form-grid { grid-template-columns: repeat(2, minmax(160px, 1fr)); } }
@media (max-width: 720px) { .content { padding: 14px; } .hero { flex-direction: column; align-items: flex-start; } .form-grid { grid-template-columns: 1fr; } }
</style>
