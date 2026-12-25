<template>
  <main class="icon-catalog">
    <h1>Sherry / SVG</h1>
    <div
      v-for="(_, name) in workbenchIcons"
      :key="name">
      <WorkbenchIcon
        v-for="size in [14, 18, 24]"
        :key="size"
        :name="name"
        :size="size" />{{ name }}
    </div>
  </main>
</template>
<script setup lang="ts">
import { workbenchIcons } from '~/common/workbench-icons';
</script>
<style scoped>
.icon-catalog {
  padding: 48px 5%;
  overflow: auto;
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(225px, 1fr));
  gap: 16px;
}
h1 {
  grid-column: 1/-1;
  font-size: 24px;
  font-weight: 600;
}
.icon-catalog div {
  display: flex;
  align-items: center;
  gap: 14px;
  padding-block: 10px;
  border-bottom: 1px solid var(--line);
}
svg {
  color: var(--accent);
}
</style>
