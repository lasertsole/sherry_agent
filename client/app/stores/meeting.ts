/**
 * Meeting store (UI upgrade S4).
 *
 * The meeting backend (its own parent plan) is not shipped in this change set.
 * Per S4's fallback and S7's placeholder strategy, this store runs against a
 * deterministic mock so the list/page UI is real and navigable. Once
 * `/api/meetings` + WS land, set `useMock = false` — the action surface is the
 * same, only the transport changes.
 */
import { defineStore } from 'pinia';
import { computed, ref } from 'vue';

export type MeetingStatus = 'in_progress' | 'waiting_user' | 'ended' | 'cancelled';

export interface MeetingSummary {
  id: string;
  topic: string;
  status: MeetingStatus;
  participant_count: number;
  flow_stage: string;
  iteration_count: number;
  created_at: number;
  updated_at: number;
  execution_plan?: MeetingExecutionPlan;
  final_summary?: string;
  /** Live roster from POST /meetings; falls back to speakers seen in history. */
  participants?: MeetingParticipant[];
}

/** One seated expert, in join order. */
export interface MeetingParticipant {
  agent_id: string;
  name: string;
  join_order: number;
}

/** A per-expert transcript derived from the single ordered message stream. */
export interface MeetingExpertTranscript {
  speakerId: string;
  speakerName: string;
  messages: MeetingMessage[];
  lastSequence: number;
  lastActivityAt: number;
}

export interface MeetingMessage {
  id: number;
  meeting_id: string;
  sequence: number;
  speaker_kind: 'agent' | 'host' | 'user';
  speaker_id: string;
  speaker_name: string;
  message_role: 'normal' | 'summary' | 'inquiry';
  content: string;
  thinking_md?: string;
  is_partial: boolean;
  timestamp: number;
}

export interface MeetingPhase {
  id: string;
  allowed_agent_ids: string[];
  prerequisites: string[];
  completion_criteria: string;
}
export interface MeetingExecutionPlan {
  phases: MeetingPhase[];
}

const MOCK_MEETINGS: MeetingSummary[] = [
  {
    id: 'meeting-demo',
    topic: '架构评审',
    status: 'in_progress',
    participant_count: 3,
    flow_stage: 'discussion',
    iteration_count: 4,
    created_at: 1_700_000_000,
    updated_at: 1_700_000_200,
    participants: [
      { agent_id: 'host', name: '主持人', join_order: 0 },
      { agent_id: 'architect', name: '架构专家', join_order: 1 },
      { agent_id: 'reviewer', name: '评审专家', join_order: 2 }
    ]
  }
];

const MOCK_MESSAGES: MeetingMessage[] = [
  {
    id: 1,
    meeting_id: 'meeting-demo',
    sequence: 1,
    speaker_kind: 'host',
    speaker_id: 'host',
    speaker_name: '主持人',
    message_role: 'normal',
    content: '今天我们讨论 **架构方案**。',
    is_partial: false,
    timestamp: 1_700_000_100
  },
  {
    id: 2,
    meeting_id: 'meeting-demo',
    sequence: 2,
    speaker_kind: 'agent',
    speaker_id: 'architect',
    speaker_name: '架构专家',
    message_role: 'summary',
    content: '建议采用分层架构。',
    thinking_md: '权衡单体与分层……',
    is_partial: false,
    timestamp: 1_700_000_150
  }
];

