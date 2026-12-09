<script setup lang="ts">
import PageHeader from "../components/ui/PageHeader.vue";
import DataTable from "../components/ui/DataTable.vue";
import { computed, inject, onMounted, reactive, ref } from "vue";
import { ElMessage, ElMessageBox, type FormInstance, type FormRules } from "element-plus";
import { AdminApi } from "@aria/shared";
import { withToastStatus } from "../toast";

interface UserItem {
  id: string;
  display_name: string;
  role: string;
  status: string;
  sso_sub: string | null;
  username: string | null;
  created_at: string;
  active_sessions: number;
}

const api = inject("adminApi") as AdminApi;
const emit = defineEmits<{ status: [text: string, error?: boolean] }>();

const users = ref<UserItem[]>([]);
const loading = ref(false);
const errorText = ref("");
const creating = ref(false);
const createForm = ref<FormInstance>();
const newUser = reactive({ display_name: "", username: "", password: "" });
const createRules: FormRules = {
  display_name: [{ required: true, whitespace: true, message: "请输入显示名", trigger: "blur" }, { max: 160, message: "最多160字", trigger: "blur" }],
  username: [{ required: true, message: "请输入用户名", trigger: "blur" }, { pattern: /^[\w.-]{2,64}$/u, message: "2～64位字母、数字、下划线、点或横线", trigger: "blur" }],
  password: [{ required: true, message: "请输入密码", trigger: "blur" }, { min: 8, max: 256, message: "密码为8～256位", trigger: "blur" }],
};
const query = ref("");
const statusFilter = ref("");
const applied = reactive({ query: "", status: "" });
const filteredUsers = computed(() => users.value.filter(user =>
  (!applied.status || user.status === applied.status) &&
  (!applied.query || [user.display_name, user.username ?? ""].some(value => value.toLowerCase().includes(applied.query.toLowerCase())))));
function search() { applied.query = query.value.trim(); applied.status = statusFilter.value; }
function resetSearch() { query.value = ""; statusFilter.value = ""; search(); }
function openCreate() { newUser.display_name = ""; newUser.username = ""; newUser.password = ""; creating.value = true; }
function closeCreate() { newUser.password = ""; createForm.value?.clearValidate(); }
function userCommand(command: string, item: UserItem) {
  if (command === "username") void setUsername(item);
  if (command === "password") void resetPassword(item);
  if (command === "status") void setStatus(item, item.status === "active" ? "disabled" : "active");
}
const busy = ref<string | null>(null);

const roleLabels: Record<string, string> = { owner: "业主", member: "成员" };
const statusLabels: Record<string, string> = { active: "活跃", disabled: "已停用" };

function fmt(value: string) {
  return value ? new Date(value).toLocaleString() : "—";
}

async function load() {
  loading.value = true;
  errorText.value = "";
  try {
    const data = await api.request<{ items: UserItem[] }>("/api/v1/admin/users");
    users.value = data.items;
  } catch (error) {
    errorText.value = error instanceof Error ? error.message : "用户列表加载失败";
  } finally {
    loading.value = false;
  }
}

async function setStatus(item: UserItem, status: "active" | "disabled") {
  if (status === "disabled") {
    const confirmed = await ElMessageBox.confirm(
      `停用「${item.display_name}」后，其全部会话立即失效且无法再登录，直到重新启用。`,
      "停用用户",
      { confirmButtonText: "停用", cancelButtonText: "取消", type: "warning" },
    ).catch(() => false);
    if (!confirmed) return;
  }
  busy.value = item.id;
  const updated = await withToastStatus(
    () =>
      api.request<UserItem>(`/api/v1/admin/users/${item.id}`, {
        method: "PATCH",
        body: JSON.stringify({ status }),
      }),
    (message) => emit("status", message, true),
    "操作失败",
  );
  busy.value = null;
  if (updated === null) return;
  Object.assign(item, updated);
  emit("status", `用户 ${updated.display_name} 已${status === "active" ? "启用" : "停用"}`);
  ElMessage.success(status === "active" ? "已启用" : "已停用");
}

