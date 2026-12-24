<template>
  <!-- Right-sidebar tab body: mounted/unmounted with the tab, which drives the load
       (the sidebar owns the tab label and the close button). The two columns stay
       side by side (the editor scrolls sideways when the sidebar is narrow). -->
  <div class="flex flex-col h-full min-h-0 overflow-y-auto p-4">
    <!-- Side-by-side, always: the editor column keeps its working width as a FLOOR
         and scrolls sideways when the sidebar is narrower, instead of reflowing or
         squeezing its rows. See the column's own note. -->
    <div class="flex min-h-0 flex-1 flex-col gap-3 md:flex-row">
      <!-- Left column: the persona editor + save-preset action. `min-w-0` lets the
           flex item be narrower than its content, `overflow-x-auto` turns that into a
           horizontal scrollbar, and the `min-w-[420px]` floor on the children keeps
           the editor readable (the rows truncate) instead of collapsing into a
           one-character-per-line sliver. -->
      <div
        class="flex min-w-0 min-h-0 flex-1 flex-col gap-3 overflow-x-auto"
        data-test="persona-editor-column">
        <div
          v-if="loading"
          class="flex items-center justify-center py-8">
          <ProgressSpinner style="width: 2rem; height: 2rem" />
        </div>
        <template v-else>
          <TabView
            v-model:activeIndex="activeTab"
            class="flex min-h-0 min-w-[420px] flex-1 flex-col">
            <!-- FIRST tab: the role config (who the AI plays, who the user plays).
                 Part of the preset: Save preset stores the names + avatars with the
                 persona files, and Apply writes the composed ROLE.md so the role
                 statement reaches the system prompt. -->
            <TabPanel
              value="role"
              :header="t('config.tabs.role')">
              <div
                class="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto"
                data-test="persona-role-tab">
                <div class="flex items-center justify-between">
                  <span class="text-sm text-gray-500 dark:text-gray-400">{{ t('config.desc.role') }}</span>
                  <Button
                    :label="t('config.persona.restoreDefault')"
                    icon="pi pi-refresh"
                    severity="secondary"
                    text
                    size="small"
                    @click="restoreRoleDefault" />
                </div>
                <p class="m-0 text-xs font-medium text-red-600 dark:text-red-400">{{ t('config.role.charNote') }}</p>

                <!-- AI role -->
                <div class="flex flex-col gap-2">
                  <span class="text-sm font-medium text-gray-600 dark:text-gray-300">{{
                    t('config.role.assistant')
                  }}</span>
                  <div class="flex items-center gap-3">
                    <!-- An empty avatar field means "no avatar of its own": the neutral
                         gray silhouette renders in its place (never a broken image). -->
                    <img
                      :src="charAssistant.avatar || DEFAULT_PLACEHOLDER_AVATAR"
                      alt="assistant avatar"
                      class="w-14 h-14 rounded-full object-cover border border-gray-300 dark:border-gray-700" />
                    <div class="flex flex-col gap-2 flex-1">
                      <InputText
                        v-model="charAssistant.name"
                        data-test="persona-role-ai-name"
                        :placeholder="t('config.role.aiName')"
                        class="w-full" />
                      <div class="flex items-center gap-2">
                        <FileUpload
                          mode="basic"
                          :choose-label="t('config.uploadAvatar')"
                          accept="image/*"
                          customUpload
                          :auto="false"
                          @select="onAssistAvatarSelect">
                          <template #filelabel="{ files }">
                            <span class="text-xs text-gray-400 dark:text-gray-500">
                              {{ avatarFileLabel(Array.isArray(files) ? files : []) }}
                            </span>
                          </template>
                        </FileUpload>
                        <Button
                          :label="t('config.role.resetAvatar')"
                          icon="pi pi-replay"
                          severity="secondary"
                          text
                          size="small"
                          :disabled="!charAssistant.avatar"
                          data-test="persona-role-ai-avatar-reset"
                          @click="resetAvatar('assistant')" />
                      </div>
                    </div>
                  </div>
                </div>

                <Divider />

                <!-- User role -->
                <div class="flex flex-col gap-2">
                  <span class="text-sm font-medium text-gray-600 dark:text-gray-300">{{
                    t('config.role.userRole')
                  }}</span>
                  <div class="flex items-center gap-3">
                    <img
                      :src="charUser.avatar || DEFAULT_PLACEHOLDER_AVATAR"
                      alt="user avatar"
                      class="w-14 h-14 rounded-full object-cover border border-gray-300 dark:border-gray-700" />
                    <div class="flex flex-col gap-2 flex-1">
                      <InputText
                        v-model="charUser.name"
                        data-test="persona-role-user-name"
                        :placeholder="t('config.role.userName')"
                        class="w-full" />
                      <div class="flex items-center gap-2">
                        <FileUpload
                          mode="basic"
                          :choose-label="t('config.uploadAvatar')"
                          accept="image/*"
                          customUpload
                          :auto="false"
                          @select="onUserAvatarSelect">
                          <template #filelabel="{ files }">
                            <span class="text-xs text-gray-400 dark:text-gray-500">
                              {{ avatarFileLabel(Array.isArray(files) ? files : []) }}
                            </span>
                          </template>
                        </FileUpload>
                        <Button
                          :label="t('config.role.resetAvatar')"
                          icon="pi pi-replay"
                          severity="secondary"
                          text
                          size="small"
                          :disabled="!charUser.avatar"
                          data-test="persona-role-user-avatar-reset"
                          @click="resetAvatar('user')" />
                      </div>
                    </div>
                  </div>
                </div>
              </div>
            </TabPanel>
            <TabPanel
              v-for="tab in tabs"
              :key="tab.key"
              :value="tab.key"
              :header="t(tab.i18nKey)">
              <div class="flex min-h-0 flex-1 flex-col gap-2">
                <div class="flex items-center justify-between">
                  <span class="text-sm text-gray-500 dark:text-gray-400">{{ t(tab.i18nDescKey) }}</span>
                  <div class="flex items-center gap-2">
                    <Button
                      :label="t('config.persona.restoreDefault')"
                      icon="pi pi-refresh"
                      severity="secondary"
                      text
                      size="small"
                      :loading="restoring"
                      :disabled="restoring"
                      @click="restoreDefault(tab)" />
                    <span
                      :class="[
                        'text-xs',
                        (editContent[tab.key]?.length ?? 0) > MAX_CHARS
                          ? 'text-red-500'
                          : (editContent[tab.key]?.length ?? 0) > MAX_CHARS * 0.9
                            ? 'text-orange-500'
                            : 'text-gray-400 dark:text-gray-500'
                      ]">
                      {{ editContent[tab.key]?.length ?? 0 }} / {{ MAX_CHARS }}
                    </span>
                  </div>
                </div>
                <Textarea
                  v-model="editContent[tab.key]"
                  rows="18"
                  class="w-full min-h-0 flex-1 font-mono text-sm"
                  :maxlength="MAX_CHARS"
                  style="overflow: auto" />
              </div>
            </TabPanel>

            <!-- Agent models tab: the main agent's model and one picker per functional
                 subagent role. Both lists are the environment-config model
                 profiles (the same list the session-model picker uses). -->
            <TabPanel
              value="agentSubagents"
              :header="t('config.agent.tabs.subagents')"
              data-test="persona-agent-subagents-tab">
              <div
                class="flex min-h-0 min-w-0 flex-1 flex-col gap-2"
                data-test="agent-models-tab">
                <div class="flex items-center gap-1">
                  <button
                    v-for="scope in AGENT_MODEL_SCOPES"
                    :key="scope"
                    type="button"
                    class="rounded-full px-2.5 py-0.5 text-xs transition-colors"
                    :class="
                      modelScope === scope
                        ? 'bg-[#c1d6e5] text-theme-main dark:bg-[#41556b]'
                        : 'bg-gray-100 text-gray-500 hover:bg-gray-200 dark:bg-gray-800 dark:text-gray-400'
                    "
                    :data-test="`agent-models-scope-${scope}`"
                    @click="modelScope = scope">
                    {{ modelLabels[scope] }}
                  </button>
                </div>
                <template v-if="modelScope === 'main'">
                  <span class="text-sm text-gray-500 dark:text-gray-400">
                    {{ t('config.agent.models.mainHint') }}
                  </span>
                  <Select
                    :model-value="agentMainModelId"
                    :options="agentMainModelOptions"
                    option-label="label"
                    option-value="value"
                    class="w-full"
                    data-test="agent-main-model"
                    @update:model-value="agentMainModel = String($event ?? '')" />
                </template>
                <template v-else>
                  <span class="text-sm text-gray-500 dark:text-gray-400">
                    {{ t('config.agent.subagents.hint') }}
                  </span>
                  <div class="min-h-0 min-w-0 flex-1 overflow-y-auto pr-1">
                    <div
                      v-for="role in agentStore.subagentRoles"
                      :key="role.role"
                      class="mb-2 flex items-center justify-between gap-3 rounded-lg border border-solid border-gray-light px-3 py-2 dark:border-[#555]">
                      <div class="min-w-0">
                        <div class="truncate text-sm text-theme-main">
                          {{ t(`config.agent.role.${role.role}`) }}
                          <span class="ml-1 font-mono text-[11px] text-gray-400 dark:text-gray-500">{{
                            role.role
                          }}</span>
                        </div>
                        <div class="truncate text-xs text-gray-400 dark:text-gray-500">
                          {{
                            role.model_tier
                              ? t('config.agent.subagents.tier', { tier: role.model_tier })
                              : t('config.agent.subagents.tierDepth')
                          }}
                        </div>
                      </div>
                      <div class="flex shrink-0 flex-col items-stretch gap-1">
                        <Select
                          :model-value="agentRoleModelId(role.role)"
                          :options="agentRoleModelOptions"
                          option-label="label"
                          option-value="value"
                          class="w-56"
                          :data-test="`agent-role-model-${role.role}`"
                          @update:model-value="value => setRoleModel(role.role, value)" />
                        <label
                          v-if="agentRoleModelId(role.role) !== FOLLOW_TIER_ID"
                          class="flex items-center justify-between gap-1 text-[11px] text-gray-400 dark:text-gray-500">
                          <span>{{ t('config.agent.subagents.maxOutput') }}</span>
                          <input
                            type="number"
                            min="8192"
                            step="1024"
                            class="w-24 rounded border border-solid border-gray-light bg-transparent px-1.5 py-0.5 text-right text-xs text-gray-600 outline-none focus:border-theme-main dark:border-[#555] dark:text-gray-300"
                            :value="agentRoleMaxOutput(role.role)"
                            :title="t('config.agent.subagents.maxOutputHint')"
                            :aria-label="t('config.agent.subagents.maxOutput')"
                            :data-test="`agent-role-max-output-${role.role}`"
                            @change="event => setRoleModelMaxOutput(role.role, event)" />
                        </label>
                      </div>
                    </div>
                  </div>
                </template>
              </div>
            </TabPanel>

            <!-- Skills tab: which skills' index entries (`<available_skills>` in the
                 system prompt) this preset keeps. Two sub-tabs split the shipped
                 skills from the uploaded third-party ones. -->
            <TabPanel
              value="agentSkills"
              :header="t('config.agent.tabs.skills')"
              data-test="persona-agent-skills-tab">
              <div
                class="flex min-h-0 min-w-0 flex-1 flex-col gap-2"
                data-test="agent-skills-tab">
                <div class="flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
                  <span class="min-w-0 flex-1 text-sm text-gray-500 dark:text-gray-400">
                    {{ t('config.agent.skills.hint') }}
                  </span>
                  <div class="flex shrink-0 items-center gap-2">
                    <span class="text-xs text-gray-400 dark:text-gray-500">
                      {{
                        t('config.agent.skills.count', {
                          selected: agentEnabledSkills.length,
                          total: agentStore.catalog.skills.length
                        })
                      }}
                    </span>
                    <Button
                      :label="t('config.agent.skills.selectAll')"
                      severity="secondary"
                      text
                      size="small"
                      data-test="agent-skills-all"
                      @click="selectAllSkills" />
                    <Button
                      :label="t('config.agent.skills.clearAll')"
                      severity="secondary"
                      text
                      size="small"
                      data-test="agent-skills-none"
                      @click="clearAllSkills" />
                  </div>
                </div>
                <div class="flex items-center gap-1">
                  <button
                    v-for="scope in AGENT_SKILL_SCOPES"
                    :key="scope"
                    type="button"
                    class="rounded-full px-2.5 py-0.5 text-xs transition-colors"
                    :class="
                      skillsScope === scope
                        ? 'bg-[#c1d6e5] text-theme-main dark:bg-[#41556b]'
                        : 'bg-gray-100 text-gray-500 hover:bg-gray-200 dark:bg-gray-800 dark:text-gray-400'
                    "
                    :data-test="`agent-skills-scope-${scope}`"
                    @click="skillsScope = scope">
                    {{ skillLabels[scope] }}
                  </button>
                </div>
                <div class="min-h-0 min-w-0 flex-1 overflow-y-auto pr-1">
                  <div
                    v-if="agentVisibleSkills.length === 0"
                    class="px-3 py-1 text-xs text-gray-400 dark:text-gray-500"
                    data-test="agent-skills-empty">
                    {{ t('config.agent.skills.empty') }}
                  </div>
                  <label
                    v-for="skill in agentVisibleSkills"
                    :key="skill.name"
                    class="flex items-center gap-1.5 py-0.5 text-xs text-gray-600 dark:text-gray-300"
                    :class="skill.required === true ? 'cursor-default' : 'cursor-pointer'"
                    :title="skillTooltip(skill)">
                    <Checkbox
                      v-if="skill.required !== true"
                      :model-value="agentSkillSelected(skill.name)"
                      binary
                      :data-test="`agent-skill-${skill.name}`"
                      @update:model-value="toggleSkill(skill.name)" />
                    <i
                      v-if="skill.required === true"
                      class="pi pi-lock text-[9px] text-gray-400 dark:text-gray-500" />
                    <span
                      class="font-mono"
                      :class="{
                        'text-gray-400 dark:text-gray-500 line-through':
                          skill.required !== true && !agentSkillSelected(skill.name)
                      }"
                      :data-test="skill.required === true ? `agent-skill-locked-${skill.name}` : undefined">
                      {{ skill.name }}
                    </span>
                  </label>
                </div>
              </div>
            </TabPanel>
            <!-- LAST tab: the extraction switches + iteration ceilings. Global
                 values apply immediately to every session that has not
                 overridden a field (the session entry shows the same tab with
                 flow replay compilation read-only). -->
            <TabPanel
              value="advanced"
              :header="t('advanced.tab')"
              data-test="persona-advanced-tab">
              <ExtractionSettingsPanel scope="global" />
            </TabPanel>
          </TabView>
          <div class="flex min-w-[420px] justify-end">
            <Button
              :label="t('config.persona.preset.savePreset')"
              icon="pi pi-save"
              severity="secondary"
              :loading="saving"
              :disabled="!actionEnabled"
              @click="savePreset" />
          </div>
        </template>
      </div>

      <!-- Right column: persona preset list -->
      <div class="flex w-full min-h-0 flex-col gap-2 md:w-[300px] md:shrink-0">
        <span class="text-sm font-semibold">{{ t('config.persona.preset.title') }}</span>
        <div class="flex max-h-[60vh] min-h-0 flex-1 flex-col gap-1 overflow-y-auto md:max-h-none">
          <!-- Virtual read-only entries: the built-in personas (no delete button,
               not Dexie rows) — the Pure preset (full rules, no persona) and the default persona (the
               full persona with the shipped character). -->
          <div
            v-for="builtin in BUILTIN_PRESETS"
            :key="builtin.id"
            role="button"
            tabindex="0"
            class="flex cursor-pointer items-center justify-between gap-2 rounded-lg border border-solid border-gray-light bg-white px-3 py-2 text-sm text-theme-main transition-colors dark:border-[#555] dark:bg-[#2a2a36]/[0.6]"
            :class="{
              'bg-[#c1d6e5]!': activeBuiltin === builtin.id,
              'md:hover:bg-[#e4efff] md:dark:hover:bg-[#c1d6e5]': activeBuiltin !== builtin.id
            }"
            :data-test="`builtin-${builtin.id}`"
            @click="selectBuiltin(builtin.id)">
            <span class="truncate">{{ t(builtin.nameKey) }}</span>
            <span
              class="shrink-0 rounded-full bg-gray-200 px-2 py-0.5 text-xs text-gray-600 dark:bg-gray-700 dark:text-gray-300">
              {{ t(builtin.badgeKey) }}
            </span>
          </div>
          <div
            v-if="presets.length === 0"
            class="px-3 py-1 text-xs text-gray-400 dark:text-gray-500">
            {{ t('config.persona.preset.emptyList') }}
          </div>
          <div
            v-for="preset in presets"
            :key="preset.id"
            role="button"
            tabindex="0"
            class="flex cursor-pointer items-center justify-between gap-2 rounded-lg border border-solid border-gray-light bg-white px-3 py-2 text-sm text-theme-main transition-colors dark:border-[#555] dark:bg-[#2a2a36]/[0.6]"
            :class="{
              'bg-[#c1d6e5]!': editingPresetId === preset.id,
              'md:hover:bg-[#e4efff] md:dark:hover:bg-[#c1d6e5]': editingPresetId !== preset.id
            }"
            @click="selectPreset(preset)">
            <span class="truncate">{{ preset.name }}</span>
            <span
              v-if="editingPresetId === preset.id"
              class="shrink-0 rounded-full bg-gray-200 px-2 py-0.5 text-xs text-gray-600 dark:bg-gray-700 dark:text-gray-300">
              {{ t('config.persona.preset.editingBadge') }}
            </span>
            <Button
              class="shrink-0"
              icon="pi pi-trash"
              severity="danger"
              text
              rounded
              size="small"
              :aria-label="t('common.delete')"
              @click.stop="requestDeletePreset(preset)" />
          </div>
        </div>
        <Button
          :label="t('config.persona.preset.apply')"
          icon="pi pi-check"
          class="w-full"
          :loading="applying"
          :disabled="!actionEnabled"
          @click="handleApply" />
      </div>
    </div>

    <!-- Name dialog: save current content as a new preset -->
    <Dialog
      v-model:visible="showNameDialog"
      :header="t('config.persona.preset.nameDialog.title')"
      :modal="true"
      :closable="true"
      :style="{ width: '360px' }">
      <div class="flex flex-col gap-2">
        <InputText
          v-model="presetName"
          :placeholder="t('config.persona.preset.nameDialog.placeholder')"
          :maxlength="50"
          @keydown.enter="confirmSavePreset" />
        <small
          v-if="nameError === 'duplicate'"
          class="text-red-500">
          {{ t('config.persona.preset.nameError.duplicate') }}
        </small>
        <small
          v-else-if="nameError === 'required'"
          class="text-red-500">
          {{ t('config.persona.preset.nameError.required') }}
        </small>
      </div>
      <template #footer>
        <div class="flex justify-end gap-2">
          <Button
            :label="t('config.cancel')"
            severity="secondary"
            @click="showNameDialog = false" />
          <Button
            :label="t('config.persona.preset.nameDialog.confirm')"
            icon="pi pi-save"
            :loading="saving"
            :disabled="!presetName.trim()"
            @click="confirmSavePreset" />
        </div>
      </template>
    </Dialog>

    <!-- Avatar crop (role tab): 1:1, output 512×512 — moved here with the role config -->
    <AvatarCropDialog
      v-model="cropVisible"
      :src="cropSource"
      :aspect-ratio="1"
      :output-width="512"
      :output-height="512"
      :header="cropVisible ? t('config.crop.title') : ''"
      @cropped="onCropConfirmed" />
  </div>
