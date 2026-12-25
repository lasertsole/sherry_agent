import { describe, it, expect, vi, beforeEach } from 'vitest';
import { reactive } from 'vue';
import { mount } from '@vue/test-utils';
import ModeSwitch from '@/pages/home/components/ModeSwitch.vue';

// `useColorMode` is a Nuxt auto-import, not available in a bare happy-dom
// environment. It is pre-stubbed in app/composables/__tests__/setup.ts; each test can
// override the returned ref via vi.mocked(getColorMode) to observe writes.
type ColorModeApi = { preference: string; value: string };

let colorModeApi: ColorModeApi;
let uiStoreApi: { setTheme: ReturnType<typeof vi.fn> };

beforeEach(() => {
  colorModeApi = reactive({ preference: 'light', value: 'light' });
  vi.stubGlobal(
    'useColorMode',
    vi.fn(() => colorModeApi)
  );
  // Shadow setup.ts's generic useUiStore so tests can observe theme writes:
  // current ModeSwitch routes all theme changes through uiStore.setTheme.
  uiStoreApi = {
    setTheme: vi.fn((mode: string) => {
      colorModeApi.preference = mode;
      colorModeApi.value = mode;
    })
  };
  vi.stubGlobal(
    'useUiStore',
    vi.fn(() => uiStoreApi)
  );
});

describe('ModeSwitch.vue (integration, backend mocked)', () => {
  it.each([
    ['light', 'light', 'dark', '浅色', '深色'],
    ['dark', 'dark', 'light', '深色', '浅色'],
    ['system', 'dark', 'light', '深色', '浅色'],
    ['system', 'light', 'dark', '浅色', '深色']
  ])('switches %s resolved as %s to %s', async (preference, from, to, current, target) => {
    colorModeApi.preference = preference;
    colorModeApi.value = from;
    const wrapper = mount(ModeSwitch);
    const button = wrapper.get('button');
    expect(button.attributes('aria-label')).toContain(current + ' → ' + target);
    expect(button.attributes('aria-checked')).toBe(String(from === 'dark'));
    await button.trigger('click');
    expect(uiStoreApi.setTheme).toHaveBeenCalledWith(to);
    expect(button.attributes('aria-checked')).toBe(String(to === 'dark'));
    expect(button.attributes('aria-label')).toContain(target + ' → ');
    expect(vi.mocked(globalThis.useColorMode)).toHaveBeenCalledTimes(1);
  });
});
