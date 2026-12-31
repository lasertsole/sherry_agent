<template>
  <div class="flex h-full min-h-0 flex-col gap-3 overflow-auto p-4 text-sm min-w-[280px]">
    <TabView
      v-model:value="activeTab"
      data-test="account-tabs">
      <TabPanel
        value="my"
        :header="t('auth.account.myTab')">
        <!-- Status -->
        <div class="flex items-center gap-2">
          <i
            :class="
              auth.authEnabled ? 'pi pi-shield text-emerald-500' : 'pi pi-shield text-gray-400 dark:text-gray-500'
            "></i>
          <span data-test="auth-status">
            {{ auth.authEnabled ? t('auth.account.statusOn') : t('auth.account.statusOff') }}
          </span>
          <span
            v-if="auth.user"
            class="ml-auto text-xs text-gray-500 dark:text-gray-400"
            data-test="auth-current-user">
            {{ t('auth.account.signedIn') }}
          </span>
        </div>
        <p class="m-0 text-xs text-gray-500 dark:text-gray-400">
          {{ t('auth.account.scopeHint') }}
        </p>

        <!-- Cell / workspace switcher lives under the account menu, not the
             top toolbar: switching cells is an account-level context change. -->
        <div
          class="flex flex-col gap-2 border-t border-solid border-gray-100 pt-3 dark:border-gray-800"
          data-test="account-cell-section">
          <p class="m-0 text-xs font-medium text-gray-500 dark:text-gray-400">
            {{ t('auth.account.workspaceHint') }}
          </p>
          <TenantSwitcher />
        </div>

        <!-- No account yet: first-time setup -->
        <template v-if="!auth.hasAccount">
          <p
            class="m-0 text-xs text-gray-500 dark:text-gray-400"
            data-test="auth-setup-hint">
            {{ t('auth.account.setupHint') }}
          </p>
          <div class="flex flex-col gap-2">
            <Password
              v-model="setupPassword"
              :placeholder="t('auth.account.passwordPlaceholder')"
              data-test="auth-setup-password"
              :feedback="false"
              toggle-mask
              input-class="w-full"
              class="w-full"
              autocomplete="new-password" />
            <Password
              v-model="setupConfirm"
              :placeholder="t('auth.account.confirmPlaceholder')"
              data-test="auth-setup-confirm"
              :feedback="false"
              toggle-mask
              input-class="w-full"
              class="w-full"
              autocomplete="new-password" />
            <Button
              :label="t('auth.account.enable')"
              icon="pi pi-shield"
              :loading="auth.busy"
              :disabled="!canSetup"
              data-test="auth-setup-submit"
              @click="submitSetup" />
          </div>
        </template>

        <!-- Account exists: change it, or flip the switch -->
        <template v-else>
          <div
            v-if="auth.authEnabled"
            class="flex flex-col gap-2 border-t border-solid border-gray-100 pt-3 dark:border-gray-800">
            <p class="m-0 text-xs font-medium text-gray-500 dark:text-gray-400">
              {{ t('auth.account.changeHint') }}
            </p>
            <Password
              v-model="newPassword"
              :placeholder="t('auth.account.newPassword')"
              data-test="auth-new-password"
              :feedback="false"
              toggle-mask
              input-class="w-full"
              class="w-full"
              autocomplete="new-password" />
            <Password
              v-model="currentPassword"
              :placeholder="t('auth.account.currentPassword')"
              data-test="auth-current-password"
              :feedback="false"
              toggle-mask
              input-class="w-full"
              class="w-full"
              autocomplete="current-password" />
            <Button
              :label="t('auth.account.save')"
              icon="pi pi-check"
              :loading="auth.busy"
              :disabled="!canSaveChanges"
              data-test="auth-save"
              @click="submitChanges" />
          </div>

          <div class="flex flex-col gap-2 border-t border-solid border-gray-100 pt-3 dark:border-gray-800">
            <p class="m-0 text-xs text-gray-500 dark:text-gray-400">
              {{ auth.authEnabled ? t('auth.account.disableHint') : t('auth.account.enableHint') }}
            </p>
            <Password
              v-model="switchPassword"
              :placeholder="t('auth.account.currentPassword')"
              data-test="auth-switch-password"
              :feedback="false"
              toggle-mask
              input-class="w-full"
              class="w-full"
              autocomplete="current-password" />
            <Button
              :label="auth.authEnabled ? t('auth.account.disable') : t('auth.account.enable')"
              :icon="auth.authEnabled ? 'pi pi-lock-open' : 'pi pi-lock'"
              :severity="auth.authEnabled ? 'danger' : undefined"
              :loading="auth.busy"
              :disabled="!switchPassword"
              :data-test="auth.authEnabled ? 'auth-disable' : 'auth-enable'"
              @click="submitSwitch" />
          </div>
        </template>

        <p
          v-if="auth.errorMessage"
          class="m-0 break-all text-xs text-red-500 dark:text-red-400"
          data-test="auth-error">
          {{ auth.errorMessage }}
        </p>
        <p
          v-if="successMessage"
          class="m-0 text-xs text-emerald-600 dark:text-emerald-400"
          data-test="auth-success">
          {{ successMessage }}
        </p>
      </TabPanel>

      <TabPanel
        v-if="isAdmin"
        value="admin"
        :header="t('auth.account.adminTab')">
        <div class="flex flex-col gap-3">
          <p class="m-0 text-xs text-gray-500 dark:text-gray-400">{{ t('auth.account.adminHint') }}</p>

          <div
            v-if="auth.rememberEnabled"
            class="flex items-center justify-between gap-2 rounded border border-solid border-gray-200 px-2 py-2 dark:border-gray-700">
            <span class="text-xs">{{ t('auth.account.remember') }}</span>
            <Button
              :label="t('auth.account.revokeRemember')"
              size="small"
              severity="secondary"
              text
              :loading="auth.busy"
              data-test="auth-revoke-remember"
              @click="submitRevokeRemember" />
          </div>

          <div class="flex flex-col gap-2 border-t border-solid border-gray-100 pt-3 dark:border-gray-800">
            <InputText
              v-model="adminUsername"
              :placeholder="t('auth.account.username')"
              data-test="admin-username"
              class="w-full" />
            <Password
              v-model="adminPassword"
              :placeholder="t('auth.account.passwordPlaceholder')"
              data-test="admin-password"
              :feedback="false"
              toggle-mask
              input-class="w-full"
              class="w-full"
              autocomplete="new-password" />
            <Select
              v-model="adminRole"
              :options="['user', 'admin']"
              data-test="admin-role"
              class="w-full" />
            <InputText
              v-model="adminTenant"
              :placeholder="t('auth.account.tenants')"
              data-test="admin-tenant"
              class="w-full" />
            <Button
              :label="t('auth.account.create')"
              icon="pi pi-user-plus"
              :loading="auth.busy"
              :disabled="!canCreateUser"
              data-test="admin-create"
              @click="submitCreateUser" />
          </div>

          <div class="flex flex-col gap-2 border-t border-solid border-gray-100 pt-3 dark:border-gray-800">
            <p
              v-if="!auth.adminUsers.length"
              class="m-0 text-xs text-gray-400 dark:text-gray-500"
              data-test="admin-empty">
              {{ t('auth.account.empty') }}
            </p>
            <div
              v-for="row in auth.adminUsers"
              :key="row.id"
              class="flex items-center justify-between gap-2 rounded border border-solid border-gray-100 px-2 py-1.5 dark:border-gray-800"
              :data-test="`admin-user-${row.id}`">
              <div class="flex min-w-0 flex-col">
                <span class="truncate font-medium">
                  {{ row.username }}
                  <span class="text-xs text-gray-400"
                    >({{ row.role === 'admin' ? t('auth.account.roleAdmin') : t('auth.account.roleUser') }})</span
                  >
                </span>
                <span class="truncate text-xs text-gray-400">{{ (row.tenants ?? [row.tenant_id]).join(', ') }}</span>
                <span
                  v-if="row.must_change_password"
                  class="text-xs text-amber-600 dark:text-amber-400">
                  {{ t('auth.account.mustChange') }}
                </span>
              </div>
              <Button
                icon="pi pi-trash"
                severity="danger"
                text
                size="small"
                :disabled="row.id === auth.user?.id || auth.busy"
                :data-test="`admin-delete-${row.id}`"
                @click="submitDeleteUser(row.id)" />
            </div>
          </div>
        </div>
      </TabPanel>
    </TabView>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import messages from '@/i18n/locales/components/AccountSettingsPanel.json';
