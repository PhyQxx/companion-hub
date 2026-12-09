<script setup lang="ts">
// 统计卡：label（12px muted）+ 数值（20px/600）+ 辅助说明（11px muted）。
// 替代各页面手写的 .stats article / el-card 统计卡。
defineProps<{
  label: string;
  value: string | number;
  hint?: string;
}>();
</script>

<template>
  <article class="stat-card">
    <span class="stat-label">{{ label }}</span>
    <strong class="stat-value">{{ value }}</strong>
    <small v-if="hint" class="stat-hint">{{ hint }}</small>
  </article>
</template>

<style scoped>
.stat-card {
  display: grid;
  gap: var(--space-1, 4px);
  padding: var(--space-4, 16px);
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: var(--radius-md, 12px);
  min-width: 0;
}
.stat-label { color: var(--muted); font-size: var(--font-body-sm, 12px); }
.stat-value {
  font-size: var(--font-h2, 20px);
  line-height: 1.2;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.stat-hint { color: var(--muted); font-size: var(--font-caption, 11px); }
</style>
