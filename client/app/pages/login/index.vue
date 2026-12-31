<template>
  <div class="flex min-h-screen w-full items-center justify-center bg-gray-50 px-4 text-theme-main dark:bg-[#141618]">
    <div
      class="w-full max-w-sm rounded-xl border border-solid border-gray-200 bg-white p-6 shadow-sm dark:border-gray-700 dark:bg-[#1a1d21]">
      <div class="mb-6 flex flex-col items-center gap-1">
        <span class="text-2xl flex items-center gap-3 font-semibold"
          ><img
            :src="orangeIconUrl"
            alt=""
            class="h-10 w-10 shrink-0 object-contain"
            width="40"
            height="40"
          />
          {{ t('chatBox.defaultAiName') }}</span
        >
        <span class="text-sm text-gray-500 dark:text-gray-400">{{ t('auth.login.subtitle') }}</span>
      </div>

      <form
        class="flex flex-col gap-3"
        v-debounce:submit.500="submit"
        @submit.prevent>
        <div
          v-if="auth.usernameRequired"
          class="flex flex-col gap-1">
          <label
            class="text-xs text-gray-500 dark:text-gray-400"
            for="auth-username"
            >{{ t('auth.login.username') }}</label
          >
          <InputText
            id="auth-username"
            v-model="username"
            data-test="login-username"
            autocomplete="username"
            :disabled="auth.busy"
            class="w-full"
            @update:model-value="auth.clearError()" />
        </div>
        <div class="flex flex-col gap-1">
          <label
            class="text-xs text-gray-500 dark:text-gray-400"
            for="auth-password"
            >{{ t('auth.login.password') }}</label
          >
          <Password
            input-id="auth-password"
            v-model="password"
            data-test="login-password"
            :feedback="false"
            toggle-mask
            autocomplete="current-password"
            :disabled="auth.busy"
            class="w-full"
            input-class="w-full"
            @update:model-value="auth.clearError()" />
        </div>

        <label
          v-if="auth.usernameRequired"
          class="flex cursor-pointer items-center gap-2 text-sm text-gray-600 dark:text-gray-300"
          data-test="login-remember">
          <Checkbox
            v-model="remember"
            input-id="auth-remember"
            :binary="true"
            :disabled="auth.busy" />
          <span for="auth-remember">{{ t('auth.login.remember') }}</span>
        </label>

        <p
          v-if="auth.errorMessage"
          class="m-0 break-all text-xs text-red-500 dark:text-red-400"
          data-test="login-error">
          {{ errorText }}
        </p>

        <Button
          type="submit"
          :label="t('auth.login.submit')"
          icon="pi pi-sign-in"
          :loading="auth.busy"
          :disabled="!canSubmit || auth.busy"
          data-test="login-submit"
          class="mt-1 w-full" />
      </form>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import messages from '@/i18n/locales/components/index.json';

const { t } = useI18n({ useScope: 'local', messages });
const auth = useAuthStore();
const route = useRoute();

/** Same orange mark as the Tauri tray icon (src-tauri/icons/icon.png). */
const orangeIconUrl = '/sherry-orange.png';
const password = ref('');
const username = ref('');
const remember = ref(false);

/** A multi-tenant Ingress needs both fields; the single-account cell needs one. */
const canSubmit = computed(() => !!password.value && (!auth.usernameRequired || !!username.value.trim()));

/**
 * The line under the form: the throttle's own message (it names the wait),
 * otherwise the uniform "wrong password" text — a wrong password and a
 * throttled client must not be told apart by anything else.
 */
const errorText = computed(() => {
  if (auth.errorCode === 'too_many_attempts' && auth.errorMessage) return auth.errorMessage;
  if (auth.errorCode === 'no_tenant') return t('auth.login.noTenant');
  return t(auth.usernameRequired ? 'auth.login.failedMulti' : 'auth.login.failed');
});

/** Sign in; on success the guard's /home target is where the user was headed. */
async function submit(): Promise<void> {
  if (!password.value) return;
  const ok = await auth.login(
    password.value,
    auth.usernameRequired ? username.value.trim() : undefined,
    auth.usernameRequired && remember.value
  );
  if (!ok) return;
  const redirect = typeof route.query.redirect === 'string' ? route.query.redirect : '/home';
  await navigateTo(redirect);
}
</script>
