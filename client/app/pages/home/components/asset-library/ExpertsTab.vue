<template>
  <div
    class="flex h-full min-h-0 flex-col"
    data-test="experts-body">
    <div class="flex shrink-0 justify-end px-2 py-1">
      <Button
        size="small"
        icon="pi pi-plus"
        :label="t('assetLibrary.newSessionFromExpert')"
        data-test="expert-new-session"
        @click="dialogVisible = true" />
    </div>
    <div class="min-h-0 flex-1 overflow-hidden">
      <ExpertListPanel />
    </div>
    <NewSessionFromExpertDialog v-model:visible="dialogVisible" />
  </div>
</template>

<script setup lang="ts">
import { ref } from 'vue';
import { useI18n } from 'vue-i18n';
import ExpertListPanel from '../nav/ExpertListPanel.vue';
import NewSessionFromExpertDialog from './NewSessionFromExpertDialog.vue';

const { t } = useI18n();
const dialogVisible = ref(false);
</script>