async function rename(item: UserItem) {
  const name = await ElMessageBox.prompt("修改显示名称", "改名", {
    inputValue: item.display_name,
    inputPattern: /^.{1,160}$/,
    inputErrorMessage: "名称不能为空且不超过 160 字",
    confirmButtonText: "保存",
    cancelButtonText: "取消",
  }).catch(() => null);
  if (!name || name.value === item.display_name) return;
  busy.value = item.id;
  const updated = await withToastStatus(
    () =>
      api.request<UserItem>(`/api/v1/admin/users/${item.id}`, {
        method: "PATCH",
        body: JSON.stringify({ display_name: name.value }),
      }),
    (message) => emit("status", message, true),
    "操作失败",
  );
  busy.value = null;
  if (updated === null) return;
  Object.assign(item, updated);
  emit("status", "名称已更新");
  ElMessage.success("已保存");
}

async function createUser() {
  if (busy.value === "new" || !await createForm.value?.validate().catch(() => false)) return;
  busy.value = "new";
  const created = await withToastStatus(
    () => api.request("/api/v1/admin/users", { method: "POST", body: JSON.stringify({
      display_name: newUser.display_name.trim(), username: newUser.username.trim(), password: newUser.password,
    }) }),
    (message) => emit("status", message, true), "创建失败",
  );
  busy.value = null;
  if (created === null) return;
  creating.value = false;
  newUser.password = "";
  ElMessage.success("用户已创建");
  await load();
}

async function setUsername(item: UserItem) {
  const input = await ElMessageBox.prompt(
    "设置本地登录用户名（2~64 位字母/数字/_/./-，不区分大小写）",
    "设置用户名",
    {
      inputValue: item.username ?? "",
      inputPattern: /^[\w.-]{2,64}$/u,
      inputErrorMessage: "2~64 位字母/数字/下划线/点/横线",
      confirmButtonText: "保存",
      cancelButtonText: "取消",
    },
  ).catch(() => null);
  if (!input || input.value === item.username) return;
  busy.value = item.id;
  const updated = await withToastStatus(
    () =>
      api.request<UserItem>(`/api/v1/admin/users/${item.id}`, {
        method: "PATCH",
        body: JSON.stringify({ username: input.value }),
      }),
    (message) => emit("status", message, true),
    "操作失败",
  );
  busy.value = null;
  if (updated === null) return;
  Object.assign(item, updated);
  emit("status", "用户名已更新");
  ElMessage.success("已保存");
}

async function resetPassword(item: UserItem) {
  const input = await ElMessageBox.prompt(
    `重置「${item.display_name}」的密码（至少 8 位）。重置后其现有会话保持有效。`,
    "重置密码",
    {
      inputType: "password",
      inputPattern: /^.{8,256}$/,
      inputErrorMessage: "密码至少 8 位",
      confirmButtonText: "重置",
      cancelButtonText: "取消",
    },
  ).catch(() => null);
  if (!input) return;
  busy.value = item.id;
  const done = await withToastStatus(
    () =>
      api.request(`/api/v1/admin/users/${item.id}/password`, {
        method: "POST",
        body: JSON.stringify({ new_password: input.value }),
      }),
    (message) => emit("status", message, true),
    "操作失败",
  );
  busy.value = null;
  if (done === null) return;
  emit("status", `已重置 ${item.display_name} 的密码`);
  ElMessage.success("已重置");
}

onMounted(load);
</script>

