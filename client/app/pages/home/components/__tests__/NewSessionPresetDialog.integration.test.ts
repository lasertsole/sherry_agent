/**
 * The new-session dialog: only SAVED presets are offered (the two built-ins are
 * gone), and with none saved it auto-creates a default session. This suite pins
 * the catalogue it offers and the creation sequence (apply → bind → character
 * snapshot → placeholder → navigate) for both the picked and implicit-default
 * paths.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { mount, flushPromises } from '@vue/test-utils';
import NewSessionPresetDialog from '@/pages/home/components/NewSessionPresetDialog.vue';
import type { PersonaPreset } from '@/composables/db';

const bridge = vi.hoisted(() => ({
  readSystemPrompt: vi.fn(),
  readSystemPromptTemplate: vi.fn(),
  writeSystemPrompt: vi.fn(),
  writePresetSystemPrompt: vi.fn()
}));
vi.mock('~/composables/bridge', () => bridge);

const mitt = vi.hoisted(() => ({ emit: vi.fn(), on: vi.fn(), off: vi.fn() }));
vi.mock('@/composables/mitt', () => mitt);

const agentBridge = vi.hoisted(() => ({
  setAgentConfig: vi.fn(async () => ({ config: {}, pending: false }))
}));
vi.mock('~/composables/bridge/agent-config', () => agentBridge);

const sessionBridge = vi.hoisted(() => ({
  setSessionModel: vi.fn(async () => ({
    override: null,
    env_model: { provider: null, model: null },
    pending: false
  }))
}));
vi.mock('~/composables/bridge/session', () => sessionBridge);

const sidebar = vi.hoisted(() => ({ ensureSessionCharacter: vi.fn(async () => undefined) }));
vi.mock('@/pages/home/components/SessionSidebar.vue', () => sidebar);

const db = vi.hoisted(() => {
  const presets: PersonaPreset[] = [];
  return {
    presets,
    DEFAULT_CACHED_CHARACTER: {
      aiName: '橘雪莉',
      aiAvatar: '/avatar/assistant.jpg',
      userName: '远野汉娜',
      userAvatar: '/avatar/user.jpg'
    },
    GLOBAL_SESSION_KEY: '__global__',
    cacheCharacter: vi.fn(async () => undefined),
    cacheSessionMeta: vi.fn(async () => undefined),
    cacheSessionPreset: vi.fn(async () => undefined),
    listPersonaPresets: vi.fn(async () => [...presets])
  };
});
vi.mock('@/composables/db', () => db);

const router = vi.hoisted(() => ({ push: vi.fn(async () => {}) }));
vi.stubGlobal('useRouter', () => router);

const TEMPLATE = {
  'AGENTS.md': '# AGENTS.md\nrules',
  'SOUL.md': '# SOUL.md\nsoul',
  'USER.md': '# USER.md\nuser'
};

const stubs = {
  Dialog: {
    name: 'Dialog',
    props: ['visible', 'header', 'modal', 'closable', 'dismissableMask', 'style'],
    emits: ['update:visible', 'hide'],
    template: '<div class="dlg" v-if="visible"><slot /><slot name="footer" /></div>'
  },
  Button: {
    name: 'Button',
    props: ['label', 'disabled', 'loading'],
    emits: ['click'],
    template: `<button class="btn" :disabled="disabled" @click="$emit('click')">{{ label }}</button>`
  }
};

/**
 * Mount the dialog open, with the writes answered.
 * @returns The wrapper and the map the apply wrote.
 */
async function mountDialog() {
  const written: Record<string, string> = {};
  bridge.writePresetSystemPrompt.mockImplementation(async (map: Record<string, string>) => {
    Object.assign(written, map);
  });
  bridge.writeSystemPrompt.mockImplementation(async (map: Record<string, string>) => {
    Object.assign(written, map);
  });
  bridge.readSystemPrompt.mockImplementation(async () => ({ ...TEMPLATE, ...written }));
  bridge.readSystemPromptTemplate.mockResolvedValue(TEMPLATE);
  const wrapper = mount(NewSessionPresetDialog, {
    props: { visible: true },
    global: { stubs }
  });
  await flushPromises();
  return { wrapper, written };
}

/**
 * The stub button carrying the given visible label.
 * @param wrapper Mounted dialog wrapper.
 * @param text Visible button label.
 * @returns The matching button wrapper.
 */
function buttonByText(wrapper: ReturnType<typeof mount>, text: string) {
  const button = wrapper.findAll('button').find(candidate => candidate.text() === text);
  if (!button) throw new Error(`no button labelled ${text}`);
  return button;
}