</template>

<script lang="ts" setup>
import { ref, computed, onMounted } from 'vue';
import { useI18n } from 'vue-i18n';
import messages from '@/i18n/locales/components/PersonaPanel.json';
import AvatarCropDialog from './AvatarCropDialog.vue';
import ExtractionSettingsPanel from './ExtractionSettingsPanel.vue';
import type { AgentConfig, PersonaPreset, PresetCharacter } from '@/composables/db';
import type { SessionModelProfile } from '~/composables/bridge/session';
import { FOLLOW_TIER_ID } from '~/stores/agent-config';
import { ENV_MODEL_ID } from '~/stores/session-model';
// DEFAULT_CACHED_CHARACTER / DEFAULT_PLACEHOLDER_AVATAR are auto-imported from
// ~/composables/defaultCharacter.
import { logUtil } from '~/utils/log';

const { t, locale } = useI18n({ useScope: 'local', messages });
const { modelLabels, skillLabels } = useScopeLabels();

const emits = defineEmits<{ saved: [] }>();

const MAX_CHARS = 2000;

interface PersonaTab {
  /** Unique key for the tab; the same basename may exist across layers. */
  key: string;
  /** Actual filename sent to the backend (e.g. 'SOUL.md'). */
  file: string;
  i18nKey: string;
  i18nDescKey: string;
  /** Read function that returns a file->content map for this tab's group. */
  readFn: () => Promise<Record<string, string>>;
}

