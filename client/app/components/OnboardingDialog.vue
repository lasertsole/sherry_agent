<template>
  <!-- First-run onboarding: welcome → core controls → start. No preset choice:
       sessions start from the default persona. Not dismissable by mask/Esc: the
       last step (or Skip on earlier steps) records the persistent
       `onboarding_completed` flag, so a stray click cannot silently drop the
       user into an empty UI. -->
  <Dialog
    :visible="visible"
    modal
    :closable="false"
    :dismissable-mask="false"
    :show-header="false"
    :style="{ width: '560px' }"
    data-test="onboarding-dialog"
    @update:visible="value => emit('update:visible', value)">
    <div class="flex flex-col gap-4 p-2">
      <!-- Step 1: welcome -->
      <div
        v-if="step === 0"
        class="flex flex-col gap-2 text-center">
        <i
          class="pi pi-sparkles text-3xl text-theme-main"
          aria-hidden="true"></i>
        <h2 class="m-0 text-lg font-semibold text-gray-800 dark:text-gray-100">
          {{ t('onboarding.welcomeTitle') }}
        </h2>
        <p class="m-0 text-sm text-gray-500 dark:text-gray-400">{{ t('onboarding.welcomeDesc') }}</p>
      </div>

      <!-- Step 2: the controls a first-time user needs to know -->
      <div
        v-else-if="step === 1"
        class="flex flex-col gap-2">
        <h2 class="m-0 text-base font-semibold text-gray-800 dark:text-gray-100">
          {{ t('onboarding.guideTitle') }}
        </h2>
        <div class="flex flex-col gap-3">
          <div
            v-for="guide in GUIDES"
            :key="guide.titleKey"
            class="flex items-start gap-3">
            <i
              :class="guide.icon"
              class="pi mt-0.5 text-lg text-theme-main"
              aria-hidden="true"></i>
            <div class="flex min-w-0 flex-col">
              <span class="text-sm font-medium text-gray-700 dark:text-gray-200">{{ t(guide.titleKey) }}</span>
              <span class="text-xs text-gray-500 dark:text-gray-400">{{ t(guide.descKey) }}</span>
            </div>
          </div>
        </div>
      </div>

      <!-- Step 4: ready -->
      <div
        v-else
        class="flex flex-col items-center gap-2 py-4 text-center">
        <i
          class="pi pi-check-circle text-3xl text-theme-main"
          aria-hidden="true"></i>
        <p class="m-0 text-sm text-gray-700 dark:text-gray-200">{{ t('onboarding.ready') }}</p>
      </div>

      <p
        v-if="error"
        class="m-0 text-xs text-red-500"
        data-test="onboarding-error">
        {{ error }}
      </p>

      <!-- Navigation -->
      <div class="flex items-center justify-between gap-2">
        <Button
          v-if="step > 0"
          :label="t('onboarding.prev')"
          size="small"
          text
          :disabled="creating"
          data-test="onboarding-prev"
          @click="step -= 1" />
        <span v-else />
        <div class="flex items-center gap-2">
          <!-- On the ready step the only exit is "Start": no redundant Skip
               that would hand the user back to the ordinary new-session dialog. -->
          <Button
            v-if="step < 2"
            :label="t('onboarding.skip')"
            size="small"
            text
            severity="secondary"
            :disabled="creating"
            data-test="onboarding-skip"
            v-debounce:click.500="skip" />
          <Button
            v-if="step < 2"
            :label="t('onboarding.next')"
            size="small"
            data-test="onboarding-next"
            @click="step += 1" />
          <Button
            v-else
            :label="t('onboarding.start')"
            size="small"
            :loading="creating"
            data-test="onboarding-start"
            v-debounce:click.500="finish" />
        </div>
      </div>
    </div>
  </Dialog>
</template>

<script lang="ts" setup>
import { ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import messages from '@/i18n/locales/components/OnboardingDialog.json';

import { describeError } from '~/utils/describe-error';
// The page owns the character snapshot helper; injected into the shared
// creator so the catalogue module never imports a component.
import { ensureSessionCharacter } from '~/pages/home/components/SessionSidebar.vue';
import { logUtil } from '~/utils/log';

/**
 * First-run onboarding (3 steps): welcome → controls → ready. No preset choice:
 * the session is created from the default persona. Only the LAST step creates
 * the session and records the persistent flag; Skip is offered on earlier steps
 * and records the flag before handing over the new-session dialog, so the flow
 * never reappears on a later visit.
 *
 * The flag is written through `useAppFlags` (Dexie `appFlags` + a localStorage
 * mirror): a browser whose IndexedDB is blocked still remembers that the tour
 * was completed instead of showing it on every entry.
 */
const props = defineProps<{ visible: boolean }>();

const emit = defineEmits<{
  'update:visible': [boolean];
  /** The user skipped: the shell opens the ordinary new-session dialog instead. */
  skip: [];
}>();

const { t, locale } = useI18n({ useScope: 'local', messages });
const router = useRouter();
const localePath = useLocalePath();
const agentStore = useAgentConfigStore();

/** Steps: 0 welcome · 1 guides · 2 ready. */
const step = ref(0);
const creating = ref(false);
const error = ref('');

/** The three controls the tour points at. */
const GUIDES = [
  { icon: 'pi-send', titleKey: 'onboarding.guideSend', descKey: 'onboarding.guideSendDesc' },
  { icon: 'pi-bolt', titleKey: 'onboarding.guideToolbar', descKey: 'onboarding.guideToolbarDesc' },
  { icon: 'pi-list', titleKey: 'onboarding.guideFold', descKey: 'onboarding.guideFoldDesc' }
] as const;

// Every open starts at the welcome step.
watch(
  () => props.visible,
  open => {
    if (!open) return;
    step.value = 0;
    creating.value = false;
    error.value = '';
  },
  { immediate: true }
);

/** Record the flag and close (shared by skip and finish). */
const complete = async (): Promise<void> => {
  await setAppFlag('onboarding_completed', true);
  emit('update:visible', false);
};

/** Skip the tour: remember it, then hand the user the ordinary new-session dialog. */
const skip = async (): Promise<void> => {
  await complete();
  emit('skip');
};

/** Finish: create the session from the default persona, then remember the tour. */
const finish = async (): Promise<void> => {
  if (creating.value) return;
  creating.value = true;
  error.value = '';
  try {
    // The tool catalogue comes first: the apply path derives its agent block from it.
    await agentStore.loadCatalog();
    await createSessionFromPreset(defaultPresetEntry(), {
      locale: locale.value,
      t,
      router,
      localePath,
      ensureCharacter: ensureSessionCharacter
    });
    await complete();
  } catch (e) {
    logUtil.e('[OnboardingDialog] Failed to create the session:', e);
    const detail = describeError(e);
    error.value = detail ? `${t('onboarding.createFailed')} (${detail})` : t('onboarding.createFailed');
  } finally {
    creating.value = false;
  }
};
</script>
