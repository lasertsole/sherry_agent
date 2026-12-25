import { describe, it, expect, vi } from 'vitest';
import { mount, flushPromises } from '@vue/test-utils';
import { computed, defineComponent, h, ref, onUnmounted } from 'vue';
import { loadPanel } from '../panel-loader';
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
describe('panel import lifecycle', () => {
  it('recovers a rejected import on demand and releases the mounted panel', async () => {
    const cleanup = vi.fn();
    const panel = defineComponent({
      setup() {
        onUnmounted(cleanup);
        return () => h('p', 'ready');
      }
    });
    const loader = vi.fn().mockRejectedValueOnce(new Error('offline')).mockResolvedValue({ default: panel });
    const host = defineComponent({
      setup() {
        const generation = ref(0);
        const component = computed(() => {
          const id = generation.value;
          return loadPanel(loader, () => {
            generation.value = id + 1;
          });
        });
        return () => h(component.value);
      }
    });
    const wrapper = mount(host, { global: { config: { errorHandler: () => {} } } });
    await flushPromises();
    expect(wrapper.get('[role=alert]').text()).toContain('workbench.failed');
    await wrapper.get('button').trigger('click');
    await flushPromises();
    expect(wrapper.text()).toBe('ready');
    expect(loader).toHaveBeenCalledTimes(2);
    wrapper.unmount();
    expect(cleanup).toHaveBeenCalledOnce();
  });
});