describe('NewSessionPresetDialog', () => {
  beforeEach(() => {
    db.presets.length = 0;
    vi.clearAllMocks();
  });

  it('lists only saved presets (no built-ins), with the first preselected', async () => {
    db.presets.push({
      id: 7,
      name: '我的预设',
      content: { 'AGENTS.md': 'A', 'SOUL.md': 'S', 'USER.md': 'U' },
      createdAt: 0,
      updatedAt: 0
    });
    const { wrapper } = await mountDialog();

    const rows = wrapper.findAll('[data-test^="new-session-preset-option-"]');
    expect(rows.map(row => row.attributes('data-test'))).toEqual(['new-session-preset-option-user:7']);
    // The only saved preset is preselected, so "Create session" is immediately actionable.
    expect(rows[0]!.find('i.pi-check').exists()).toBe(true);
    expect(buttonByText(wrapper, '创建会话').attributes('disabled')).toBeUndefined();
  });

  it('applies the chosen saved preset, binds and creates the session, then announces it', async () => {
    db.presets.push({
      id: 7,
      name: '我的预设',
      content: { 'AGENTS.md': 'A', 'SOUL.md': 'S', 'USER.md': 'U' },
      createdAt: 0,
      updatedAt: 0
    });
    const { wrapper, written } = await mountDialog();

    await wrapper.get('[data-test="new-session-preset-option-user:7"]').trigger('click');
    await buttonByText(wrapper, '创建会话').trigger('click');
    // The confirm button is debounced (v-debounce:click.500).
    await vi.waitFor(() => expect(db.cacheSessionPreset).toHaveBeenCalled());

    // 1. The saved preset's files were applied (written + verified) …
    //    loadPresetPayload reads stored content straight through.
    expect(written['AGENTS.md']).toBe('A');
    expect(written['SOUL.md']).toBe('S');
    expect(written['USER.md']).toBe('U');

    // 2. … the binding, the character snapshot and the placeholder were created
    //    for the SAME session id …
    const sessionId = (db.cacheSessionPreset.mock.calls[0]![0] as { session_id: string }).session_id;
    expect(sessionId).toBeTruthy();
    expect(db.cacheSessionPreset).toHaveBeenCalledWith({
      session_id: sessionId,
      preset_id: 'user:7',
      preset_name: '我的预设'
    });
    expect(sidebar.ensureSessionCharacter).toHaveBeenCalledWith(sessionId);
    expect((db.cacheSessionMeta.mock.calls[0]![0] as { id: string }).id).toBe(sessionId);

    // 3. … the sidebar was told and the app navigated to it, dialog closed.
    expect(mitt.emit).toHaveBeenCalledWith('session:created', expect.objectContaining({ id: sessionId }));
    expect(router.push).toHaveBeenCalledWith(`/home/${sessionId}`);
    expect(wrapper.emitted('update:visible')?.at(-1)).toEqual([false]);
  });

  it('auto-creates a default session when no saved preset exists', async () => {
    const { written } = await mountDialog();

    await vi.waitFor(() => expect(db.cacheSessionPreset).toHaveBeenCalled());

    // The implicit default is the built-in sherry persona (full rules + character).
    expect(written['AGENTS.md']).toBe(TEMPLATE['AGENTS.md']);
    expect(written['SOUL.md']).toBe(TEMPLATE['SOUL.md']);
    expect(written['USER.md']).toBe('');
    const sessionId = (db.cacheSessionPreset.mock.calls[0]![0] as { session_id: string }).session_id;
    expect(db.cacheSessionPreset).toHaveBeenCalledWith({
      session_id: sessionId,
      preset_id: 'sherry',
      preset_name: '橘雪莉'
    });
    expect(router.push).toHaveBeenCalledWith(`/home/${sessionId}`);
  });

  it('lists multiple saved presets and applies the one the user picks', async () => {
    db.presets.push(
      {
        id: 7,
        name: '预设 A',
        content: { 'AGENTS.md': 'A', 'SOUL.md': 'SA', 'USER.md': 'UA' },
        createdAt: 0,
        updatedAt: 0
      },
      {
        id: 8,
        name: '预设 B',
        content: { 'AGENTS.md': 'B', 'SOUL.md': 'SB', 'USER.md': 'UB' },
        createdAt: 1,
        updatedAt: 1
      }
    );
    const { wrapper, written } = await mountDialog();

    const rows = wrapper.findAll('[data-test^="new-session-preset-option-"]');
    expect(rows.map(row => row.attributes('data-test'))).toEqual([
      'new-session-preset-option-user:7',
      'new-session-preset-option-user:8'
    ]);
    expect(rows[0]!.find('i.pi-check').exists()).toBe(true);

    await wrapper.get('[data-test="new-session-preset-option-user:8"]').trigger('click');
    await buttonByText(wrapper, '创建会话').trigger('click');
    await vi.waitFor(() => expect(db.cacheSessionPreset).toHaveBeenCalled());

    expect(written['AGENTS.md']).toBe('B');
    const sessionId = (db.cacheSessionPreset.mock.calls[0]![0] as { session_id: string }).session_id;
    expect(db.cacheSessionPreset).toHaveBeenCalledWith({
      session_id: sessionId,
      preset_id: 'user:8',
      preset_name: '预设 B'
    });
  });

  it('keeps the dialog open when the apply cannot be verified', async () => {
    // With a saved preset the dialog waits for an explicit create; no auto path fires.
    db.presets.push({
      id: 7,
      name: '我的预设',
      content: { 'AGENTS.md': 'A', 'SOUL.md': 'S', 'USER.md': 'U' },
      createdAt: 0,
      updatedAt: 0
    });
    const { wrapper } = await mountDialog();
    // The saved preset's write is made to read back differently → the apply fails.
    bridge.readSystemPrompt.mockResolvedValue({ 'AGENTS.md': 'something else' });

    await buttonByText(wrapper, '创建会话').trigger('click');
    // Let the debounce fire and the failed apply settle before asserting the no-op.
    await new Promise(resolve => setTimeout(resolve, 650));
    await flushPromises();

    expect(wrapper.emitted('update:visible')).toBeUndefined();
    expect(db.cacheSessionPreset).not.toHaveBeenCalled();
    expect(db.cacheSessionMeta).not.toHaveBeenCalled();
    expect(router.push).not.toHaveBeenCalled();
  });
});