const tabs: PersonaTab[] = [
  {
    key: 'SOUL.md',
    file: 'SOUL.md',
    i18nKey: 'config.tabs.soul',
    i18nDescKey: 'config.desc.soul',
    readFn: readSystemPrompt
  },
  {
    key: 'USER.md',
    file: 'USER.md',
    i18nKey: 'config.tabs.user',
    i18nDescKey: 'config.desc.user',
    readFn: readSystemPrompt
  }
] as const;

/** The role statement file the role tab owns (composed, not a textarea tab). */
const ROLE_FILE = 'ROLE.md';

const activeTab = ref(0);
const loading = ref(false);
const saving = ref(false);
const restoring = ref(false);
const applying = ref(false);
const editContent = ref<Record<string, string>>({});
const originalContent = ref<Record<string, string>>({});

// ── Role config (the first tab): both role names + avatars ─────────────────
// The names are display info (Dexie global profile, locked per session on first
// open) AND prompt content: Apply composes ROLE.md from them in the active UI
// language, so the agent reads who it plays and who the user plays.
// ── Agent models / Skills drafts (the preset's `agent` block) ──────
// The catalog (roles + skills) comes from the backend once; the drafts below are
// what Save Preset stores and Apply writes to the session.
const agentStore = useAgentConfigStore();
const llmProfiles = useLlmProfilesStore();
/** The session's main-model control (its own store: the toolbar picker's key). */
const sessionModel = useSessionModelStore();
const route = useRoute();
/** The session an Apply targets (the open chat's sid; empty on the bare shell). */
const panelSessionId = computed(() => (typeof route.params.sid === 'string' ? route.params.sid : ''));

