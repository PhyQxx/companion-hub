<script setup lang="ts">
import { nextTick, ref } from "vue";
import type { AdminTab } from "../../admin-navigation";
const props = defineProps<{ tabs: AdminTab[]; modelValue: string; label: string; idPrefix: string }>();
const emit = defineEmits<{ 'update:modelValue': [key: string] }>();
const root = ref<HTMLElement>();
async function move(event: KeyboardEvent, index: number) {
  const keys = ['ArrowLeft', 'ArrowRight', 'Home', 'End'];
  if (!keys.includes(event.key)) return;
  event.preventDefault();
  const n = props.tabs.length;
  const target = event.key === 'Home' ? 0 : event.key === 'End' ? n - 1
    : (index + (event.key === 'ArrowRight' ? 1 : -1) + n) % n;
  emit('update:modelValue', props.tabs[target].key);
  await nextTick();
  const button = root.value?.querySelectorAll<HTMLButtonElement>('[role="tab"]')[target];
  button?.focus();
  button?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
}
</script>
<template>
  <div v-if="tabs.length > 1" ref="root" class="module-tabs" role="tablist" :aria-label="label">
    <button v-for="(tab, index) in tabs" :id="`${idPrefix}-tab-${tab.key}`" :key="tab.key"
      type="button" role="tab" :aria-selected="modelValue === tab.key"
      :aria-controls="`${idPrefix}-panel`" :tabindex="modelValue === tab.key ? 0 : -1"
      :class="{ active: modelValue === tab.key }" @click="emit('update:modelValue', tab.key)" @keydown="move($event, index)">
      {{ tab.label }}
    </button>
  </div>
</template>
