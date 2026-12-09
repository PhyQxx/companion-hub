import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { onBeforeRouteLeave, onBeforeRouteUpdate, type RouteLocationNormalized } from "vue-router";
import { ElMessageBox } from "element-plus";

/** Snapshot only after successful load/save. Failed requests never mark edits saved. */
export function useDraftGuard(read: () => string, discard: () => void, retainsDraft: (to: RouteLocationNormalized) => boolean) {
  const baseline = ref<string | null>(null);
  const dirty = computed(() => baseline.value !== null && read() !== baseline.value);
  function markSaved() { baseline.value = read(); }
  async function confirmDiscard(leaving = true) {
    if (!dirty.value) return true;
    try {
      await ElMessageBox.confirm(leaving ? "离开将放弃尚未保存的修改。" : "放弃未保存修改并恢复到上次保存的内容？", "有未保存修改", {
        confirmButtonText: leaving ? "放弃修改并离开" : "放弃修改", cancelButtonText: "继续编辑", type: "warning", closeOnClickModal: false,
      });
      discard(); markSaved(); return true;
    } catch { return false; }
  }
  const guard = (to: RouteLocationNormalized) => retainsDraft(to) || confirmDiscard();
  onBeforeRouteLeave(guard);
  onBeforeRouteUpdate(guard);
  function beforeUnload(event: BeforeUnloadEvent) {
    if (dirty.value) { event.preventDefault(); event.returnValue = ""; }
  }
  onMounted(() => window.addEventListener('beforeunload', beforeUnload));
  onBeforeUnmount(() => window.removeEventListener('beforeunload', beforeUnload));
  return { dirty, markSaved, confirmDiscard };
}
