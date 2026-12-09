<script setup lang="ts">
// 页面级三态容器：加载骨架 / 错误+重试 / 空态，其余内容走默认插槽。
// 约定：首屏与 Tab 切换统一用它承接加载与失败，不再各自手写 v-if。
withDefaults(
  defineProps<{
    loading?: boolean;
    error?: string | null;
    empty?: boolean;
    emptyText?: string;
  }>(),
  { loading: false, error: null, empty: false, emptyText: "暂无数据" },
);
const emit = defineEmits<{ retry: [] }>();
</script>

<template>
  <div v-if="loading" class="state state--loading" aria-busy="true" aria-label="加载中">
    <el-skeleton :rows="5" animated />
  </div>
  <div v-else-if="error" class="state state--error" role="alert">
    <el-alert type="error" :title="error" :closable="false" show-icon />
    <el-button size="small" @click="emit('retry')">重试</el-button>
  </div>
  <div v-else-if="empty" class="state state--empty">
    <el-empty :description="emptyText" />
  </div>
  <slot v-else />
</template>

<style scoped>
.state { display: grid; gap: var(--space-3, 12px); justify-items: start; }
.state--loading { justify-items: stretch; }
.state--empty { justify-items: stretch; }
.state--error .el-alert { width: 100%; }
</style>