/** role → chosen env-config profile id (`''` = follow the role tier). */
const agentRoleModels = ref<Record<string, string>>({});
/** role → the role profile's own output cap (decimal string, min 8192). */
const agentRoleMaxOutputs = ref<Record<string, string>>({});
/** Skill names whose index entries enter the prompt (`null` = every skill). */
const agentSkills = ref<string[] | null>(null);
/** Main-agent model for this preset (`ENV_MODEL_ID` = follow the env config). */
const agentMainModel = ref<string>(ENV_MODEL_ID);
/** Select-options: "follow the role tier" + every env-config profile. */
const agentRoleModelOptions = computed<Array<{ label: string; value: string }>>(() => [
  { label: t('config.agent.subagents.followTier'), value: FOLLOW_TIER_ID },
  ...llmProfiles.listFor('MAIN_LLM').map(profile => ({ label: profile.label, value: profile.id }))
]);

/** Select-options: "follow the environment config" + every env-config profile. */
const agentMainModelOptions = computed<Array<{ label: string; value: string }>>(() => [
  { label: t('config.agent.models.followEnv'), value: ENV_MODEL_ID },
  ...llmProfiles.listFor('MAIN_LLM').map(profile => ({ label: profile.label, value: profile.id }))
]);

/** The profile id the Main agent picker shows (an unknown id falls back to env). */
const agentMainModelId = computed<string>(() =>
  llmProfiles.byId('MAIN_LLM', agentMainModel.value) ? agentMainModel.value : ENV_MODEL_ID
);

/**
 * The skill's profile descriptor for the main-model payload (null = env).
 * @returns The chosen profile, or null to follow the environment config.
 */
const agentMainModelProfile = (): SessionModelProfile | null => {
  const profile = llmProfiles.byId('MAIN_LLM', agentMainModelId.value);
  return profile ? llmProfiles.toSessionProfile(profile) : null;
};

/**
 * The hover text of one skill row: the SKILL.md description, the frontmatter's
 * trigger / exclusion conditions when present, plus the locked explanation for a
 * required skill.
 * @param skill Catalogue skill entry.
 * @param skill.name
 * @param skill.description
 * @param skill.when_to_use
 * @param skill.when_not_to_use
 * @param skill.required
 */
