<template>
  <!-- Inline SVG glyphs for the left sidebar's nav row. The previous PrimeIcons
       font classes rendered as tofu boxes on some desktop builds, so the
       built-in items draw their own strokes here and never depend on a font
       file. Unknown/future nav items keep the PrimeIcons fallback. -->
  <svg
    v-if="icon === 'pi-comments'"
    class="h-4 w-4"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    stroke-width="1.8"
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true">
    <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" />
  </svg>
  <svg
    v-else-if="icon === 'pi-folder'"
    class="h-4 w-4"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    stroke-width="1.8"
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true">
    <path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" />
  </svg>
  <svg
    v-else-if="icon === 'pi-users'"
    class="h-4 w-4"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    stroke-width="1.8"
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true">
    <path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2" />
    <circle
      cx="9"
      cy="7"
      r="4" />
    <path d="M22 21v-2a4 4 0 0 0-3-3.87" />
    <path d="M16 3.13a4 4 0 0 1 0 7.75" />
  </svg>
  <svg
    v-else-if="icon === 'pi-list-check'"
    class="h-4 w-4"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    stroke-width="1.8"
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true">
    <path d="M8 6h13M8 12h13M8 18h13" />
    <path d="m3 6 1.5 1.5L7 5" />
    <path d="m3 12 1.5 1.5L7 11" />
    <path d="m3 18 1.5 1.5L7 17" />
  </svg>
  <svg
    v-else-if="icon === 'pi-video'"
    class="h-4 w-4"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    stroke-width="1.8"
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true">
    <path d="m23 7-7 5 7 5V7z" />
    <rect
      x="1"
      y="5"
      width="15"
      height="14"
      rx="2" />
  </svg>
  <svg
    v-else-if="icon === 'pi-sitemap'"
    class="h-4 w-4"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    stroke-width="1.8"
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true">
    <rect
      x="9"
      y="2"
      width="6"
      height="5"
      rx="1" />
    <rect
      x="2"
      y="17"
      width="6"
      height="5"
      rx="1" />
    <rect
      x="16"
      y="17"
      width="6"
      height="5"
      rx="1" />
    <path d="M12 7v5M5 17v-3h14v3" />
  </svg>
  <svg
    v-else-if="icon === 'pi-box'"
    class="h-4 w-4"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    stroke-width="1.8"
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true">
    <path d="m21 8-9-5-9 5v8l9 5 9-5V8z" />
    <path d="m3 8 9 5 9-5M12 13v8" />
  </svg>
  <svg
    v-else-if="icon === 'pi-bolt'"
    class="h-4 w-4"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    stroke-width="1.8"
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true">
    <path d="M13 2 4 14h7l-1 8 9-12h-7z" />
  </svg>
  <i
    v-else
    :class="`pi ${icon}`"
    aria-hidden="true" />
</template>

<script setup lang="ts">
defineProps<{ icon: string }>();
</script>
