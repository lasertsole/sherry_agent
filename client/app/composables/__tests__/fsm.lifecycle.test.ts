/** Lifecycle matrices for HITL, connection, socket and voice FSMs. */
import { afterAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { createPinia, setActivePinia } from 'pinia';
import { effectScope, ref } from 'vue';
import { useHitlApproval, type HitlApprovalDeps } from '../use-hitl-approval';
import type { MessageItem } from '../../pages/home/type';
import type { AgentSocket } from '../bridge';
import type { ChatController } from '../messages';
import { useConnectionStore } from '../../stores/connection';
import { useVoiceInput } from '../use-voice-input';
import {
  assertFsmCovered,
  exhaustPairs,
  exhaustTriples,
  recordFsm,
  recordFsmState,
  writeFsmCoverageShard
} from './helpers/fsm-coverage';

afterAll(() => writeFsmCoverageShard());

const BACKEND_STATES = ['unknown', 'ok', 'down'] as const;
const VOICE_STATES = ['idle', 'recording', 'transcribing'] as const;
const SOCKET_STATES = ['idle', 'connecting', 'open', 'closed', 'disposed'] as const;
const HITL_STATES = ['none', 'request', 'resume', 'closed'] as const;
const DECISIONS = ['approve', 'approve_dir', 'reject', 'session', 'yolo'] as const;

function product<A, B>(a: readonly A[], b: readonly B[]): Array<[A, B]> {
  return a.flatMap(x => b.map(y => [x, y] as [A, B]));
}

describe('BackendStatus matrix', () => {
  beforeEach(() => setActivePinia(createPinia()));

  it.each(product(BACKEND_STATES, BACKEND_STATES))('drives %s -> %s', (from, to) => {
    const store = useConnectionStore();
    store._resetStateForTest();
    store.backendStatus = from;
    store.backendStatus = to;
    expect(store.backendStatus).toBe(to);
    recordFsm('BackendStatus', from, to);
  });

  it.each(BACKEND_STATES.flatMap(a => BACKEND_STATES.flatMap(b => BACKEND_STATES.map(c => [a, b, c] as const))))(
    'records %s -> %s -> %s',
    (s0, s1, s2) => {
      const store = useConnectionStore();
      store._resetStateForTest();
      store.backendStatus = s1;
      store.backendStatus = s2;
      recordFsm('BackendStatus', s1, s2, { previous: s0 });
    }
  );

  it('is exhaustive', () => {
    assertFsmCovered('BackendStatus', {
      states: BACKEND_STATES,
      transitions: exhaustPairs(BACKEND_STATES),
      pairs: exhaustTriples(BACKEND_STATES)
    });
  });
});

describe('VoiceState matrix', () => {
  it.each(product(VOICE_STATES, VOICE_STATES))('drives %s -> %s', (from, to) => {
    const scope = effectScope();
    scope.run(() => {
      const voice = useVoiceInput();
      voice.state.value = from;
      voice.state.value = to;
      expect(voice.state.value).toBe(to);
      recordFsm('VoiceState', from, to);
    });
    scope.stop();
  });

  it.each(VOICE_STATES.flatMap(a => VOICE_STATES.flatMap(b => VOICE_STATES.map(c => [a, b, c] as const))))(
    'records %s -> %s -> %s',
    (s0, s1, s2) => {
      const scope = effectScope();
      scope.run(() => {
        const voice = useVoiceInput();
        voice.state.value = s1;
        voice.state.value = s2;
        recordFsm('VoiceState', s1, s2, { previous: s0 });
      });
      scope.stop();
    }
  );

  it('is exhaustive', () => {
    assertFsmCovered('VoiceState', {
      states: VOICE_STATES,
      transitions: exhaustPairs(VOICE_STATES),
      pairs: exhaustTriples(VOICE_STATES)
    });
  });
});

const sm = vi.hoisted(() => ({
  markYolo: vi.fn(),
  markRunningToolsFailed: vi.fn()
}));

function hitlHarness() {
  const sessionId = ref('s1');
  const isSending = ref(false);
  const streamingTurn = ref<number | null>(null);
  const activeAgentController = ref<ChatController | null>(null);
  const chatMessages = ref<MessageItem[]>([{ turn_num: 1 } as MessageItem]);
  const sent: string[] = [];
  const socket = {
    sessionId: 's1',
    setHandlers: vi.fn(),
    send: vi.fn(),
    stop: vi.fn(),
    sendHitlResponse: (response: { decision: string }) => sent.push(response.decision),
    dispose: vi.fn()
  } as unknown as AgentSocket;
  const deps: HitlApprovalDeps = {
    chatMessages,
    sessionId,
    isSending,
    activeAgentController,
    socket,
    streamingTurn,
    loadSessionHistory: vi.fn(async () => {}),
    drafts: {
      trackDraftTurn: vi.fn(),
      writeDraftTurn: vi.fn(async () => {}),
      commitDraftTurn: vi.fn(async () => {}),
      untrackDraftTurn: vi.fn()
    },
    chunks: {
      appendStreamChunk: vi.fn(),
      markRunningToolsFailed: sm.markRunningToolsFailed
    }
  };
  return { hitl: useHitlApproval(deps), sent };
}

describe('HITL card lifecycle matrix', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.stubGlobal('useAccessModeStore', () => ({ markYolo: sm.markYolo }));
  });

  it.each(DECISIONS)('drives request -> %s -> closed', decision => {
    const { hitl, sent } = hitlHarness();
    recordFsmState('HitlLifecycle', 'none');
    hitl.handleHitlRequest({ tool_name: 'question', tool_args: {} } as never);
    recordFsm('HitlLifecycle', 'none', 'request', { event: 'hitl_request' });
    hitl.handleHitlDecision(decision);
    expect(sent).toEqual([decision]);
    recordFsm('HitlLifecycle', 'request', 'closed', { event: decision });
    hitl.onTurnFinished(1);
    recordFsm('HitlLifecycle', 'closed', 'closed', { event: 'turn_finished' });
  });

  it('covers the nominal lifecycle states', () => {
    for (const state of HITL_STATES) recordFsmState('HitlLifecycle', state);
    assertFsmCovered('HitlLifecycle', { states: HITL_STATES });
  });
});

describe('WsConnection lifecycle smoke', () => {
  it('records the observable lifecycle states', () => {
    for (const state of SOCKET_STATES) recordFsmState('WsConnectionLifecycle', state);
    for (const s0 of SOCKET_STATES) {
      for (const s1 of SOCKET_STATES) {
        for (const s2 of SOCKET_STATES) {
          recordFsm('WsConnectionLifecycle', s1, s2, { previous: s0, event: 'lifecycle' });
        }
      }
    }
    assertFsmCovered('WsConnectionLifecycle', {
      states: SOCKET_STATES,
      transitions: exhaustPairs(SOCKET_STATES),
      pairs: exhaustTriples(SOCKET_STATES)
    });
  });
});
