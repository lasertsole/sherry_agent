<template>
  <!-- Right-sidebar tab body: mounted and unmounted with the tab, which drives the
       subscription lifecycle (the inner frontend/backend tabs stay here; the sidebar owns
       only the outer tab strip). -->
  <div class="flex flex-col h-full min-h-0">
    <TabView
      v-model:activeIndex="activeTab"
      class="flex-1 min-h-0">
      <!-- ===== Frontend logs Tab ===== -->
      <TabPanel
        value="frontend"
        :header="t('logs.tabs.frontend')">
        <div class="flex flex-col gap-3 h-full">
          <!-- Toolbar: type + per-day bucket dropdown (mirroring the server tab's "file per day" hierarchy) -->
          <div class="flex items-center gap-2 flex-wrap">
            <Select
              :model-value="selectedType"
              :options="logTypes"
              :placeholder="t('logs.tabs.frontend')"
              class="w-36"
              size="small"
              :loading="loadingTypes"
              @update:model-value="onTypeChange">
              <template #option="slotProps">
                {{ t(`logs.type.${slotProps.option}`) }}
              </template>
            </Select>
            <Select
              :model-value="selectedBucket"
              :options="buckets"
              option-label="name"
              option-value="name"
              :placeholder="t('logs.bucket')"
              class="w-64"
              size="small"
              :loading="loadingBucketContent"
              @update:model-value="onBucketChange">
              <template #option="slotProps">
                <div
                  :class="[
                    'flex items-center justify-between gap-2',
                    slotProps.option.is_current
                      ? 'rounded-md bg-green-100/80 px-1.5 py-0.5 text-green-800 dark:bg-green-500/20 dark:text-green-300'
                      : ''
                  ]">
                  <span :class="slotProps.option.is_current ? 'font-medium' : ''">
                    {{ slotProps.option.name }}
                  </span>
                  <i
                    v-if="slotProps.option.is_current"
                    class="pi pi-play-circle text-green-600 dark:text-green-400"
                    :title="t('logs.currentFile')" />
                </div>
              </template>
            </Select>
            <Button
              :icon="frontendLive ? 'pi pi-pause' : 'pi pi-play'"
              :label="frontendLive ? t('logs.pause') : t('logs.live')"
              :severity="frontendLive ? 'warn' : 'success'"
              size="small"
              :disabled="!selectedBucket || !selectedBucketIsCurrent"
              :title="selectedBucketIsCurrent ? '' : (t('logs.liveDisabledHint') as string)"
              @click="toggleFrontendLive" />
            <Button
              icon="pi pi-refresh"
              :label="t('logs.refresh')"
              size="small"
              :disabled="!selectedBucket"
              @click="loadBucketContent" />
            <Button
              icon="pi pi-trash"
              :label="t('logs.clear')"
              size="small"
              severity="secondary"
              @click="clearFrontend" />
            <div class="flex items-center gap-1.5 ml-auto">
              <span class="text-xs text-gray-500 dark:text-gray-400">{{ t('logs.autoScroll') }}</span>
              <ToggleSwitch v-model="frontendAutoScroll" />
            </div>
          </div>

          <!-- Connection status hint -->
          <div
            v-if="frontendLive"
            class="flex items-center gap-2 text-xs">
            <i class="pi pi-circle-fill text-green-500" />
            <span class="text-gray-500 dark:text-gray-400">
              {{ t('logs.connected') }}
            </span>
          </div>

          <!-- Frontend log console -->
          <div
            ref="frontendConsoleRef"
            class="flex-1 min-h-0 overflow-auto rounded-lg bg-gray-50 dark:bg-gray-800/50 p-3 font-mono text-xs leading-relaxed"
            @scroll="onFrontendScroll">
            <div
              v-if="loadingBucketContent"
              class="flex items-center justify-center h-full">
              <ProgressSpinner style="width: 2rem; height: 2rem" />
            </div>
            <template v-else-if="frontendLines.length > 0">
              <div
                v-for="(line, index) in frontendLines"
                :key="index"
                :class="levelClass(line.level)"
                class="whitespace-pre-wrap break-all">
                {{ line.text }}
              </div>
            </template>
            <div
              v-else
              class="flex items-center justify-center h-full text-sm text-gray-400 dark:text-gray-500">
              {{ t('logs.empty') }}
            </div>
          </div>
        </div>
      </TabPanel>

      <!-- ===== Backend logs Tab ===== -->
      <TabPanel
        value="backend"
        :header="t('logs.tabs.backend')">
        <div class="flex flex-col gap-3 h-full">
          <!-- Toolbar: type mega-bucket + date column + PID column (each row maps to one real log file, located by date + PID) -->
          <div class="flex items-center gap-2 flex-wrap">
            <Select
              :model-value="serverSelectedType"
              :options="serverLogTypes"
              :placeholder="t('logs.tabs.backend')"
              class="w-36"
              size="small"
              :loading="loadingFiles"
              @update:model-value="onServerTypeChange">
              <template #option="slotProps">
                {{ t(`logs.type.${slotProps.option}`) }}
              </template>
            </Select>
            <Select
              :model-value="serverSelectedDate"
              :options="serverDates"
              :placeholder="t('logs.bucket')"
              class="w-36"
              size="small"
              :loading="loadingFiles"
              @update:model-value="onServerDateChange" />
            <Select
              :model-value="serverSelectedPid"
              :options="serverPidsForDate"
              option-value="pid"
              option-label="pid"
              :placeholder="t('logs.pid')"
              class="w-28"
              size="small"
              :loading="loadingFiles"
              :disabled="!serverSelectedDate"
              @update:model-value="onServerPidChange">
              <template #option="slotProps">
                <div
                  :class="[
                    'flex items-center justify-between gap-2',
                    slotProps.option.is_current
                      ? 'rounded-md bg-green-100/80 px-1.5 py-0.5 text-green-800 dark:bg-green-500/20 dark:text-green-300'
                      : ''
                  ]">
                  <span :class="slotProps.option.is_current ? 'font-medium' : ''">
                    PID {{ slotProps.option.pid }}
                  </span>
                  <i
                    v-if="slotProps.option.is_current"
                    class="pi pi-play-circle text-green-600 dark:text-green-400"
                    :title="t('logs.currentFile')" />
                </div>
              </template>
            </Select>
            <Button
              :icon="live ? 'pi pi-pause' : 'pi pi-play'"
              :label="live ? t('logs.pause') : t('logs.live')"
              :severity="live ? 'warn' : 'success'"
              size="small"
              :disabled="!serverSelectedBucket || !serverSelectedBucketIsCurrent"
              :title="serverSelectedBucketIsCurrent ? '' : (t('logs.liveDisabledHint') as string)"
              v-debounce:click.500="toggleLive" />
            <Button
              icon="pi pi-refresh"
              :label="t('logs.refresh')"
              size="small"
              :disabled="!serverSelectedBucket"
              v-debounce:click.300="loadContent" />
            <Button
              icon="pi pi-trash"
              :label="t('logs.clear')"
              size="small"
              severity="secondary"
              @click="clearBackend" />
            <div class="flex items-center gap-1.5 ml-auto">
              <span class="text-xs text-gray-500 dark:text-gray-400">{{ t('logs.autoScroll') }}</span>
              <ToggleSwitch v-model="autoScroll" />
            </div>
          </div>

          <!-- Connection status hint -->
          <div
            v-if="live"
            class="flex items-center gap-2 text-xs">
            <i
              :class="[
                'pi',
                wsStatus === 'connected' ? 'pi-circle-fill text-green-500' : 'pi-spin pi-spinner text-amber-500'
              ]" />
            <span class="text-gray-500 dark:text-gray-400">
              {{ wsStatus === 'connected' ? t('logs.connected') : t('logs.connecting') }}
            </span>
          </div>

          <!-- Backend log console -->
          <div
            ref="consoleRef"
            class="flex-1 min-h-0 overflow-auto rounded-lg bg-gray-50 dark:bg-gray-800/50 p-3 font-mono text-xs leading-relaxed"
            @scroll="onConsoleScroll">
            <div
              v-if="loadingContent"
              class="flex items-center justify-center h-full">
              <ProgressSpinner style="width: 2rem; height: 2rem" />
            </div>
            <template v-else-if="lines.length > 0">
              <div
                v-for="(line, index) in lines"
                :key="index"
                :class="levelClass(line.level)"
                class="whitespace-pre-wrap break-all">
                {{ formatLine(line) }}
              </div>
            </template>
            <div
              v-else
              class="flex items-center justify-center h-full text-sm text-gray-400 dark:text-gray-500">
              {{ t('logs.empty') }}
            </div>
          </div>
        </div>
      </TabPanel>
    </TabView>
  </div>
