<template>
  <div
    class="team-list-panel flex flex-col h-full"
    data-test="team-list-panel">
    <small
      v-if="store.useMock"
      role="status"
      class="wb-demo"
      ><i
        class="pi pi-flask"
        aria-hidden="true" />
      {{ t('workbench.demo') }}</small
    >
    <div class="flex items-center justify-between px-3 py-2">
      <span class="font-medium">{{ t('nav.teams') }}</span>
      <Button
        icon="pi pi-plus"
        size="small"
        data-test="team-create"
        :aria-label="t('teams.create')"
        @click="onCreate" />
    </div>
    <div class="flex-1 overflow-y-auto px-3">
      <div
        v-if="store.loading"
        class="text-center py-4"
        data-test="team-loading">
        …
      </div>
      <div
        v-else-if="store.teams.length === 0"
        class="text-center py-4 text-gray-400 dark:text-gray-500"
        data-test="team-empty">
        {{ t('teams.empty') }}
      </div>
      <div
        v-else
        class="space-y-2">
        <ListItemCard
          v-for="team in store.teams"
          :key="team.name"
          icon="pi pi-sitemap"
          :title="team.name"
          :meta="[
            { icon: 'pi pi-users', value: `${team.members.length} ${t('teams.membersSuffix')}` },
            { icon: 'pi pi-cog', value: team.host }
          ]"
          data-test="team-card"
          @click="onEdit(team)" />
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { onMounted } from 'vue';
import { useI18n } from 'vue-i18n';
import { useTeamRegistryStore, type TeamConfig } from '@/stores/team-registry';
import { useExpertRegistryStore } from '@/stores/expert-registry';
import { useRightSidebarStore } from '@/stores/right-sidebar';
import ListItemCard from '@/components/ListItemCard.vue';

const { t } = useI18n();
const store = useTeamRegistryStore();
const experts = useExpertRegistryStore();
const rightSidebar = useRightSidebarStore();

function onEdit(team: TeamConfig): void {
  rightSidebar.openTab('teamEdit', { teamName: team.name });
}
function onCreate(): void {
  rightSidebar.openTab('teamEdit', { teamName: null });
}

onMounted(() => {
  void experts.useBackend();
  void store.loadAll().then(() => store.useBackend());
});
</script>
