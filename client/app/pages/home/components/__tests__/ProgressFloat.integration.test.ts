/**
 * The floating plan-progress read-out.
 *
 * Contract: it is an overlay in the chat area's top-right, collapsed to a pill by
 * default (the panel is only rendered after a click), it is PERMANENT — it stays
 * on screen with no plan at all, the panel then carrying the empty state — and
 * every number it displays comes from the pushed payloads: a WebSocket frame
 * re-renders it without a reload.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { mount, flushPromises } from '@vue/test-utils';
import { setActivePinia } from 'pinia';
import { createTestingPinia } from '@pinia/testing';
import ProgressFloat from '@/pages/home/components/ProgressFloat.vue';
import type { FlowProgress } from '@/stores/taskflow';

const mittMocks = vi.hoisted(() => ({ on: vi.fn(), emit: vi.fn(), off: vi.fn() }));
vi.mock('@/composables/mitt', () => mittMocks);

function makeFlow(overrides: Partial<FlowProgress> = {}): FlowProgress {
  return {
    flow_id: 'flow-1',
    status: 'running',
    description: '两段任务流',
    total: 3,
    done: 2,
    by_status: { done: 2, ready: 1 },
    steps: [
      { step_id: 'a', task: '第一段任务 A', status: 'done' },
      { step_id: 'b', task: '第一段任务 B', status: 'done' },
      { step_id: 'c', task: '第二段任务 C', status: 'ready' }
    ],
    ...overrides
  };
}

function taskflowFrame(flows: FlowProgress[]) {
  return {
    event: 'taskflow_updated',
    session_id: 'sid-1',
    content: {
      flows,
      totals: {
        flows: flows.length,
        total: flows.reduce((sum, f) => sum + f.total, 0),
        done: flows.reduce((sum, f) => sum + f.done, 0)
      }
    }
  };
}

function todoFrame() {
  return {
    event: 'todo_updated',
    session_id: 'sid-1',
    content: {
      todos: [
        { content: '写文档', status: 'completed', priority: 'medium' },
        { content: '跑测试', status: 'in_progress', priority: 'high' }
      ]
    }
  };
}

function handlers() {
  return {
    taskflow: mittMocks.on.mock.calls.find(c => c[0] === 'ws:taskflow_updated')?.[1] as
      ((payload: unknown) => void) | undefined,
    todo: mittMocks.on.mock.calls.find(c => c[0] === 'ws:todo_updated')?.[1] as ((payload: unknown) => void) | undefined
  };
}

async function mountFloat() {
  const wrapper = mount(ProgressFloat);
  await flushPromises();
  return wrapper;
}

describe('ProgressFloat', () => {
  beforeEach(() => {
    mittMocks.on.mockClear();
    mittMocks.emit.mockClear();
    setActivePinia(createTestingPinia({ stubActions: false }));
    // The component imports the real stores explicitly, so the active Pinia is the
    // only wiring this suite needs (the mitt mock is what feeds frames in).
  });

  it('stays on screen with no plan work, and the panel says there is none', async () => {
    // The float used to disappear when neither half had data; the user asked for
    // it to be permanent ("always show, even with no task running"). It must never leave the screen.
    const wrapper = await mountFloat();

    expect(wrapper.find('[data-test="progress-float"]').exists()).toBe(true);
    expect(wrapper.get('[data-test="progress-float-summary"]').text()).toContain('0/0');
    // No step chip without steps — an idle pill must not read "0/0 done".
    expect(wrapper.find('[data-test="progress-float-steps"]').exists()).toBe(false);

    await wrapper.get('[data-test="progress-float-trigger"]').trigger('click');
    await flushPromises();

    const panel = wrapper.get('[data-test="progress-float-panel"]');
    expect(panel.get('[data-test="progress-float-empty"]').text()).toBe('暂无进行中的任务');
    // Empty state replaces the plan body — no header, no rows, no flows.
    expect(panel.find('[data-test="progress-float-header"]').exists()).toBe(false);
    expect(panel.findAll('[data-test="progress-todo"]')).toHaveLength(0);
    expect(panel.findAll('[data-test="progress-flow"]')).toHaveLength(0);
  });

  it('leaves the empty state and grows the plan when the first frame lands', async () => {
    const wrapper = await mountFloat();
    await wrapper.get('[data-test="progress-float-trigger"]').trigger('click');
    await flushPromises();
    expect(wrapper.find('[data-test="progress-float-empty"]').exists()).toBe(true);

    handlers().taskflow!(taskflowFrame([makeFlow()]));
    await flushPromises();

    const panel = wrapper.get('[data-test="progress-float-panel"]');
    expect(panel.find('[data-test="progress-float-empty"]').exists()).toBe(false);
    expect(panel.get('[data-test="progress-float-header"]').text()).toContain('2/3');
    expect(panel.findAll('[data-test="progress-flow"]')).toHaveLength(1);
  });

  it('opens the full task board tab from the expanded header', async () => {
    const { useRightSidebarStore } = await import('@/stores/right-sidebar');
    const sidebar = useRightSidebarStore();
    const openTab = vi.spyOn(sidebar, 'openTab');
    const wrapper = await mountFloat();
    handlers().taskflow!(taskflowFrame([makeFlow()]));
    await flushPromises();

    await wrapper.get('[data-test="progress-float-trigger"]').trigger('click');
    await flushPromises();
    await wrapper.get('[data-test="progress-float-open-board"]').trigger('click');

    expect(openTab).toHaveBeenCalledWith('taskFlowBoard');
  });

  it('is translucent while collapsed, opaque when expanded, over a 150ms transition', async () => {
    // Class contract (happy-dom computes no stylesheet): the pill carries the
    // alpha variant + the transition, and swaps to the solid background on expand;
    // the panel itself is solid (it only exists while expanded).
    const wrapper = await mountFloat();
    const pill = wrapper.get('[data-test="progress-float-trigger"]');

    expect(pill.classes()).toContain('bg-white/30');
    expect(pill.classes()).toContain('transition-colors');
    expect(pill.classes()).toContain('duration-150');
    expect(pill.attributes('aria-expanded')).toBe('false');

    await pill.trigger('click');
    await flushPromises();

    expect(pill.attributes('aria-expanded')).toBe('true');
    expect(pill.classes()).toContain('bg-white');
    expect(pill.classes()).not.toContain('bg-white/30');
    const panel = wrapper.get('[data-test="progress-float-panel"]');
    expect(panel.classes()).toContain('bg-white');
    expect(panel.classes()).not.toContain('bg-white/95');

    // Collapsing restores the translucent pill.
    await pill.trigger('click');
    await flushPromises();
    expect(pill.classes()).toContain('bg-white/30');
  });

  it('collapses to a pill by default, with the pushed numbers on it', async () => {
    const wrapper = await mountFloat();
    handlers().taskflow!(taskflowFrame([makeFlow()]));
    await flushPromises();

    expect(wrapper.find('[data-test="progress-float"]').exists()).toBe(true);
    expect(wrapper.find('[data-test="progress-float-panel"]').exists()).toBe(false);
    expect(wrapper.get('[data-test="progress-float-summary"]').text()).toContain('2/3');
    expect(wrapper.get('[data-test="progress-float-steps"]').text()).toContain('已完成 2/3');
  });

  it('expands on click into ONE box: checklist rows and steps under a single header', async () => {
    const wrapper = await mountFloat();
    handlers().taskflow!(taskflowFrame([makeFlow()]));
    handlers().todo!(todoFrame());
    await flushPromises();

    await wrapper.get('[data-test="progress-float-trigger"]').trigger('click');
    await flushPromises();

    const panel = wrapper.get('[data-test="progress-float-panel"]');
    // One header for the whole plan — not one per source.
    expect(panel.findAll('[data-test="progress-float-header"]')).toHaveLength(1);
    // 1 completed + 1 in-progress todo, plus the flow's 2/3.
    expect(panel.get('[data-test="progress-float-header"]').text()).toContain('3/5');
    expect(panel.get('[data-test="progress-float-todos"]').text()).toContain('跑测试');
    expect(panel.findAll('[data-test="progress-todo"]')).toHaveLength(2);
    expect(panel.findAll('[data-test="progress-flow"]')).toHaveLength(1);
    expect(panel.findAll('[data-test="progress-step"]')).toHaveLength(3);
    expect(panel.text()).toContain('第二段任务 C');
  });

  it('shows a flow-linked todo once — inside its flow, never as a second row', async () => {
    // The agent may mirror a TaskFlow step into the checklist (`flow_id` +
    // `step_id`). Both halves are the same plan item, so the box must not list
    // it twice ("aren't the task plan and the checklist the same thing?").
    const wrapper = await mountFloat();
    handlers().taskflow!(taskflowFrame([makeFlow()]));
    handlers().todo!({
      event: 'todo_updated',
      session_id: 'sid-1',
      content: {
        todos: [
          { content: '第二段任务 C', status: 'in_progress', priority: 'high', flow_id: 'flow-1', step_id: 'c' },
          { content: '独立的清单项', status: 'pending', priority: 'medium' }
        ]
      }
    });
    await flushPromises();

    await wrapper.get('[data-test="progress-float-trigger"]').trigger('click');
    await flushPromises();

    const panel = wrapper.get('[data-test="progress-float-panel"]');
    // Only the unlinked checklist row renders as a checklist row.
    expect(panel.findAll('[data-test="progress-todo"]')).toHaveLength(1);
    expect(panel.get('[data-test="progress-float-todos"]').text()).toContain('独立的清单项');
    // The mirrored step still appears once, inside its flow.
    expect(panel.findAll('[data-test="progress-step"]')).toHaveLength(3);
    // And it is counted once: 2 flow steps done + 1 unlinked todo out of 3 + 1.
    expect(panel.get('[data-test="progress-float-header"]').text()).toContain('2/4');
  });

  it('gives a COMPLETED checklist row the same green tick as a done step', async () => {
    // The two halves speak different vocabularies (todos: completed; steps:
    // done). Mapping only one of them silently degraded every finished
    // checklist row to a grey circle ("finished ones get no green check in front").
    const wrapper = await mountFloat();
    handlers().todo!({
      event: 'todo_updated',
      session_id: 'sid-1',
      content: {
        todos: [
          { content: '已完成的清单项', status: 'completed', priority: 'high' },
          { content: '进行中的清单项', status: 'in_progress', priority: 'high' }
        ]
      }
    });
    await flushPromises();

    await wrapper.get('[data-test="progress-float-trigger"]').trigger('click');
    await flushPromises();

    const rows = wrapper.get('[data-test="progress-float-todos"]').findAll('[data-test="progress-todo"]');
    expect(rows).toHaveLength(2);
    expect(rows[0].find('i.pi').classes()).toEqual(expect.arrayContaining(['pi-check-circle', 'text-emerald-500']));
    expect(rows[1].find('i.pi').classes()).toContain('pi-spinner');
  });

  it('says "not started" while every step is merely ready', async () => {
    // A board nobody has begun must not read as progress: the chip only switches
    // to a done count once a step finished or a child is dispatched.
    const wrapper = await mountFloat();
    handlers().taskflow!(
      taskflowFrame([
        makeFlow({
          done: 0,
          by_status: { ready: 3 },
          steps: [
            { step_id: 'a', task: 'A', status: 'ready' },
            { step_id: 'b', task: 'B', status: 'ready' },
            { step_id: 'c', task: 'C', status: 'ready' }
          ],
          total: 3
        })
      ])
    );
    await flushPromises();

    expect(wrapper.get('[data-test="progress-float-summary"]').text()).toContain('0/3');
    expect(wrapper.get('[data-test="progress-float-steps"]').text()).toContain('未开始');
  });

  it('reports done counts once work is under way', async () => {
    const wrapper = await mountFloat();
    // A dispatched step = a child agent is on it → the count is real progress.
    handlers().taskflow!(
      taskflowFrame([
        makeFlow({
          done: 2,
          by_status: { done: 2, dispatched: 1 },
          steps: [
            { step_id: 'a', task: 'A', status: 'done' },
            { step_id: 'b', task: 'B', status: 'done' },
            { step_id: 'c', task: 'C', status: 'dispatched' }
          ],
          total: 3
        })
      ])
    );
    await flushPromises();
    expect(wrapper.get('[data-test="progress-float-steps"]').text()).toContain('已完成 2/3');

    // Every step settled → the same chip reports the final count.
    handlers().taskflow!(
      taskflowFrame([
        makeFlow({
          done: 3,
          by_status: { done: 3 },
          steps: [
            { step_id: 'a', task: 'A', status: 'done' },
            { step_id: 'b', task: 'B', status: 'done' },
            { step_id: 'c', task: 'C', status: 'done' }
          ],
          total: 3
        })
      ])
    );
    await flushPromises();
    expect(wrapper.get('[data-test="progress-float-steps"]').text()).toContain('已完成 3/3');
  });

  it('re-renders from a later push without remounting (live updates)', async () => {
    const wrapper = await mountFloat();
    handlers().taskflow!(taskflowFrame([makeFlow()]));
    await flushPromises();
    expect(wrapper.get('[data-test="progress-float-summary"]').text()).toContain('2/3');

    // The last step finishes: done 3/3.
    handlers().taskflow!(
      taskflowFrame([
        makeFlow({
          done: 3,
          by_status: { done: 3 },
          steps: [
            { step_id: 'a', task: '第一段任务 A', status: 'done' },
            { step_id: 'b', task: '第一段任务 B', status: 'done' },
            { step_id: 'c', task: '第二段任务 C', status: 'done' }
          ],
          total: 3
        })
      ])
    );
    await flushPromises();

    expect(wrapper.get('[data-test="progress-float-summary"]').text()).toContain('3/3');
    await wrapper.get('[data-test="progress-float-trigger"]').trigger('click');
    await flushPromises();
    expect(wrapper.findAll('[data-test="progress-step"]')).toHaveLength(3);
  });

  it('shows only the checklist when no flow is tracked', async () => {
    const wrapper = await mountFloat();
    handlers().todo!(todoFrame());
    await flushPromises();

    expect(wrapper.find('[data-test="progress-float"]').exists()).toBe(true);
    await wrapper.get('[data-test="progress-float-trigger"]').trigger('click');
    await flushPromises();
    expect(wrapper.find('[data-test="progress-float-todos"]').exists()).toBe(true);
    expect(wrapper.findAll('[data-test="progress-flow"]')).toHaveLength(0);
  });
});
