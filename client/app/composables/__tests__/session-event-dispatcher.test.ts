import { describe, it, expect, vi, afterEach } from 'vitest';
import {
  acquireSessionDispatcher,
  releaseSessionDispatcher,
  closeAllSessionDispatchers,
  emitDomainEvent
} from '../bridge/session-event-dispatcher';
import { on, off } from '../mitt';
import { routeAgentFrame, type AgentFrameContext } from '../bridge/agent-socket-frames';
import { acquireAgentSocket, releaseAgentSocket, closeAllAgentSockets } from '../bridge/agent-socket';

const fire = (ctx: AgentFrameContext, data: unknown) =>
  routeAgentFrame({ data: JSON.stringify(data) } as MessageEvent, ctx);

function makeCtx(sessionId = 'sess'): AgentFrameContext {
  return {
    sessionId,
    handlers: {},
    markAllReceivedChunk: vi.fn(),
    settleResolve: vi.fn(),
    settleReject: vi.fn(),
    getActiveTurn: () => null,
    setActiveTurn: vi.fn(),
    pendingKeys: () => ['p1'],
    flushStopResolvers: vi.fn(),
    getSnapshotSeq: () => 0,
    setSnapshotSeq: vi.fn(),
    getSnapshotTurnId: () => '',
    setSnapshotTurnId: vi.fn()
  };
}

describe('session-event-dispatcher (F12/F13 step 1)', () => {
  afterEach(() => {
    closeAllSessionDispatchers();
    closeAllAgentSockets();
  });

  it('acquire returns the same dispatcher per session and release removes it', () => {
    const a = acquireSessionDispatcher('s1');
    expect(acquireSessionDispatcher('s1')).toBe(a);
    expect(a.sessionId).toBe('s1');
    releaseSessionDispatcher('s1');
    expect(acquireSessionDispatcher('s1')).not.toBe(a);
  });

  it('emitDomainEvent mirrors onto the global mitt bus AND the session dispatcher', () => {
    const globalSpy = vi.fn();
    on('ws:system_notice', globalSpy);
    const sessionSpy = vi.fn();
    const d = acquireSessionDispatcher('s1');
    d.on('ws:system_notice', sessionSpy);

    const frame = { event: 'system_notice', session_id: 's1', content: { title: 'hi' } };
    emitDomainEvent('s1', 'ws:system_notice', frame);

    expect(globalSpy).toHaveBeenCalledTimes(1);
    expect(globalSpy).toHaveBeenCalledWith(frame);
    expect(sessionSpy).toHaveBeenCalledTimes(1);
    expect(sessionSpy).toHaveBeenCalledWith(frame);

    off('ws:system_notice', globalSpy);
    d.off('ws:system_notice', sessionSpy);
  });

  it('session dispatcher is isolated: s2 never sees s1 events, global bus still sees both', () => {
    const globalSpy = vi.fn();
    on('ws:conn-loss', globalSpy);
    const s1Spy = vi.fn();
    const s2Spy = vi.fn();
    acquireSessionDispatcher('s1').on('ws:conn-loss', s1Spy);
    acquireSessionDispatcher('s2').on('ws:conn-loss', s2Spy);

    const payload1 = { sessionId: 's1', midStream: false };
    const payload2 = { sessionId: 's2', midStream: true };
    emitDomainEvent('s1', 'ws:conn-loss', payload1);
    emitDomainEvent('s2', 'ws:conn-loss', payload2);

    expect(globalSpy.mock.calls.map(c => c[0])).toEqual([payload1, payload2]);
    expect(s1Spy.mock.calls.map(c => c[0])).toEqual([payload1]);
    expect(s2Spy.mock.calls.map(c => c[0])).toEqual([payload2]);

    off('ws:conn-loss', globalSpy);
  });

  it('without an active dispatcher, emitDomainEvent still delivers globally (unchanged path)', () => {
    const globalSpy = vi.fn();
    on('ws:todo_updated', globalSpy);
    const frame = { event: 'todo_updated', content: 'x' };
    emitDomainEvent('unregistered', 'ws:todo_updated', frame);
    expect(globalSpy).toHaveBeenCalledWith(frame);
    off('ws:todo_updated', globalSpy);
  });

  it('routeAgentFrame dual-emits secondary-domain frames without altering global payloads', () => {
    const globalSpy = vi.fn();
    on('ws:system_notice', globalSpy);
    const sessionSpy = vi.fn();
    acquireSessionDispatcher('sess').on('ws:system_notice', sessionSpy);

    const frame = {
      event: 'system_notice',
      session_id: 'sess',
      content: { title: 'bg exited', content: '$ sleep 5', level: 'success', source: 'tool:terminal' }
    };
    fire(makeCtx('sess'), frame);

    expect(globalSpy).toHaveBeenCalledWith(frame);
    expect(sessionSpy).toHaveBeenCalledWith(frame);

    off('ws:system_notice', globalSpy);
  });

  it('acquireAgentSocket creates the session dispatcher and releaseAgentSocket removes it', () => {
    const socket = acquireAgentSocket('sock-s1');
    expect(socket.sessionId).toBe('sock-s1');
    const d = acquireSessionDispatcher('sock-s1');
    const spy = vi.fn();
    d.on('ws:model_retry', spy);

    const frame = { event: 'model_retry', session_id: 'sock-s1', content: { status: 'scheduled' } };
    emitDomainEvent('sock-s1', 'ws:model_retry', frame);
    expect(spy).toHaveBeenCalledWith(frame);

    releaseAgentSocket('sock-s1');
    const recreated = acquireSessionDispatcher('sock-s1');
    expect(recreated).not.toBe(d);
    expect(recreated.sessionId).toBe('sock-s1');
  });
});

describe('session-event-dispatcher: secondary-domain payload contract (F12 step 2)', () => {
  afterEach(() => {
    closeAllSessionDispatchers();
    closeAllAgentSockets();
  });

  /**
   * Every secondary-domain frame routed by `routeAgentFrame` must reach the
   * global mitt bus AND the session dispatcher with the exact same object, so
   * migrating consumers per-domain cannot change their observed payload.
   * @param event
   * @param channel
   */
  function assertDualEmit(event: string, channel: string): void {
    const globalSpy = vi.fn();
    on(channel, globalSpy);
    const sessionSpy = vi.fn();
    acquireSessionDispatcher('sess').on(channel, sessionSpy);

    const frame = { event, session_id: 'sess', content: { marker: event } };
    fire(makeCtx('sess'), frame);

    expect(globalSpy).toHaveBeenCalledTimes(1);
    expect(globalSpy).toHaveBeenCalledWith(frame);
    expect(sessionSpy).toHaveBeenCalledTimes(1);
    expect(sessionSpy).toHaveBeenCalledWith(frame);
    expect(sessionSpy.mock.calls[0]![0]).toBe(globalSpy.mock.calls[0]![0]);

    off(channel, globalSpy);
  }

  it.each([
    ['todo_updated', 'ws:todo_updated'],
    ['taskflow_updated', 'ws:taskflow_updated'],
    ['system_notice', 'ws:system_notice'],
    ['search_backend_fallback', 'ws:search_backend_fallback'],
    ['model_download_updated', 'ws:model_download_updated'],
    ['model_retry', 'ws:model_retry'],
    ['load_warning', 'ws:load_warning']
  ])('%s dual-emits an identical payload on %s', assertDualEmit);
});
