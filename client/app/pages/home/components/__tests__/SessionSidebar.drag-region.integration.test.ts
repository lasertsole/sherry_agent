/**
 * The left column is full height, so its top 36px must be a window drag region
 * flush with TitleBar.vue (which starts at the column's right edge). Together
 * the two strips make the whole top edge draggable like a system title bar,
 * while the narrow-screen back button and the resize handle stay clickable.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { createTestingPinia } from '@pinia/testing';
import { setActivePinia } from 'pinia';
import SessionSidebar from '../SessionSidebar.vue';
import { TITLEBAR_HEIGHT } from '@/common/titlebar';

beforeEach(() => {
  setActivePinia(createTestingPinia({ stubActions: false, createSpy: vi.fn }));
});

describe('SessionSidebar.vue — title-bar-height drag strip', () => {
  it('covers the top TITLEBAR_HEIGHT px with a Tauri drag region', async () => {
    const wrapper = mount(SessionSidebar);
    await flushPromises();

    const drag = wrapper.get('[data-test="sidebar-drag-region"]');
    expect(drag.attributes()).toHaveProperty('data-tauri-drag-region');
    expect(drag.attributes('style')).toContain(`height: ${TITLEBAR_HEIGHT}px`);
    expect(drag.classes()).toContain('top-0');
    // Leave the resize handle clear at the right edge.
    expect(drag.classes()).toContain('right-2');
    wrapper.unmount();
  });

  it('keeps the resize handle and the narrow-screen back button above the drag strip', async () => {
    const wrapper = mount(SessionSidebar);
    await flushPromises();

    const drag = wrapper.get('[data-test="sidebar-drag-region"]');
    expect(drag.classes()).toContain('z-20');
    expect(wrapper.get('[data-test="session-sidebar-resize"]').classes()).toContain('z-30');
    expect(wrapper.get('[data-test="sidebar-title-row"] button').classes()).toContain('z-30');
    wrapper.unmount();
  });

  it('keeps the resize strip draggable without a decorative grip pill', async () => {
    const wrapper = mount(SessionSidebar);
    await flushPromises();

    const resize = wrapper.get('[data-test="session-sidebar-resize"]');
    expect(resize.classes()).toContain('cursor-col-resize');
    expect(resize.classes()).toContain('w-1');
    expect(resize.find('span').exists()).toBe(false);
    wrapper.unmount();
  });
});
