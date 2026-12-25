<template>
  <button
    class="wb-theme"
    type="button"
    role="switch"
    :aria-checked="current === 'dark'"
    :aria-label="label"
    :title="label"
    @click="ui.setTheme(next)">
    <i class="pi pi-sun" aria-hidden="true"></i>
    <span class="track" aria-hidden="true"><span /></span>
    <i class="pi pi-moon" aria-hidden="true"></i>
  </button>
</template>
<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import { computed } from 'vue';
const { t } = useI18n();
const mode = useColorMode();
const ui = useUiStore();
const current = computed(() => (mode.value === 'dark' ? 'dark' : 'light'));
const next = computed(() => (current.value === 'light' ? 'dark' : 'light'));
const label = computed(
  () => t('a11y.toggleTheme') + ' · ' + t(`workbench.${current.value}`) + ' → ' + t(`workbench.${next.value}`)
);
</script>
<style scoped>
.wb-theme {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 4px;
  min-height: 28px;
  color: var(--muted);
  border-radius: 8px;
}
.track {
  display: inline-flex;
  align-items: center;
  width: 22px;
  height: 13px;
  padding: 2px;
  border-radius: 12px;
  background: var(--outline);
}
.track > span {
  width: 9px;
  height: 9px;
  border-radius: 50%;
  background: var(--surface);
}
[aria-checked='true'] .track {
  background: var(--accent);
}
[aria-checked='true'] .track > span {
  transform: translateX(9px);
}
button:hover {
  background: var(--hover);
  color: var(--ink);
}
</style>
