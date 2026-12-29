/**
 * Asset library panel: the left-column entry that groups skills / experts /
 * teams / WASM plugins behind one nav item. Pins the four tabs and that each tab mounts its
 * own management panel. The heavy panels are stubbed so this test only pins
 * the tab-switching contract.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { createTestingPinia } from '@pinia/testing';
import { setActivePinia } from 'pinia';
import AssetLibraryPanel from '../nav/AssetLibraryPanel.vue';

const globalStubs = {
  AssetSkillsTab: { name: 'AssetSkillsTab', template: '<div data-test="skills-body" />' },
  ExpertsTab: { name: 'ExpertsTab', template: '<div data-test="experts-body" />' },
  TeamListPanel: { name: 'TeamListPanel', template: '<div data-test="teams-body" />' },
  WasmPluginsTab: { name: 'WasmPluginsTab', template: '<div data-test="wasm-body" />' }
};

beforeEach(() => {
  setActivePinia(createTestingPinia({ stubActions: false, createSpy: vi.fn }));
});

describe('AssetLibraryPanel.vue', () => {
  it('renders four tabs and defaults to the skills tab', async () => {
    const wrapper = mount(AssetLibraryPanel, { global: { stubs: globalStubs } });
    await flushPromises();
    expect(wrapper.findAll('[data-test^="asset-tab-"]').length).toBe(4);
    expect(wrapper.find('[data-test="skills-body"]').exists()).toBe(true);
  });

  it('swaps the body when switching tabs', async () => {
    const wrapper = mount(AssetLibraryPanel, { global: { stubs: globalStubs } });
    await flushPromises();
    await wrapper.get('[data-test="asset-tab-experts"]').trigger('click');
    await flushPromises();
    expect(wrapper.find('[data-test="experts-body"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="skills-body"]').exists()).toBe(false);

    await wrapper.get('[data-test="asset-tab-teams"]').trigger('click');
    await flushPromises();
    expect(wrapper.find('[data-test="teams-body"]').exists()).toBe(true);

    await wrapper.get('[data-test="asset-tab-wasm"]').trigger('click');
    await flushPromises();
    expect(wrapper.find('[data-test="wasm-body"]').exists()).toBe(true);
  });
});
