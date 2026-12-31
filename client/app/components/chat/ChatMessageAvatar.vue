<template>
  <!-- The box always occupies its 40px so bubbles keep their x-position; when the avatar
       is hidden (consecutive same-role message / tool row) the whole slot is fully
       transparent instead of showing the empty placeholder disc. -->
  <div
    class="flex justify-center items-center w-10 h-10 rounded-full overflow-hidden shrink-0"
    :class="hidden ? 'opacity-0' : 'bg-gray-100 dark:bg-gray-800'"
    :aria-hidden="hidden ? 'true' : undefined">
    <!-- An empty src means "this role has no avatar of its own" (the role tab's reset
         clears it, Pure ships none): the neutral gray silhouette renders instead of
         a bare glyph, matching the placeholder the role tab shows. A broken/unresolvable
         avatar URL (e.g. a missing file on disk) falls back to that same placeholder on
         load error instead of showing a broken-image icon. -->
    <img
      :class="['w-full h-full object-cover', { hidden }]"
      :src="resolvedSrc"
      :alt="alt"
      loading="lazy"
      decoding="async"
      @error="onImageError" />
  </div>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue';

// DEFAULT_PLACEHOLDER_AVATAR is auto-imported from ~/composables/defaultCharacter.
interface Props {
  /** Avatar URL; when empty or unresolvable the neutral placeholder silhouette is rendered */
  src: string;
  /** Alt text for the avatar image */
  alt: string;
  /** Hide the avatar (consecutive same-role message or a tool row) */
  hidden: boolean;
}
const props = defineProps<Props>();

const resolvedSrc = ref(props.src || DEFAULT_PLACEHOLDER_AVATAR);

// Reset when the role's avatar changes (e.g. persona switch) so a previous
// failed source does not keep the placeholder pinned to the new URL.
watch(
  () => props.src,
  value => {
    resolvedSrc.value = value || DEFAULT_PLACEHOLDER_AVATAR;
  }
);

// Guard against an infinite error loop when the placeholder itself fails to load.
function onImageError(): void {
  if (resolvedSrc.value !== DEFAULT_PLACEHOLDER_AVATAR) {
    resolvedSrc.value = DEFAULT_PLACEHOLDER_AVATAR;
  }
}
</script>
