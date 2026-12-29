/**
 * First-login password-change reminder: shown only for a seeded admin whose
 * flag has not been recorded, and dismissed once with a persistent app flag.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import FirstLoginWarnDialog from '../FirstLoginWarnDialog.vue';

const flags = vi.hoisted(() => ({
  getAppFlag: vi.fn(async () => undefined as unknown),
  setAppFlag: vi.fn(async () => undefined)
}));
vi.mock('@/composables/use-app-flags', () => flags);

const sidebar = vi.hoisted(() => ({ openTab: vi.fn() }));
vi.stubGlobal('useRightSidebarStore', () => sidebar);

const auth = vi.hoisted(() => ({ user: null as { must_change_password?: boolean } | null }));
vi.stubGlobal('useAuthStore', () => auth);

const stubs = {
  Dialog: {
    name: 'Dialog',
    props: ['visible', 'header'],
    template: '<div class="dlg" v-if="visible"><slot /><slot name="footer" /></div>'
  },
  Button: {
    name: 'Button',
    props: ['label'],
    emits: ['click'],
    template: '<button class="btn" @click="$emit(\'click\')">{{ label }}</button>'
  }
};

beforeEach(() => {
  flags.getAppFlag.mockReset().mockResolvedValue(undefined);
  flags.setAppFlag.mockReset().mockResolvedValue(undefined);
  sidebar.openTab.mockReset();
  auth.user = null;
});

describe('FirstLoginWarnDialog', () => {
  it('stays hidden for a normal account', async () => {
    auth.user = { must_change_password: false };
    const wrapper = mount(FirstLoginWarnDialog, { global: { stubs } });
    await flushPromises();
    expect(wrapper.find('[data-test="first-login-warn-dialog"]').exists()).toBe(false);
  });

  it('stays hidden when the reminder was already recorded', async () => {
    auth.user = { must_change_password: true };
    flags.getAppFlag.mockResolvedValue(true);
    const wrapper = mount(FirstLoginWarnDialog, { global: { stubs } });
    await flushPromises();
    expect(wrapper.find('[data-test="first-login-warn-dialog"]').exists()).toBe(false);
  });

  it('prompts a seeded admin and opens the account panel once', async () => {
    auth.user = { must_change_password: true };
    const wrapper = mount(FirstLoginWarnDialog, { global: { stubs } });
    await flushPromises();
    expect(wrapper.find('[data-test="first-login-warn-dialog"]').exists()).toBe(true);

    await wrapper.get('[data-test="first-login-warn-account"]').trigger('click');
    await flushPromises();
    expect(flags.setAppFlag).toHaveBeenCalledWith('admin_first_login_warned', true);
    expect(sidebar.openTab).toHaveBeenCalledWith('account');
    expect(wrapper.find('[data-test="first-login-warn-dialog"]').exists()).toBe(false);
  });
});
