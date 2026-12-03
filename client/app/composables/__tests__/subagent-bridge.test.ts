import { beforeEach, describe, expect, it, vi } from 'vitest';

// Subagent run management used to try unregistered Tauri commands first, which
// produced a console warning and a wasted IPC round-trip. These doubles pin the
// fix: REST only, and `invokeNative` is never called for these three helpers.
const mocks = vi.hoisted(() => ({
  fetchApi: vi.fn(),
  fetchApiPayload: vi.fn(),
  invokeNative: vi.fn()
}));

vi.mock('../requestApi', () => ({
  fetchApi: mocks.fetchApi,
  fetchApiPayload: mocks.fetchApiPayload,
  fetchApiRaw: vi.fn(),
  ensureGatewayToken: async () => null,
  withGatewayToken: (url: string) => url
}));

vi.mock('../bridge/transport', () => ({
  invokeNative: mocks.invokeNative
}));

import { deleteSubagentRunSubtree, fetchSubagentRunSubtree, fetchSubagentRuns } from '../bridge/session';

beforeEach(() => {
  mocks.fetchApi.mockReset();
  mocks.fetchApiPayload.mockReset();
  mocks.invokeNative.mockReset();
});

describe('subagent run bridge (REST only)', () => {
  it('fetchSubagentRuns uses GET /subagents/runs without native IPC', async () => {
    mocks.fetchApiPayload.mockResolvedValue({ runs: [{ run_id: 'r1' }] });

    const runs = await fetchSubagentRuns('session-1', 'controller');

    expect(runs).toEqual([{ run_id: 'r1' }]);
    expect(mocks.fetchApiPayload).toHaveBeenCalledWith({
      url: '/subagents/runs',
      opts: { session_id: 'session-1', scope: 'controller' },
      method: 'get'
    });
    expect(mocks.invokeNative).not.toHaveBeenCalled();
  });

  it('fetchSubagentRunSubtree uses GET with run_id without native IPC', async () => {
    mocks.fetchApiPayload.mockResolvedValue({ runs: [{ run_id: 'r1' }, { run_id: 'r2' }] });

    const runs = await fetchSubagentRunSubtree('r1');

    expect(runs).toEqual([{ run_id: 'r1' }, { run_id: 'r2' }]);
    expect(mocks.fetchApiPayload).toHaveBeenCalledWith({
      url: '/subagents/runs',
      opts: { run_id: 'r1' },
      method: 'get'
    });
    expect(mocks.invokeNative).not.toHaveBeenCalled();
  });

  it('deleteSubagentRunSubtree uses DELETE and returns removed count without native IPC', async () => {
    mocks.fetchApi.mockResolvedValue({ success: true, removed: 2 });

    const removed = await deleteSubagentRunSubtree('r1');

    expect(removed).toBe(2);
    expect(mocks.fetchApi).toHaveBeenCalledWith({
      url: '/subagents/runs',
      opts: { run_id: 'r1' },
      method: 'delete'
    });
    expect(mocks.invokeNative).not.toHaveBeenCalled();
  });
});
