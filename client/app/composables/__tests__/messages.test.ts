import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest';
import type { CachedMessage } from '../db';

// `fetchApi` is used inside messages.ts as a Nuxt auto-import: the binding
// resolves through the `../requestApi` module (unimport injection, see
// vitest.config.ts), so mock that module — a globalThis stub would never be
// read by an import binding.
//
// The Dexie `db` module (`../db`) is mocked so tests never touch a real
// IndexedDB instance.
const dbMock = vi.hoisted(() => ({
  cacheMessages: vi.fn(async () => {}),
  readCachedMessages: vi.fn(async (): Promise<CachedMessage[]> => []),
  cachedMaxTurnNum: vi.fn(async () => 0),
  clearCachedSession: vi.fn(async () => {})
}));

vi.mock('../db', () => dbMock);

const fetchApiMock = vi.hoisted(() => vi.fn());

vi.mock('../requestApi', () => ({
  fetchApi: fetchApiMock,
  // Gateway-token helpers (the agent socket appends ?token= to its URL). The
  // doubles keep tests deterministic: no token, URLs unchanged.
  ensureGatewayToken: async () => null,
  withGatewayToken: (url: string) => url
}));

import {
  get_history_by_turn_page,
  get_history_page_with_active_turn,
  clearSession,
  getPendingInterrupt,
  getSessionList,
  postAgentStream
} from '../messages';
import { closeAllAgentSockets } from '../bridge/agent-socket';

function stubFetchApi(data: unknown) {
  fetchApiMock.mockReset();
  fetchApiMock.mockResolvedValue(data);
  return fetchApiMock;
}

const mockDb = dbMock;

