/**
 * Meeting list panel: load → live-probe wiring, error state, retry.
 *
 * `useBackend()` is the ONLY path that leaves the demo library, and this panel
 * is its caller (mirroring the expert/team panels). A failed load must be
 * visible and retryable instead of degrading into the empty state, which reads
 * as "you have no meetings".
 */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { createTestingPinia } from '@pinia/testing';
import { setActivePinia } from 'pinia';

vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }) }));

import MeetingListPanel from '../nav/MeetingListPanel.vue';
import { useMeetingStore } from '@/stores/meeting';

const globalStubs = {
  Button: {
    name: 'Button',
    props: ['label', 'icon', 'size'],
    emits: ['click'],
    template: '<button @click="$emit(\'click\')">{{ label }}<slot /></button>'
  },
  ListItemCard: {
    name: 'ListItemCard',
    props: ['title', 'icon', 'badges', 'meta'],
    emits: ['click'],
    template: '<div data-test="stub-card" @click="$emit(\'click\')">{{ title }}</div>'
  },
  MeetingCreate: {
    name: 'MeetingCreate',
    props: ['visible'],
    template: '<div data-test="stub-create" />'
  }
};

async function mountPanel() {
  const store = useMeetingStore();
  const loadSpy = vi.spyOn(store, 'loadMeetings').mockResolvedValue(undefined);
  const probeSpy = vi.spyOn(store, 'useBackend').mockResolvedValue(false);
  const wrapper = mount(MeetingListPanel, { global: { stubs: globalStubs } });
  await flushPromises();
  return { wrapper, store, loadSpy, probeSpy };
}

beforeEach(() => {
  setActivePinia(createTestingPinia({ stubActions: false, createSpy: vi.fn }));
});

describe('MeetingListPanel.vue', () => {
  it('loads the list and then probes the live API', async () => {
    const { loadSpy, probeSpy } = await mountPanel();

    expect(loadSpy).toHaveBeenCalledTimes(1);
    expect(probeSpy).toHaveBeenCalledTimes(1);
  });

  it('renders a load error with a retry that re-runs load and probe', async () => {
    const { wrapper, store, loadSpy, probeSpy } = await mountPanel();
    store.error = 'backend down';
    await flushPromises();

    expect(wrapper.get('[data-test="meeting-load-error"]').text()).toContain('backend down');

    await wrapper.get('[data-test="meeting-load-retry"]').trigger('click');
    await flushPromises();

    expect(loadSpy).toHaveBeenCalledTimes(2);
    expect(probeSpy).toHaveBeenCalledTimes(2);
  });

  it('shows the empty state only when there is no error', async () => {
    const { wrapper, store } = await mountPanel();

    expect(wrapper.find('[data-test="meeting-empty"]').exists()).toBe(true);

    store.error = 'boom';
    await flushPromises();

    expect(wrapper.find('[data-test="meeting-empty"]').exists()).toBe(false);
    expect(wrapper.find('[data-test="meeting-load-error"]').exists()).toBe(true);
  });
});
