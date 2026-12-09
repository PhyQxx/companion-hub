<script setup lang="ts">
import { onActivated, onDeactivated, onMounted, ref } from "vue";
// 共用 Tab 行右侧的操作区；缓存页面停用时移除按钮，避免跨页残留。
defineProps<{ title?: string; description?: string }>();
const active = ref(false);
onMounted(() => { active.value = true; });
onActivated(() => { active.value = true; });
onDeactivated(() => { active.value = false; });
</script>
<template>
  <Teleport v-if="active && $slots.actions" to="#module-tab-actions">
    <div class="page-header-actions"><slot name="actions" /></div>
  </Teleport>
</template>
<style scoped>
.page-header-actions { display:flex; justify-content:flex-end; align-items:center; gap:8px; flex-wrap:wrap; min-width:0; }
.page-header-actions :deep(.hero-actions), .page-header-actions :deep(.head-actions),
.page-header-actions :deep(.actions), .page-header-actions :deep(.tabs-actions) { display:flex; gap:8px; align-items:center; flex-wrap:wrap; min-width:0; }
</style>
