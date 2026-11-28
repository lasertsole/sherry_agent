/** Team list panel: roster cards, empty state and create/edit hand-off. */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { createTestingPinia } from '@pinia/testing';
import { setActivePinia } from 'pinia';
import TeamListPanel from '../nav/TeamListPanel.vue';
import { useTeamRegistryStore } from '@/stores/team-registry';
import { useRightSidebarStore } from '@/stores/right-sidebar';

const globalStubs = {
  Button: {
    name: 'Button',
    props: ['icon', 'size', 'ariaLabel'],
    emits: ['click'],
    template: '<button data-test="stub-button" @click="$emit(\'click\')"><slot /></button>'
  }
};

async function mountPanel() {
  const store = useTeamRegistryStore();
  await store.loadAll();
  const wrapper = mount(TeamListPanel, { global: { stubs: globalStubs } });
  await flushPromises();
  return { wrapper, store };
}

beforeEach(() => {
  setActivePinia(createTestingPinia({ stubActions: false, createSpy: vi.fn }));
});

describe('TeamListPanel.vue', () => {
  it('renders one card per team', async () => {
    const { wrapper, store } = await mountPanel();
    expect(store.teams.length).toBeGreaterThan(0);
    expect(wrapper.findAll('[data-test="team-card"]').length).toBe(store.teams.length);
    expect(wrapper.text()).toContain('web-team');
  });

  it('create opens a blank team tab; card click opens its editor', async () => {
    const { wrapper } = await mountPanel();
    const right = useRightSidebarStore();

    await wrapper.get('[data-test="team-create"]').trigger('click');
    expect(right.tabs.some(tab => tab.kind === 'teamEdit' && tab.payload?.teamName === null)).toBe(true);

    await wrapper.findAll('[data-test="team-card"]')[0]!.trigger('click');
    expect(right.tabs.some(tab => tab.kind === 'teamEdit' && typeof tab.payload?.teamName === 'string')).toBe(true);
  });
});
