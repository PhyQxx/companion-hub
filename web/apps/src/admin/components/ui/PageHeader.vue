<script setup lang="ts">
// 页头：视图内标题（h2）+ 可选描述 + 右侧操作区。
// 约定：顶栏 h1 已是模块名，视图内不再重复模块名，只写当前 Tab / 分区名。
defineProps<{
  title: string;
  description?: string;
}>();
</script>

<template>
  <header class="page-header">
    <div class="page-header-text">
      <h2>{{ title }}</h2>
      <p v-if="description">{{ description }}</p>
    </div>
    <div v-if="$slots.actions" class="page-header-actions">
      <slot name="actions" />
    </div>
  </header>
</template>

<style scoped>
.page-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--space-4, 16px);
  flex-wrap: wrap;
}
.page-header-text { display: grid; gap: var(--space-1, 4px); min-width: 0; }
h2 { margin: 0; font-size: var(--font-h3, 18px); line-height: 1.3; }
p { margin: 0; color: var(--muted); font-size: var(--font-body-sm, 12px); line-height: 1.6; }
.page-header-actions { display: flex; align-items: center; gap: var(--space-2, 8px); flex: none; }
@media (max-width: 768px) {
  .page-header-actions { width: 100%; justify-content: flex-start; }
}
</style>