<template>
  <section class="content admin-page">
    <PageHeader description="管理账号、角色与会话；停用用户将使其全部会话失效。">
      <template #actions><el-button type="primary" @click="openCreate">创建本地用户</el-button></template>
    </PageHeader>
    <el-alert v-if="errorText" class="page-error" :title="errorText" type="error" :closable="false" show-icon>
      <el-button @click="load">重试</el-button>
    </el-alert>
    <div class="panel">
      <form class="filters" @submit.prevent="search">
        <el-input v-model="query" aria-label="搜索用户" placeholder="显示名 / 用户名" clearable />
        <el-select v-model="statusFilter" aria-label="用户状态" placeholder="全部状态" clearable>
          <el-option label="活跃" value="active" /><el-option label="已停用" value="disabled" />
        </el-select>
        <el-button type="primary" native-type="submit">查询</el-button><el-button @click="resetSearch">重置</el-button>
        <el-button :loading="loading" @click="load">刷新</el-button><el-tag effect="plain">{{ filteredUsers.length }} 个账号</el-tag>
      </form>
      <DataTable
        v-loading="loading"
        :data="filteredUsers"
        size="default"
        :empty-text="errorText ? '加载失败，请重试' : users.length ? '没有匹配的用户' : '还没有用户'"
        style="width: 100%"
      >
        <el-table-column label="用户" min-width="180">
          <template #default="{ row }">
            <div class="user-cell">
              <span class="name">{{ row.display_name }}</span>
              <span class="sub">pnkx：{{ row.sso_sub ?? "（无绑定）" }} · 账号：{{ row.username ?? "未设置" }}</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="角色" width="90">
          <template #default="{ row }">
            <el-tag :type="row.role === 'owner' ? 'warning' : 'info'" size="small">
              {{ roleLabels[row.role] ?? row.role }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <el-tag :type="row.status === 'active' ? 'success' : 'danger'" size="small">
              {{ statusLabels[row.status] ?? row.status }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="active_sessions" label="活跃会话" width="90" />
        <el-table-column label="创建时间" width="170">
          <template #default="{ row }">{{ fmt(row.created_at) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="150" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" :disabled="busy === row.id" @click="rename(row as UserItem)">改名</el-button>
            <el-dropdown trigger="click" :disabled="busy === row.id" @command="(command: string) => userCommand(command, row as UserItem)">
              <el-button link :disabled="busy === row.id">更多</el-button>
              <template #dropdown><el-dropdown-menu>
                <el-dropdown-item command="username">设置用户名</el-dropdown-item>
                <el-dropdown-item command="password">重置密码</el-dropdown-item>
                <el-dropdown-item command="status" divided>{{ row.status === 'active' ? '停用用户' : '启用用户' }}</el-dropdown-item>
              </el-dropdown-menu></template>
            </el-dropdown>
          </template>
        </el-table-column>
      </DataTable>
    </div>
    <el-dialog v-model="creating" title="创建本地用户" width="480px" :close-on-click-modal="false" :close-on-press-escape="busy !== 'new'" :show-close="busy !== 'new'" @closed="closeCreate">
      <el-form ref="createForm" :model="newUser" :rules="createRules" label-position="top" :disabled="busy === 'new'" @submit.prevent="createUser">
        <el-form-item label="显示名" prop="display_name"><el-input v-model="newUser.display_name" maxlength="160" autocomplete="off" /></el-form-item>
        <el-form-item label="用户名" prop="username"><el-input v-model="newUser.username" maxlength="64" autocomplete="off" /></el-form-item>
        <el-form-item label="密码" prop="password"><el-input v-model="newUser.password" type="password" show-password autocomplete="new-password" maxlength="256" /></el-form-item>
        <p class="hint">创建成员账号，支持用户名和密码登录。</p>
        <div class="dialog-actions"><el-button :disabled="busy === 'new'" @click="creating = false">取消</el-button><el-button type="primary" native-type="submit" :loading="busy === 'new'">创建</el-button></div>
      </el-form>
    </el-dialog>
  </section>
</template>

<style scoped>
.content { padding: 20px 24px 28px; display: grid; gap: 16px; align-content: start; overflow-y: auto; }
.panel { background: var(--panel); border: 1px solid var(--line); border-radius: 14px; padding: 18px; }
.panel h2 { margin: 0; font-size: 16px; }
.panel-head { display: flex; justify-content: space-between; align-items: center; gap: 16px; margin-bottom: 14px; }
.panel-head p { margin: 6px 0 0; color: var(--muted); font-size: 12px; line-height: 1.6; max-width: 720px; }
.head-actions { display: flex; align-items: center; gap: 10px; flex: none; }
.filters { display:flex; gap:12px; margin-bottom:16px; }
.filters .el-input { max-width:280px; }
.filters .el-select { width:160px; }
.dialog-actions { display:flex; justify-content:flex-end; gap:8px; margin-top:24px; }
.user-cell { display: grid; gap: 2px; }
.user-cell .name { font-weight: 600; }
.user-cell .sub { color: var(--muted); font-size: 12px; }

@media (max-width: 768px) {
  .content { padding: 14px; }
  .panel-head { flex-direction: column; align-items: flex-start; }
  .head-actions { width: 100%; }
}
</style>
