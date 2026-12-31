<template>
  <!-- Overlay thumb for the session list: WebKitGTK draws a 1px trough edge
       next to its native scrollbar that no CSS pseudo-element can suppress, so
       the native bar is hidden and this rail renders only a rounded thumb. -->
  <div
    v-if="visible"
    class="wb-edge-scrollbar absolute inset-y-0 -right-3 z-10 w-2"
    data-test="edge-scrollbar"
    @pointerdown="onTrackPointerDown">
    <div
      class="wb-edge-scrollbar-thumb absolute right-0 w-2 rounded-full"
      :style="thumbStyle"
      data-test="edge-scrollbar-thumb"
      @pointerdown.stop="onThumbPointerDown" />
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';

const props = defineProps<{ scrollEl: HTMLElement | null }>();

const MIN_THUMB_PX = 24;
const trackHeight = ref(0);
const scrollHeight = ref(0);
const scrollTop = ref(0);
const dragging = ref(false);

const visible = computed(() => scrollHeight.value > trackHeight.value + 1 && trackHeight.value > 0);
const thumbHeight = computed(() =>
  visible.value ? Math.max(MIN_THUMB_PX, Math.round((trackHeight.value / scrollHeight.value) * trackHeight.value)) : 0
);
const thumbTop = computed(() => {
  const maxScroll = scrollHeight.value - trackHeight.value;
  if (!visible.value || maxScroll <= 0) return 0;
  return Math.round((scrollTop.value / maxScroll) * Math.max(0, trackHeight.value - thumbHeight.value));
});
const thumbStyle = computed(() => ({
  height: `${thumbHeight.value}px`,
  transform: `translateY(${thumbTop.value}px)`,
  opacity: dragging.value ? 0.6 : 1
}));

let resizeObserver: ResizeObserver | null = null;
let detach: (() => void) | null = null;

function sync(): void {
  const el = props.scrollEl;
  if (!el) return;
  trackHeight.value = el.clientHeight;
  scrollHeight.value = el.scrollHeight;
  scrollTop.value = el.scrollTop;
}

function onThumbPointerDown(event: PointerEvent): void {
  const el = props.scrollEl;
  if (!el) return;
  event.preventDefault();
  dragging.value = true;
  const startY = event.clientY;
  const startScrollTop = el.scrollTop;
  const maxThumbTravel = Math.max(1, trackHeight.value - thumbHeight.value);
  const scrollPerPx = (el.scrollHeight - el.clientHeight) / maxThumbTravel;

  const onMove = (move: PointerEvent): void => {
    el.scrollTop = startScrollTop + (move.clientY - startY) * scrollPerPx;
  };
  const onUp = (): void => {
    dragging.value = false;
    window.removeEventListener('pointermove', onMove);
    window.removeEventListener('pointerup', onUp);
    window.removeEventListener('pointercancel', onUp);
  };
  window.addEventListener('pointermove', onMove);
  window.addEventListener('pointerup', onUp);
  window.addEventListener('pointercancel', onUp);
}

function onTrackPointerDown(event: PointerEvent): void {
  const el = props.scrollEl;
  if (!el || event.target !== event.currentTarget) return;
  event.preventDefault();
  const railTop = (event.currentTarget as HTMLElement).getBoundingClientRect().top;
  const before = event.clientY < railTop + thumbTop.value;
  el.scrollTop = Math.max(
    0,
    Math.min(el.scrollHeight - el.clientHeight, el.scrollTop + (before ? -0.8 : 0.8) * el.clientHeight)
  );
}

watch(
  () => props.scrollEl,
  el => {
    detach?.();
    detach = null;
    resizeObserver?.disconnect();
    resizeObserver = null;
    if (!el) return;
    const onScroll = () => sync();
    el.addEventListener('scroll', onScroll, { passive: true });
    window.addEventListener('resize', onScroll);
    if (typeof ResizeObserver !== 'undefined') {
      resizeObserver = new ResizeObserver(() => sync());
      resizeObserver.observe(el);
      if (el.firstElementChild) resizeObserver.observe(el.firstElementChild);
    }
    detach = () => {
      el.removeEventListener('scroll', onScroll);
      window.removeEventListener('resize', onScroll);
    };
    sync();
  },
  { immediate: true }
);

onBeforeUnmount(() => {
  detach?.();
  resizeObserver?.disconnect();
});
</script>

<style scoped>
.wb-edge-scrollbar {
  cursor: default;
}
.wb-edge-scrollbar-thumb {
  background-color: rgba(156, 163, 175, 0.3);
  transition:
    background-color 0.15s ease,
    opacity 0.15s ease;
}
.wb-edge-scrollbar:hover .wb-edge-scrollbar-thumb {
  background-color: rgba(156, 163, 175, 0.6);
}
:global(.dark) .wb-edge-scrollbar-thumb {
  background-color: rgba(156, 163, 175, 0.2);
}
:global(.dark) .wb-edge-scrollbar:hover .wb-edge-scrollbar-thumb {
  background-color: rgba(156, 163, 175, 0.45);
}
</style>
