/**
 * Meeting store — real-mode branch: probe, open, error, retry.
 *
 * The shipped default is the deterministic mock (the panel must render with no
 * backend). `useBackend()` is the ONLY path that turns it off, and the failure
 * contract matters as much as the success one:
 *  - a probe that fails keeps the demo library (and the demo badge honest);
 *  - opening a meeting clears the previous transcript FIRST, so a 404 can never
 *    leave another meeting's messages under the new id;
 *  - a failed open surfaces `error` (the page renders an error state + retry),
 *    and a retry clears it once the backend answers.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { createPinia, setActivePinia } from 'pinia';

vi.mock('@/composables/requestApi', () => ({ fetchApiPayload: vi.fn() }));

import { fetchApiPayload } from '@/composables/requestApi';
import { useMeetingStore, type MeetingMessage, type MeetingSummary } from '@/stores/meeting';

interface ApiCall {
  url: string;
  method: string;
  opts?: Record<string, unknown>;
}

type Handler = (call: ApiCall) => unknown;
type MockFetch = {
  mockReset: () => void;
  mockImplementation: (impl: (params: Record<string, unknown>) => Promise<unknown>) => void;
};

const calls: ApiCall[] = [];
const routes = new Map<string, Handler>();
const apiMock = fetchApiPayload as unknown as MockFetch;

/**
 * Answer one endpoint for this test file.
 * @param method HTTP method (case-insensitive).
 * @param url Endpoint path as the store calls it.
 * @param handler Payload factory for a matching call.
 */
function stub(method: string, url: string, handler: Handler): void {
  routes.set(`${method.toLowerCase()} ${url}`, handler);
}

const MEETING: MeetingSummary = {
  id: 'm1',
  topic: '架构评审',
  status: 'in_progress',
  participant_count: 2,
  flow_stage: 'discussion',
  iteration_count: 1,
  created_at: 1,
  updated_at: 2
};

function message(meetingId: string): MeetingMessage {
  return {
    id: 1,
    meeting_id: meetingId,
    sequence: 1,
    speaker_kind: 'agent',
    speaker_id: 'a',
    speaker_name: 'A',
    message_role: 'normal',
    content: 'old turn',
    is_partial: false,
    timestamp: 0
  };
}

beforeEach(() => {
  setActivePinia(createPinia());
  calls.length = 0;
  routes.clear();
  apiMock.mockReset();
  apiMock.mockImplementation(async params => {
    const call: ApiCall = {
      url: String(params.url ?? ''),
      method: String(params.method ?? 'get').toLowerCase(),
      opts: params.opts as Record<string, unknown> | undefined
    };
    calls.push(call);
    const handler = routes.get(`${call.method} ${call.url}`);
    if (!handler) throw new Error(`unstubbed ${call.method.toUpperCase()} ${call.url}`);
    return handler(call);
  });
});

describe('meeting store — real mode', () => {
  it('useBackend leaves mock mode only on a valid live payload', async () => {
    stub('get', '/meetings', () => ({ meetings: [MEETING] }));
    const store = useMeetingStore();
    expect(store.useMock).toBe(true);

    await expect(store.useBackend()).resolves.toBe(true);

    expect(store.useMock).toBe(false);
    expect(store.meetings.map(meeting => meeting.id)).toEqual(['m1']);
  });

  it('useBackend keeps the demo library when the probe fails', async () => {
    stub('get', '/meetings', () => {
      throw new Error('backend down');
    });
    const store = useMeetingStore();

    await expect(store.useBackend()).resolves.toBe(false);

    expect(store.useMock).toBe(true);
    expect(store.meetings).toEqual([]);
  });

  it('openMeeting clears the previous transcript before loading', async () => {
    stub('get', '/meetings/one', () => ({ meeting: MEETING }));
    stub('get', '/meetings/messages', () => ({ messages: [] }));
    const store = useMeetingStore();
    store.useMock = false;
    store.messages = [message('old-meeting')];

    await store.openMeeting('m1');

    expect(store.messages).toEqual([]);
    expect(store.currentMeeting?.id).toBe('m1');
    expect(store.error).toBeNull();
  });

  it('a failed open surfaces an error and leaves no stale meeting', async () => {
    stub('get', '/meetings/one', () => {
      throw new Error('404 not found');
    });
    stub('get', '/meetings/messages', () => ({ messages: [] }));
    const store = useMeetingStore();
    store.useMock = false;
    store.currentMeeting = { ...MEETING, id: 'old-meeting' };
    store.messages = [message('old-meeting')];

    await store.openMeeting('missing');

    expect(store.currentMeeting).toBeNull();
    expect(store.messages).toEqual([]);
    expect(store.error).toContain('404');
  });

  it('retrying after a failure recovers and clears the error', async () => {
    let failing = true;
    stub('get', '/meetings/one', () => {
      if (failing) throw new Error('backend down');
      return { meeting: MEETING };
    });
    stub('get', '/meetings/messages', () => ({ messages: [message('m1')] }));
    const store = useMeetingStore();
    store.useMock = false;

    await store.openMeeting('m1');
    expect(store.error).toBeTruthy();

    failing = false;
    await store.openMeeting('m1');

    expect(store.error).toBeNull();
    expect(store.currentMeeting?.id).toBe('m1');
    expect(store.messages).toHaveLength(1);
  });
});
