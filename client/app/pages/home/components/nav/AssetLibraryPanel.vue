<template>
  <!-- Asset library: one left-column panel grouping the three reusable asset
       types (skills / experts / teams). Each tab reuses an existing panel
       component so the management logic stays in one place. -->
  <div
    class="asset-library-panel flex flex-col h-full min-h-0"
    data-test="asset-library-panel">
    <div
      class="flex items-center gap-1 px-2 py-2 border-b border-solid border-gray-200 dark:border-gray-700"
      data-test="asset-library-tabs">
      <button
        v-for="tab in tabs"
        :key="tab.id"
        type="button"
        class="px-2 py-1 rounded text-sm transition-colors"
        :class="
          activeTab === tab.id ? 'bg-theme-main text-white' : 'text-gray-500 hover:bg-gray-100 dark:hover:bg-gray-800'
        "
        :data-test="`asset-tab-${tab.id}`"
        :aria-label="t(tab.labelKey)"
        @click="activeTab = tab.id">
        {{ t(tab.labelKey) }}
      </button>
    </div>
    <div
      class="flex-1 min-h-0 overflow-hidden"
      data-test="asset-library-body">
      <KeepAlive>
        <component
          :is="activeComponent"
          :key="activeTab" />
      </KeepAlive>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, markRaw, ref, type Component } from 'vue';
import { useI18n } from 'vue-i18n';
import ExpertsTab from '@/pages/home/components/asset-library/ExpertsTab.vue';
import TeamListPanel from './TeamListPanel.vue';
import AssetSkillsTab from '@/pages/home/components/asset-library/AssetSkillsTab.vue';

const { t } = useI18n();

type TabId = 'skills' | 'experts' | 'teams';
const activeTab = ref<TabId>('skills');

const tabs: { id: TabId; labelKey: string }[] = [
  { id: 'skills', labelKey: 'assetLibrary.tabSkills' },
  { id: 'experts', labelKey: 'assetLibrary.tabExperts' },
  { id: 'teams', labelKey: 'assetLibrary.tabTeams' }
];

const components: Record<TabId, Component> = {
  skills: markRaw(AssetSkillsTab),
  experts: markRaw(ExpertsTab),
  teams: markRaw(TeamListPanel)
};

const activeComponent = computed(() => components[activeTab.value]);
</script>
