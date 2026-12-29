/**
 * The Current-session menu entry for the preset: a regular menu tile that names
 * the session's preset in its tooltip and opens that preset's VIEW as a
 * right-sidebar tab in the Current session group — there is no popup (the panel
 * is a tab and survives outside clicks).
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { mount, flushPromises } from '@vue/test-utils';
import SessionPresetButton from '@/pages/home/components/SessionPresetButton.vue';

const db = vi.hoisted(() => ({
  readCachedSessionPreset: vi.fn(),
  DEFAULT_CACHED_CHARACTER: {
    aiName: '',
    aiAvatar: '/avatar/default.svg',
    userName: '',
    userAvatar: '/avatar/default.svg'
  },
  GLOBAL_SESSION_KEY: '__global__',
  cacheCharacter: vi.fn(async () => undefined)
}));
vi.mock('@/composables/db', () => db);

const sidebar = vi.hoisted(() => ({ openTab: vi.fn(() => 'sessionPreset-1') }));
vi.stubGlobal(
  'useRightSidebarStore',
  () =>
    ({
      openTab: sidebar.openTab
    }) as never
);

const stubs = {
  WorkbenchIcon: {
    name: 'WorkbenchIcon',
    props: ['name', 'size'],
    template: '<svg class="workbench-icon" />'
  }
};

/**
 * Mount the menu entry for a session.
 * @param sessionId Session the entry belongs to.
 * @returns The mounted wrapper.
 */
async function mountButton(sessionId = 'sid-1') {
  const wrapper = mount(SessionPresetButton, {
    props: { sessionId },
    global: { stubs }
  });
  await flushPromises();
  return wrapper;
}

describe('SessionPresetButton', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('renders a labeled menu tile and names the bound preset in its tooltip', async () => {
    db.readCachedSessionPreset.mockResolvedValue({ session_id: 'sid-1', preset_id: 'user:7', preset_name: '我的预设' });
    const wrapper = await mountButton();

    const trigger = wrapper.get('[data-test="settings-menu-sessionPreset"]');
    expect(trigger.text()).toBe('会话设置');
    expect(trigger.classes()).toContain('wb-tool');
    expect(trigger.attributes('title')).toBe('当前会话预设角色：我的预设');
  });

  it('names 未选择 when the session has no binding', async () => {
    db.readCachedSessionPreset.mockResolvedValue(undefined);
    const wrapper = await mountButton('sid-old');

    expect(wrapper.get('[data-test="settings-menu-sessionPreset"]').attributes('title')).toBe('未选择');
  });

  it('opens the session preset tab in the right sidebar instead of a popup', async () => {
    db.readCachedSessionPreset.mockResolvedValue({ session_id: 'sid-1', preset_id: 'user:7', preset_name: '我的预设' });
    const wrapper = await mountButton();

    await wrapper.get('[data-test="settings-menu-sessionPreset"]').trigger('click');

    expect(sidebar.openTab).toHaveBeenCalledWith('sessionPreset');
    // No popup: nothing is rendered besides the menu entry.
    expect(wrapper.find('[data-test="session-preset-panel"]').exists()).toBe(false);
    expect(wrapper.find('[data-test="toolbar-popover"]').exists()).toBe(false);
  });
});
