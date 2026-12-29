/**
 * Experimental nav items: a flask marker, a first-use confirmation dialog and
 * the localStorage acknowledgement that suppresses later prompts.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { createTestingPinia } from '@pinia/testing';
import { setActivePinia } from 'pinia';
import { defineComponent, markRaw } from 'vue';
import SessionSidebar from '../SessionSidebar.vue';
import { useNavStore } from '@/stores/nav';
import { primevueStub } from '../../__tests__/primevue-stub';

// The shared Dialog stub renders only the default slot; the confirmation
// buttons live in #footer, so this suite needs the footer slot too.
const stubs = {
  ...primevueStub,
  Dialog: {
    name: 'Dialog',
    props: ['visible'],
    template: '<div class="dlg" v-if="visible"><slot /><slot name="footer" /></div>'
  }
};

const StubPanel = markRaw(defineComponent({ name: 'StubPanel', template: '<div data-test="stub-panel" />' }));

function mountSidebar() {
  return mount(SessionSidebar, { global: { stubs } });
}

beforeEach(() => {
  localStorage.clear();
  setActivePinia(createTestingPinia({ stubActions: false, createSpy: vi.fn }));
  const nav = useNavStore();
  // Panels are irrelevant here; a stub keeps their lazy importers out of the run.
  nav.items = nav.items.map(item => ({ ...item, component: StubPanel }));
  nav.activate('chat');
});

describe('SessionSidebar experimental functions', () => {
  it('marks the experimental nav items with a flask', async () => {
    const wrapper = mountSidebar();
    await flushPromises();

    expect(wrapper.find('[data-test="nav-meetings"] [data-test="nav-experimental"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="nav-superagent"] [data-test="nav-experimental"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="nav-chat"] [data-test="nav-experimental"]').exists()).toBe(false);
    expect(wrapper.find('[data-test="nav-assets"] [data-test="nav-experimental"]').exists()).toBe(false);
  });

  it('asks before the first activation and activates only on continue', async () => {
    const wrapper = mountSidebar();
    await flushPromises();

    await wrapper.get('[data-test="nav-meetings"]').trigger('click');
    await flushPromises();

    expect(useNavStore().activeId).toBe('chat');
    expect(wrapper.find('[data-test="experimental-dialog"]').exists()).toBe(true);
    expect(wrapper.get('[data-test="experimental-dialog"]').text()).toContain('会议');

    await wrapper.get('[data-test="experimental-continue"]').trigger('click');
    await flushPromises();

    expect(useNavStore().activeId).toBe('meetings');
    expect(wrapper.find('[data-test="experimental-dialog"]').exists()).toBe(false);
    expect(localStorage.getItem('experimental:meetings:dismissed')).toBe('1');
  });

  it('does not ask again once the user accepted', async () => {
    localStorage.setItem('experimental:meetings:dismissed', '1');
    const wrapper = mountSidebar();
    await flushPromises();

    await wrapper.get('[data-test="nav-meetings"]').trigger('click');
    await flushPromises();

    expect(useNavStore().activeId).toBe('meetings');
    expect(wrapper.find('[data-test="experimental-dialog"]').exists()).toBe(false);
  });

  it('cancel keeps the current panel', async () => {
    const wrapper = mountSidebar();
    await flushPromises();

    await wrapper.get('[data-test="nav-superagent"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-test="experimental-dialog"]').text()).toContain('超级代理');

    await wrapper.get('[data-test="experimental-cancel"]').trigger('click');
    await flushPromises();

    expect(useNavStore().activeId).toBe('chat');
    expect(wrapper.find('[data-test="experimental-dialog"]').exists()).toBe(false);
    expect(localStorage.getItem('experimental:superagent:dismissed')).toBeNull();
  });

  it('a non-experimental item activates without a dialog', async () => {
    const wrapper = mountSidebar();
    await flushPromises();

    await wrapper.get('[data-test="nav-assets"]').trigger('click');
    await flushPromises();

    expect(useNavStore().activeId).toBe('assets');
    expect(wrapper.find('[data-test="experimental-dialog"]').exists()).toBe(false);
  });
});
