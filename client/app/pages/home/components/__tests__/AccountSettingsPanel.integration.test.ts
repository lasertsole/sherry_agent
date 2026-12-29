/**
 * The account panel: three states, and the password proofs each action needs.
 *
 * Contract: no account → the setup form (which enables protection); protection
 * on → the change form plus the disable form (both need the current password);
 * protection off with an account → the re-enable form. Failures render in
 * place, successes confirm in place.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { mount, flushPromises } from '@vue/test-utils';
import { setActivePinia } from 'pinia';
import { createTestingPinia } from '@pinia/testing';
import AccountSettingsPanel from '@/pages/home/components/AccountSettingsPanel.vue';
import { useAuthStore } from '@/stores/auth';

const bridge = vi.hoisted(() => ({
  fetchAuthStatus: vi.fn(),
  loginRequest: vi.fn(),
  logoutRequest: vi.fn(),
  fetchMe: vi.fn(),
  setupAccountRequest: vi.fn(),
  updateAccountRequest: vi.fn(),
  disableAuthRequest: vi.fn(),
  enableAuthRequest: vi.fn(),
  fetchTenants: vi.fn(),
  switchTenantRequest: vi.fn(),
  fetchWsTicket: vi.fn(),
  revokeRememberRequest: vi.fn(),
  fetchAdminUsers: vi.fn(),
  createAdminUserRequest: vi.fn(),
  deleteAdminUserRequest: vi.fn()
}));
vi.mock('~/composables/bridge/auth', () => bridge);

const stubs = {
  InputText: {
    props: ['modelValue', 'placeholder'],
    emits: ['update:modelValue'],
    template: '<input class="it" :value="modelValue" @input="$emit(\'update:modelValue\', $event.target.value)" />'
  },
  Password: {
    props: ['modelValue', 'placeholder'],
    emits: ['update:modelValue'],
    template: '<input class="pw" :value="modelValue" @input="$emit(\'update:modelValue\', $event.target.value)" />'
  },
  Button: {
    props: ['label', 'disabled', 'loading'],
    emits: ['click'],
    template: '<button class="btn" :disabled="disabled" @click="$emit(\'click\')">{{ label }}</button>'
  },
  TabView: {
    template: '<div class="tabs"><slot /></div>'
  },
  TabPanel: {
    props: ['value', 'header'],
    template: '<div class="tab" :data-test="`tab-${value}`"><slot /></div>'
  },
  Select: {
    props: ['modelValue', 'options'],
    emits: ['update:modelValue'],
    template:
      '<select class="sel" :value="modelValue" @change="$emit(\'update:modelValue\', $event.target.value)">' +
      '<option v-for="o in options" :key="o" :value="o">{{ o }}</option></select>'
  }
};

async function mountPanel() {
  const wrapper = mount(AccountSettingsPanel, { global: { stubs } });
  await flushPromises();
  return wrapper;
}

describe('AccountSettingsPanel', () => {
  beforeEach(() => {
    setActivePinia(createTestingPinia({ stubActions: false }));
    vi.stubGlobal('useAuthStore', () => useAuthStore());
    Object.values(bridge).forEach(fn => fn.mockReset());
    bridge.fetchAuthStatus.mockResolvedValue({
      authRequired: false,
      authEnabled: false,
      hasAccount: false
    });
    bridge.fetchMe.mockResolvedValue(null);
  });

  it('offers the setup form while no account exists', async () => {
    const wrapper = await mountPanel();

    expect(wrapper.get('[data-test="auth-status"]').text()).toContain('未启用');
    expect(wrapper.find('[data-test="auth-setup-hint"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="auth-setup-password"]').exists()).toBe(true);
  });

  it('creates the account through the setup form', async () => {
    bridge.setupAccountRequest.mockResolvedValue({ id: 1 });
    const wrapper = await mountPanel();

    await wrapper.get('[data-test="auth-setup-password"]').setValue('hunter2-long');
    await wrapper.get('[data-test="auth-setup-confirm"]').setValue('hunter2-long');
    await wrapper.get('[data-test="auth-setup-submit"]').trigger('click');
    await flushPromises();

    expect(bridge.setupAccountRequest).toHaveBeenCalledWith('hunter2-long');
    expect(wrapper.get('[data-test="auth-success"]').text()).toContain('已启用');
  });

  it('keeps the setup button disabled until the confirmation matches', async () => {
    const wrapper = await mountPanel();

    await wrapper.get('[data-test="auth-setup-password"]').setValue('hunter2-long');
    await wrapper.get('[data-test="auth-setup-confirm"]').setValue('different-one');
    await flushPromises();

    expect(wrapper.get('[data-test="auth-setup-submit"]').attributes('disabled')).toBeDefined();
  });

  it('shows the change + disable forms while protection is on', async () => {
    bridge.fetchAuthStatus.mockResolvedValue({
      authRequired: false,
      authEnabled: true,
      hasAccount: true
    });
    bridge.fetchMe.mockResolvedValue({ id: 1 });
    const wrapper = await mountPanel();

    expect(wrapper.get('[data-test="auth-status"]').text()).toContain('已启用');
    expect(wrapper.get('[data-test="auth-current-user"]').text()).toContain('已登录');
    expect(wrapper.find('[data-test="auth-new-password"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="auth-disable"]').exists()).toBe(true);
  });

  it('changes the password with the current one', async () => {
    bridge.fetchAuthStatus.mockResolvedValue({
      authRequired: false,
      authEnabled: true,
      hasAccount: true
    });
    bridge.fetchMe.mockResolvedValue({ id: 1 });
    bridge.updateAccountRequest.mockResolvedValue({ id: 1 });
    const wrapper = await mountPanel();

    await wrapper.get('[data-test="auth-new-password"]').setValue('brand-new-pass');
    await wrapper.get('[data-test="auth-current-password"]').setValue('hunter2-long');
    await wrapper.get('[data-test="auth-save"]').trigger('click');
    await flushPromises();

    expect(bridge.updateAccountRequest).toHaveBeenCalledWith({
      password: 'hunter2-long',
      newPassword: 'brand-new-pass'
    });
    expect(wrapper.get('[data-test="auth-success"]').text()).toContain('已保存');
  });

  it('renders a rejected password in place', async () => {
    bridge.fetchAuthStatus.mockResolvedValue({
      authRequired: false,
      authEnabled: true,
      hasAccount: true
    });
    bridge.fetchMe.mockResolvedValue({ id: 1 });
    bridge.updateAccountRequest.mockRejectedValue(
      Object.assign(new Error('the current password is incorrect'), { code: 'invalid_password' })
    );
    const wrapper = await mountPanel();

    await wrapper.get('[data-test="auth-new-password"]').setValue('brand-new-pass');
    await wrapper.get('[data-test="auth-current-password"]').setValue('wrong');
    await wrapper.get('[data-test="auth-save"]').trigger('click');
    await flushPromises();

    expect(wrapper.get('[data-test="auth-error"]').text()).toContain('incorrect');
  });

  it('disables protection with the password, and can re-enable it', async () => {
    bridge.fetchAuthStatus.mockResolvedValue({
      authRequired: false,
      authEnabled: true,
      hasAccount: true
    });
    bridge.fetchMe.mockResolvedValue({ id: 1 });
    bridge.disableAuthRequest.mockResolvedValue(undefined as never);
    bridge.enableAuthRequest.mockResolvedValue(undefined as never);
    const wrapper = await mountPanel();

    await wrapper.get('[data-test="auth-switch-password"]').setValue('hunter2-long');
    await wrapper.get('[data-test="auth-disable"]').trigger('click');
    await flushPromises();

    expect(bridge.disableAuthRequest).toHaveBeenCalledWith('hunter2-long');
    expect(wrapper.get('[data-test="auth-status"]').text()).toContain('未启用');
    expect(wrapper.find('[data-test="auth-enable"]').exists()).toBe(true);

    await wrapper.get('[data-test="auth-switch-password"]').setValue('hunter2-long');
    await wrapper.get('[data-test="auth-enable"]').trigger('click');
    await flushPromises();

    expect(bridge.enableAuthRequest).toHaveBeenCalledWith('hunter2-long');
    expect(wrapper.get('[data-test="auth-status"]').text()).toContain('已启用');
  });

  function mockAdmin() {
    bridge.fetchAuthStatus.mockResolvedValue({
      authRequired: true,
      authEnabled: true,
      hasAccount: true,
      usernameRequired: true
    });
    bridge.fetchMe.mockResolvedValue({ id: 1, username: 'admin', role: 'admin' });
  }

  it('hides the admin tab for a non-admin account', async () => {
    bridge.fetchAuthStatus.mockResolvedValue({
      authRequired: true,
      authEnabled: true,
      hasAccount: true,
      usernameRequired: true
    });
    bridge.fetchMe.mockResolvedValue({ id: 2, username: 'alice', role: 'user' });
    const wrapper = await mountPanel();

    expect(wrapper.find('[data-test="tab-admin"]').exists()).toBe(false);
    expect(bridge.fetchAdminUsers).not.toHaveBeenCalled();
  });

  it('renders the admin tab, lists accounts and creates/deletes a user', async () => {
    mockAdmin();
    bridge.fetchAdminUsers
      .mockResolvedValueOnce([
        { id: 1, username: 'admin', role: 'admin', tenant_id: 'admin' },
        { id: 2, username: 'alice', role: 'user', tenant_id: 'alice' }
      ])
      .mockResolvedValueOnce([
        { id: 1, username: 'admin', role: 'admin', tenant_id: 'admin' },
        { id: 2, username: 'alice', role: 'user', tenant_id: 'alice' },
        { id: 3, username: 'bob', role: 'user', tenant_id: 'bob' }
      ])
      .mockResolvedValueOnce([
        { id: 1, username: 'admin', role: 'admin', tenant_id: 'admin' },
        { id: 3, username: 'bob', role: 'user', tenant_id: 'bob' }
      ]);
    bridge.createAdminUserRequest.mockResolvedValue({ id: 3 });
    bridge.deleteAdminUserRequest.mockResolvedValue(undefined);
    const wrapper = await mountPanel();

    expect(wrapper.find('[data-test="tab-admin"]').exists()).toBe(true);
    expect(wrapper.get('[data-test="admin-user-2"]').text()).toContain('alice');
    expect(wrapper.get('[data-test="admin-delete-1"]').attributes('disabled')).toBeDefined();

    await wrapper.get('[data-test="admin-username"]').setValue('bob');
    await wrapper.get('[data-test="admin-password"]').setValue('hunter2-long');
    await wrapper.get('[data-test="admin-create"]').trigger('click');
    await flushPromises();

    expect(bridge.createAdminUserRequest).toHaveBeenCalledWith({
      username: 'bob',
      password: 'hunter2-long',
      role: 'user',
      tenantId: undefined
    });
    expect(wrapper.get('[data-test="admin-user-3"]').text()).toContain('bob');

    await wrapper.get('[data-test="admin-delete-2"]').trigger('click');
    await flushPromises();

    expect(bridge.deleteAdminUserRequest).toHaveBeenCalledWith(2);
    expect(wrapper.find('[data-test="admin-user-2"]').exists()).toBe(false);
  });

  it('offers to cancel persistent auto-login when remember is active', async () => {
    mockAdmin();
    bridge.fetchAdminUsers.mockResolvedValue([]);
    bridge.revokeRememberRequest.mockResolvedValue(undefined);
    const wrapper = await mountPanel();
    const auth = useAuthStore();
    auth.rememberEnabled = true;
    await flushPromises();

    expect(wrapper.find('[data-test="auth-revoke-remember"]').exists()).toBe(true);
    await wrapper.get('[data-test="auth-revoke-remember"]').trigger('click');
    await flushPromises();

    expect(bridge.revokeRememberRequest).toHaveBeenCalledTimes(1);
    expect(auth.rememberEnabled).toBe(false);
    expect(wrapper.find('[data-test="auth-revoke-remember"]').exists()).toBe(false);
  });
});
