/**
 * Meeting transport strategy.
 *
 * The store owns state and sees only this interface; mock and HTTP are
 * interchangeable implementations. Adding a third transport (fixture/gateway)
 * requires a new factory, not edits to every store action.
 */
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

export interface MeetingOpenResult {
  meeting: MeetingSummary;
  messages: MeetingMessage[];
  participants: MeetingParticipant[];
  executionPlan: MeetingExecutionPlan | null;
}

export interface MeetingWriteResult {
  meetings: MeetingSummary[];
  current: MeetingSummary | null;
}

export interface MeetingTransport {
  readonly kind: 'mock' | 'http';
  list(): Promise<MeetingSummary[]>;
  create(topic: string, participantIds: string[]): Promise<{ meetings: MeetingSummary[]; meeting: MeetingSummary }>;
  open(id: string, meetings: MeetingSummary[]): Promise<MeetingOpenResult>;
  interrupt(meetingId: string, content: string, messages: MeetingMessage[]): Promise<MeetingMessage[]>;
  confirmEnd(
    meetingId: string,
    summary: string | undefined,
    meetings: MeetingSummary[],
    current: MeetingSummary
  ): Promise<MeetingWriteResult>;
  cancel(meetingId: string, meetings: MeetingSummary[], current: MeetingSummary): Promise<MeetingWriteResult>;
  execute(meetingId: string, sessionId: string): Promise<void>;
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

function cloneMeeting(meeting: MeetingSummary): MeetingSummary {
  return {
    ...meeting,
    participants: meeting.participants?.map(participant => ({ ...participant })),
    execution_plan: meeting.execution_plan
      ? { phases: meeting.execution_plan.phases.map(phase => ({ ...phase })) }
      : undefined
  };
}

function withStatus(result: MeetingWriteResult, status: MeetingStatus): MeetingWriteResult {
  const current = result.current ? { ...result.current, status } : null;
  return {
    current,
    meetings: result.meetings.map(meeting => (meeting.id === current?.id ? { ...meeting, status } : meeting))
  };
}

export function createMockMeetingTransport(): MeetingTransport {
  return {
    kind: 'mock',
    async list() {
      return MOCK_MEETINGS.map(cloneMeeting);
    },
    async create(topic, participantIds) {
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
      return { meeting, meetings: [meeting, ...MOCK_MEETINGS.map(cloneMeeting)] };
    },
    async open(id, meetings) {
      const meeting = cloneMeeting(meetings.find(item => item.id === id) ?? { ...MOCK_MEETINGS[0]!, id });
      return {
        meeting,
        messages: MOCK_MESSAGES.filter(item => item.meeting_id === 'meeting-demo' || item.meeting_id === id).map(
          item => ({ ...item })
        ),
        participants: (meeting.participants ?? MOCK_MEETINGS[0]!.participants ?? []).map(item => ({ ...item })),
        executionPlan: {
          phases: [
            { id: 'discussion', allowed_agent_ids: [], prerequisites: [], completion_criteria: '达成共识' },
            { id: 'conclusion', allowed_agent_ids: [], prerequisites: ['discussion'], completion_criteria: '产出结论' }
          ]
        }
      };
    },
    async interrupt(meetingId, content, messages) {
      return [
        ...messages,
        {
          id: messages.length + 1,
          meeting_id: meetingId,
          sequence: Math.max(0, ...messages.map(item => item.sequence)) + 1,
          speaker_kind: 'user' as const,
          speaker_id: 'user',
          speaker_name: '我',
          message_role: 'inquiry' as const,
          content,
          is_partial: false,
          timestamp: Date.now() / 1000
        }
      ];
    },
    async confirmEnd(meetingId, _summary, meetings, current) {
      return withStatus(
        {
          meetings: meetings.map(cloneMeeting),
          current: cloneMeeting(meetings.find(m => m.id === meetingId) ?? current)
        },
        'ended'
      );
    },
    async cancel(meetingId, meetings, current) {
      return withStatus(
        {
          meetings: meetings.map(cloneMeeting),
          current: cloneMeeting(meetings.find(m => m.id === meetingId) ?? current)
        },
        'cancelled'
      );
    },
    async execute() {
      // Mock mode is UI-only; execution is a no-op.
    }
  };
}

export async function probeMeetingBackend(): Promise<boolean> {
  try {
    const res = await fetchApiPayload<{ meetings: MeetingSummary[] }>({ url: '/meetings', method: 'get' });
    return Boolean(res && Array.isArray(res.meetings));
  } catch {
    return false;
  }
}

export function createHttpMeetingTransport(): MeetingTransport {
  return {
    kind: 'http',
    async list() {
      const res = await fetchApiPayload<{ meetings: MeetingSummary[] }>({ url: '/meetings' });
      return res?.meetings ?? [];
    },
    async create(topic, participantIds) {
      // The backend seats participants by registered EXPERT NAME and needs a
      // session id; the app uses the same fixed 'default' session as the WS channel.
      const res = await fetchApiPayload<{ meeting: MeetingSummary }>({
        url: '/meetings',
        method: 'post',
        opts: { session_id: 'default', topic, participants: participantIds }
      });
      return { meeting: res!.meeting, meetings: await this.list() };
    },
    async open(id) {
      const [detail, history] = await Promise.all([
        fetchApiPayload<{ meeting: MeetingSummary }>({ url: '/meetings/one', opts: { id } }),
        fetchApiPayload<{ messages: MeetingMessage[] }>({ url: '/meetings/messages', opts: { id } })
      ]);
      if (!detail?.meeting) throw new Error(`meeting ${id} not found`);
      return {
        meeting: detail.meeting,
        messages: history?.messages ?? [],
        participants: detail.meeting.participants ?? [],
        executionPlan: detail.meeting.execution_plan ? { phases: detail.meeting.execution_plan.phases ?? [] } : null
      };
    },
    async interrupt(meetingId, content, messages) {
      await fetchApiPayload({
        url: '/meetings/interrupt',
        method: 'post',
        opts: { meeting_id: meetingId, content }
      });
      return messages;
    },
    async confirmEnd(meetingId, summary, _meetings, current) {
      await fetchApiPayload({
        url: '/meetings/confirm-end',
        method: 'post',
        opts: { meeting_id: meetingId, summary: summary || undefined }
      });
      const meetings = await this.list();
      return { meetings, current: meetings.find(item => item.id === meetingId) ?? current };
    },
    async cancel(meetingId, _meetings, current) {
      await fetchApiPayload({
        url: '/meetings/cancel',
        method: 'post',
        opts: { meeting_id: meetingId }
      });
      const meetings = await this.list();
      return { meetings, current: meetings.find(item => item.id === meetingId) ?? current };
    },
    async execute(meetingId, sessionId) {
      await fetchApiPayload({
        url: '/meetings/execute',
        method: 'post',
        opts: { meeting_id: meetingId, session_id: sessionId }
      });
    }
  };
}
