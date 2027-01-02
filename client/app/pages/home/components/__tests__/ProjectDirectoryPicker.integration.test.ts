/**
 * The in-app folder picker (browser build): ONE absolute path, nothing else.
 *
 * The contract under test: the dialog opens with the session's current folder,
 * binds that value on Confirm (or Enter), keeps itself open with the server's
 * reason when the bind is rejected, and NEVER lists the server's filesystem —
 * the browse endpoint must not be reachable through this dialog.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { mount, flushPromises } from '@vue/test-utils';
import { setActivePinia } from 'pinia';
import { createTestingPinia } from '@pinia/testing';
import ProjectDirectoryPicker from '@/pages/home/components/ProjectDirectoryPicker.vue';
import { useProjectDirectoryStore } from '@/stores/project-directory';

const bridge = vi.hoisted(() => ({
  fetchProjectDirectory: vi.fn(),
  setProjectDirectory: vi.fn(),
  ProjectSwitchBlockedError: class ProjectSwitchBlockedError extends Error {}
}));

vi.mock('~/composables/bridge/session', () => bridge);

const stubs = {
  Dialog: {
    name: 'Dialog',
    props: ['visible', 'header'],
    template: '<div v-if="visible" class="dlg"><slot /></div>'
  },
  Button: {
    props: ['label', 'disabled'],
    emits: ['click'],
    template: '<button class="btn" :disabled="disabled" @click="$emit(\'click\')">{{ label }}</button>'
  }
};

const stateOf = (dir: string | null) => ({
  directory: dir,
  effective: dir ?? '/repo',
  source: dir ? 'session' : 'default',
  pendingDirectory: null
});

async function mountPicker(visible = true, initialPath = '/home/me') {
  const wrapper = mount(ProjectDirectoryPicker, {
    props: { sessionId: 'sid-1', initialPath, visible },
    global: { stubs }
  });
  await flushPromises();
  return wrapper;
}

/**
 * The current value of the address box.
 * @param wrapper
 * @returns
 */
const boxValue = (wrapper: ReturnType<typeof mount>) =>
  (wrapper.get('[data-test="dir-picker-path"]').element as HTMLInputElement).value;

describe('ProjectDirectoryPicker', () => {
  beforeEach(() => {
    setActivePinia(createTestingPinia({ stubActions: false }));
    vi.stubGlobal('useProjectDirectoryStore', () => useProjectDirectoryStore());
    bridge.fetchProjectDirectory.mockReset();
    bridge.setProjectDirectory.mockReset();
    bridge.fetchProjectDirectory.mockResolvedValue(stateOf(null));
  });

  it('opens with the session folder already in the box', async () => {
    const wrapper = await mountPicker(true, '/home/me');

    expect(boxValue(wrapper)).toBe('/home/me');
  });

  it('never lists the filesystem', async () => {
    const wrapper = await mountPicker(true, '/home/me');

    await wrapper.get('[data-test="dir-picker-path"]').setValue('G:/projects');
    await flushPromises();

    expect(wrapper.find('[data-test="dir-picker-entry"]').exists()).toBe(false);
    expect(wrapper.find('[data-test="dir-picker-up"]').exists()).toBe(false);
  });

  it('binds the typed path on 确定 and closes', async () => {
    bridge.setProjectDirectory.mockResolvedValue({ ok: true, pending: false, state: stateOf('G:/projects') });
    const wrapper = await mountPicker();

    await wrapper.get('[data-test="dir-picker-path"]').setValue('  G:/projects  ');
    await wrapper.get('[data-test="dir-picker-select"]').trigger('click');
    await flushPromises();

    expect(bridge.setProjectDirectory).toHaveBeenCalledWith('sid-1', 'G:/projects');
    expect(wrapper.emitted('update:visible')?.at(-1)).toEqual([false]);
  });

  it('binds the same value on Enter', async () => {
    bridge.setProjectDirectory.mockResolvedValue({ ok: true, pending: false, state: stateOf('/home/me/docs') });
    const wrapper = await mountPicker();

    await wrapper.get('[data-test="dir-picker-path"]').setValue('/home/me/docs');
    await wrapper.get('[data-test="dir-picker-path"]').trigger('keydown.enter');
    await flushPromises();

    expect(bridge.setProjectDirectory).toHaveBeenCalledWith('sid-1', '/home/me/docs');
  });

  it('keeps 确定 disabled while the box is empty', async () => {
    const wrapper = await mountPicker(true, '');

    expect(boxValue(wrapper)).toBe('');
    expect(wrapper.get('[data-test="dir-picker-select"]').attributes('disabled')).toBeDefined();

    await wrapper.get('[data-test="dir-picker-path"]').setValue('   ');
    await wrapper.get('[data-test="dir-picker-select"]').trigger('click');
    await flushPromises();

    expect(bridge.setProjectDirectory).not.toHaveBeenCalled();
  });

  it('keeps the dialog open and shows the reason when the bind is rejected', async () => {
    bridge.setProjectDirectory.mockRejectedValue(new Error('project directory cannot be resolved'));
    const wrapper = await mountPicker();

    await wrapper.get('[data-test="dir-picker-select"]').trigger('click');
    await flushPromises();

    expect(bridge.setProjectDirectory).toHaveBeenCalledWith('sid-1', '/home/me');
    expect(wrapper.emitted('update:visible')).toBeUndefined();
    expect(wrapper.get('[data-test="dir-picker-bind-error"]').text()).toContain('cannot be resolved');
  });

  it('does not bind when cancelled', async () => {
    const wrapper = await mountPicker();

    await wrapper.get('[data-test="dir-picker-cancel"]').trigger('click');
    await flushPromises();

    expect(bridge.setProjectDirectory).not.toHaveBeenCalled();
  });
});
