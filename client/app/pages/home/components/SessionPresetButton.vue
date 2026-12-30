<template>
  <!-- Menu entry in the Current session scope (labelled "Session Settings"): it names the
       session's preset in its tooltip and opens that preset's VIEW as a
       right-sidebar tab in the Current session group (no popup — the tab
       survives outside clicks). -->
  <button
    type="button"
    class="wb-tool"
    :title="triggerTitle"
    data-test="settings-menu-sessionPreset"
    @click="openPresetTab">
    <WorkbenchIcon
      name="sessionPreset"
      :size="20" />
    <span class="text-sm">{{ t('toolbar.sessionSettings') }}</span>
  </button>
</template>

<script lang="ts" setup>
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import WorkbenchIcon from '~/components/WorkbenchIcon.vue';
import type { SessionPresetBinding } from '@/composables/db';
import { logUtil } from '~/utils/log';

const props = defineProps<{ sessionId: string }>();
const emit = defineEmits<{ select: [] }>();

const { t } = useI18n();

/** The right sidebar hosts the preset view as a tab (This session group). */
const rightSidebar = useRightSidebarStore();

/** This session's preset binding (`null` = created before the binding existed). */
const binding = ref<SessionPresetBinding | null>(null);

/** Tooltip / accessible name of the trigger. */
const triggerTitle = computed(() => {
  if (!binding.value) return t('personaPreset.unbound');
  const name =
    binding.value.preset_name ||
    (binding.value.preset_id === 'pure' ? t('config.persona.preset.builtinPureName') : binding.value.preset_id);
  return t('personaPreset.currentWithName', { name });
});

/** Open (or activate) the session preset tab in the right sidebar. */
const openPresetTab = () => {
  emit('select');
  rightSidebar.openTab('sessionPreset');
};

/** Read this session's binding — used only for the tooltip. */
const loadBinding = async () => {
  try {
    binding.value = (await readCachedSessionPreset(props.sessionId)) ?? null;
  } catch (e) {
    logUtil.e('[SessionPresetButton] Failed to read the preset binding:', e);
    binding.value = null;
  }
};

useResource(() => props.sessionId, loadBinding, { immediate: true });
</script>
