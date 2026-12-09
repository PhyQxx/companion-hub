<script setup lang="ts">
import "element-plus/es/components/pagination/style/css";
import { ElPagination } from "element-plus";
import { onBeforeUnmount, onMounted, ref } from "vue";
defineOptions({ inheritAttrs: false });
const compact = ref(false);
let query: MediaQueryList | undefined;
function update() { compact.value = query?.matches ?? false; }
onMounted(() => { query = window.matchMedia('(max-width: 768px)'); update(); query.addEventListener('change', update); });
onBeforeUnmount(() => query?.removeEventListener('change', update));
</script>
<template>
  <div class="admin-pagination">
    <ElPagination v-bind="$attrs" :layout="compact ? 'prev, pager, next' : String($attrs.layout ?? 'total, sizes, prev, pager, next, jumper')" :pager-count="compact ? 5 : 7" />
  </div>
</template>
