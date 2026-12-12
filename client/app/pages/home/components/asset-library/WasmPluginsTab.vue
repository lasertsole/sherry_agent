<template>
  <div
    class="flex flex-col h-full min-h-0"
    data-test="wasm-plugins-tab">
    <div class="flex items-center gap-1 px-2 py-2">
      <button
        type="button"
        class="px-2 py-1 rounded text-xs bg-theme-main text-white"
        data-test="wasm-plugin-upload-open"
        @click="uploadDialogVisible = true">
        {{ t('wasmPlugins.upload') }}
      </button>
      <button
        type="button"
        class="px-2 py-1 rounded text-xs bg-gray-100 dark:bg-[#2a2a36]"
        data-test="wasm-plugin-refresh"
        @click="load">
        {{ t('assetLibrary.refresh') }}
      </button>
    </div>

    <div class="px-2 pb-2">
      <input
        v-model="query"
        type="search"
        class="w-full rounded border border-gray-300 dark:border-[#555] bg-transparent px-2 py-1 text-xs"
        :placeholder="t('wasmPlugins.searchPlaceholder')"
        data-test="wasm-plugin-search" />
    </div>

    <div
      class="flex-1 min-h-0 overflow-y-auto"
      data-test="wasm-plugin-list">
      <div
        v-for="plugin in filtered"
        :key="plugin.name"
        class="flex items-center gap-2 px-2 py-2 rounded cursor-pointer hover:bg-gray-100 dark:hover:bg-[#2a2a36]"
        :class="selected === plugin.name ? 'bg-gray-100 dark:bg-[#2a2a36]' : ''"
        :data-test="`wasm-plugin-${plugin.name}`"
        @click="select(plugin)">
        <span class="pi pi-box text-xs" />
        <div class="min-w-0 flex-1">
          <div class="text-xs font-medium truncate">{{ plugin.name }}</div>
          <div class="text-[10px] text-gray-500 dark:text-gray-400 truncate">
            {{ plugin.version || '—' }} · {{ plugin.language || 'wasm' }} · {{ plugin.description || '' }}
          </div>
        </div>
        <span
          class="text-[10px] px-1.5 py-0.5 rounded"
          :class="
            plugin.healthy
              ? plugin.enabled
                ? 'bg-green-100 dark:bg-green-900'
                : 'bg-gray-200 dark:bg-gray-700'
              : 'bg-red-100 dark:bg-red-900'
          "
          :data-test="`wasm-plugin-status-${plugin.name}`">
          {{
            plugin.healthy
              ? plugin.enabled
                ? t('wasmPlugins.enabled')
                : t('wasmPlugins.disabled')
              : t('wasmPlugins.unhealthy')
          }}
        </span>
        <button
          type="button"
          class="px-1.5 py-0.5 rounded text-[10px] border border-gray-300 dark:border-[#555]"
          :data-test="`wasm-plugin-toggle-${plugin.name}`"
          @click.stop="toggle(plugin)">
          {{ plugin.enabled ? t('wasmPlugins.disable') : t('wasmPlugins.enable') }}
        </button>
        <button
          type="button"
          class="px-1.5 py-0.5 rounded text-[10px] border border-red-300 text-red-600"
          :data-test="`wasm-plugin-delete-${plugin.name}`"
          @click.stop="remove(plugin)">
          {{ t('assetLibrary.delete') }}
        </button>
      </div>

      <div
        v-if="filtered.length === 0"
        class="px-2 py-6 text-center text-xs text-gray-500 dark:text-gray-400"
        data-test="wasm-plugin-empty">
        {{ t('wasmPlugins.empty') }}
      </div>
    </div>

    <WasmPluginDetail
      :plugin="detail"
      @close="detail = null" />

    <Dialog
      v-model:visible="uploadDialogVisible"
      modal
      :style="{ width: '420px' }"
      data-test="wasm-plugin-upload-dialog">
      <template #header>{{ t('wasmPlugins.uploadTitle') }}</template>
      <div class="flex flex-col gap-2">
        <label class="text-xs">
          {{ t('wasmPlugins.manifestLabel') }}
          <textarea
            v-model="manifestText"
            class="w-full h-28 rounded border border-gray-300 dark:border-[#555] bg-transparent p-2 text-xs font-mono"
            data-test="wasm-plugin-manifest-input" />
        </label>
        <label class="text-xs">
          {{ t('wasmPlugins.moduleLabel') }}
          <input
            type="file"
            accept=".wasm"
            class="w-full text-xs"
            data-test="wasm-plugin-module-input"
            @change="onModuleChange" />
        </label>
        <div
          v-if="error"
          class="text-xs text-red-600"
          data-test="wasm-plugin-upload-error">
          {{ error }}
        </div>
      </div>
      <template #footer>
        <button
          type="button"
          class="px-2 py-1 rounded text-xs bg-gray-100 dark:bg-[#2a2a36]"
          data-test="wasm-plugin-upload-cancel"
          @click="uploadDialogVisible = false">
          {{ t('assetLibrary.cancel') }}
        </button>
        <button
          type="button"
          class="px-2 py-1 rounded text-xs bg-theme-main text-white disabled:opacity-50"
          :disabled="uploading"
          data-test="wasm-plugin-upload-submit"
          @click="upload">
          {{ t('wasmPlugins.upload') }}
        </button>
      </template>
    </Dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import Dialog from 'primevue/dialog';
