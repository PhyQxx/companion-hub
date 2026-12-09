<script setup lang="ts">
import { ref } from "vue";
const open = ref(false);
</script>
<template>
  <div class="row-actions">
    <slot name="primary" />
    <el-popover v-model:visible="open" trigger="click" placement="bottom-end" :width="200">
      <template #reference><el-button link aria-label="更多操作">更多</el-button></template>
      <div class="row-actions-menu" @click="open = false"><slot /></div>
    </el-popover>
  </div>
</template>
<style scoped>
.row-actions { display:flex; align-items:center; gap:8px; flex-wrap:wrap; }
.row-actions-menu { display:flex; flex-direction:column; align-items:stretch; gap:8px; }
.row-actions-menu :deep(.el-button) { margin:0; width:100%; justify-content:flex-start; }
</style>
