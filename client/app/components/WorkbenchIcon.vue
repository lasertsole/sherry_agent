<template>
  <svg
    viewBox="0 0 24 24"
    :width="size"
    :height="size"
    fill="none"
    stroke="currentColor"
    stroke-width="1.75"
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true"
    focusable="false">
    <path :d="workbenchIcons[name] ?? workbenchIcons.assets" />
  </svg>
</template>
<script setup lang="ts">
import { workbenchIcons } from '~/common/workbench-icons';
withDefaults(defineProps<{ name: string; size?: number }>(), { size: 18 });
</script>
