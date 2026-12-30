import { describe, it, expect } from 'vitest';
import { mount } from '@vue/test-utils';
import EdgeScrollbar from '@/pages/home/components/nav/EdgeScrollbar.vue';

/**
 * Minimal scroll element whose geometry can be driven deterministically in tests.
 * @param clientHeight Visible viewport height.
 * @param scrollHeight Total content height.
 * @param scrollTop Initial scroll offset.
 * @returns A detached element with writable scroll geometry.
 */
function makeScrollEl(clientHeight: number, scrollHeight: number, scrollTop = 0): HTMLDivElement {
  const el = document.createElement('div');
  let top = scrollTop;
  Object.defineProperty(el, 'clientHeight', { configurable: true, get: () => clientHeight });
  Object.defineProperty(el, 'scrollHeight', { configurable: true, get: () => scrollHeight });
  Object.defineProperty(el, 'scrollTop', {
    configurable: true,
    get: () => top,
    set: (value: number) => {
      top = value;
    }
  });
  return el;
}

function pointer(type: string, clientY: number, bubbles = false): MouseEvent {
  return new MouseEvent(type, { bubbles, cancelable: true, clientY });
}

describe('EdgeScrollbar.vue (integration)', () => {
  it('stays hidden when the content does not overflow', () => {
    const wrapper = mount(EdgeScrollbar, { props: { scrollEl: makeScrollEl(200, 200) } });
    expect(wrapper.find('[data-test="edge-scrollbar"]').exists()).toBe(false);
    wrapper.unmount();
  });

  it('renders a rounded edge thumb proportional to the viewport', () => {
    const wrapper = mount(EdgeScrollbar, { props: { scrollEl: makeScrollEl(200, 800) } });
    const rail = wrapper.get('[data-test="edge-scrollbar"]');
    const thumb = wrapper.get('[data-test="edge-scrollbar-thumb"]');
    expect(rail.classes()).toContain('-right-3');
    expect(thumb.classes()).toContain('rounded-full');
    expect(thumb.attributes('style')).toContain('height: 50px');
    wrapper.unmount();
  });

  it('tracks scrolling and clamps the thumb within the rail', async () => {
    const el = makeScrollEl(200, 800);
    const wrapper = mount(EdgeScrollbar, { props: { scrollEl: el } });
    const thumb = wrapper.get('[data-test="edge-scrollbar-thumb"]');
    expect(thumb.attributes('style')).toContain('translateY(0px)');
    el.scrollTop = 600;
    el.dispatchEvent(new Event('scroll'));
    await wrapper.vm.$nextTick();
    expect(thumb.attributes('style')).toContain('translateY(150px)');
    wrapper.unmount();
  });

  it('drags the thumb to scroll the target element', () => {
    const el = makeScrollEl(200, 800);
    const wrapper = mount(EdgeScrollbar, { props: { scrollEl: el } });
    wrapper.get('[data-test="edge-scrollbar-thumb"]').element.dispatchEvent(pointer('pointerdown', 0, true));
    // viewport 200 / content 800 -> 50px thumb, 150px travel maps to 600px scroll.
    window.dispatchEvent(pointer('pointermove', 60));
    expect(el.scrollTop).toBeCloseTo(240, 0);
    window.dispatchEvent(pointer('pointerup', 60));
    wrapper.unmount();
  });

  it('pages on rail clicks outside the thumb', () => {
    const el = makeScrollEl(200, 800);
    const wrapper = mount(EdgeScrollbar, { props: { scrollEl: el } });
    wrapper.get('[data-test="edge-scrollbar"]').element.dispatchEvent(pointer('pointerdown', 100, true));
    expect(el.scrollTop).toBeCloseTo(160, 0);
    wrapper.unmount();
  });
});
