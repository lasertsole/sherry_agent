<template>
  <div
    v-if="plugin"
    class="shrink-0 overflow-y-auto border-t border-solid border-gray-200 dark:border-[#555] p-3"
    data-test="wasm-plugin-detail">
    <div class="flex items-center justify-between gap-2 mb-2">
      <div class="min-w-0">
        <div
          class="text-sm font-semibold truncate"
          data-test="wasm-plugin-detail-name">
          {{ plugin.name }}
        </div>
        <div class="text-xs text-gray-500 dark:text-gray-400">
          {{ plugin.version || '—' }} · {{ plugin.language || 'wasm' }}
        </div>
      </div>
      <button
        type="button"
        class="px-2 py-1 rounded text-xs bg-gray-100 dark:bg-[#2a2a36]"
        data-test="wasm-plugin-detail-close"
        @click="emit('close')">
        {{ t('assetLibrary.close') }}
      </button>
    </div>

    <p class="text-xs text-gray-600 dark:text-gray-300 mb-2">
      {{ plugin.description || '—' }}
    </p>

    <div class="text-xs font-semibold mb-1">{{ t('wasmPlugins.capabilities') }}</div>
    <div
      class="flex flex-wrap gap-1 mb-3"
      data-test="wasm-plugin-detail-capabilities">
      <template
        v-for="(patterns, kind) in capabilities"
        :key="kind">
        <span
          v-for="pattern in patterns"
          :key="`${kind}-${pattern}`"
          class="px-1.5 py-0.5 rounded bg-gray-100 dark:bg-[#2a2a36] text-[10px]">
          {{ kind }}: {{ pattern }}
        </span>
      </template>
      <span
        v-if="!hasCapabilities"
        class="text-[10px] text-gray-400 dark:text-gray-500"
        data-test="wasm-plugin-detail-no-capabilities">
        {{ t('wasmPlugins.noCapabilities') }}
      </span>
    </div>

    <div class="text-xs font-semibold mb-1">{{ t('wasmPlugins.testRun') }}</div>
    <textarea
      v-model="argsJson"
      class="w-full h-20 rounded border border-gray-300 dark:border-[#555] bg-transparent p-2 text-xs font-mono"
      :placeholder="t('wasmPlugins.argsPlaceholder')"
      data-test="wasm-plugin-test-args" />
    <button
      type="button"
      class="mt-2 px-2 py-1 rounded text-xs bg-theme-main text-white disabled:opacity-50"
      :disabled="testing"
      data-test="wasm-plugin-test-run"
      @click="runTest">
      {{ testing ? t('wasmPlugins.running') : t('wasmPlugins.run') }}
    </button>
    <pre
      v-if="testOutput"
      class="mt-2 p-2 rounded bg-gray-100 dark:bg-[#2a2a36] text-[10px] overflow-auto max-h-32"
      data-test="wasm-plugin-test-output"
      >{{ testOutput }}</pre>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import type { WasmPluginInfo } from '@/composables/bridge/wasm-plugins';

const props = defineProps<{ plugin: WasmPluginInfo | null }>();
const emit = defineEmits<{ close: [] }>();
const { t } = useI18n();

const argsJson = ref('{}');
const testOutput = ref('');
const testing = ref(false);

const capabilities = computed(() => props.plugin?.capabilities ?? {});
const hasCapabilities = computed(() =>
  Object.values(capabilities.value).some(patterns => Array.isArray(patterns) && patterns.length > 0)
);

watch(
  () => props.plugin?.name,
  () => {
    argsJson.value = '{}';
    testOutput.value = '';
  }
);

async function runTest(): Promise<void> {
  if (!props.plugin) return;
  testing.value = true;
  testOutput.value = '';
  try {
    let args: Record<string, unknown> = {};
    try {
      args = JSON.parse(argsJson.value || '{}') as Record<string, unknown>;
    } catch {
      testOutput.value = t('wasmPlugins.invalidArgs');
      return;
    }
    const result = await testWasmPlugin(props.plugin.name, args);
    testOutput.value = result?.success
      ? JSON.stringify(result.result ?? {}, null, 2)
      : result?.message || t('assetLibrary.invalid');
  } finally {
    testing.value = false;
  }
}
</script>