</template>

<script lang="ts" setup>
import { ref, onMounted, onBeforeUnmount } from 'vue';
import { useI18n } from 'vue-i18n';
import messages from '@/i18n/locales/components/LogsPanel.json';
import { MAX_LOG_LINES, useFrontendLogs } from './use-frontend-logs';
import { formatLine, levelClass, useServerLogs } from './use-server-logs';

const { t } = useI18n({ useScope: 'local', messages });

const activeTab = ref(0);

const {
  frontendLines,
  logTypes,
  buckets,
  selectedType,
  selectedBucket,
  loadingTypes,
  loadingBucketContent,
  frontendLive,
  frontendAutoScroll,
  frontendConsoleRef,
  selectedBucketIsCurrent,
  loadTypeList,
  loadBucketContent,
  onTypeChange,
  onBucketChange,
  toggleFrontendLive,
  clearFrontend,
  onFrontendScroll,
  reset: resetFrontend
} = useFrontendLogs();

const {
  loadingFiles,
  loadingContent,
  lines,
  live,
  autoScroll,
  wsStatus,
  serverLogTypes,
  serverSelectedType,
  serverDates,
  serverPidsForDate,
  serverSelectedDate,
  serverSelectedPid,
  serverSelectedBucket,
  serverSelectedBucketIsCurrent,
  consoleRef,
  loadFileList,
  loadContent,
  onServerDateChange,
  onServerPidChange,
  onServerTypeChange,
  toggleLive,
  clearBackend,
  onConsoleScroll,
  reset: resetServer
} = useServerLogs(MAX_LOG_LINES);