const skillTooltip = (skill: {
  name: string;
  description?: string;
  when_to_use?: string;
  when_not_to_use?: string;
  required?: boolean;
}): string => {
  const parts = [skill.description || skill.name];
  if (skill.when_to_use) parts.push(`${t('config.agent.skills.whenToUse')}: ${skill.when_to_use}`);
  if (skill.when_not_to_use) parts.push(`${t('config.agent.skills.whenNotToUse')}: ${skill.when_not_to_use}`);
  if (skill.required === true) parts.push(t('config.agent.skills.requiredHint'));
  return parts.join('\n');
};

/** Which Agent models sub-tab is on screen. */
const modelScope = ref<(typeof AGENT_MODEL_SCOPES)[number]>('main');

/** Which Skills sub-tab is on screen. */
const skillsScope = ref<(typeof AGENT_SKILL_SCOPES)[number]>('builtin');

/** The skills of the active sub-tab. */
const agentVisibleSkills = computed(() =>
  skillsScope.value === 'builtin' ? agentStore.skills.builtin : agentStore.skills.thirdParty
);

/** Skill names the draft keeps (required always in; every skill with no opinion). */
const agentEnabledSkills = computed<string[]>(() => {
  const all = agentStore.catalog.skills;
  if (agentSkills.value === null) return all.map(skill => skill.name);
  const selected = new Set(agentSkills.value);
  return all.filter(skill => selected.has(skill.name) || skill.required === true).map(skill => skill.name);
});

/**
 * Whether one skill is checked.
 * @param name
 */
const agentSkillSelected = (name: string): boolean => agentEnabledSkills.value.includes(name);

/**
 * Toggle one skill's index entry (the draft starts as "no opinion" = all on).
 * @param name Skill name.
 */
const toggleSkill = (name: string): void => {
  if (agentStore.catalog.skills.some(skill => skill.name === name && skill.required === true)) return;
  const current = agentEnabledSkills.value;
  agentSkills.value = current.includes(name) ? current.filter(candidate => candidate !== name) : [...current, name];
};

/** Keep every skill in the index (the draft collapses back to "no opinion"). */
const selectAllSkills = (): void => {
  agentSkills.value = null;
};

/** Drop every skill's index entry (an explicit, legal empty selection). */
const clearAllSkills = (): void => {
  agentSkills.value = [];
};

/** The 8K business floor for a role profile's output cap. */
const MIN_ROLE_MAX_OUTPUT_TOKENS = 8192;

/**
 * The profile id a role's picker shows (`''` = follow the tier).
 * @param role
 */
const agentRoleModelId = (role: string): string => agentRoleModels.value[role] || FOLLOW_TIER_ID;

/**
 * A role's output cap, defaulting to the 8K floor when the draft is empty.
 * @param role Functional role.
 */
const agentRoleMaxOutput = (role: string): number => {
  const parsed = Number(agentRoleMaxOutputs.value[role]);
  return Number.isFinite(parsed) && parsed >= MIN_ROLE_MAX_OUTPUT_TOKENS ? parsed : MIN_ROLE_MAX_OUTPUT_TOKENS;
};

/**
 * Point one role at an env-config profile (or back at its tier). Selecting a
 * profile seeds the output cap from that profile (default 8192).
 * @param role Functional role.
 * @param profileId Chosen profile id (`''` = follow the tier).
 */
const setRoleModel = (role: string, profileId: string): void => {
  const chosen = String(profileId ?? '');
  const profile = chosen && chosen !== FOLLOW_TIER_ID ? llmProfiles.byId('MAIN_LLM', chosen) : undefined;
  agentRoleModels.value = {
    ...agentRoleModels.value,
    [role]: chosen === FOLLOW_TIER_ID ? '' : chosen
  };
  agentRoleMaxOutputs.value = {
    ...agentRoleMaxOutputs.value,
    [role]: profile
      ? (llmProfiles.toSubagentProfile(profile).max_output_tokens ?? String(MIN_ROLE_MAX_OUTPUT_TOKENS))
      : ''
  };
};

/**
 * Update a role's output cap in the draft, clamped to the 8K floor.
 * @param role Functional role.
 * @param event Change event from the numeric input.
 */
const setRoleModelMaxOutput = (role: string, event: Event): void => {
  const parsed = Number((event.target as HTMLInputElement).value);
  const next = Number.isFinite(parsed)
    ? Math.max(MIN_ROLE_MAX_OUTPUT_TOKENS, Math.trunc(parsed))
    : MIN_ROLE_MAX_OUTPUT_TOKENS;
  agentRoleMaxOutputs.value = {
    ...agentRoleMaxOutputs.value,
    [role]: String(next)
  };
};

/**
 * Build the payload from the drafts.
 * @returns The `agent` block ({} when everything is at its default).
 */
const buildAgentDraft = (): AgentConfig => {
  const models: Record<string, SessionModelProfile | null> = {};
  for (const role of agentStore.subagentRoles) {
    const profileId = agentRoleModels.value[role.role] ?? '';
    if (!profileId) {
      models[role.role] = null;
      continue;
    }
    const profile = llmProfiles.byId('MAIN_LLM', profileId);
    const base = profile ? llmProfiles.toSubagentProfile(profile) : null;
    models[role.role] = base ? { ...base, max_output_tokens: String(agentRoleMaxOutput(role.role)) } : null;
  }
  const anyModel = Object.values(models).some(value => value !== null);
  const block: AgentConfig = {};
  if (anyModel) block.subagent_models = models;
  // `null` = no opinion (every skill stays in the index) and collapses away; an
  // explicit list — including the empty "only the required chain" choice — is
  // stored as-is.
  if (agentSkills.value !== null) block.skills = [...agentSkills.value];
  return block;
};

/**
 * Load an `agent` block into the drafts (a preset selection, a session hydrate).
 * @param block Stored / effective config ({} = every default).
 */
const fillAgentDraft = (block: AgentConfig | undefined): void => {
  const models: Record<string, string> = {};
  const outputs: Record<string, string> = {};
  for (const [role, profile] of Object.entries(block?.subagent_models ?? {})) {
    models[role] = profile?.id ?? '';
    outputs[role] = profile?.max_output_tokens ?? String(MIN_ROLE_MAX_OUTPUT_TOKENS);
  }
  agentRoleModels.value = models;
  agentRoleMaxOutputs.value = outputs;
  agentSkills.value = Array.isArray(block?.skills) ? [...block.skills] : null;
};

