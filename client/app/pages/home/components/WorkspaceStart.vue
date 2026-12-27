<template>
  <section class="start">
    <div>
      <h1>{{ t('workbench.welcome') }}</h1>
      <button
        class="launch"
        @click="$emit('search')">
        <WorkbenchIcon name="search" />{{ t('workbench.search') }}<kbd v-if="shortcut">{{ shortcut }}</kbd>
      </button>
      <h2>{{ t('workbench.quick') }}</h2>
      <button
        v-for="action in actions"
        :key="action"
        class="action"
        @click="$emit('run', action)">
        <span class="glyph"
          ><WorkbenchIcon
            :name="action === 'start' ? 'plus' : action"
            :size="20"
        /></span>
        <span
          ><strong>{{ t(action === 'start' ? 'toolbar.newChat' : 'toolbar.' + action) }}</strong
          ><small>{{ t(`workbench.${action}`) }}</small></span
        >
        <WorkbenchIcon
          name="arrow"
          :size="16" />
      </button>
    </div>
  </section>
</template>
<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import WorkbenchIcon from '~/components/WorkbenchIcon.vue';
const { t } = useI18n();
defineProps<{ shortcut: string }>();
defineEmits<{ search: []; run: [action: string] }>();
const actions = ['start', 'skills', 'knowledgeGraph', 'systemConfig'];
</script>
<style scoped>
.start {
  height: 100%;
  display: flex;
  overflow: auto;
  padding: clamp(20px, 6cqw, 72px);
}
.start > div {
  margin: auto;
  width: min(100%, 580px);
}
h1 {
  margin: 0 0 24px;
  font-size: clamp(24px, 4.3cqw, 36px);
  line-height: 1.3;
  letter-spacing: -0.03em;
  font-weight: 650;
}
h2 {
  color: var(--muted);
  font-size: 13px;
  font-weight: 600;
  margin: 32px 0 8px;
}
button {
  display: flex;
  align-items: center;
  gap: 14px;
  width: 100%;
  padding: 12px 10px;
  text-align: left;
  border-radius: 12px;
}
.launch {
  border: 1px solid var(--outline);
  background: var(--surface);
  padding: 16px;
  color: var(--muted);
  box-shadow: 0 3px 8px #151c1306;
}
button > :last-child {
  margin-left: auto;
  color: var(--muted);
}
button:hover {
  background: var(--hover);
}
.launch:hover {
  border-color: var(--accent);
}
.glyph {
  padding: 10px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 11px;
}
.action:first-of-type .glyph,
h2 + button .glyph {
  background: var(--accent);
  color: var(--on-accent);
  border-color: transparent;
}
strong,
small {
  display: block;
}
strong {
  font-size: 15px;
  font-weight: 600;
}
small {
  color: var(--muted);
  font-size: 13px;
}
@media (max-height: 670px) {
  .start {
    padding-block: 16px;
  }
  button {
    padding: 7px;
  }
  h2 {
    margin-top: 18px;
  }
  h1 {
    margin: 6px 0 14px;
  }
}
</style>
