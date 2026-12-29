/**
 * Meeting store (UI upgrade S4).
 *
 * State lives here; persistence and mock/real selection live in the transport
 * strategy. Adding a third backend requires a new MeetingTransport, not edits
 * to every action.
 */
import { defineStore } from 'pinia';
import { computed, ref } from 'vue';
import {
  createHttpMeetingTransport,
  createMockMeetingTransport,
  probeMeetingBackend,
  type MeetingTransport
} from './transports/meeting-transport';

export type {
  MeetingExecutionPlan,
  MeetingExpertTranscript,
  MeetingMessage,
  MeetingParticipant,
  MeetingPhase,
  MeetingStatus,
  MeetingSummary
} from './transports/meeting-transport';
import type { MeetingStatus, MeetingSummary } from './transports/meeting-transport';

export const useMeetingStore = defineStore('meeting', () => {
  const meetings = ref<MeetingSummary[]>([]);
  const currentMeeting = ref<MeetingSummary | null>(null);
  const messages = ref<import('./transports/meeting-transport').MeetingMessage[]>([]);
  /** Real roster (host first), independent of the execution-plan phases. */
  const participants = ref<import('./transports/meeting-transport').MeetingParticipant[]>([]);
  const executionPlan = ref<import('./transports/meeting-transport').MeetingExecutionPlan | null>(null);
  let transport: MeetingTransport = createMockMeetingTransport();
  const mockMode = ref(true);
  const useMock = computed({
    get: () => mockMode.value,
    set: (mock: boolean) => {
      mockMode.value = mock;
      transport = mock ? createMockMeetingTransport() : createHttpMeetingTransport();
    }
  });
  const loading = ref(false);
  const error = ref<string | null>(null);
  const currentSpeakerId = ref<string | null>(null);
  const pendingQuestion = ref<string>('');
  const finalSummary = ref<string>('');

  function syncMode(): void {
    useMock.value = transport.kind === 'mock';
  }

  const activeCount = computed(() => meetings.value.filter(m => m.status === 'in_progress').length);
  /** One global timeline; sequence is the stable primary key. */
  const orderedMessages = computed(() => [...messages.value].sort((a, b) => a.sequence - b.sequence || a.id - b.id));

  /**
   * Participant rail order: the backend's join_order when present, otherwise
   * the order in which speakers first appeared in the transcript.
   */
  const orderedParticipants = computed(() => {
    const seated = [...participants.value].sort((a, b) => a.join_order - b.join_order);
    if (seated.length) return seated;
    const seen = new Map<string, import('./transports/meeting-transport').MeetingParticipant>();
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
  const expertMessages = computed(() => {
    const grouped = new Map<string, typeof messages.value>();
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
  function messagesForSpeaker(speakerId: string) {
    return orderedMessages.value.filter(
      message => message.speaker_id === speakerId || (!message.speaker_id && message.speaker_name === speakerId)
    );
  }

  /**
   * Reject an illegal source state instead of mutating a terminal meeting.
   * @param to Intended target state.
   * @param allowed Source states permitted to enter the target.
   * @returns Whether the transition is legal.
   */
  function transitionTo(to: MeetingStatus, allowed: MeetingStatus[]): boolean {
    const from = currentMeeting.value?.status;
    if (!from || !allowed.includes(from)) {
      error.value = `Cannot transition meeting from ${from ?? 'none'} to ${to}`;
      return false;
    }
    return true;
  }

  async function loadMeetings(): Promise<void> {
    loading.value = true;
    error.value = null;
    try {
      meetings.value = await transport.list();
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
    if (!(await probeMeetingBackend())) return false;
    transport = createHttpMeetingTransport();
    syncMode();
    await loadMeetings();
    return true;
  }

  async function createMeeting(topic: string, participantIds: string[]): Promise<MeetingSummary> {
    error.value = null;
    try {
      const result = await transport.create(topic, participantIds);
      meetings.value = result.meetings;
      return result.meeting;
    } catch (err) {
      error.value = String(err);
      throw err;
    }
  }

  async function openMeeting(id: string): Promise<void> {
    error.value = null;
    // A failed open (404 / backend down) must NOT keep the previous meeting on
    // screen under the new id: clear first, then load, then surface the error.
    currentMeeting.value = null;
    messages.value = [];
    participants.value = [];
    executionPlan.value = null;
    try {
      const result = await transport.open(id, meetings.value);
      currentMeeting.value = result.meeting;
      messages.value = result.messages;
      participants.value = result.participants;
      executionPlan.value = result.executionPlan;
    } catch (err) {
      error.value = String(err instanceof Error ? err.message : err);
    }
  }

  const speakerKindOf = (
    value: unknown
  ): import('./transports/meeting-transport').MeetingMessage['speaker_kind'] | null =>
    value === 'host' || value === 'agent' || value === 'user' ? value : null;
  const roleOf = (value: unknown): import('./transports/meeting-transport').MeetingMessage['message_role'] | null =>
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
  function messageFromFrame(
    frame: Record<string, unknown>,
    content: string,
    partial: boolean
  ): import('./transports/meeting-transport').MeetingMessage {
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
    if (!transitionTo('in_progress', ['in_progress', 'waiting_user'])) return;
    pendingQuestion.value = '';
    try {
      messages.value = await transport.interrupt(currentMeeting.value!.id, content, messages.value);
      // Answering a pending question explicitly resumes the waiting meeting.
      if (currentMeeting.value?.status === 'waiting_user') {
        currentMeeting.value = { ...currentMeeting.value, status: 'in_progress' };
      }
    } catch (err) {
      error.value = String(err);
    }
  }

  async function confirmEnd(): Promise<void> {
    if (!currentMeeting.value || !transitionTo('ended', ['in_progress'])) return;
    try {
      const result = await transport.confirmEnd(
        currentMeeting.value.id,
        finalSummary.value || undefined,
        meetings.value,
        currentMeeting.value
      );
      meetings.value = result.meetings;
      currentMeeting.value = result.current;
    } catch (err) {
      error.value = String(err);
    }
  }

  async function cancelMeeting(): Promise<void> {
    if (!currentMeeting.value || !transitionTo('cancelled', ['in_progress', 'waiting_user'])) return;
    try {
      const result = await transport.cancel(currentMeeting.value.id, meetings.value, currentMeeting.value);
      meetings.value = result.meetings;
      currentMeeting.value = result.current;
    } catch (err) {
      error.value = String(err);
    }
  }

  async function execute(): Promise<void> {
    if (!currentMeeting.value || !transitionTo('in_progress', ['in_progress'])) return;
    try {
      await transport.execute(currentMeeting.value.id, 'default');
    } catch (err) {
      error.value = String(err);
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
    cancelMeeting,
    execute,
    closeMeeting
  };
});
