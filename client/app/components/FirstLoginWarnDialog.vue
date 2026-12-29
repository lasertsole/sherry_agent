<template>
  <Dialog
    v-model:visible="visible"
    modal
    :draggable="false"
    :dismissable-mask="false"
    :header="t('firstLoginWarn.title')"
    data-test="first-login-warn-dialog"
    class="w-full max-w-md">
    <p class="m-0 text-sm text-gray-600 dark:text-gray-300">{{ t('firstLoginWarn.body') }}</p>
    <template #footer>
      <Button
        :label="t('firstLoginWarn.later')"
        severity="secondary"
        text
        data-test="first-login-warn-later"
        @click="dismiss" />
      <Button
        :label="t('firstLoginWarn.goToAccount')"
        icon="pi pi-key"
        data-test="first-login-warn-account"
        @click="goToAccount" />
    </template>
  </Dialog>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import messages from '@/i18n/locales/components/FirstLoginWarnDialog.json';

const { t } = useI18n({ useScope: 'local', messages });
const auth = useAuthStore();
const sidebar = useRightSidebarStore();
const visible = ref(false);

const FLAG = 'admin_first_login_warned';

onMounted(async () => {
  if (!auth.user?.must_change_password) return;
  if ((await getAppFlag<boolean>(FLAG)) === true) return;
  visible.value = true;
});

async function dismiss(): Promise<void> {
  visible.value = false;
  await setAppFlag(FLAG, true);
}

async function goToAccount(): Promise<void> {
  await dismiss();
  sidebar.openTab('account');
}
</script>