beforeEach(() => {
  // Reset in-memory cache state to empty on each test.
  mockDb.readCachedMessages.mockResolvedValue([]);
  mockDb.cachedMaxTurnNum.mockResolvedValue(0);
  mockDb.cacheMessages.mockClear();
  mockDb.clearCachedSession.mockClear();
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('getSessionList', () => {
  it('maps created_time to createTime and keeps last_time separate', async () => {
    stubFetchApi([
      {
        session_id: 's1',
        created_time: '20260101090000',
        last_time: '20260105120500',
        title: '长期会话'
      }
    ]);
    const rows = await getSessionList();
    expect(rows).toHaveLength(1);
    expect(rows[0].createTime).toBe('20260101090000');
    expect(rows[0].lastTime).toBe('20260105120500');
  });

  it('maps the projectDir binding used for sidebar grouping', async () => {
    stubFetchApi([
      {
        session_id: 's1',
        created_time: '20260101090000',
        last_time: '20260105120500',
        title: '长期会话',
        projectDir: '/work/sherry_agent'
      }
    ]);
    const rows = await getSessionList();
    expect(rows[0].projectDir).toBe('/work/sherry_agent');
  });

  it('falls back to last_time when an older backend omits created_time', async () => {
    stubFetchApi([{ session_id: 's1', last_time: '20260105120500', title: '旧后端' }]);
    const rows = await getSessionList();
    expect(rows[0].createTime).toBe('20260105120500');
    expect(rows[0].lastTime).toBe('20260105120500');
  });
});

describe('get_history_by_turn_page', () => {
  const rows: [CachedMessage, CachedMessage] = [
    {
      id: 1,
      turn_num: 1,
      session_id: 's1',
      role: 'human',
      content: 'hi',
      timestamp: null,
      tool_call_id: null,
      tool_calls: null,
      tool_status: null,
      tool_name: null,
      finish_reason: null,
      reasoning: null,
      reasoning_content: null,
      images: null,
      audios: null,
      videos: null,
      model_name: null,
      input_tokens: null,
      output_tokens: null
    },
    {
      id: 2,
      turn_num: 2,
      session_id: 's1',
      role: 'ai',
      content: 'hello',
      timestamp: null,
      tool_call_id: null,
      tool_calls: null,
      tool_status: null,
      tool_name: null,
      finish_reason: null,
      reasoning: null,
      reasoning_content: null,
      images: null,
      audios: null,
      videos: null,
      model_name: null,
      input_tokens: null,
      output_tokens: null
    }
  ];

  it('returns cached + fetched merged data (deduped by id)', async () => {
    // Cache already contains turn 1 & 2.
    mockDb.readCachedMessages.mockResolvedValue([rows[0], rows[1]]);
    mockDb.cachedMaxTurnNum.mockResolvedValue(2);
    // Server responds with the missing turn (turn 3).
    const fetched = [{ ...rows[1], id: 3, turn_num: 3, role: 'ai', content: 'world' }];
    const mock = stubFetchApi({ code: 200, data: fetched });

    const result = await get_history_by_turn_page('s1', 0, 10, 1);

    expect(result).toEqual([rows[0], rows[1], fetched[0]]);
    // min_turn_num derives from the cached max turn_num (2), not the caller's 0.
    expect(mock).toHaveBeenCalledWith({
      url: '/get_history_by_turn_page',
      opts: {
        session_id: 's1',
        min_turn_num: 2,
        turn_page_size: 10,
        turn_page_num: 1
      },
      method: 'get'
    });
    expect(mockDb.cacheMessages).toHaveBeenCalledWith(fetched);
  });

  it('include_active_turn returns the running-turn snapshot with the rows', async () => {
    mockDb.cachedMaxTurnNum.mockResolvedValue(0);
    const fetched = [{ ...rows[0], id: 20, turn_num: 1 }];
    const mock = stubFetchApi({
      messages: fetched,
      active_turn: {
        text: 'partial',
        has_reasoning: true,
        seq: 4,
        turn_id: 'turn-1',
        turn_num: 2
      }
    });

    const result = await get_history_page_with_active_turn('s1', 0, 10, 1);

    expect(result.messages).toEqual(fetched);
    expect(result.activeTurn).toEqual({
      text: 'partial',
      has_reasoning: true,
      seq: 4,
      turn_id: 'turn-1',
      turn_num: 2
    });
    expect(mock).toHaveBeenCalledWith({
      url: '/get_history_by_turn_page',
      opts: {
        session_id: 's1',
        min_turn_num: 1,
        turn_page_size: 10,
        turn_page_num: 1,
        include_active_turn: 1
      },
      method: 'get'
    });
  });

  it('uses caller provided min_turn_num when cache is empty', async () => {
    const data = [{ ...rows[0], id: 10, turn_num: 5 }];
    const mock = stubFetchApi({ code: 200, data });

    await get_history_by_turn_page('s1', 5, 20, 2);
    expect(mock).toHaveBeenCalledWith({
      url: '/get_history_by_turn_page',
      opts: {
        session_id: 's1',
        min_turn_num: 5,
        turn_page_size: 20,
        turn_page_num: 2
      },
      method: 'get'
    });
  });

  it('clamps turn_page_size to the 1-200 server cap', async () => {
    const data = [{ ...rows[0], id: 11, turn_num: 6 }];
    const mock = stubFetchApi({ code: 200, data });

    await get_history_by_turn_page('s1', 1, 500, 1);
    expect(mock).toHaveBeenCalledWith({
      url: '/get_history_by_turn_page',
      opts: {
        session_id: 's1',
        min_turn_num: 1,
        turn_page_size: 200,
        turn_page_num: 1
      },
      method: 'get'
    });

    await get_history_by_turn_page('s1', 1, 0, 1);
    expect(mock).toHaveBeenLastCalledWith({
      url: '/get_history_by_turn_page',
      opts: {
        session_id: 's1',
        min_turn_num: 1,
        turn_page_size: 1,
        turn_page_num: 1
      },
      method: 'get'
    });
  });

  it('returns [] when data is falsy and cache empty', async () => {
    stubFetchApi({ code: 200, data: null });
    await expect(get_history_by_turn_page('s1', 0, 10, 1)).resolves.toEqual([]);
  });

  it('clamps caller-passed min_turn_num=0 to 1 when cache is empty (server requires >= 1)', async () => {
    // Cache empty => cachedMaxTurnNum = 0, caller passes 0 => must be clamped to 1,
    // otherwise the server-side Pydantic validation rejects it (>= 1).
    const data = [{ ...rows[0], id: 10, turn_num: 1 }];
    const mock = stubFetchApi({ code: 200, data });

    await get_history_by_turn_page('s1', 0, 10, 1);

    expect(mock).toHaveBeenCalledWith({
      url: '/get_history_by_turn_page',
      opts: {
        session_id: 's1',
        min_turn_num: 1,
        turn_page_size: 10,
        turn_page_num: 1
      },
      method: 'get'
    });
  });

  it('falls back to cache when fetchApi rejects', async () => {
    mockDb.readCachedMessages.mockResolvedValue([rows[0]]);
    stubFetchApi(Promise.reject(new Error('boom')));
    await expect(get_history_by_turn_page('s1', 0, 10, 1)).resolves.toEqual([rows[0]]);
    expect(mockDb.cacheMessages).not.toHaveBeenCalled();
  });
});

describe('getPendingInterrupt', () => {
  const interrupt = {
    tool_name: 'terminal',
    tool_args: { command: 'ls' },
    description: 'needs approval',
    allowed_decisions: ['approve', 'reject']
  };

  it('returns the bare interrupt payload', async () => {
    stubFetchApi(interrupt);
    await expect(getPendingInterrupt('s1')).resolves.toEqual(interrupt);
  });

  it('unwraps the legacy { data } envelope', async () => {
    stubFetchApi({ code: 200, data: interrupt });
    await expect(getPendingInterrupt('s1')).resolves.toEqual(interrupt);
  });

  it('returns null when the request failed', async () => {
    fetchApiMock.mockReset();
    fetchApiMock.mockResolvedValue(null);
    await expect(getPendingInterrupt('s1')).resolves.toBeNull();
  });

  it.each([
    ['the literal "None"', 'None'],
    ['an array', [interrupt]],
    ['the { None: true } marker', { None: true }],
    ['a number', 42],
    ['a boolean', true]
  ])('treats %s payload as no pending interrupt', async (_label, payload) => {
    stubFetchApi(payload);
    await expect(getPendingInterrupt('s1')).resolves.toBeNull();
  });
});

describe('clearSession', () => {
  it('returns true and purges cache on success', async () => {
    const mock = stubFetchApi({ code: 200 });
    await expect(clearSession('abc')).resolves.toBe(true);
    expect(mock).toHaveBeenCalledWith({
      url: '/sessions',
      opts: { session_id: 'abc' },
      method: 'delete'
    });
    expect(mockDb.clearCachedSession).toHaveBeenCalledWith('abc');
  });

  it('returns false on failure and does not purge cache', async () => {
    stubFetchApi(Promise.reject(new Error('down')));
    await expect(clearSession('abc')).resolves.toBe(false);
    expect(mockDb.clearCachedSession).not.toHaveBeenCalled();
  });
});

describe('postAgentStream', () => {
  let sockets: FakeWebSocket[];

  /** Minimal WebSocket double used to observe the bridge's browser-mode socket. */
  class FakeWebSocket {
    static readonly CONNECTING = 0;
    static readonly OPEN = 1;
    static readonly CLOSING = 2;
    static readonly CLOSED = 3;
    onopen: ((ev: any) => void) | null = null;
    onmessage: ((ev: any) => void) | null = null;
    onerror: ((ev: any) => void) | null = null;
    onclose: ((ev: any) => void) | null = null;
    sent: string[] = [];
    url: string;
    closed = false;
    readyState = FakeWebSocket.CONNECTING;
    constructor(url: string) {
      this.url = url;
      sockets.push(this);
    }
    send(data: string) {
      this.sent.push(data);
    }
    close() {
      this.closed = true;
      this.readyState = FakeWebSocket.CLOSED;
    }
    // Simulate the backend opening the connection; mirrors the real
    // WebSocket readyState transition to OPEN.
    open() {
      this.readyState = FakeWebSocket.OPEN;
      this.onopen?.({});
    }
  }

  beforeEach(() => {
    // The persistent per-session socket is a module singleton: reset it so each
    // test opens a fresh connection.
    closeAllAgentSockets();
    sockets = [];
    vi.stubGlobal('WebSocket', FakeWebSocket);
  });

  it('opens the WS bridge, sends the request, and calls onData with each chunk', async () => {
    const onData = vi.fn();
    const onDone = vi.fn();

    const promise = new Promise<void>((resolve, reject) => {
      postAgentStream(
        's1',
        { text: 'hi' },
        onData,
        () => {
          onDone();
          resolve();
        },
        reject
      );
    });

    const ws = sockets[0]!;
    expect(ws.url).toBe('ws://localhost:8080/sessions/agent/ws');
    ws.open();
    // Tauri mode guarded out; browser uses streamChatMessage -> sendChatMessageWs.
    expect(ws.sent).toHaveLength(1);
    const payload = JSON.parse(ws.sent[0]!);
    expect(payload).toMatchObject({
      session_id: 's1',
      origin: 'user',
      multi_modal_message: {
        text: 'hi',
        image_base64_list: [],
        image_path_list: [],
        audio_bytes_list: [],
        audio_path_list: [],
        video_bytes_list: [],
        video_path_list: []
      }
    });
    expect(typeof payload.msg_id).toBe('string');

    ws.onmessage?.({ data: JSON.stringify({ event: 'chunk', session_id: 's1', content: 'hel', type: 'text' }) });
    ws.onmessage?.({ data: JSON.stringify({ event: 'chunk', session_id: 's1', content: 'lo', type: 'text' }) });
    expect(onData).toHaveBeenCalledTimes(2);
    expect(onData).toHaveBeenNthCalledWith(1, 'hel', 'text', 's1', {
      tool_id: undefined,
      tool_name: undefined,
      args: undefined,
      error: undefined
    });
    expect(onData).toHaveBeenNthCalledWith(2, 'lo', 'text', 's1', {
      tool_id: undefined,
      tool_name: undefined,
      args: undefined,
      error: undefined
    });

    ws.onmessage?.({ data: JSON.stringify({ event: 'done', session_id: 's1', content: '' }) });
    await promise;
    expect(onDone).toHaveBeenCalledTimes(1);
  });

  it('sends the request body with the given session id/text', async () => {
    const done = new Promise<void>((resolve, reject) => {
      postAgentStream(
        's7',
        { text: 'ping' },
        () => {},
        () => resolve(),
        reject
      );
    });
    const ws = sockets[0]!;
    ws.open();
    ws.onmessage?.({ data: JSON.stringify({ event: 'done', session_id: 's7', content: '' }) });
    await done;

    expect(ws.sent).toHaveLength(1);
    const payload = JSON.parse(ws.sent[0]!);
    expect(payload).toMatchObject({
      session_id: 's7',
      origin: 'user',
      multi_modal_message: {
        text: 'ping',
        image_base64_list: [],
        image_path_list: [],
        audio_bytes_list: [],
        audio_path_list: [],
        video_bytes_list: [],
        video_path_list: []
      }
    });
    expect(typeof payload.msg_id).toBe('string');
  });

  it('calls onError on an error frame', async () => {
    const onError = vi.fn();
    const promise = new Promise<void>(resolve => {
      postAgentStream(
        's1',
        { text: 'x' },
        () => {},
        () => {},
        onError
      );
      setTimeout(resolve, 20);
    });
    const ws = sockets[0]!;
    ws.open();
    ws.onmessage?.({ data: JSON.stringify({ event: 'error', session_id: 's1', content: 'boom' }) });
    await promise;
    expect(onError).toHaveBeenCalled();
  });

  it('calls onError on socket error (重连预算耗尽后)', async () => {
    // New contract: a pre-chunk stream break -> bridge enters exponential-backoff reconnect (1s/2s/4s);
    // only when the budget is exhausted does it end with StreamInterruptedError and dispatch onError
    // (the old version called back immediately).
    vi.useFakeTimers();
    try {
      const onError = vi.fn();
      postAgentStream(
        's1',
        { text: 'x' },
        () => {},
        () => {},
        onError
      );
      const ws = sockets[0]!;
      ws.open();
      ws.onerror?.({});
      for (let i = 0; i < 3; i++) {
        await vi.advanceTimersByTimeAsync(1000 * 2 ** i);
        // Each reconnect's new socket keeps failing, driving the reconnect budget to exhaustion
        const retry = sockets[sockets.length - 1]!;
        retry.onerror?.({});
      }
      // flush microtasks: release -> promise.catch -> onError dispatch
      await vi.advanceTimersByTimeAsync(0);
      expect(onError).toHaveBeenCalledTimes(1);
      // [sid].vue consumes this semantics: StreamInterruptedError -> interruption hint + delayed reconciliation
      const firstError = onError.mock.calls[0]![0];
      expect(firstError).toMatchObject({ name: 'StreamInterruptedError' });
    } finally {
      vi.useRealTimers();
    }
  });

  it('does not call onError when the request is aborted', async () => {
    const onError = vi.fn();
    const controller = postAgentStream(
      's1',
      { text: 'x' },
      () => {},
      () => {},
      onError
    );
    const ws = sockets[0]!;
    ws.open();

    controller.abort();

    await new Promise(r => setTimeout(r, 30));
    expect(onError).not.toHaveBeenCalled();
    // Stop frame is sent over the same socket before teardown.
    expect(ws.sent.some(s => JSON.parse(s).type === 'stop')).toBe(true);
  });
});

// ── recovery matrix: history cache fail-open ────────────────────────────────
import { cover as coverRecovery } from './helpers/recovery-coverage';

describe('recovery: history cache is best-effort', () => {
  const row = {
    id: 1,
    turn_num: 1,
    session_id: 's1',
    role: 'human',
    content: 'hi',
    timestamp: null,
    tool_call_id: null,
    tool_calls: null,
    tool_status: null,
    tool_name: null,
    finish_reason: null,
    reasoning: null,
    reasoning_content: null,
    images: null,
    audios: null,
    videos: null
  } as unknown as CachedMessage;

  it('falls back to the server when the cache read rejects', async () => {
    stubFetchApi([row]);
    mockDb.readCachedMessages.mockRejectedValueOnce(new Error('blocked'));
    mockDb.cachedMaxTurnNum.mockRejectedValueOnce(new Error('blocked'));

    const page = await get_history_by_turn_page('s1');

    expect(page).toEqual([row]);
    coverRecovery('frontend.db.history_cache_read_fail_open', {
      layer: 'frontend',
      fault: 'Dexie cache read rejects (blocked/quota/corrupt)',
      expected: 'history still resolves from the server'
    });
  });

  it('keeps freshly fetched rows when the cache write rejects', async () => {
    stubFetchApi([row]);
    mockDb.cacheMessages.mockRejectedValueOnce(new Error('quota exceeded'));

    const page = await get_history_by_turn_page('s1');

    expect(page).toEqual([row]);
    coverRecovery('frontend.db.history_cache_write_fail_open', {
      layer: 'frontend',
      fault: 'Dexie cache write rejects after a successful fetch',
      expected: 'return the fetched rows instead of only the empty cache'
    });
  });
});