import TenantSwitcher from '~/components/TenantSwitcher.vue';

const { t } = useI18n({ useScope: 'local', messages });
const auth = useAuthStore();

const setupPassword = ref('');
const setupConfirm = ref('');
const newPassword = ref('');
const currentPassword = ref('');
const switchPassword = ref('');
const successMessage = ref<string | null>(null);
const activeTab = ref('my');
const adminUsername = ref('');
const adminPassword = ref('');
const adminRole = ref<'user' | 'admin'>('user');
const adminTenant = ref('');

const canSetup = computed(() => !!setupPassword.value && setupPassword.value === setupConfirm.value);
const canSaveChanges = computed(() => !!currentPassword.value && !!newPassword.value && newPassword.value.length >= 8);
const isAdmin = computed(() => auth.usernameRequired && auth.user?.role === 'admin');
const canCreateUser = computed(
  () =>
    !!adminUsername.value.trim() &&
    /^[A-Za-z0-9._-]{1,32}$/.test(adminUsername.value.trim()) &&
    adminPassword.value.length >= 8
);

/** Refresh the flags when the panel opens (the switch may have moved elsewhere). */
onMounted(async () => {
  await auth.checkAuthStatus(true);
  await auth.fetchUser();
  if (isAdmin.value) await auth.loadAdminUsers();
});