const charAssistant = ref({ name: DEFAULT_CACHED_CHARACTER.aiName, avatar: DEFAULT_CACHED_CHARACTER.aiAvatar });
const charUser = ref({ name: DEFAULT_CACHED_CHARACTER.userName, avatar: DEFAULT_CACHED_CHARACTER.userAvatar });
/** Snapshot of the loaded character (Dexie writes only happen when something changed). */
const originalChar = ref<PresetCharacter>({
  aiName: DEFAULT_CACHED_CHARACTER.aiName,
  aiAvatar: DEFAULT_CACHED_CHARACTER.aiAvatar,
  userName: DEFAULT_CACHED_CHARACTER.userName,
  userAvatar: DEFAULT_CACHED_CHARACTER.userAvatar
});

// Avatar crop state (1:1; the crop dialog itself is shared with the background editor)
const cropVisible = ref(false);
const cropSource = ref('');
const cropTarget = ref<'user' | 'assistant'>('user');

// Preset state machine: editingPresetId = the user preset currently loaded into the
// editor (null = built-in / new mode); activeBuiltin = which virtual built-in entry
// is loaded. The DEFAULT preset (Full) starts highlighted; the list itself
// (BUILTIN_PRESETS + the saved presets) is defined in the shared catalogue, so the
// new-session dialog and the top-bar viewer render the identical order and badges.
const editingPresetId = ref<number | null>(null);
const activeBuiltin = ref<BuiltinPresetId | null>(DEFAULT_PRESET_ID);

// Name dialog (save current content as a new preset) state.
const showNameDialog = ref(false);
const presetName = ref('');
const nameError = ref<'' | 'duplicate' | 'required'>('');

// Shared preset list singleton (auto-refreshes on first use).
const { presets, create, update, remove } = usePersonaPresets();

const onDialogShow = () => {
  void loadContent();
  editingPresetId.value = null;
  activeBuiltin.value = 'sherry';
  showNameDialog.value = false;
  presetName.value = '';
};

// The panel's mount lifetime drives the load (replaces the dialog's @show).
onMounted(onDialogShow);

const loadContent = async () => {
  loading.value = true;
  try {
    // Group tabs by their read function so each group is fetched once.
    const byReadFn = new Map<PersonaTab['readFn'], PersonaTab[]>();
    for (const tab of tabs) {
      const list = byReadFn.get(tab.readFn) ?? [];
      list.push(tab);
      byReadFn.set(tab.readFn, list);
    }
    const content: Record<string, string> = {};
    for (const [readFn, groupTabs] of byReadFn) {
      const data = await readFn();
      for (const tab of groupTabs) {
        content[tab.key] = data[tab.file] ?? '';
      }
    }
    editContent.value = { ...content };
    originalContent.value = { ...content };

    // The three agent tabs: the catalogue first (the drafts are expressed in
    // catalogue order), then the OPEN session's own config when there is one
    // (a session-less panel — the bare shell — edits the every-default draft).
    await agentStore.loadCatalog();
    if (panelSessionId.value) {
      await agentStore.hydrate(panelSessionId.value);
      fillAgentDraft(agentStore.configOf(panelSessionId.value));
    } else {
      fillAgentDraft({});
    }

    // Role names/avatars come from the local Dexie global profile (the same row
    // the old System Config → Character Setup tab edited); ROLE.md itself is NOT parsed back —
    // the compose direction is one-way (names -> sentence).
    const charData = await readCachedCharacter(GLOBAL_SESSION_KEY);
    // An explicitly EMPTY name/avatar stays empty (the input shows its
    // placeholder): the nameless built-ins (Pure) ship no names on
    // purpose, and prefilling the shipped character here made the panel disagree
    // with the preset it had just applied.
    fillCharacter({
      aiName: charData?.aiName ?? DEFAULT_CACHED_CHARACTER.aiName,
      aiAvatar: charData?.aiAvatar ?? DEFAULT_CACHED_CHARACTER.aiAvatar,
      userName: charData?.userName ?? DEFAULT_CACHED_CHARACTER.userName,
      userAvatar: charData?.userAvatar ?? DEFAULT_CACHED_CHARACTER.userAvatar
    });
    originalChar.value = buildPresetCharacter();
  } catch (e) {
    logUtil.e('[PersonaPanel] Failed to load content:', e);
  } finally {
    loading.value = false;
  }
};

/**
 * Gate for Save Preset / Apply: every file tab within the char limit. Empty content
 * is LEGAL — the Pure built-in ships an empty soul / user profile (a plain
 * assistant without role-play) and an empty user role name means "the user
 * plays nothing" — so no non-empty requirement remains. The backend accepts
 * blank persona writes for the same reason.
 */
const allTabsValid = computed(() => tabs.every(tab => (editContent.value[tab.file] ?? '').length <= MAX_CHARS));

/** Enablement for both the Save Preset and Apply buttons. */
const actionEnabled = computed(
  () => allTabsValid.value && !loading.value && !saving.value && !applying.value && !restoring.value
);

/**
 * The role names + avatars as one snapshot (the preset's `character` block).
 * @returns The current role state.
 */
const buildPresetCharacter = (): PresetCharacter => ({
  aiName: charAssistant.value.name,
  aiAvatar: charAssistant.value.avatar,
  userName: charUser.value.name,
  userAvatar: charUser.value.avatar
});

/**
 * Current role state from a preset / the defaults / the loaded profile.
 * @param character Role names + avatars to load into the tab.
 */
const fillCharacter = (character: PresetCharacter) => {
  charAssistant.value = { name: character.aiName, avatar: character.aiAvatar };
  charUser.value = { name: character.userName, avatar: character.userAvatar };
};

/**
 * File map for the persona API: the edited files + the composed role file
 * (`composeRoleFile` in the shared catalogue states the roles, in the current UI
 * language, and omits a blank name entirely).
 * @returns The full apply payload written through `writeSystemPrompt`.
 */
const buildApplyContent = (): Record<string, string> => {
  const fileToContent: Record<string, string> = {};
  for (const tab of tabs) {
    fileToContent[tab.file] = editContent.value[tab.key] ?? '';
  }
  fileToContent[ROLE_FILE] = composeRoleFile(buildPresetCharacter(), t);
  return fileToContent;
};

