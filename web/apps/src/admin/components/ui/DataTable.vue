<script setup lang="ts">
import "element-plus/es/components/table/style/css";
import { ref } from "vue";
import { ElTable } from "element-plus";
// Keep Element Plus column slots, events and attributes intact. Sorting/paging remain server-owned.
defineOptions({ inheritAttrs: false });
const table = ref<{ clearSelection: () => void }>();
defineExpose({ clearSelection: () => table.value?.clearSelection() });
</script>
<template>
  <ElTable ref="table" v-bind="$attrs" class="admin-data-table" :empty-text="String($attrs['empty-text'] ?? '暂无数据')">
    <template v-for="(_, name) in $slots" #[name]="scope"><slot :name="name" v-bind="scope ?? {}" /></template>
  </ElTable>
</template>
