/**
 * Trajectory ledger bridge calls.
 *
 * @module bridge/session-trajectory
 */

/** One row of the session's trajectory ledger (`GET /sessions/{sid}/trajectory`). */
export interface TrajectoryEvent {
  event_id: string;
  turn_id: string;
  seq: number;
  /** Local time, second precision, no timezone suffix. */
  ts: string;
  kind: string;
  is_error: boolean;
  summary: string;
  payload: Record<string, unknown>;
}

/**
 * Read the session's trajectory ledger, newest events first on the wire (the
 * store orders by seq; the panel re-sorts by `(ts, seq, event_id)`).
 *
 * A failed request returns `null` so the panel can distinguish a read failure
 * from a session that genuinely has no events; an empty ledger is `[]`.
 * @param sessionId Session whose ledger to read.
 * @param opts turn filter / pagination.
 * @param opts.turnId
 * @param opts.limit
 * @param opts.offset
 */
export async function fetchTrajectory(
  sessionId: string,
  opts: { turnId?: string; limit?: number; offset?: number } = {}
): Promise<TrajectoryEvent[] | null> {
  const params = new URLSearchParams();
  if (opts.turnId) params.set('turn_id', opts.turnId);
  params.set('limit', String(opts.limit ?? 500));
  params.set('offset', String(opts.offset ?? 0));
  const res = await fetchApiPayload<{ events?: TrajectoryEvent[] } | null>({
    url: `/sessions/${encodeURIComponent(sessionId)}/trajectory?${params.toString()}`,
    method: 'get'
  });
  if (res === null) return null;
  return Array.isArray(res.events) ? res.events : [];
}
