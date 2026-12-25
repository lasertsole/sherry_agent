<template>
  <!-- Right-sidebar tab body: mounted with the tab (load, onMounted) and unmounted
       with it (state reset, onBeforeUnmount); the sidebar owns the tab strip. -->
  <div class="flex flex-col h-full min-h-0 overflow-x-auto overflow-y-hidden p-4 min-w-[520px]">
    <!-- The sidebar baseline (RIGHT_SIDEBAR_PANEL_MIN_WIDTH) is an INLINE
         min-width on the panel root, which would win over this root's class;
         repeating the two-column floor on the content wrapper is what actually
         makes the panel wider than that baseline and scroll here. -->
    <div class="flex min-w-[520px] flex-1 min-h-0 flex-col gap-3">
      <!-- Loading skeleton mirrors the real layout (category chips + list +
           editor) instead of a lone spinner, so the panel does not jump when
           the data arrives. -->
      <div
        v-if="loading"
        class="flex flex-col gap-3"
        data-test="skills-skeleton">
        <Skeleton
          width="40%"
          height="1.2rem" />
        <div class="flex flex-wrap gap-2">
          <Skeleton
            v-for="n in 3"
            :key="n"
            width="6rem"
            height="2rem"
            border-radius="0.375rem" />
        </div>
        <div class="flex gap-3">
          <div class="flex w-72 flex-col gap-1">
            <Skeleton
              v-for="n in 5"
              :key="n"
              height="2.5rem"
              border-radius="0.5rem" />
          </div>
          <div class="flex flex-1 flex-col gap-1">
            <Skeleton
              width="60%"
              height="0.8rem" />
            <Skeleton height="2rem" />
            <Skeleton
              width="80%"
              height="0.8rem" />
            <Skeleton height="2rem" />
          </div>
        </div>
      </div>
      <template v-else>
        <div class="flex gap-2 flex-wrap">
          <Button
            v-for="cat in categories"
            :key="cat.key"
            :label="t(cat.i18nKey) + ' (' + (groupedSkills[cat.key]?.length || 0) + ')'"
            :severity="activeCategory === cat.key ? undefined : 'secondary'"
            size="small"
            @click="activeCategory = cat.key" />
        </div>
        <div
          v-if="activeCategory !== 'builtin'"
          class="flex items-center gap-2">
          <Button
            size="small"
            severity="secondary"
            icon="pi pi-upload"
            :label="t('skills.tabs.addToLibrary')"
            data-test="skills-add-to-library"
            @click="openAddToLibrary" />
          <Button
            size="small"
            severity="secondary"
            icon="pi pi-download"
            :label="t('skills.tabs.importFromLibrary')"
            data-test="skills-import-from-library"
            @click="openImportFromLibrary" />
        </div>
        <div class="flex flex-1 min-h-0 gap-3">
          <div class="w-72 shrink-0 flex min-h-0 flex-col gap-1 pr-1">
            <div
              v-if="activeCategory === 'auto'"
              class="flex flex-col gap-2 pb-2">
              <div class="flex items-center gap-2">
                <Button
                  :label="t('skills.tabs.runCurator')"
                  :loading="curatorRunning"
                  :disabled="curatorRunning"
                  icon="pi pi-refresh"
                  size="small"
                  class="shrink-0"
                  style="flex-shrink: 0"
                  v-debounce:click.500="runCurator" />
                <Button
                  v-tooltip.right="t('skills.tabs.runCuratorHint')"
                  icon="pi pi-question-circle"
                  severity="secondary"
                  text
                  rounded
                  size="small"
                  :aria-label="t('skills.tabs.runCurator')"
                  class="p-button-icon-only" />
              </div>
              <div
                v-if="curatorResult || curatorError"
                class="flex items-center gap-1">
                <span
                  v-if="curatorResult"
                  class="text-xs text-gray-500 dark:text-gray-400"
                  >{{ curatorResult }}</span
                >
                <span
                  v-else-if="curatorError"
                  class="text-xs text-red-500 dark:text-red-400"
                  >{{ curatorError }}</span
                >
              </div>
              <div
                class="self-center w-full flex flex-col gap-1 bg-white dark:bg-gray-800 rounded-lg p-2 border border-gray-200 dark:border-gray-700">
                <label class="text-xs text-gray-500 dark:text-gray-400">
                  {{ t('skills.tabs.autoMaintenanceInterval') }}（{{ t('skills.tabs.autoMaintenanceIntervalUnit') }}）
                </label>
                <SelectButton
                  v-model="autoIntervalDays"
                  :options="autoIntervalOptions"
                  optionLabel="label"
                  optionValue="value"
                  :allowEmpty="false"
                  :disabled="intervalSaving"
                  size="small"
                  class="self-center w-fit [&>button]:px-1.5 [&>button]:py-0 [&>button]:text-xs [&>button]:min-w-8 [&>button]:mr-1 last:[&>button]:mr-0 [&>button]:rounded-md"
                  @change="onAutoIntervalChange" />
                <div class="flex items-center gap-1">
                  <span class="text-xs text-gray-400 dark:text-gray-500">
                    {{ t('skills.tabs.lastMaintenance') }}:
                  </span>
                  <span class="text-xs text-gray-500 dark:text-gray-400">
                    {{ lastMaintenanceDisplay }}
                  </span>
                </div>
                <span
                  v-if="intervalMessage"
                  class="text-xs"
                  :class="intervalError ? 'text-red-500 dark:text-red-400' : 'text-green-600 dark:text-green-400'">
                  {{ intervalMessage }}
                </span>
              </div>
            </div>
            <div
              v-if="activeCategory === 'third_party'"
              class="flex flex-col gap-1 pb-1">
              <div class="flex items-center gap-2">
                <Button
                  :label="t('skills.tabs.uploadSkill')"
                  :loading="uploading"
                  :disabled="uploading"
                  icon="pi pi-upload"
                  size="small"
                  @click="fileInput?.click()" />
                <input
                  :key="fileInputKey"
                  ref="fileInput"
                  type="file"
                  accept=".md,text/markdown"
                  class="hidden"
                  @change="handleUpload" />
              </div>
              <span
                v-if="uploadStatus"
                class="text-xs text-green-600 dark:text-green-400"
                >{{ uploadStatus }}</span
              >
              <span
                v-else-if="uploadError"
                class="text-xs text-red-500 dark:text-red-400"
                >{{ uploadError }}</span
              >
              <span
                v-else-if="toggleError"
                class="text-xs text-red-500 dark:text-red-400"
                >{{ toggleError }}</span
              >
              <span
                v-else
                class="text-xs text-gray-400 dark:text-gray-500"
                >{{ t('skills.tabs.uploadSkillHint') }}</span
              >
              <ul
                v-if="uploadWarnings.length"
                class="mt-1 flex flex-col gap-0.5"
                role="alert"
                aria-live="polite">
                <li
                  v-for="warn in uploadWarnings"
                  :key="warn"
                  class="text-xs text-amber-600 dark:text-amber-400">
                  {{ warn }}
                </li>
              </ul>
            </div>
            <div class="flex flex-1 min-h-0 flex-col gap-1 overflow-y-auto pr-1">
              <div
                v-for="skill in currentSkills"
                :key="skill.location"
                :class="[
                  'px-3 py-1.5 rounded-lg cursor-pointer text-xs leading-snug break-all border border-transparent',
                  selectedSkill?.location === skill.location
                    ? 'bg-gray-100 dark:bg-gray-700 border-gray-300 dark:border-gray-600'
                    : 'hover:bg-gray-50 dark:hover:bg-gray-800'
                ]"
                role="button"
                tabindex="0"
                :aria-pressed="selectedSkill?.location === skill.location"
                v-debounce:click.300="() => selectSkill(skill)"
                @keydown.enter.prevent="selectSkill(skill)"
                @keydown.space.prevent="selectSkill(skill)"
                :title="skill.name">
                <div class="flex items-center justify-between gap-2">
                  <span class="min-w-0 break-all">
                    {{ skill.name }}
                    <i
                      v-if="skill.pinned"
                      v-tooltip.right="t('skills.tabs.pinHint')"
                      class="pi pi-paperclip text-gray-400 dark:text-gray-500 ml-1" />
                  </span>
                  <div class="flex items-center gap-1 shrink-0">
                    <ToggleSwitch
                      v-if="activeCategory === 'third_party'"
                      :model-value="(skill as SkillInfo & { active?: boolean }).active ?? false"
                      :disabled="togglingActiveIds.has(skill.name)"
                      size="small"
                      @update:model-value="
                        toggleActive(skill as SkillInfo & { active?: boolean }, $event as boolean)
                      " />
                    <template v-if="activeCategory === 'auto'">
                      <Button
                        v-tooltip.top="skill.pinned ? t('skills.tabs.unpin') : t('skills.tabs.pin')"
                        :icon="skill.pinned ? 'pi pi-paperclip' : 'pi pi-paperclip'"
                        :severity="skill.pinned ? 'warn' : 'secondary'"
                        size="small"
                        :data-testid="`pin-skill-${skill.name}`"
                        class="p-button-icon-only"
                        :aria-label="skill.pinned ? t('skills.tabs.unpin') : t('skills.tabs.pin')"
                        @click.stop
                        v-debounce:click.300="() => togglePin(skill, !!skill.pinned)" />
                      <Button
                        v-tooltip.top="t('skills.tabs.delete')"
                        :disabled="!!skill.pinned"
                        icon="pi pi-trash"
                        severity="danger"
                        size="small"
                        :data-testid="`delete-skill-${skill.name}`"
                        class="p-button-icon-only"
                        :aria-label="t('skills.tabs.delete')"
                        @click.stop="confirmDelete(skill)" />
                    </template>
                  </div>
                </div>
              </div>
              <div
                v-if="currentSkills.length === 0"
                class="text-sm text-gray-400 dark:text-gray-500 px-3 py-2">
                {{ t('skills.empty') }}
              </div>
            </div>
          </div>
          <div class="flex-1 flex min-h-0 flex-col overflow-hidden rounded-lg bg-gray-50 dark:bg-gray-800/50">
            <div
              v-if="detailLoading"
              class="flex items-center justify-center h-full">
              <ProgressSpinner style="width: 2rem; height: 2rem" />
            </div>
            <template v-else-if="skillDetail">
              <div class="flex items-center justify-between p-4 pb-2 shrink-0">
                <div class="flex flex-col">
                  <span class="text-lg font-bold">{{ skillDetail.name }}</span>
                  <span
                    v-if="skillDetail.description"
                    class="text-sm text-gray-500 dark:text-gray-400"
                    >{{ skillDetail.description }}</span
                  >
                </div>
                <div class="flex items-center gap-2 shrink-0">
                  <Tag
                    v-if="isReadonly(activeCategory)"
                    :value="t('skills.readonly')"
                    severity="warn"
                    size="small" />
                  <Tag
                    :value="t(categoryI18nKey(activeCategory))"
                    severity="info"
                    size="small" />
                </div>
              </div>
              <div class="flex flex-1 min-h-0 overflow-hidden border-t border-gray-200 dark:border-gray-700">
                <div
                  v-if="skillTree.length"
                  class="w-64 shrink-0 overflow-y-auto border-r border-gray-200 dark:border-gray-700 py-2">
                  <div
                    v-for="row in skillTree"
                    :key="row.key"
                    class="flex items-center gap-1 py-0.5 cursor-pointer select-none rounded px-1"
                    :class="[
                      'text-xs',
                      selectedFile?.path === row.node.path
                        ? 'bg-gray-100 dark:bg-gray-700/50 text-gray-700 dark:text-gray-200'
                        : 'hover:bg-gray-100 dark:hover:bg-gray-700/50'
                    ]"
                    :style="{ paddingLeft: 4 + row.depth * 16 + 'px' }"
                    @click="selectFile(row.node)">
                    <i
                      :class="
                        row.node.type === 'dir'
                          ? expandedDirs.has(row.node.path)
                            ? 'pi pi-folder-open'
                            : 'pi pi-folder'
                          : fileIcon(row.node.name)
                      "
                      class="text-xs"
                      :style="row.node.type === 'dir' ? { color: '#f0b429' } : { color: '#6366f1' }" />
                    <span class="font-mono whitespace-pre">{{ row.node.name }}</span>
                  </div>
                  <div
                    v-if="!skillTree.length"
                    class="text-sm text-gray-400 dark:text-gray-500 px-3 py-2">
                    {{ t('skills.noFiles') }}
                  </div>
                </div>
                <pre
                  v-if="selectedContent !== null"
                  class="text-sm whitespace-pre-wrap font-mono m-0 p-4 overflow-y-auto flex-1 min-h-0">
                  {{ selectedContent }}
                </pre>
              </div>
            </template>
            <div
              v-else
              class="flex items-center justify-center h-full text-sm text-gray-400 dark:text-gray-500">
              {{ t('skills.selectHint') }}
            </div>
          </div>
        </div>
      </template>
    </div>
    <Dialog
      v-model:visible="deleteConfirmVisible"
      :header="t('skills.tabs.deleteTitle')"
      :modal="true"
      :closable="!deleteSaving"
      class="w-[90vw] md:w-[480px]">
      <p class="text-sm text-gray-700 dark:text-gray-300">
        {{ t('skills.tabs.deleteConfirm', { name: deleteTarget?.name ?? '' }) }}
      </p>
      <p
        v-if="deleteError"
        class="mt-2 text-sm text-red-500 dark:text-red-400">
        {{ deleteError }}
      </p>
      <div class="flex justify-end gap-2 mt-4">
        <Button
          :label="t('skills.tabs.cancel')"
          severity="secondary"
          size="small"
          :disabled="deleteSaving"
          @click="deleteConfirmVisible = false" />
        <Button
          :label="t('skills.tabs.delete')"
          severity="danger"
          size="small"
          :loading="deleteSaving"
          icon="pi pi-trash"
          v-debounce:click.500="performDelete" />
      </div>
    </Dialog>
    <AddToLibraryDialog
      v-model:visible="libraryAddVisible"
      :initial-name="libraryAddName"
      :initial-category="libraryAddCategory"
      @added="loadSkills" />
    <ImportSkillDialog
      v-model:visible="libraryImportVisible"
      :initial-category="libraryImportCategory"
      @imported="loadSkills" />
  </div>
