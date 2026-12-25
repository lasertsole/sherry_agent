<template>
  <button
    type="button"
    class="wb-message-action"
    :aria-label="copied ? copiedLabel : copyLabel"
    :title="copied ? copiedLabel : copyLabel"
    @click="$emit('copy')">
    <WorkbenchIcon :name="copied ? 'check' : 'copy'" :size="15" />
  </button>
</template>

<script setup lang="ts">
import WorkbenchIcon from '~/components/WorkbenchIcon.vue';
interface Props {
  /** Whether the "copied ✓" feedback is currently shown for this message */
  copied: boolean;
  /** Localized "Copy" label */
  copyLabel: string;
  /** Localized "Copied" label */
  copiedLabel: string;
}
defineProps<Props>();
defineEmits<{ copy: [] }>();
</script>
