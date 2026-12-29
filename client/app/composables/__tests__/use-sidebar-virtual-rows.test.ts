import { describe, it, expect } from 'vitest';
import { defineComponent } from 'vue';
import { mount } from '@vue/test-utils';
import type { SessionRecord } from '@/pages/home/type';
import {
  SESSION_ROW_ESTIMATE_PX,
  buildGroupedSessionRows,
  buildSessionRows,
  useVirtualRows
} from '../use-sidebar-virtual-rows';

const session = (id: string, title = id): SessionRecord => ({
  id,
  title,
  createTime: '2026-09-25 10:00'
});

describe('buildSessionRows', () => {
  it('keys every session by id, display order preserved', () => {
    const rows = buildSessionRows([session('b'), session('a'), session('c')]);
    expect(rows.map(r => r.key)).toEqual(['s-b', 's-a', 's-c']);
    expect(rows[1]!.item.title).toBe('a');
  });

  it('keys stay stable across rebuilds (identity, not index)', () => {
    const first = buildSessionRows([session('x'), session('y')]);
    const second = buildSessionRows([session('y'), session('x')]);
    expect(second[0]!.key).toBe(first[1]!.key);
  });

  it('is empty for an empty list', () => {
    expect(buildSessionRows([])).toEqual([]);
  });

  it('uses the compact 32px first-render estimate', () => {
    expect(SESSION_ROW_ESTIMATE_PX).toBe(32);
  });
});

describe('buildGroupedSessionRows', () => {
  const groups = [
    { name: 'sherry_agent', projectDir: '/work/sherry_agent', sessions: [session('s1'), session('s2')] },
    { name: 'Ungrouped', projectDir: '', sessions: [session('s3')] }
  ];

  it('emits one header per group followed by its sessions', () => {
    const rows = buildGroupedSessionRows(groups, () => false);
    expect(rows.map(row => row.key)).toEqual(['g-/work/sherry_agent', 's-s1', 's-s2', 'g-name:Ungrouped', 's-s3']);
    expect(rows[0]).toMatchObject({ kind: 'header', count: 2, collapsed: false, groupKey: '/work/sherry_agent' });
    expect(rows[1]).toMatchObject({ kind: 'session', item: { id: 's1' } });
  });

  it('collapsed groups cost exactly one row', () => {
    const rows = buildGroupedSessionRows(groups, key => key === '/work/sherry_agent');
    expect(rows.map(row => row.key)).toEqual(['g-/work/sherry_agent', 'g-name:Ungrouped', 's-s3']);
    expect(rows[0]).toMatchObject({ collapsed: true });
  });

  it('collapses the ungrouped bucket by its stable group key', () => {
    const rows = buildGroupedSessionRows(groups, key => key === 'name:Ungrouped');
    expect(rows.map(row => row.key)).toEqual(['g-/work/sherry_agent', 's-s1', 's-s2', 'g-name:Ungrouped']);
    expect(rows[3]).toMatchObject({ kind: 'header', collapsed: true });
  });

  it('a headerless group contributes only its sessions', () => {
    const rows = buildGroupedSessionRows(
      [{ name: '', projectDir: '__timeline__', sessions: [session('s1'), session('s2')] }],
      () => true
    );
    expect(rows.map(row => row.key)).toEqual(['s-s1', 's-s2']);
  });
});

type ListVm = {
  virtualRows: Array<{ index: number; key: string }>;
  totalSize: number;
  rowCount: number;
  rowAt: (index: number) => { key: string } | undefined;
  remeasure: () => void;
};

/**
 * Harness: the composable's contract is the row model plus the window it hands
 * the template. `@tanstack/vue-virtual` is stubbed in the shared test setup
 * (happy-dom has no layout), so this suite covers the model/window wiring and
 * the real geometry is verified against the browser.
 * @param rows
 * @returns The mounted harness wrapper (cast to the composable's surface).
 */
const mountHarness = (rows: SessionRecord[]) => {
  const wrapper = mount(
    defineComponent({
      props: { records: { type: Array as () => SessionRecord[], default: () => [] } },
      setup(props) {
        const rowsRef = computed(() => buildSessionRows(props.records));
        const scrollRef = useTemplateRef<HTMLDivElement>('scrollRef');
        const api = useVirtualRows(
          scrollRef,
          () => rowsRef.value,
          () => SESSION_ROW_ESTIMATE_PX
        );
        return { ...api, rowsRef, scrollRef };
      },
      template: `<div ref="scrollRef"><div v-for="v in virtualRows" :key="String(v.key)" :data-index="v.index" /></div>`
    }),
    { props: { records: rows } }
  );
  return wrapper as unknown as { vm: ListVm; findAll: (s: string) => unknown[] };
};

describe('useVirtualRows', () => {
  it('maps virtual indexes back to row models', () => {
    const wrapper = mountHarness([session('s1'), session('s2')]);
    const vm = wrapper.vm;
    expect(vm.rowAt(0)?.key).toBe('s-s1');
    expect(vm.rowAt(1)?.key).toBe('s-s2');
  });

  it('returns undefined for an index outside the list', () => {
    const vm = mountHarness([session('s1')]).vm;
    expect(vm.rowAt(5)).toBeUndefined();
  });

  it('renders one positioned row per model and drops them when the list empties', async () => {
    const wrapper = mountHarness([session('s1'), session('s2')]);
    expect(wrapper.findAll('[data-index]')).toHaveLength(2);
    const vm = wrapper.vm;
    await wrapper.setProps({ records: [] });
    expect(vm.virtualRows).toHaveLength(0);
  });

  it('re-measures safely before the container is attached and after', () => {
    const wrapper = mountHarness([]);
    expect(() => wrapper.vm.remeasure()).not.toThrow();
  });
});