/**
 * File map stored in a preset: only the files the user edits. ROLE.md is
 * recomposed from the preset's `character` on apply, so a stale sentence can
 * never be replayed (and never drifts from the names).
 * @returns The file map stored in a persona preset.
 */
const buildPresetContent = (): Record<string, string> => {
  const fileToContent: Record<string, string> = {};
  for (const tab of tabs) {
    fileToContent[tab.file] = editContent.value[tab.key] ?? '';
  }
  return fileToContent;
};

/**
 * Fill all file tabs with the given file->content map.
 * @param content File basename -> content (extra files, e.g. ROLE.md, are ignored here).
 * @returns Nothing.
 */
const fillTabs = (content: Record<string, string>) => {
  for (const tab of tabs) {
    editContent.value[tab.key] = content[tab.file] ?? '';
  }
};

/**
 * Localized label for the avatar FileUpload (`#filelabel` slot, replacing the
 * browser-native "No file chosen"): file selected → its name; otherwise the prompt.
 * @param files Selected files from the FileUpload event.
 * @returns The label text for the upload row.
 */
const avatarFileLabel = (files: File[]): string => {
  if (files.length > 0) return files[0]?.name ?? '';
  return t('config.role.noFileChosen');
};

/**
 * Reads an uploaded image file as a base64 data URL.
 * @param file Image file to read.
 * @returns The data URL, or '' when the reader produced no string.
 */
const readFileAsDataUrl = (file: File): Promise<string> =>
  new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(typeof reader.result === 'string' ? reader.result : '');
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });

const onUserAvatarSelect = (event: { files: File[] }) => {
  const file = event.files?.[0];
  if (!file) return;
  void openAvatarCrop('user', file);
};

const onAssistAvatarSelect = (event: { files: File[] }) => {
  const file = event.files?.[0];
  if (!file) return;
  void openAvatarCrop('assistant', file);
};

/**
 * Open the 1:1 crop dialog for an avatar pick.
 * @param target Which role the avatar belongs to.
 * @param file
 */
const openAvatarCrop = async (target: 'user' | 'assistant', file: File) => {
  try {
    cropTarget.value = target;
    cropSource.value = await readFileAsDataUrl(file);
    cropVisible.value = true;
  } catch (e) {
    logUtil.e('[PersonaPanel] Image read failed:', e);
  }
};

/**
 * Apply the crop result to the role the dialog was opened for.
 * @param dataUrl
 */
const onCropConfirmed = (dataUrl: string) => {
  if (cropTarget.value === 'user') {
    charUser.value.avatar = dataUrl;
  } else {
    charAssistant.value.avatar = dataUrl;
  }
  cropVisible.value = false;
};

/** Reset the role tab to the built-in default names + avatars (mirrors Restore Default). */
const restoreRoleDefault = () => {
  fillCharacter({ ...DEFAULT_CACHED_CHARACTER });
};

/**
 * Clear ONE role's avatar back to the neutral placeholder ("reset to the
 * default avatar"): the field becomes empty — an empty avatar means "no avatar
 * of its own" and every render site falls back to the auto-imported
 * `DEFAULT_PLACEHOLDER_AVATAR` gray silhouette. The name is left untouched, so
 * this is the per-avatar sibling of Restore Default.
 * @param target Which role the avatar belongs to.
 */
const resetAvatar = (target: 'user' | 'assistant') => {
  if (target === 'user') {
    charUser.value.avatar = '';
    return;
  }
  charAssistant.value.avatar = '';
};

const restoreDefault = async (tab: PersonaTab) => {
  restoring.value = true;
  try {
    const content = await readSystemPromptTemplate(locale.value);
    editContent.value[tab.key] = content[tab.file] ?? '';
  } catch (e) {
    logUtil.e('[PersonaPanel] Failed to restore default:', e);
  } finally {
    restoring.value = false;
  }
};

/**
 * Click a built-in entry: load its shipped template through the shared catalogue
 * (the same payload the new-session dialog and the top-bar viewer use).
 * - Pure → nobody named, no persona content, and only the required tools;
 * - Companion / Full → the full language template plus the default names/avatars
 *   (Companion also pins the orchestration surfaces off).
 * @param id Which built-in entry was clicked.
 */
const selectBuiltin = async (id: BuiltinPresetId) => {
  if (restoring.value || loading.value) return;
  restoring.value = true;
  try {
    // The catalogue feeds Pure / Companion's agent block; it is fetched once per
    // process (the panel already awaited it during load, so this is a cache hit).
    await agentStore.loadCatalog();
    const template = await readSystemPromptTemplate(locale.value);
    const payload = builtinPayload(id, template, t);
    fillTabs(payload.content);
    fillCharacter(payload.character);
    fillAgentDraft(payload.agent);
    agentMainModel.value = payload.mainModel?.id ?? ENV_MODEL_ID;
    editingPresetId.value = null;
    activeBuiltin.value = id;
  } catch (e) {
    logUtil.e('[PersonaPanel] Failed to load persona template:', e);
  } finally {
    restoring.value = false;
  }
};

/**
 * Click a user preset entry: load its content into all tabs and enter edit mode.
 * @param preset
 */
const selectPreset = (preset: PersonaPreset) => {
  if (loading.value || restoring.value || preset.id === undefined) return;
  fillTabs(preset.content);
  // Presets saved before the role tab existed carry no character block: leave
  // the current roles untouched rather than silently resetting them.
  if (preset.character) fillCharacter(preset.character);
  // Same tolerance for the agent block: an old preset = every default.
  fillAgentDraft(preset.agent);
  // Same tolerance for the model: an old preset leaves the picker at "follow env".
  agentMainModel.value = preset.main_model?.id ?? ENV_MODEL_ID;
  editingPresetId.value = preset.id;
  activeBuiltin.value = null;
};

/**
 * Click Save Preset:
 * - editing an existing preset → overwrite it directly (no name dialog);
 * - otherwise (default/new mode) → open the name dialog to save as a new preset.
 */
const savePreset = () => {
  if (!actionEnabled.value) return;
  if (editingPresetId.value !== null) {
    void overwriteEditingPreset();
  } else {
    presetName.value = '';
    nameError.value = '';
    showNameDialog.value = true;
  }
};

