/**
 * Windowed listing for the left sidebar's two lists (sessions / background
 * tasks), built on `@tanstack/vue-virtual`.
 *
 * Why these two lists need it: the sidebar is a fixed-height column, and both
 * lists are unbounded in practice — a long-lived install accumulates hundreds
 * of sessions, and the subagent registry accumulates thousands of task runs
 * (7484 first-level runs in the dev database at the time of writing). Rendering
 * one card per entry made every sidebar interaction pay for the whole list.
 *
 * Differences from `use-chat-virtual-list` (deliberately NOT shared):
 *  - top-anchored, no pagination, nothing to preserve across prepends — the
 *    chat list is bottom-anchored with older-history prepends;
 *  - no follow-the-tail semantics, no KeepAlive position restore;
 *  - the container is a plain fixed-height box, so the only lifecycle hook
 *    needed is a re-measure when the tab (or the cached page) re-attaches.
 *
 * `measureElement` still drives dynamic heights: a session row grows while its
 * title is renamed inline, and task cards wrap at two lines.
 *
 * @module composables/use-sidebar-virtual-rows
 */
import { onActivated, nextTick } from 'vue';
import { useVirtualizer } from '@tanstack/vue-virtual';
import type { VirtualItem, Virtualizer } from '@tanstack/vue-virtual';
import type { SessionRecord } from '~/pages/home/type';
import type { SessionGroup } from './sessionFilter';

/** Rows kept mounted outside the viewport (both directions). */
const OVERSCAN = 6;

/** First-render height guesses, corrected by real measurement. A session row is
 *  now one 32px line; a project header is a 28px strip. */
export const SESSION_ROW_ESTIMATE_PX = 32;
export const SESSION_GROUP_HEADER_ESTIMATE_PX = 28;

/** One windowed row: a stable identity key plus its model. */
export interface SidebarVirtualRow {
  /**
   * Stable row key. Rows are matched by key (not index) so a filtered or
   * re-fetched list re-measures only what actually changed.
   */
  key: string;
}

/** A session row: one history entry. */
export interface SessionVirtualRow extends SidebarVirtualRow {
  item: SessionRecord;
}

/**
 * Flatten the session list into virtual rows.
 * @param list Sessions in display order.
 * @returns One row per session, keyed by session id.
 */
export const buildSessionRows = (list: SessionRecord[]): SessionVirtualRow[] =>
  list.map(item => ({ key: `s-${item.id}`, item }));

/** A collapsible project header in the windowed session list. */
export interface SessionGroupHeaderVirtualRow extends SidebarVirtualRow {
  kind: 'header';
  name: string;
  /** Stable key used for the persisted collapsed state. */
  groupKey: string;
  count: number;
  collapsed: boolean;
}

/** A single compact session line. */
export interface SessionItemVirtualRow extends SidebarVirtualRow {
  kind: 'session';
  item: SessionRecord;
}

export type SessionListVirtualRow = SessionGroupHeaderVirtualRow | SessionItemVirtualRow;

/**
 * Flatten project groups into windowed rows: one header plus its visible
 * sessions. Group headers participate in virtualization so a collapsed group
 * costs exactly one row, and stable keys keep measurements across re-fetches.
 *
 * A group with an EMPTY name is a headerless bucket (the timeline view's flat
 * list): it contributes its sessions and nothing else. The collapsed lookup
 * uses the same stable ``groupKey`` the header toggles, so the ungrouped bucket
 * (projectDir ``''``) collapses like every other group.
 *
 * @param groups Project buckets in display order.
 * @param isCollapsed Lookup for the group's collapsed state (by group key).
 * @returns A flat list of header and (when expanded) session rows.
 */
export const buildGroupedSessionRows = (
  groups: Array<SessionGroup<SessionRecord>>,
  isCollapsed: (groupKey: string) => boolean
): SessionListVirtualRow[] =>
  groups.flatMap(group => {
    const groupKey = group.projectDir || `name:${group.name}`;
    const sessionRows = group.sessions.map((item): SessionItemVirtualRow => ({
      kind: 'session',
      key: `s-${item.id}`,
      item
    }));
    if (!group.name) return sessionRows;
    const collapsed = isCollapsed(groupKey);
    const header: SessionGroupHeaderVirtualRow = {
      kind: 'header',
      key: `g-${groupKey}`,
      name: group.name,
      groupKey,
      count: group.sessions.length,
      collapsed
    };
    if (collapsed) return [header];
    return [header, ...sessionRows];
  });

/** Explicit return surface of useVirtualRows(). */
type UseVirtualRowsReturn<T> = {
  virtualizer: Ref<Virtualizer<HTMLElement, Element>, Virtualizer<HTMLElement, Element>>;
  virtualRows: ComputedRef<VirtualItem[]>;
  totalSize: ComputedRef<number>;
  rowAt: (index: number) => T | undefined;
  remeasure: () => void;
};

/**
 * Create a windowed controller over `rows` for the scroll container `scrollRef`.
 *
 * The caller owns the DOM: a spacers div of `totalSize` height holds absolutely
 * positioned rows translated by `start` (see `SessionSidebar.vue`), and binds
 * `:ref="el => virtualizer.measureElement(el)"` on every row so dynamic heights
 * feed back into the geometry.
 *
 * @param scrollRef Scroll container ref (resolved after mount; may be null while
 *   the owning tab is hidden).
 * @param rows Getter returning the current row models.
 * @param estimateSize Height guess per row index, corrected by measurement.
 * @returns The virtualizer, the current window, the spacer height, a row lookup,
 *   and the re-measure hook.
 */
export function useVirtualRows<T extends SidebarVirtualRow>(
  scrollRef: Ref<HTMLElement | null | undefined>,
  rows: () => T[],
  estimateSize: (index: number) => number
): UseVirtualRowsReturn<T> {
  const virtualizer = useVirtualizer({
    // Getters keep the options reactive: the adapter re-applies them whenever a
    // tracked value changes (count / keys / scroll element).
    get count() {
      return rows().length;
    },
    getScrollElement: () => scrollRef.value ?? null,
    estimateSize,
    getItemKey: (index: number) => rows()[index]?.key ?? String(index),
    overscan: OVERSCAN
  });

  /** Positioned rows currently in the window. */
  const virtualRows = computed(() => virtualizer.value.getVirtualItems());
  /** Total scrollable height of all rows. */
  const totalSize = computed(() => virtualizer.value.getTotalSize());

  /**
   * Row model by virtual index (the template holds indexes, this holds models).
   * @param index
   * @returns The row model at that index, or undefined past the end.
   */
  const rowAt = (index: number): T | undefined => rows()[index];

  /**
   * Re-measure after the container appears or its box changes (tab switch, a
   * KeepAlive re-attach). Without it the first window is computed against a
   * stale/zero viewport and the list can render empty until the first scroll.
   */
  const remeasure = () => {
    void nextTick(() => virtualizer.value.measure());
  };

  // Outside KeepAlive this never fires; inside it, the cached page is re-attached
  // with its DOM intact but the viewport size possibly changed.
  onActivated(remeasure);

  return { virtualizer, virtualRows, totalSize, rowAt, remeasure };
}