</template>

<script lang="ts" setup>
import { ref, computed, onMounted, onBeforeUnmount, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import messages from '@/i18n/locales/components/SkillsPanel.json';
import dayjs from 'dayjs';
import type { SkillInfo, SkillDetail, SkillFileNode } from '@/composables/bridge';
import { logUtil } from '~/utils/log';
import AddToLibraryDialog from './asset-library/AddToLibraryDialog.vue';
import ImportSkillDialog from './asset-library/ImportSkillDialog.vue';

const { t } = useI18n({ useScope: 'local', messages });

const categories = [
  { key: 'builtin' as const, i18nKey: 'skills.tabs.builtin' },
  { key: 'auto' as const, i18nKey: 'skills.tabs.auto' },
  { key: 'third_party' as const, i18nKey: 'skills.tabs.thirdParty' }
];

const loading = ref(false);
const detailLoading = ref(false);
const allSkills = ref<SkillInfo[]>([]);
const activeCategory = ref<'builtin' | 'auto' | 'third_party'>('builtin');
const selectedSkill = ref<SkillInfo | null>(null);
const skillDetail = ref<SkillDetail | null>(null);
const curatorRunning = ref(false);
const curatorResult = ref('');
const curatorError = ref('');
const autoIntervalDays = ref<number | null>(null);
// Options use explicit { label, value } so PrimeVue renders the label as a
// String (ToggleButton's onLabel/offLabel demand String) while keeping the
// bound value numeric (autoIntervalDays is `number | null`).
const autoIntervalOptions = [
  { label: '1', value: 1 },
  { label: '2', value: 2 },
  { label: '3', value: 3 },
  { label: '4', value: 4 },
  { label: '5', value: 5 }
];
const lastMaintenance = ref<string | null>(null);
const intervalSaving = ref(false);
const intervalMessage = ref('');
const intervalError = ref(false);
const uploading = ref(false);
const uploadStatus = ref('');
const uploadError = ref('');
const uploadWarnings = ref<string[]>([]);
const toggleError = ref('');
// In-flight pin/activate toggle requests (tracked by skill.name to prevent double-click duplicate triggers)
const pinningIds = ref<Set<string>>(new Set());
const togglingActiveIds = ref<Set<string>>(new Set());
const fileInputKey = ref(0);
const fileInput = ref<HTMLInputElement | null>(null);
const deleteTarget = ref<SkillInfo | null>(null);
const deleteConfirmVisible = ref(false);
const deleteSaving = ref(false);
const deleteError = ref('');
const libraryAddVisible = ref(false);
const libraryAddName = ref('');
const libraryAddCategory = ref<'auto' | 'third_party'>('auto');
const libraryImportVisible = ref(false);
const libraryImportCategory = ref<'auto' | 'third_party'>('auto');

const groupedSkills = computed(() => {
  const groups: Record<string, SkillInfo[]> = { builtin: [], auto: [], third_party: [] };
  for (const s of allSkills.value) {
    const cat = s.category;
    if (groups[cat]) groups[cat].push(s);
    else groups.third_party?.push(s);
  }
  return groups;
});

const currentSkills = computed(() => groupedSkills.value[activeCategory.value] ?? []);

const lastMaintenanceDisplay = computed(() => {
  if (!lastMaintenance.value) return t('skills.tabs.lastMaintenanceNone');
  const parsed = dayjs(lastMaintenance.value);
  return parsed.isValid() ? parsed.format('YYYY-MM-DD HH:mm') : lastMaintenance.value;
});

const isReadonly = (category: string) => category === 'builtin' || category === 'auto';

const categoryI18nKey = (category: string) => {
  const found = categories.find(c => c.key === category);
  return found ? found.i18nKey : 'skills.tabs.thirdParty';
};

const stripFrontmatter = (content: string) => {
  if (content.startsWith('---')) {
    const parts = content.split('---', 3);
    const body = parts[2];
    if (parts.length >= 3 && body !== undefined) return body.trim();
  }
  return content;
};

/** Nested representation of a skill's directory structure. */
interface TreeNode {
  node: SkillFileNode;
  children: TreeNode[];
}

/**
 * Build a nested tree from the backend's flat `files[]` listing (depth-first order).
 * @param files
 */
const buildTree = (files: SkillFileNode[]): TreeNode[] => {
  // Build a proper nested tree by accumulating each node on its parent path.
  const byPath = new Map<string, TreeNode>();
  const roots: TreeNode[] = [];
  for (const f of files) {
    const tn: TreeNode = { node: f, children: [] };
    byPath.set(f.path, tn);
  }
  for (const f of files) {
    const tn = byPath.get(f.path)!;
    const parts = f.path.split('/');
    if (parts.length === 1) {
      roots.push(tn);
    } else {
      const parentPath = parts.slice(0, -1).join('/');
      const parent = byPath.get(parentPath);
      if (parent) {
        parent.children.push(tn);
      } else {
        roots.push(tn); // safety: orphan node at root
      }
    }
  }
  return roots;
};

/** Flatten the nested tree into display rows with depth + expansion state. */
interface TreeRow {
  key: string;
  node: SkillFileNode;
  depth: number;
}

const expandedDirs = ref<Set<string>>(new Set<string>());
const selectedFile = ref<SkillFileNode | null>(null);

// A tab switch changes WHICH kind of skill the list shows; the previous tab's
// selection must not keep the detail pane occupied (the right side used to keep
// rendering the old builtin skill after switching to automatic/third-party). The field set
// mirrors selectSkill's own reset.
watch(activeCategory, () => {
  selectedSkill.value = null;
  skillDetail.value = null;
  selectedFile.value = null;
  expandedDirs.value = new Set<string>();
});

const skillTree = computed<TreeRow[]>(() => {
  if (!skillDetail.value?.files?.length) return [];
  const rows: TreeRow[] = [];
  const walk = (nodes: TreeNode[], depth: number) => {
    for (const tn of nodes) {
      rows.push({ key: tn.node.path, node: tn.node, depth });
      if (tn.node.type === 'dir' && expandedDirs.value.has(tn.node.path)) {
        walk(tn.children, depth + 1);
      }
    }
  };
  walk(buildTree(skillDetail.value.files), 0);
  return rows;
});

const selectFile = (node: SkillFileNode) => {
  if (node.type === 'dir') {
    const next = new Set(expandedDirs.value);
    if (next.has(node.path)) next.delete(node.path);
    else next.add(node.path);
    expandedDirs.value = next;
    return;
  }
  selectedFile.value = node;
};

const fileIcon = (name: string) => {
  if (name.endsWith('.md')) return 'pi pi-book';
  if (/\.(py|js|ts|tsx|jsx|rs|go|java|c|cpp|sh|ps1)$/.test(name)) return 'pi pi-code';
  if (name.endsWith('.json')) return 'pi pi-database';
  if (name.endsWith('.yaml') || name.endsWith('.yml')) return 'pi pi-sliders-h';
  return 'pi pi-file';
};

const selectedContent = computed(() => {
  if (!selectedFile.value) return null;
  if (selectedFile.value.path === 'SKILL.md') return stripFrontmatter(skillDetail.value?.content ?? '');
  return selectedFile.value.content ?? null;
});

const loadSkills = async () => {
  loading.value = true;
  try {
    const resp = await listSkills();
    allSkills.value = resp.skills ?? [];
    // Refresh curator settings (interval override + last maintenance) alongside skills.
    await loadCuratorSettings();
  } catch (e) {
    logUtil.e('[SkillsPanel] Failed to load skills:', e);
  } finally {
    loading.value = false;
  }
};

const loadCuratorSettings = async () => {
  try {
    const resp = await getCuratorSettings();
    if (resp.success) {
      autoIntervalDays.value = resp.auto_interval_days;
      lastMaintenance.value = resp.last_maintenance_at;
      intervalMessage.value = '';
      intervalError.value = false;
    } else {
      intervalMessage.value = resp.error || t('skills.tabs.autoMaintenanceLoadFailed');
      intervalError.value = true;
    }
  } catch (e) {
    logUtil.e('[SkillsPanel] Failed to load curator settings:', e);
    intervalMessage.value = t('skills.tabs.autoMaintenanceLoadFailed');
    intervalError.value = true;
  }
};

const onAutoIntervalChange = async (event: { value: number; originalEvent: Event }) => {
  if (intervalSaving.value) return;
  // allowEmpty=false: re-clicking the ACTIVE day keeps it selected and emits the
  // same number again — it can no longer deselect into a null "restore default".
  const value = event.value;
  intervalSaving.value = true;
  intervalMessage.value = '';
  intervalError.value = false;
  try {
    const resp = await setCuratorSettings(value);
    if (resp.success) {
      // Reload to reflect backend-normalized state (e.g. server-clamped value).
      await loadCuratorSettings();
      intervalMessage.value = t('skills.tabs.autoMaintenanceSaved');
      intervalError.value = false;
    } else {
      intervalMessage.value = resp.error || t('skills.tabs.autoMaintenanceSaveFailed');
      intervalError.value = true;
    }
  } catch (e) {
    logUtil.e('[SkillsPanel] Failed to update curator interval:', e);
    intervalMessage.value = t('skills.tabs.autoMaintenanceSaveFailed');
    intervalError.value = true;
  } finally {
    intervalSaving.value = false;
  }
};

const handleUpload = async (event: Event) => {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  // Reset the input value so re-selecting the same file re-triggers onchange.
  input.value = '';
  if (!file) return;
  uploading.value = true;
  uploadStatus.value = '';
  uploadError.value = '';
  uploadWarnings.value = [];
  try {
    const resp = await uploadSkill(file);
    if (resp.success) {
      uploadStatus.value = t('skills.uploadSuccess');
      // Surface CAUTION scanner warnings (advisory only) without blocking the
      // accepted upload. Warnings like "flagged by security scanner" let the
      // user decide whether to keep/activate the skill.
      uploadWarnings.value = Array.isArray(resp.warnings) ? resp.warnings : [];
      await loadSkills();
    } else {
      uploadError.value = resp.message || t('skills.uploadFailed');
    }
  } catch (e) {
    logUtil.e('[SkillsPanel] Upload failed:', e);
    uploadError.value = t('skills.uploadFailed');
  } finally {
    uploading.value = false;
  }
};

const toggleActive = async (skill: SkillInfo & { active?: boolean }, value: boolean) => {
  // Double-click guard: ignore directly when an activate request for this skill is already in flight
  if (togglingActiveIds.value.has(skill.name)) return;
  togglingActiveIds.value = new Set(togglingActiveIds.value).add(skill.name);
  const prev = skill.active ?? false;
  skill.active = value;
  toggleError.value = '';
  try {
    const resp = await setSkillActive(skill.name, value);
    if (!resp.success) {
      skill.active = prev;
      toggleError.value = resp.message || t('skills.toggleFailed');
    }
  } catch (e) {
    logUtil.e('[SkillsPanel] Toggle failed:', e);
    skill.active = prev;
    toggleError.value = t('skills.toggleFailed');
  } finally {
    togglingActiveIds.value = new Set(togglingActiveIds.value);
    togglingActiveIds.value.delete(skill.name);
  }
};

const togglePin = async (skill: SkillInfo, current: boolean) => {
  // Double-click guard: ignore directly when a pin request for this skill is already in flight
  if (pinningIds.value.has(skill.name)) return;
  pinningIds.value = new Set(pinningIds.value).add(skill.name);
  const next = !current;
  const prev = skill.pinned;
  skill.pinned = next;
  toggleError.value = '';
  try {
    const resp = await pinSkill(skill.name, next);
    if (!resp.success) {
      skill.pinned = prev;
      toggleError.value = resp.message || t('skills.toggleFailed');
    }
  } catch (e) {
    logUtil.e('[SkillsPanel] Pin toggle failed:', e);
    skill.pinned = prev;
    toggleError.value = t('skills.toggleFailed');
  } finally {
    pinningIds.value = new Set(pinningIds.value);
    pinningIds.value.delete(skill.name);
  }
};

const confirmDelete = (skill: SkillInfo) => {
  deleteTarget.value = skill;
  deleteError.value = '';
  deleteConfirmVisible.value = true;
};

const performDelete = async () => {
  const skill = deleteTarget.value;
  if (!skill || deleteSaving.value) return;
  deleteSaving.value = true;
  deleteError.value = '';
  try {
    const resp = await deleteSkill(skill.name);
    if (resp.success) {
      deleteConfirmVisible.value = false;
      deleteTarget.value = null;
      // Refresh list and reset selection if the deleted skill was selected.
      await loadSkills();
      if (selectedSkill.value?.name === skill.name) {
        selectedSkill.value = null;
        skillDetail.value = null;
        selectedFile.value = null;
      }
    } else {
      deleteError.value = resp.message || t('skills.tabs.deleteFailed');
    }
  } catch (e) {
    logUtil.e('[SkillsPanel] Delete skill failed:', e);
    deleteError.value = t('skills.tabs.deleteFailed');
  } finally {
    deleteSaving.value = false;
  }
};

const selectSkill = async (skill: SkillInfo) => {
  selectedSkill.value = skill;
  skillDetail.value = null;
  selectedFile.value = null;
  expandedDirs.value = new Set<string>();
  detailLoading.value = true;
  try {
    const detail = await readSkill(skill.location);
    skillDetail.value = detail;
    // Default the preview to SKILL.md (the skill's primary entry point).
    const rootMd = detail.files?.find(f => f.path === 'SKILL.md') ?? null;
    selectedFile.value = rootMd ?? null;
  } catch (e) {
    logUtil.e('[SkillsPanel] Failed to read skill:', e);
  } finally {
    detailLoading.value = false;
  }
};

const runCurator = async () => {
  if (curatorRunning.value) return;
  curatorRunning.value = true;
  curatorResult.value = '';
  curatorError.value = '';
  try {
    const resp = await runCuratorReview();
    if (resp.success && resp.result) {
      const r = resp.result;
      const total = Object.values(r.auto_transitions).reduce((sum, n) => sum + n, 0);
      curatorResult.value = `${t('skills.tabs.curatorDone')} ${total} ${t('skills.tabs.curatorTransitions')}${r.summary_so_far ? ` · ${r.summary_so_far}` : ''}`;
    } else {
      curatorError.value = resp.error || t('skills.tabs.curatorFailed');
    }
  } catch (e) {
    logUtil.e('[SkillsPanel] Curator run failed:', e);
    curatorError.value = t('skills.tabs.curatorFailed');
  } finally {
    curatorRunning.value = false;
  }
  loadSkills();
};

const openAddToLibrary = () => {
  libraryAddName.value = selectedSkill.value?.name ?? '';
  libraryAddCategory.value = activeCategory.value === 'third_party' ? 'third_party' : 'auto';
  libraryAddVisible.value = true;
};

const openImportFromLibrary = () => {
  libraryImportCategory.value = activeCategory.value === 'third_party' ? 'third_party' : 'auto';
  libraryImportVisible.value = true;
};

const onHide = () => {
  selectedSkill.value = null;
  skillDetail.value = null;
  selectedFile.value = null;
  expandedDirs.value = new Set<string>();
  activeCategory.value = 'builtin';
  curatorRunning.value = false;
  curatorResult.value = '';
  curatorError.value = '';
  autoIntervalDays.value = null;
  lastMaintenance.value = null;
  intervalSaving.value = false;
  intervalMessage.value = '';
  intervalError.value = false;
  uploading.value = false;
  uploadStatus.value = '';
  uploadError.value = '';
  uploadWarnings.value = [];
  toggleError.value = '';
  deleteTarget.value = null;
  deleteConfirmVisible.value = false;
  deleteSaving.value = false;
  deleteError.value = '';
  libraryAddVisible.value = false;
  libraryAddName.value = '';
  libraryImportVisible.value = false;
};

// The tab's lifetime drives the load; unmounting resets the panel's state.
onMounted(loadSkills);
onBeforeUnmount(onHide);
</script>
