/**
 * WASM plugin tab: pins the list/toggle/test-run contract with the bridge
 * mocked, so the test stays offline and deterministic.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { createTestingPinia } from '@pinia/testing';
import { setActivePinia } from 'pinia';
import WasmPluginsTab from '../asset-library/WasmPluginsTab.vue';

const { testWasmPlugin, toggleWasmPlugin } = vi.hoisted(() => ({
  testWasmPlugin: vi.fn(async () => ({ success: true, result: { echoed: true } })),
  toggleWasmPlugin: vi.fn(async (_name: string, enabled: boolean) => ({
    success: true,
    name: _name,
    enabled
  }))
}));

vi.mock('@/composables/bridge/wasm-plugins', () => ({
  listWasmPlugins: vi.fn(async () => ({
    success: true,
    plugins: [
      {
        name: 'echo',
        version: '1.0.0',
        language: 'rust',
        description: 'Echo args',
        capabilities: { fs_read: ['/src/**'] },
        enabled: true,
        healthy: true
      }
    ]
  })),
  getWasmPlugin: vi.fn(),
  uploadWasmPlugin: vi.fn(),
  toggleWasmPlugin,
  deleteWasmPlugin: vi.fn(async () => ({ success: true })),
  testWasmPlugin
}));

const stubs = {
  Dialog: { name: 'Dialog', template: '<div><slot /></div>' },
  WasmPluginDetail: {
    name: 'WasmPluginDetail',
    props: ['plugin'],
    template: '<div data-test="wasm-detail-stub">{{ plugin?.name }}</div>'
  }
};

beforeEach(() => {
  setActivePinia(createTestingPinia({ stubActions: false, createSpy: vi.fn }));
  vi.clearAllMocks();
});

describe('WasmPluginsTab.vue', () => {
  it('lists installed plugins and opens detail on click', async () => {
    const wrapper = mount(WasmPluginsTab, { global: { stubs } });
    await flushPromises();
    expect(wrapper.find('[data-test="wasm-plugin-echo"]').exists()).toBe(true);
    expect(wrapper.get('[data-test="wasm-plugin-status-echo"]').text().length).toBeGreaterThan(0);

    await wrapper.get('[data-test="wasm-plugin-echo"]').trigger('click');
    await flushPromises();
    expect(wrapper.get('[data-test="wasm-detail-stub"]').text()).toContain('echo');
  });

  it('calls the toggle bridge when the enable button is clicked', async () => {
    const wrapper = mount(WasmPluginsTab, { global: { stubs } });
    await flushPromises();
    await wrapper.get('[data-test="wasm-plugin-toggle-echo"]').trigger('click');
    await flushPromises();
    expect(toggleWasmPlugin).toHaveBeenCalledWith('echo', false);
  });
});