/** Direct-overwrite path for Save Preset while editing a user preset. */
const overwriteEditingPreset = async () => {
  const id = editingPresetId.value;
  if (id === null) return;
  saving.value = true;
  try {
    const ok = await update(
      id,
      buildPresetContent(),
      buildPresetCharacter(),
      buildAgentDraft(),
      agentMainModelProfile()
    );
    if (ok) {
      toastSuccess(t('config.persona.preset.toast.presetSaved'));
    } else {
      toastError(t('config.persona.preset.toast.presetSaveFailed'));
    }
  } finally {
    saving.value = false;
  }
};

/** Confirm the name dialog: create a new preset (duplicate → inline error, dialog stays open). */
const confirmSavePreset = async () => {
  if (saving.value || !showNameDialog.value) return;
  const name = presetName.value.trim();
  if (!name) {
    nameError.value = 'required';
    return;
  }
  saving.value = true;
  try {
    const result = await create(
      name,
      buildPresetContent(),
      buildPresetCharacter(),
      buildAgentDraft(),
      agentMainModelProfile()
    );
    if (result.ok) {
      showNameDialog.value = false;
      // The just-created preset becomes the edited one (its entry is highlighted).
      editingPresetId.value = result.id;
      activeBuiltin.value = null;
      toastSuccess(t('config.persona.preset.toast.presetSaved'));
    } else if (result.reason === 'duplicate') {
      nameError.value = 'duplicate';
    } else {
      toastError(t('config.persona.preset.toast.presetSaveFailed'));
    }
  } finally {
    saving.value = false;
  }
};

// PrimeVue ConfirmationService (ConfirmDialog mounted in app.vue) — same pattern as SessionSidebar.
const confirm = useConfirm();

/**
 * Delete a preset after a second confirmation.
 * @param preset
 */
const requestDeletePreset = (preset: PersonaPreset) => {
  if (preset.id === undefined) return;
  confirm.require({
    header: t('config.persona.preset.confirmDelete.title'),
    message: t('config.persona.preset.confirmDelete.message', { name: preset.name }),
    acceptProps: { label: t('common.delete'), severity: 'danger', icon: 'pi pi-trash' },
    rejectProps: { label: t('config.cancel'), severity: 'secondary' },
    accept: () => {
      void doRemovePreset(preset);
    }
  });
};

/**
 * Actual delete executor (triggered by the confirmation dialog accept callback).
 * @param preset
 */
const doRemovePreset = async (preset: PersonaPreset) => {
  const id = preset.id;
  if (id === undefined) return;
  const ok = await remove(id);
  if (!ok) return;
  toastSuccess(t('config.persona.preset.toast.presetDeleted'));
  if (editingPresetId.value === id) {
    // The deleted preset was being edited: reset the edit state (no entry highlighted).
    editingPresetId.value = null;
    activeBuiltin.value = null;
  }
};

/**
 * Write the role names/avatars to the local Dexie global profile when they
 * changed — the "global pending profile" new sessions copy their display
 * snapshot from, exactly as the old System Config → Character Setup tab wrote it.
 */
const persistCharacter = async () => {
  const current = buildPresetCharacter();
  const changed =
    current.userName !== originalChar.value.userName ||
    current.userAvatar !== originalChar.value.userAvatar ||
    current.aiName !== originalChar.value.aiName ||
    current.aiAvatar !== originalChar.value.aiAvatar;
  if (!changed) return;
  await cacheCharacter({
    session_id: GLOBAL_SESSION_KEY,
    userName: current.userName,
    userAvatar: current.userAvatar,
    aiName: current.aiName,
    aiAvatar: current.aiAvatar
  });
  originalChar.value = current;
};

/** Click Apply: full-write the persona files (incl. the composed ROLE.md) + the role profile; success → toast + saved + close, failure → stay open. */
const handleApply = async () => {
  if (!actionEnabled.value) return;
  applying.value = true;
  try {
    const snapshot = buildApplyContent();
    await writeSystemPrompt(snapshot);
    // Verify the write actually landed: in browser mode fetchApi swallows request
    // failures (retries 3x, then resolves null instead of throwing), so a failed
    // PUT would otherwise be indistinguishable from success here. Read the files
    // back and compare; any read failure or mismatch → treat the apply as failed.
    const written = await readSystemPrompt();
    const verified = !!written && Object.entries(snapshot).every(([file, content]) => written[file] === content);
    if (!verified) {
      throw new Error('[PersonaPanel] applied content verification failed');
    }
    await persistCharacter();
    // The agent config lands on the SESSION (this preset's Agent models / Skills
    // go live for the open chat; the backend parks it until the turn boundary
    // when one is in flight). A session-less panel skips it.
    if (panelSessionId.value) {
      await agentStore.save(panelSessionId.value, buildAgentDraft());
      // The main model rides its own endpoint (the session-model control owns
      // that key); the write parks mid-turn exactly like the config above.
      await sessionModel.select(panelSessionId.value, agentMainModelProfile());
    }
    emits('saved');
    toastSuccess(t('config.persona.preset.toast.applySuccess'));
  } catch (e) {
    logUtil.e('[PersonaPanel] Failed to apply persona:', e);
    toastError(t('config.persona.preset.toast.applyFailed'));
  } finally {
    applying.value = false;
  }
};
</script>

<style scoped>
/* The strip's own surface must wrap EVERY tab. The theme paints the background
   and the bottom border on the tab ROW, whose box is capped at the scroller's
   width — a row that overflows (four tabs are wider than a narrow sidebar) then
   scrolls its last tabs onto bare panel background, with the underline cut off
   at the row's edge. `max-content` grows the row with its tabs (so added tabs
   stay wrapped) and `min-width: 100%` keeps the underline spanning the panel
   when a tab is removed. */
:deep(.p-tabview-tablist) {
  width: max-content;
  min-width: 100%;
}

/* Make the panel body a flex column container: the root layout fills the body's
   height exactly via flex-1, the inner flex chain (TabView → panels → panel →
   textarea) stretches adaptively, so fixed heights like 72vh never push the body into a vertical scrollbar. */
:deep(.p-tabview-panels) {
  display: flex;
  flex-direction: column;
  flex: 1 1 0%;
  min-height: 0;
}

:deep(.p-tabview-panel) {
  display: flex;
  flex: 1 1 0%;
  min-height: 0;
}
</style>