import type { WasmPluginInfo } from '@/composables/bridge/wasm-plugins';
import WasmPluginDetail from './WasmPluginDetail.vue';

const { t } = useI18n();

const plugins = ref<WasmPluginInfo[]>([]);
const query = ref('');
const selected = ref('');
const detail = ref<WasmPluginInfo | null>(null);
const uploadDialogVisible = ref(false);
const manifestText = ref('');
const moduleFile = ref<File | null>(null);
const error = ref('');
const uploading = ref(false);

const filtered = computed(() => {
  const q = query.value.trim().toLowerCase();
  return q ? plugins.value.filter(p => p.name.toLowerCase().includes(q)) : plugins.value;
});

async function load(): Promise<void> {
  try {
    const response = await listWasmPlugins();
    plugins.value = response?.plugins ?? [];
  } finally {
    // transport returns null on network failure; keep the last known list.
  }
}

async function select(plugin: WasmPluginInfo): Promise<void> {
  selected.value = plugin.name;
  detail.value = plugin;
}

async function toggle(plugin: WasmPluginInfo): Promise<void> {
  const result = await toggleWasmPlugin(plugin.name, !plugin.enabled);
  if (result?.success) await load();
}

async function remove(plugin: WasmPluginInfo): Promise<void> {
  await deleteWasmPlugin(plugin.name);
  if (detail.value?.name === plugin.name) detail.value = null;
  await load();
}

function onModuleChange(event: Event): void {
  const input = event.target as HTMLInputElement;
  moduleFile.value = input.files?.[0] ?? null;
}

async function upload(): Promise<void> {
  error.value = '';
  if (!moduleFile.value) {
    error.value = t('wasmPlugins.moduleRequired');
    return;
  }
  uploading.value = true;
  try {
    let name = '';
    try {
      const parsed = JSON.parse(manifestText.value) as { name?: string };
      name = parsed.name ?? '';
    } catch {
      error.value = t('wasmPlugins.invalidManifest');
      return;
    }
    const result = await uploadWasmPlugin({
      name,
      manifest: manifestText.value,
      module: moduleFile.value
    });
    if (!result?.success) {
      error.value = result?.message || t('assetLibrary.invalid');
      return;
    }
    uploadDialogVisible.value = false;
    manifestText.value = '';
    moduleFile.value = null;
    await load();
  } finally {
    uploading.value = false;
  }
}

onMounted(() => {
  void load();
});
</script>
