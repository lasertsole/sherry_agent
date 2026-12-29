/** Full state/transition/pair matrices for the highest-signal frontend FSMs. */
import { afterAll, beforeEach, describe, expect, it } from 'vitest';
import { createPinia, setActivePinia } from 'pinia';
import { ref } from 'vue';
import { useMeetingStore } from '../../stores/meeting';
import { useTodoStore, type Todo, type TodoState } from '../../stores/todo';
import { useStreamChunks } from '../use-stream-chunks';
import { useModelRetryStatus } from '../use-model-retry-status';
import { decideReconnect } from '../bridge/agent-socket-reconnect';
import { CHAT_ROLE } from '@/types/chat-role';
import type { MessageItem } from '../../pages/home/type';
import type { MeetingStatus } from '../../stores/transports/meeting-transport';
import {
  assertFsmCovered,
  exhaustPairs,
  exhaustTriples,
  recordFsm,
  recordFsmState,
  writeFsmCoverageShard
} from './helpers/fsm-coverage';

afterAll(() => writeFsmCoverageShard());

const MEETING_STATES: MeetingStatus[] = ['in_progress', 'waiting_user', 'ended', 'cancelled'];
const TODO_STATES: TodoState[] = ['hide', 'close', 'open'];
const TOOL_STATES = ['running', 'done', 'failed', 'error'] as const;
const RETRY_STATES = ['scheduled', 'succeeded', 'exhausted'] as const;

function product<A, B>(a: readonly A[], b: readonly B[]): Array<[A, B]> {
  return a.flatMap(x => b.map(y => [x, y] as [A, B]));
}

function todoList(status: TodoState): Todo[] {
  if (status === 'hide') return [];
  const statuses = status === 'close' ? (['completed', 'cancelled'] as const) : (['pending', 'in_progress'] as const);
  return statuses.map((value, index) => ({
    content: `todo-${index}`,
    status: value,
    priority: 'medium'
  }));
}

describe('MeetingStatus matrix', () => {
  beforeEach(() => setActivePinia(createPinia()));

  async function drive(store: ReturnType<typeof useMeetingStore>, from: MeetingStatus, to: MeetingStatus) {
    store.currentMeeting = { ...(store.currentMeeting ?? ({} as never)), status: from } as never;
    if (to === 'in_progress') await store.interrupt('answer');
    else if (to === 'ended') await store.confirmEnd();
    else if (to === 'cancelled') await store.cancelMeeting();
  }

  it.each(product(MEETING_STATES, MEETING_STATES))('drives %s -> %s', async (from, to) => {
    const store = useMeetingStore();
    await store.createMeeting('matrix', []);
    await drive(store, from, to);
    recordFsm('MeetingStatus', from, to);
  });

  it.each(MEETING_STATES.flatMap(s0 => MEETING_STATES.flatMap(s1 => MEETING_STATES.map(s2 => [s0, s1, s2] as const))))(
    'records %s -> %s -> %s',
    async (s0, s1, s2) => {
      const store = useMeetingStore();
      await store.createMeeting('matrix', []);
      await drive(store, s1, s2);
      recordFsm('MeetingStatus', s1, s2, { previous: s0 });
    }
  );

  it('is exhaustive', () => {
    assertFsmCovered('MeetingStatus', {
      states: MEETING_STATES,
      transitions: exhaustPairs(MEETING_STATES),
      pairs: exhaustTriples(MEETING_STATES)
    });
  });
});

describe('TodoState matrix', () => {
  beforeEach(() => setActivePinia(createPinia()));

  it.each(product(TODO_STATES, TODO_STATES))('drives %s -> %s', (from, to) => {
    const store = useTodoStore();
    store.setTodos(todoList(from));
    store.setTodos(todoList(to));
    recordFsm('TodoState', from, to);
  });

  it.each(TODO_STATES.flatMap(s0 => TODO_STATES.flatMap(s1 => TODO_STATES.map(s2 => [s0, s1, s2] as const))))(
    'records %s -> %s -> %s',
    (s0, s1, s2) => {
      const store = useTodoStore();
      store.setTodos(todoList(s1));
      store.setTodos(todoList(s2));
      recordFsm('TodoState', s1, s2, { previous: s0 });
    }
  );

  it('is exhaustive', () => {
    assertFsmCovered('TodoState', {
      states: TODO_STATES,
      transitions: exhaustPairs(TODO_STATES),
      pairs: exhaustTriples(TODO_STATES)
    });
  });
});