export const useMeetingStore = defineStore('meeting', () => {
  const meetings = ref<MeetingSummary[]>([]);
  const currentMeeting = ref<MeetingSummary | null>(null);
  const messages = ref<MeetingMessage[]>([]);
  /** Real roster (host first), independent of the execution-plan phases. */
  const participants = ref<MeetingParticipant[]>([]);
  const executionPlan = ref<MeetingExecutionPlan | null>(null);
  const useMock = ref(true);
  const loading = ref(false);
  const error = ref<string | null>(null);
  const currentSpeakerId = ref<string | null>(null);
  const pendingQuestion = ref<string>('');
  const finalSummary = ref<string>('');

  const activeCount = computed(() => meetings.value.filter(m => m.status === 'in_progress').length);
  /** One global timeline; sequence is the stable primary key. */
  const orderedMessages = computed(() => [...messages.value].sort((a, b) => a.sequence - b.sequence || a.id - b.id));

  /**
   * Participant rail order: the backend's join_order when present, otherwise
   * the order in which speakers first appeared in the transcript.
   */
  const orderedParticipants = computed<MeetingParticipant[]>(() => {
    const seated = [...participants.value].sort((a, b) => a.join_order - b.join_order);
    if (seated.length) return seated;
    const seen = new Map<string, MeetingParticipant>();
    for (const message of orderedMessages.value) {
      if (message.speaker_kind !== 'agent') continue;
      if (!seen.has(message.speaker_id)) {
        seen.set(message.speaker_id, {
          agent_id: message.speaker_id,
          name: message.speaker_name || message.speaker_id,
          join_order: seen.size
        });
      }
    }
    return [...seen.values()];
  });

  /**
   * Per-expert transcript used by the history rail and the expert drawer.
   * Host and user turns stay in the global stream but are not "expert" rows.
   */
  const expertMessages = computed<MeetingExpertTranscript[]>(() => {
    const grouped = new Map<string, MeetingMessage[]>();
    for (const message of orderedMessages.value) {
      if (message.speaker_kind !== 'agent') continue;
      const key = message.speaker_id || message.speaker_name;
      if (!key) continue;
      const bucket = grouped.get(key);
      if (bucket) bucket.push(message);
      else grouped.set(key, [message]);
    }
    return [...grouped.entries()]
      .map(([speakerId, group]) => ({
        speakerId,
        speakerName: group.at(-1)?.speaker_name || speakerId,
        messages: group,
        lastSequence: group.at(-1)?.sequence ?? 0,
        lastActivityAt: group.at(-1)?.timestamp ?? 0
      }))
      .sort((a, b) => b.lastSequence - a.lastSequence || a.speakerId.localeCompare(b.speakerId));
  });

  /**
   * Complete ordered transcript for one speaker (agent, host or user). Used by
   * the expert drawer; accepts either a speaker_id or the display name so old
   * records without a stable id remain inspectable.
   * @param speakerId Speaker id (or legacy display name).
   * @returns The speaker's messages in global sequence order.
   */
  function messagesForSpeaker(speakerId: string): MeetingMessage[] {
    return orderedMessages.value.filter(
      message => message.speaker_id === speakerId || (!message.speaker_id && message.speaker_name === speakerId)
    );
  }

  async function loadMeetings(): Promise<void> {
    loading.value = true;
    error.value = null;
    try {
      if (useMock.value) {
        meetings.value = MOCK_MEETINGS.map(m => ({ ...m }));
      } else {
        const res = await fetchApiPayload<{ meetings: MeetingSummary[] }>({ url: '/meetings' });
        meetings.value = res?.meetings ?? [];
      }
    } catch (err) {
      error.value = String(err);
      meetings.value = [];
    } finally {
      loading.value = false;
    }
  }

  /**
   * Probe the live meeting API. The shipped default stays deterministic mock;
   * a successful probe is the ONLY path that turns mock mode off, so the UI can
   * show an honest "demo data" badge while the backend is absent.
   * @returns True when the live API is active.
   */
  async function useBackend(): Promise<boolean> {
    if (!useMock.value) return true;
    try {
      const res = await fetchApiPayload<{ meetings: MeetingSummary[] }>({ url: '/meetings', method: 'get' });
      if (!res || !Array.isArray(res.meetings)) return false;
      useMock.value = false;
      await loadMeetings();
      return true;
    } catch {
      return false;
    }
  }

  async function createMeeting(topic: string, participantIds: string[]): Promise<MeetingSummary> {
    if (useMock.value) {
      const now = Math.floor(Date.now() / 1000);
      const meeting: MeetingSummary = {
        id: `meeting-${now}`,
        topic,
        status: 'in_progress',
        participant_count: participantIds.length,
        flow_stage: 'discussion',
        iteration_count: 0,
        created_at: now,
        updated_at: now
      };
      meetings.value = [meeting, ...meetings.value];
      return meeting;
    }
    // The backend seats participants by registered EXPERT NAME and needs a
    // session id; the app uses the same fixed 'default' session as the WS channel.
    const sessionId = 'default';
    const res = await fetchApiPayload<{ meeting: MeetingSummary }>({
      url: '/meetings',
      method: 'post',
      opts: { session_id: sessionId, topic, participants: participantIds }
    });
    await loadMeetings();
    return res!.meeting;
  }

  async function openMeeting(id: string): Promise<void> {
    error.value = null;
    if (useMock.value) {
      currentMeeting.value = meetings.value.find(m => m.id === id) ?? { ...MOCK_MEETINGS[0]!, id };
      messages.value = MOCK_MESSAGES.filter(m => m.meeting_id === 'meeting-demo' || m.meeting_id === id).map(m => ({
        ...m
      }));
      participants.value = (currentMeeting.value.participants ?? MOCK_MEETINGS[0]!.participants ?? []).map(p => ({
        ...p
      }));
      executionPlan.value = {
        phases: [
          { id: 'discussion', allowed_agent_ids: [], prerequisites: [], completion_criteria: '达成共识' },
          { id: 'conclusion', allowed_agent_ids: [], prerequisites: ['discussion'], completion_criteria: '产出结论' }
        ]
      };
      return;
    }
    // A failed open (404 / backend down) must NOT keep the previous meeting on
    // screen under the new id: clear first, then load, then surface the error so
    // the page can render an error state with a retry.
    currentMeeting.value = null;
    messages.value = [];
    participants.value = [];
    executionPlan.value = null;
    try {
      const [detail, history] = await Promise.all([
        fetchApiPayload<{ meeting: MeetingSummary }>({ url: '/meetings/one', opts: { id } }),
        fetchApiPayload<{ messages: MeetingMessage[] }>({ url: '/meetings/messages', opts: { id } })
      ]);
      if (!detail?.meeting) throw new Error(`meeting ${id} not found`);
      currentMeeting.value = detail.meeting;
      messages.value = history?.messages ?? [];
      participants.value = detail.meeting.participants ?? [];
      executionPlan.value = detail.meeting.execution_plan
        ? { phases: detail.meeting.execution_plan.phases ?? [] }
        : null;
    } catch (err) {
      error.value = String(err instanceof Error ? err.message : err);
    }
  }

  const speakerKindOf = (value: unknown): MeetingMessage['speaker_kind'] | null =>
    value === 'host' || value === 'agent' || value === 'user' ? value : null;
  const roleOf = (value: unknown): MeetingMessage['message_role'] | null =>
    value === 'normal' || value === 'summary' || value === 'inquiry' ? value : null;
  const stringOf = (value: unknown): string | null => (typeof value === 'string' ? value : null);
  const timestampOf = (value: unknown): number => (typeof value === 'number' ? value : Date.now() / 1000);
  const nextMessageId = (): number => Math.max(0, ...messages.value.map(message => message.id)) + 1;

  /**
   * Build a message from a WS frame without hard-coding the speaker identity.
   * Host/summary frames carry their own role; older delta-only frames omit it
   * and keep the historical agent/normal default.
   * @param frame
   * @param content
   * @param partial
   * @returns The normalized message object.
   */
  function messageFromFrame(frame: Record<string, unknown>, content: string, partial: boolean): MeetingMessage {
    return {
      id: typeof frame.id === 'number' ? frame.id : nextMessageId(),
      meeting_id: stringOf(frame.meeting_id) ?? currentMeeting.value?.id ?? '',
      sequence: Number(frame.sequence ?? 0),
      speaker_kind: speakerKindOf(frame.speaker_kind) ?? 'agent',
      speaker_id: stringOf(frame.speaker_id) ?? '',
      speaker_name: stringOf(frame.speaker_name) ?? '',
      message_role: roleOf(frame.message_role) ?? 'normal',
      content,
      is_partial: partial,
      timestamp: timestampOf(frame.timestamp)
    };
  }

  function handleFrame(frame: Record<string, unknown>): void {
    switch (frame.event) {
      case 'ready': {
        // WSPushChannel emits a full snapshot on subscribe. Merge by sequence
        // so a reconnect can never duplicate or rewind the timeline.
        const snapshot = Array.isArray(frame.messages) ? frame.messages : [];
        for (const raw of snapshot) {
          if (!raw || typeof raw !== 'object') continue;
          const incoming = messageFromFrame(
            raw as Record<string, unknown>,
            stringOf((raw as Record<string, unknown>).content) ?? '',
            false
          );
          const existing = messages.value.find(message => message.sequence === incoming.sequence);
          if (existing) {
            Object.assign(existing, { ...incoming, thinking_md: existing.thinking_md });
          } else {
            messages.value.push(incoming);
          }
        }
        break;
      }
      case 'meeting_speaker_changed':
        currentSpeakerId.value = String(frame.speaker_id ?? '');
        break;
      case 'meeting_message_delta': {
        const sequence = Number(frame.sequence ?? 0);
        const existing = messages.value.find(message => message.sequence === sequence);
        if (existing) existing.content += String(frame.delta ?? '');
        else messages.value.push(messageFromFrame(frame, String(frame.delta ?? ''), true));
        break;
      }
      case 'meeting_message_completed': {
        const sequence = Number(frame.sequence ?? 0);
        const target = messages.value.find(message => message.sequence === sequence);
        const complete = messageFromFrame(frame, stringOf(frame.content) ?? target?.content ?? '', false);
        if (target) {
          // The completed frame is authoritative: it carries the final text AND
          // the real host/summary identity. Keep only locally accumulated thinking.
          Object.assign(target, { ...complete, thinking_md: target.thinking_md });
        } else {
          // A previous delta can be lost on reconnect. Never drop a completed turn.
          messages.value.push(complete);
        }
        break;
      }
      case 'meeting_thinking_delta': {
        const target = messages.value.find(message => message.sequence === Number(frame.sequence ?? 0));
        if (target) target.thinking_md = (target.thinking_md ?? '') + String(frame.delta ?? '');
        break;
      }
      case 'meeting_ask_user':
        pendingQuestion.value = String(frame.question ?? '');
        break;
      case 'meeting_summary_draft':
        finalSummary.value = String(frame.summary ?? '');
        break;
    }
  }

  async function interrupt(content: string): Promise<void> {
    pendingQuestion.value = '';
    if (useMock.value) {
      messages.value.push({
        id: messages.value.length + 1,
        meeting_id: currentMeeting.value?.id ?? '',
        sequence: Math.max(0, ...messages.value.map(m => m.sequence)) + 1,
        speaker_kind: 'user',
        speaker_id: 'user',
        speaker_name: '我',
        message_role: 'inquiry',
        content,
        is_partial: false,
        timestamp: Date.now() / 1000
      });
      return;
    }
    await fetchApiPayload({
      url: '/meetings/interrupt',
      method: 'post',
      opts: { meeting_id: currentMeeting.value?.id, content }
    });
    pendingQuestion.value = '';
  }

  async function confirmEnd(): Promise<void> {
    if (!currentMeeting.value) return;
    if (useMock.value) {
      currentMeeting.value.status = 'ended';
      meetings.value = meetings.value.map(m => (m.id === currentMeeting.value?.id ? { ...m, status: 'ended' } : m));
      return;
    }
    await fetchApiPayload({
      url: '/meetings/confirm-end',
      method: 'post',
      opts: { meeting_id: currentMeeting.value.id, summary: finalSummary.value || undefined }
    });
    await loadMeetings();
  }

  async function execute(): Promise<void> {
    if (!currentMeeting.value) return;
    if (!useMock.value) {
      await fetchApiPayload({
        url: '/meetings/execute',
        method: 'post',
        opts: { meeting_id: currentMeeting.value.id, session_id: 'default' }
      });
    }
  }

  function closeMeeting(): void {
    currentMeeting.value = null;
    messages.value = [];
    participants.value = [];
    executionPlan.value = null;
    currentSpeakerId.value = null;
    pendingQuestion.value = '';
    finalSummary.value = '';
  }

  return {
    meetings,
    currentMeeting,
    messages,
    orderedMessages,
    participants,
    orderedParticipants,
    expertMessages,
    messagesForSpeaker,
    executionPlan,
    currentSpeakerId,
    pendingQuestion,
    finalSummary,
    useMock,
    loading,
    error,
    activeCount,
    loadMeetings,
    useBackend,
    createMeeting,
    openMeeting,
    handleFrame,
    interrupt,
    confirmEnd,
    execute,
    closeMeeting
  };
});
