/**
 * Recovery: draft hydration is best-effort. A blocked / corrupt Dexie draft
 * read must not prevent committed server history from rendering.
 */
import { describe, it, expect, vi, afterEach } from 'vitest';
import { ref } from 'vue';

vi.mock('@/composables/db', async importOriginal => {
  const actual = await importOriginal<typeof import('../db')>();
  return {
    ...actual,
    readDraftTurns: vi.fn(async () => {
      throw new Error('IndexedDB blocked');
    })
  };
});

vi.mock('@/composables/messages', () => ({
  get_history_by_turn_page: vi.fn(async () => [
    {
      id: 1,
      session_id: 's1',
      turn_num: 1,
      role: 'human',
      content: 'persisted question'
    }
  ]),
  get_history_page_with_active_turn: vi.fn()
}));

import { useSessionLifecycle } from '../use-session-lifecycle';
import { cover } from './helpers/recovery-coverage';

afterEach(() => {
  vi.clearAllMocks();
});

describe('recovery: session history draft hydration', () => {
  it('renders committed history when the Dexie draft read rejects', async () => {
    const chatMessages = ref<any[]>([]);
    const { loadSessionHistory } = useSessionLifecycle(chatMessages);

    await expect(loadSessionHistory('s1')).resolves.toBeNull();

    expect(chatMessages.value.map(m => m.content)).toEqual(['persisted question']);
    cover('frontend.db.draft_read_fail_open', {
      layer: 'frontend',
      fault: 'Dexie readDraftTurns() rejects (blocked/corrupt IndexedDB)',
      expected: 'committed server history still renders'
    });
  });
});
