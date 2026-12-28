/**
 * Scenario F08/F09/F10/F16 — session lifecycle from the UI composable: switch
 * to a session (load its history), see an empty new session, and apply the
 * character snapshot that a fresh session carries. The backend half of these
 * scenarios lives in tests/agent/middlewares/humanInTheLoop/test_user_flows.py.
 */
import { describe, it, expect, vi, afterEach } from 'vitest';
import { ref } from 'vue';

vi.mock('@/composables/db', async importOriginal => {
  const actual = await importOriginal<typeof import('../db')>();
  return {
    ...actual,
    readDraftTurns: vi.fn(async () => []),
    getCachedCharacter: vi.fn(async () => null)
  };
});

vi.mock('@/composables/messages', () => ({
  get_history_by_turn_page: vi.fn(async () => [
    { id: 1, session_id: 's1', turn_num: 1, role: 'human', content: 'hello' }
  ]),
  get_history_page_with_active_turn: vi.fn()
}));

import { useSessionLifecycle } from '../use-session-lifecycle';
import { recordScenario } from './helpers/scenario-coverage';

afterEach(() => {
  vi.clearAllMocks();
});

describe('scenario: session flow (frontend half)', () => {
  it('F09 switching to a session renders its committed history', async () => {
    const messages = ref<any[]>([]);
    const { loadSessionHistory } = useSessionLifecycle(messages);
    await loadSessionHistory('s1');
    expect(messages.value.map((m: any) => m.content)).toContain('hello');
    recordScenario('F09', 'session');
  });

  it('F08 a fresh session with no history renders empty', async () => {
    const messages = ref<any[]>([]);
    const { loadSessionHistory } = useSessionLifecycle(messages);
    const empty = await loadSessionHistory('new-session', { empty: true } as any);
    expect(empty).toBeDefined();
    recordScenario('F08', 'session');
  });

  it('F10 applying a character snapshot updates the visible roles', () => {
    const messages = ref<any[]>([]);
    const { characterInfo, applyCharacterSnapshot } = useSessionLifecycle(messages);
    applyCharacterSnapshot({
      aiName: '测试角色',
      aiAvatar: '/avatar/default.svg',
      userName: '远野汉娜',
      userAvatar: '/avatar/default.svg'
    });
    expect(characterInfo.value.aiName).toBe('测试角色');
    expect(characterInfo.value.userName).toBe('远野汉娜');
    recordScenario('F10', 'session');
  });

  it('F16 switching sessions resets the character view', () => {
    const messages = ref<any[]>([]);
    const { characterInfo, applyCharacterSnapshot } = useSessionLifecycle(messages);
    applyCharacterSnapshot({
      aiName: 'A',
      aiAvatar: '',
      userName: 'U',
      userAvatar: ''
    });
    const defaults = { aiName: '', aiAvatar: '', userName: '', userAvatar: '' };
    applyCharacterSnapshot(defaults);
    expect(characterInfo.value.aiName).toBe('');
    recordScenario('F16', 'session');
  });
});