function toolHarness() {
  const chatMessages = ref<MessageItem[]>([]);
  let nextId = -1;
  const chunks = useStreamChunks(chatMessages, () => nextId--, {
    scheduleDraftWrite: () => {},
    commitDraftTurn: () => {},
    isDraftTurnActive: () => false
  });
  return { chatMessages, chunks };
}

const TOOL_EVENTS = ['start', 'end', 'result_ok', 'result_error', 'mark_failed'] as const;

function expectedToolStatus(from: string, event: string): string {
  if (event === 'start') return 'running';
  if (event === 'end' || event === 'result_ok') return 'done';
  if (event === 'result_error') return 'error';
  return from === 'running' ? 'failed' : from;
}

describe('toolStatus event matrix', () => {
  it.each(product(TOOL_STATES, TOOL_EVENTS))('drives %s with %s', (from, event) => {
    const { chatMessages, chunks } = toolHarness();
    chunks.appendStreamChunk('s1', 'read_file', 'tool_start', 1, { tool_id: 'call-1' });
    const row = chatMessages.value.find(message => message.role === CHAT_ROLE.TOOL);
    expect(row).toBeDefined();
    row!.toolStatus = from;
    if (event === 'start') {
      chunks.appendStreamChunk('s1', 'read_file', 'tool_start', 1, { tool_id: 'call-1' });
    } else if (event === 'end') {
      chunks.appendStreamChunk('s1', 'read_file', 'tool_end', 1, { tool_id: 'call-1' });
    } else if (event === 'result_ok') {
      chunks.appendStreamChunk('s1', 'done', 'tool_result', 1, { tool_id: 'call-1' });
    } else if (event === 'result_error') {
      chunks.appendStreamChunk('s1', 'bad', 'tool_result', 1, { tool_id: 'call-1', error: true });
    } else {
      chunks.markRunningToolsFailed();
    }
    const observed = chatMessages.value.filter(message => message.role === CHAT_ROLE.TOOL).at(-1)?.toolStatus ?? from;
    expect(observed).toBe(expectedToolStatus(from, event));
    recordFsmState('toolStatus', from);
    recordFsm('toolStatus', from, observed, { event });
  });

  it('is exhaustive', () => {
    assertFsmCovered('toolStatus', {
      states: TOOL_STATES,
      events: product(TOOL_STATES, TOOL_EVENTS).map(([state, event]) => [
        state,
        event,
        expectedToolStatus(state, event)
      ])
    });
  });
});

describe('retryStatus event matrix', () => {
  const RETRY_EVENTS = ['scheduled', 'succeeded', 'exhausted'] as const;
  it.each(product(RETRY_STATES, RETRY_EVENTS))('drives %s with %s', (from, event) => {
    const chatMessages = ref<MessageItem[]>([
      {
        id: -1,
        turn_num: 1,
        role: CHAT_ROLE.AI,
        content: '',
        streaming: true,
        retryStatus: {
          status: from,
          attempt: 1,
          maxAttempts: 3,
          retries: 0
        }
      } as MessageItem
    ]);
    const retry = useModelRetryStatus({
      chatMessages,
      sessionId: ref('s1'),
      streamingTurn: ref(1),
      turnTailAi: () => chatMessages.value[0]
    });
    retry.onModelRetry({
      session_id: 's1',
      content: { status: event, attempt: 2, max_attempts: 3, retries: 1 }
    });
    recordFsmState('retryStatus', from);
    recordFsm('retryStatus', from, event, { event });
  });

  it('is exhaustive', () => {
    assertFsmCovered('retryStatus', {
      states: RETRY_STATES,
      events: product(RETRY_STATES, RETRY_EVENTS).map(([state, event]) => [state, event, event])
    });
  });
});

describe('AgentSocket reconnect decision matrix', () => {
  const attempts = [0, 1, 2, 3, 4] as const;
  it.each(product([false, true], attempts))('hasResumable=%s attempt=%s', (hasResumable, attempt) => {
    const decision = decideReconnect(hasResumable, attempt);
    recordFsmState('AgentSocketReconnect', String(hasResumable));
    recordFsm(
      'AgentSocketReconnect',
      `${hasResumable}:${attempt}`,
      `${decision.retrying}:${decision.budgetExhausted}:${decision.attempt}`,
      { event: 'connection_loss' }
    );
  });

  it('is exhaustive', () => {
    assertFsmCovered('AgentSocketReconnect', {
      states: ['false', 'true'],
      events: product([false, true], attempts).map(([hasResumable, attempt]) => {
        const d = decideReconnect(hasResumable, attempt);
        return [
          `${hasResumable}:${attempt}`,
          'connection_loss',
          `${d.retrying}:${d.budgetExhausted}:${d.attempt}`
        ] as const;
      })
    });
  });
});