/** Tab mounted: load the frontend bucket history + the backend file list. */
const activate = () => {
  loadTypeList();
  loadFileList();
};

/** Tab unmounted: stop live streams and reset state (frontend history is kept for next viewing). */
const deactivate = () => {
  resetFrontend();
  resetServer();
};

// The tab's lifetime drives the subscription lifecycle.
onMounted(activate);
onBeforeUnmount(deactivate);
</script>

<style scoped>
/* Fill the tab: the strip keeps its own height and the panels area is what
   stretches, so the log console below the toolbar rows takes the whole
   remaining height instead of the old fixed 40-60vh block with dead space
   underneath. Same chain as ExtendPanel / ConfigPanel, with ONE difference:
   the panel here SHRINKS as well (`flex: 1 1 auto`) — a log console must never
   drive the layout with its content, it scrolls inside its own box, so the
   panel is always exactly the panels-area height. (ExtendPanel is grow-only on
   purpose: a long channel grid must scroll the panels area instead of being
   squashed.) */
:deep(.p-tabview) {
  display: flex;
  flex-direction: column;
  flex: 1 1 auto;
  min-height: 0;
}

/* This PrimeVue version renders the strip as .p-tabview-tablist-container
   (there is no .p-tabview-nav): keep it at its own height so the panels area
   below is the only thing that scrolls. */
:deep(.p-tabview-tablist-container) {
  flex-shrink: 0;
}

:deep(.p-tabview-panels) {
  display: flex;
  flex-direction: column;
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
}

:deep(.p-tabview-panel) {
  display: flex;
  flex-direction: column;
  flex: 1 1 auto;
  min-height: 0;
}
</style>