/** First-time setup: sets THE password and enables protection. */
async function submitSetup(): Promise<void> {
  successMessage.value = null;
  if (!canSetup.value) {
    auth.clearError();
    return;
  }
  if (setupPassword.value !== setupConfirm.value) return;
  const ok = await auth.setupAccount(setupPassword.value);
  if (ok) {
    successMessage.value = t('auth.account.enabled');
    setupPassword.value = '';
    setupConfirm.value = '';
  }
}

/** Replace the password (the current password is mandatory). */
async function submitChanges(): Promise<void> {
  successMessage.value = null;
  const ok = await auth.updateAccount(currentPassword.value, newPassword.value);
  if (!ok) return;
  successMessage.value = t('auth.account.saved');
  newPassword.value = '';
  currentPassword.value = '';
}

/** Turn protection on (account exists) or off — both need the password. */
async function submitSwitch(): Promise<void> {
  successMessage.value = null;
  const ok = auth.authEnabled
    ? await auth.disableAuth(switchPassword.value)
    : await auth.enableAuth(switchPassword.value);
  if (ok) {
    successMessage.value = auth.authEnabled ? t('auth.account.enabled') : t('auth.account.disabled');
  }
  switchPassword.value = '';
}

async function submitRevokeRemember(): Promise<void> {
  successMessage.value = null;
  if (await auth.revokeRemember()) successMessage.value = t('auth.account.revokeRemember');
}

async function submitCreateUser(): Promise<void> {
  successMessage.value = null;
  const ok = await auth.adminCreateUser({
    username: adminUsername.value.trim(),
    password: adminPassword.value,
    role: adminRole.value,
    tenantId: adminTenant.value.trim() || undefined
  });
  if (!ok) return;
  successMessage.value = t('auth.account.created');
  adminUsername.value = '';
  adminPassword.value = '';
  adminTenant.value = '';
}

async function submitDeleteUser(userId: number): Promise<void> {
  successMessage.value = null;
  await auth.adminDeleteUser(userId);
}

/** Password confirmation mismatch is shown by disabling the button (see canSetup). */
</script>
