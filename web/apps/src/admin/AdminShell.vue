<script setup lang="ts">
import zhCn from "element-plus/es/locale/lang/zh-cn";
import ModuleTabs from "./components/ui/ModuleTabs.vue";
import DeploymentInfo from "../DeploymentInfo.vue";
import { computed, provide, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { AdminApi, ChatApi } from "@aria/shared";
import {
  adminModules,
  defaultModulePath,
  findModuleForRole,
  groupsForRole,
  isOwner,
  tabsFor,
} from "./admin-navigation";

// 管理后台外壳（并入主应用）：SSO 会话鉴权 + 侧栏导航 + 路由视图。
// 子视图通过 inject("adminApi") 拿到已鉴权的客户端实例。
// 会话令牌来自 pnkx SSO 登录（回调页写入 localStorage.ariaChatToken）。
// 多用户：/auth/me 返回 role——业主见全局配置；成员只见个人数据模块
// （后端 Admin 分级鉴权为准，导航仅收敛入口与拦截越权深链）。
const api = new AdminApi();
api.token = localStorage.getItem("ariaChatToken") ?? "";
const connected = ref(false);
const statusText = ref("");
const statusError = ref(false);
const operationText = ref("");
const operationError = ref(false);
const role = ref<string>("");
const displayName = ref<string>("");

provide("adminApi", api);
provide("adminRole", role);

const route = useRoute();
const router = useRouter();
const normalizedPath = computed(() => {
  const path = route.path.replace(/\/$/, "");
  return path === "/admin/timeline" ? "/admin/memory" : path;
});
const activeModule = computed(() => findModuleForRole(normalizedPath.value, role.value));
// 成员打开仅业主模块的深链：显示无权限提示而不是静默跳转
const deniedModule = computed(() => {
  if (!connected.value || isOwner(role.value)) return null;
  return adminModules.find((item) => item.path === normalizedPath.value && item.requiresOwner) ?? null;
});
const heading = computed(() => activeModule.value?.label ?? "管理后台");
const visibleTabs = computed(() => (activeModule.value ? tabsFor(activeModule.value, role.value) : []));
const activeTab = computed(() => String(route.query.tab ?? visibleTabs.value[0]?.key ?? ""));

function ensureActiveTab() {
  // 成员落在 /admin（overview 仅业主）：跳到首个可见模块
  if (connected.value && !isOwner(role.value) && normalizedPath.value === "/admin") {
    void router.replace({ path: defaultModulePath(role.value), query: route.query });
    return;
  }
  if (!activeModule.value || deniedModule.value) return;
  const valid = visibleTabs.value.some((tab) => tab.key === route.query.tab);
  if (!valid) {
    const first = visibleTabs.value[0];
    if (first) void router.replace({ path: activeModule.value.path, query: { ...route.query, tab: first.key } });
  }
}

watch(() => [normalizedPath.value, route.query.tab, role.value], ensureActiveTab, { flush: "post" });
void router.isReady().then(ensureActiveTab);

function openModule(path: string, tab: string) {
  void router.push({ path, query: { tab } });
}

function openTab(tab: string) {
  if (!activeModule.value) return;
  void router.push({ path: activeModule.value.path, query: { ...route.query, tab, section: undefined } });
}

function setStatus(text: string, error = false) {
  operationText.value = text;
  operationError.value = error;
}
watch(() => [route.path, route.query.tab], () => { operationText.value = ""; });

interface MeResponse {
  user: { display_name: string; role: string };
}

async function connect() {
  try {
    const me = await api.request<MeResponse>("/api/v1/auth/me");
    role.value = me.user.role;
    displayName.value = me.user.display_name;
    connected.value = true;
    statusError.value = false;
    statusText.value = (
      isOwner(role.value)
        ? `已连接 · ${displayName.value}（业主）`
        : `已连接 · ${displayName.value}（成员）`
    );
  } catch (error) {
    connected.value = false;
    statusText.value = "会话失效或连接失败，请重新登录";
    statusError.value = true;
  }
}

// 会话缺失/失效：账号密码登录，或跳 pnkx SSO 重新建立（回调落回本应用根）
const chatApi = new ChatApi();
const loginUsername = ref("");
const loginPassword = ref("");
const loginBusy = ref(false);
const ssoEnabled = ref(false);

async function loginWithPassword() {
  if (!loginPassword.value || loginBusy.value) return;
  loginBusy.value = true;
  try {
    const session = await chatApi.login(
      loginPassword.value,
      loginUsername.value.trim() || null,
    );
    api.token = session.access_token;
    localStorage.setItem("ariaChatToken", session.access_token);
    loginPassword.value = "";
    await connect();
  } catch (error) {
    statusText.value = "登录失败，请检查用户名和密码后重试";
    statusError.value = true;
  } finally {
    loginBusy.value = false;
  }
}

function loginWithPnkx() {
  window.location.href = "/api/v1/auth/sso/login";
}

function backToMyModules() {
  void router.push({ path: defaultModulePath(role.value) });
}

const navGroups = computed(() => groupsForRole(role.value));

if (api.token) void connect();
else {
  statusText.value = "请登录后进入管理后台";
  api.ssoStatus()
    .then((data) => {
      ssoEnabled.value = data.enabled === true;
    })
    .catch(() => {
      ssoEnabled.value = false;
    });
}
</script>

<template>
  <el-config-provider :locale="zhCn">
  <div v-if="!connected" class="auth">
    <el-card class="card" shadow="never">
      <h1>Aria 管理后台</h1>
      <form class="login-form" @submit.prevent="loginWithPassword">
        <label for="admin-username">用户名</label>
        <el-input id="admin-username" v-model="loginUsername" placeholder="用户名（未设置可留空）" autocomplete="username" />
        <label for="admin-password">密码</label>
        <el-input id="admin-password"
          v-model="loginPassword"
          type="password"
          placeholder="密码"
          autocomplete="current-password"
          show-password
        />
        <el-button type="primary" native-type="submit" :disabled="loginBusy || !loginPassword" :loading="loginBusy">登录</el-button>
      </form>
      <template v-if="ssoEnabled">
        <div class="login-divider"><span>或</span></div>
        <el-button @click="loginWithPnkx">使用 pnkx 账号登录</el-button>
      </template>
      <p v-if="statusText" class="status" :class="{ error: statusError }">{{ statusText }}</p>
    </el-card>
  </div>

  <div v-else class="shell admin-shell">
    <aside>
      <div class="brand"><span class="brand-mark">A</span><span>Aria Hub</span></div>
      <nav class="side-menu" aria-label="管理后台导航">
        <section v-for="group in navGroups" :key="group.group" class="nav-group">
          <p>{{ group.group }}</p>
          <button
            v-for="item in group.items"
            :key="item.key"
            type="button"
            :class="{ active: item.path === normalizedPath }"
            :aria-current="item.path === normalizedPath ? 'page' : undefined"
            @click="openModule(item.path, tabsFor(item, role)[0]?.key ?? '')"
          >{{ item.label }}</button>
        </section>
      </nav>
      <div class="privacy-note"><span class="dot"></span>{{ statusText }}</div>
      <DeploymentInfo />
    </aside>
    <main>
      <header class="topbar">
        <h1>{{ heading }}</h1>
        <span class="status" :class="{ error: statusError }">{{ statusText }}</span>
      </header>
      <div v-if="deniedModule" class="route-content denied">
        <el-card class="card" shadow="never">
          <h2>需要业主权限</h2>
          <p class="hint">「{{ deniedModule.label }}」属于中枢全局配置，仅业主可访问。你已登录为成员（{{ displayName }}）。</p>
          <el-button type="primary" @click="backToMyModules">返回我的工作区</el-button>
        </el-card>
      </div>
      <template v-else-if="activeModule">
        <div class="module-navigation">
          <ModuleTabs :tabs="visibleTabs" :model-value="activeTab" :label="`${heading}子功能`"
            :id-prefix="`admin-${activeModule.key}`" @update:model-value="openTab" />
          <div id="module-tab-actions" class="module-tab-actions" />
        </div>
        <div class="route-content">
          <el-alert v-if="operationText" class="operation-feedback" :type="operationError ? 'error' : 'success'"
            :title="operationText" show-icon @close="operationText = ''" />
          <div :id="`admin-${activeModule.key}-panel`" class="module-panel" role="tabpanel"
            :aria-labelledby="visibleTabs.length > 1 ? `admin-${activeModule.key}-tab-${activeTab}` : undefined" :aria-label="visibleTabs.length === 1 ? heading : undefined" tabindex="0">
            <router-view @status="setStatus" />
          </div>
        </div>
      </template>
    </main>
  </div>
  </el-config-provider>
</template>

<style scoped>
.auth { display: grid; place-items: center; height: 100%; }
.card { width: min(380px, 90vw); border-radius: var(--radius-lg); }
.card :deep(.el-card__body) { display:grid; gap:12px; padding:28px; }
.card h1 { margin: 0; font-size: var(--font-h2); }
.hint, .status { color: var(--muted); font-size: var(--font-body); margin: 0; }
.status.error { color: var(--danger); }
.login-form { display: grid; gap: 10px; }
.login-divider { display: flex; align-items: center; gap: 10px; color: var(--muted); font-size: var(--font-caption); }
.login-divider::before, .login-divider::after { content: ""; flex: 1; height: 1px; background: var(--line); }

.shell { display: grid; grid-template-columns: 230px minmax(0, 1fr); height: 100%; }
aside { overflow-y:auto; min-height:0; display: flex; flex-direction: column; gap: 18px; border-right: 1px solid var(--line); padding: 16px; }
.brand { display: flex; align-items: center; gap: 10px; font-weight: 600; }
.brand-mark { display: grid; place-items: center; width: 30px; height: 30px; border-radius: var(--radius-sm); background: var(--accent); color: var(--panel); }
.side-menu { display: grid; gap: 10px; }
.nav-group > p { margin: 0 10px 4px; color: var(--muted); font-size: var(--font-overline); font-weight: 700; letter-spacing: .1em; }
.nav-group button { width: 100%; height: 36px; border: 0; border-radius: var(--radius-sm); padding: 0 11px; background: transparent; color: var(--muted); font: inherit; font-size: var(--font-body); text-align: left; cursor: pointer; }
.nav-group button:hover { background: var(--panel2); color: var(--text); }
.nav-group button.active { color: var(--accent); background: var(--accent-soft); font-weight: 600; }
.privacy-note { margin-top: auto; display: flex; align-items: center; gap: 8px; color: var(--muted); font-size: var(--font-caption); }
.dot { width: 8px; height: 8px; border-radius: 50%; background: var(--success); }
main { min-width:0; display: flex; flex-direction: column; min-height: 0; }
.topbar { display: flex; justify-content: space-between; align-items: center; padding: 18px 24px; border-bottom: 1px solid var(--line); }
.topbar h1 { margin: 0; font-size: var(--font-h3); }

.admin-shell { background: var(--bg); color: var(--text); }
.admin-shell aside { background: var(--panel); border-right-color: var(--line); }
.admin-shell main { background: var(--bg); color: var(--text); }
.admin-shell .topbar { background: var(--panel); border-bottom-color: var(--line); }
.module-navigation { display:flex; align-items:center; flex-wrap:wrap; gap:8px 16px; flex:none; min-width:0; margin:12px 24px 0; }
.module-navigation:empty { display:none; }
.module-tab-actions { display:flex; align-items:center; justify-content:flex-end; min-width:0; max-width:100%; margin-left:auto; flex:0 1 auto; }
.module-tab-actions:empty { display:none; }
.route-content { flex:1; min-height:0; overflow:auto; }
.route-content.denied { display:grid; place-items:center; padding:24px; }
.route-content.denied .card { width:min(420px,90vw); border-radius: var(--radius-md); }
.route-content.denied .card :deep(.el-card__body) { display:grid; gap:12px; padding:26px; }
.route-content.denied h2 { margin:0; font-size:17px; }
.route-content.denied .hint { color: var(--muted); font-size: var(--font-body); margin:0; line-height:1.6; }
.route-content--fixed { overflow:hidden; }
.route-content--fixed > :deep(*) { height:100%; min-height:0; }
.side-menu { scrollbar-width: thin; }
.module-panel { min-width:0; min-height:0; }
.route-content--fixed .module-panel { height:100%; }
.operation-feedback { margin:16px 24px 0; width:auto; }

@media (max-width: 768px) {
  .shell { grid-template-columns: 1fr; grid-template-rows:auto minmax(0,1fr); }
  .topbar { padding:12px 16px; gap:12px; }
  .topbar .status { max-width:55%; font-size:12px; text-align:right; }
  aside :deep(.deployment-info) { display:none; }
  aside { height: auto; flex-direction: column; align-items: stretch; gap: 10px; overflow: visible; }
  .side-menu { display: flex; width: 100%; overflow-x: auto; }
  .nav-group { display: flex; }
  .nav-group > p { display: none; }
  .nav-group button { width: auto; white-space: nowrap; }
  .privacy-note { display: none; }
  .module-navigation { margin-inline:16px; flex-wrap:wrap; }
  .module-tab-actions { flex-basis:100%; margin-left:0; }
}
</style>
