<template>
  <!-- Central skill repository: read-only entries with versions; skills enter
       via "add to library" from an agent panel and leave via explicit import. -->
  <div
    class="flex h-full min-h-0 flex-col gap-2 p-2"
    data-test="skills-body">
    <div class="flex flex-wrap items-center gap-1">
      <Button
        size="small"
        icon="pi pi-plus"
        :label="t('assetLibrary.newSkill')"
        data-test="asset-new-skill"
        @click="wizardVisible = true" />
      <Button
        size="small"
        severity="secondary"
        icon="pi pi-upload"
        :label="t('assetLibrary.addToLibrary')"
        data-test="asset-add-skill"
        @click="addVisible = true" />
      <Button
        size="small"
        severity="secondary"
        icon="pi pi-download"
        :label="t('assetLibrary.import')"
        data-test="asset-import-skill"
        @click="importVisible = true" />
      <Button
        size="small"
        severity="secondary"
        icon="pi pi-refresh"
        :aria-label="t('assetLibrary.refresh')"
        data-test="asset-refresh-skills"
        @click="load" />
    </div>

    <input
      v-model="query"
      type="search"
      class="w-full rounded border border-solid border-gray-light px-2 py-1 text-xs dark:border-[#555]"
      :placeholder="t('assetLibrary.searchPlaceholder')"
      data-test="asset-skill-search" />

    <div
      class="min-h-0 flex-1 overflow-y-auto"
      data-test="asset-skill-list">
      <p
        v-if="!loading && filtered.length === 0"
        class="text-xs text-gray-500 dark:text-gray-400"
        data-test="asset-skill-empty">
        {{ t('assetLibrary.empty') }}
      </p>
      <div
        v-for="skill in filtered"
        :key="skill.name"
        role="button"
        tabindex="0"
        class="mb-1 cursor-pointer rounded border border-solid border-gray-light px-2 py-1.5 text-xs dark:border-[#555]"
        :data-test="`asset-skill-${skill.name}`"
        @click="select(skill.name)"
        @contextmenu.prevent="openMenu(skill, $event)">
        <div class="flex items-center justify-between gap-2">
          <span class="truncate font-medium">{{ skill.name }}</span>
          <span
            class="shrink-0 rounded bg-gray-200 px-1.5 py-0.5 text-[10px] dark:bg-gray-700"
            :data-test="`asset-skill-version-${skill.name}`">
            v{{ skill.version }}
          </span>
        </div>
        <div class="truncate text-gray-500 dark:text-gray-400">
          {{ t('assetLibrary.source') }}: {{ skill.source_expert_id }} · {{ skill.source_type }}
        </div>
      </div>
    </div>

    <div
      class="shrink-0 overflow-y-auto border-t border-solid border-gray-200 pt-2 text-xs dark:border-gray-700"
      data-test="asset-skill-detail">
      <template v-if="detail">
        <div class="mb-1 flex items-center justify-between gap-2">
          <strong class="truncate">{{ detail.name }}</strong>
          <Button
            size="small"
            text
            severity="danger"
            :label="t('assetLibrary.delete')"
            data-test="asset-skill-delete"
            @click="remove" />
          <Button
            size="small"
            text
            :label="t('assetLibrary.close')"
            data-test="asset-skill-close"
            @click="detail = null" />
        </div>
        <p class="m-0 mb-1 text-gray-500 dark:text-gray-400">
          {{ t('assetLibrary.version') }}: v{{ detail.version }} · {{ t('assetLibrary.versionHistory') }}:
          {{ detail.version_history.length }}
        </p>
        <pre class="max-h-32 overflow-auto whitespace-pre-wrap break-words text-[11px]">{{ detail.skill_md }}</pre>
      </template>
      <p
        v-else
        class="m-0 text-gray-400 dark:text-gray-500">
        {{ t('assetLibrary.skillDetail') }}
      </p>
    </div>

    <div
      v-if="menuSkill"
      class="fixed z-50 rounded border border-solid border-gray-light bg-white p-1 shadow-lg dark:bg-[#2a2a36]"
      :style="{ left: `${menuX}px`, top: `${menuY}px` }"
      data-test="asset-skill-menu">
      <button
        type="button"
        class="block w-full px-2 py-1 text-left text-xs"
        data-test="asset-skill-edit-version"
        @click="openVersionDialog">
        {{ t('assetLibrary.editVersion') }}
      </button>
      <button
        type="button"
        class="block w-full px-2 py-1 text-left text-xs"
        data-test="asset-skill-view-history"
        @click="openVersionDialog">
        {{ t('assetLibrary.versionHistory') }}
      </button>
    </div>

    <ScaffoldSkillDialog
      v-model:visible="wizardVisible"
      @created="load" />
    <AddToLibraryDialog
      v-model:visible="addVisible"
      @added="load" />
    <ImportSkillDialog
      v-model:visible="importVisible"
      @imported="load" />
    <SkillVersionDialog
      v-model:visible="versionVisible"
      :skill="versionSkill"
      @updated="load" />
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import type { AssetSkillDetail, AssetSkillInfo } from '@/composables/bridge/asset-library';
import ScaffoldSkillDialog from './ScaffoldSkillDialog.vue';
import AddToLibraryDialog from './AddToLibraryDialog.vue';
import ImportSkillDialog from './ImportSkillDialog.vue';
import SkillVersionDialog from './SkillVersionDialog.vue';

const { t } = useI18n();

const skills = ref<AssetSkillInfo[]>([]);
const detail = ref<AssetSkillDetail | null>(null);
const query = ref('');
const loading = ref(false);
const wizardVisible = ref(false);
const addVisible = ref(false);
const importVisible = ref(false);
const versionVisible = ref(false);
const menuSkill = ref<AssetSkillInfo | null>(null);
const versionSkill = ref<AssetSkillInfo | null>(null);
const menuX = ref(0);
const menuY = ref(0);

const filtered = computed(() => {
  const needle = query.value.trim().toLowerCase();
  return needle ? skills.value.filter(skill => skill.name.includes(needle)) : skills.value;
});

async function load(): Promise<void> {
  loading.value = true;
  try {
    const response = await listAssetSkills();
    skills.value = response?.skills ?? [];
  } finally {
    loading.value = false;
  }
}

async function select(name: string): Promise<void> {
  const response = await getAssetSkill(name);
  detail.value = response?.skill ?? null;
}

async function remove(): Promise<void> {
  if (!detail.value) return;
  const name = detail.value.name;
  await deleteAssetSkill(name);
  detail.value = null;
  await load();
}

function openMenu(skill: AssetSkillInfo, event: MouseEvent): void {
  menuSkill.value = skill;
  menuX.value = event.clientX;
  menuY.value = event.clientY;
}

function openVersionDialog(): void {
  versionSkill.value = menuSkill.value;
  versionVisible.value = true;
  closeMenu();
}

function closeMenu(): void {
  menuSkill.value = null;
}

function onDocumentClick(): void {
  if (menuSkill.value) closeMenu();
}

onMounted(() => {
  void load();
  document.addEventListener('click', onDocumentClick);
});
onBeforeUnmount(() => document.removeEventListener('click', onDocumentClick));
</script>
