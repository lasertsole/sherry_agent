/**
 * Recovery: session-existence checks fall back to the server list when the
 * local Dexie placeholder read fails.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';

const db = vi.hoisted(() => ({
  readCachedSessionMetaList: vi.fn(),
  readCachedSubagentRuns: vi.fn(async () => []),
  cacheSubagentRuns: vi.fn(async () => undefined)
}));
const messages = vi.hoisted(() => ({
  getSessionList: vi.fn(async () => [{ id: 'server-1', title: 't' }])
}));

vi.mock('@/composables/db', () => db);
vi.mock('@/composables/messages', () => messages);

import { getExistingSessionIds } from '../subagent-repository';
import { cover } from './helpers/recovery-coverage';

beforeEach(() => {
  db.readCachedSessionMetaList.mockReset();
});

describe('recovery: session id collection', () => {
  it('keeps the server ids when the Dexie placeholder read rejects', async () => {
    db.readCachedSessionMetaList.mockRejectedValue(new Error('IndexedDB blocked'));

    await expect(getExistingSessionIds()).resolves.toEqual(new Set(['server-1']));
    cover('frontend.db.session_meta_read_fail_open', {
      layer: 'frontend',
      fault: 'Dexie readCachedSessionMetaList() rejects',
      expected: 'fall back to the authoritative server session ids'
    });
  });
});
