import dayjs from 'dayjs';
import customParseFormat from 'dayjs/plugin/customParseFormat';

// This plugin must be registered before strings in custom formats can be parsed
dayjs.extend(customParseFormat);

/**
 * Elapsed time since a start timestamp (epoch ms), as `mm:ss` or `h:mm:ss`.
 * The ticking value comes from the caller (it re-renders on its own interval).
 * @param startedAtMs Epoch milliseconds, or null/undefined when it never started.
 * @param nowMs Current time in epoch milliseconds.
 */
export function formatElapsed(startedAtMs: number | null | undefined, nowMs: number): string {
  if (startedAtMs == null || Number.isNaN(Number(startedAtMs))) return '--:--';
  const seconds = Math.max(0, Math.floor((nowMs - Number(startedAtMs)) / 1000));
  const s = seconds % 60;
  const m = Math.floor(seconds / 60) % 60;
  const h = Math.floor(seconds / 3600);
  const pad = (n: number) => String(n).padStart(2, '0');
  return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
}

/**
 * A tool's measured execution time, ZCode's `formatDuration` rules:
 * `<1s → "850ms"`, `<10s → "1.2s"`, otherwise whole seconds `"12s"`.
 * Language-independent by design (only the surrounding labels are i18n).
 * @param durationMs Milliseconds, or null/undefined/negative when unknown.
 * @returns The formatted duration, or '' when unknown (callers render nothing).
 */
export function formatToolDuration(durationMs: number | null | undefined): string {
  if (durationMs == null || Number.isNaN(Number(durationMs)) || durationMs < 0) return '';
  const ms = Math.round(Number(durationMs));
  if (ms < 1000) return `${ms}ms`;
  if (ms < 10000) return `${(ms / 1000).toFixed(1)}s`;
  return `${Math.round(ms / 1000)}s`;
}

/**
 * Convert a session/message time string into a target display format.
 *
 * Two source formats reach the sidebar and the chat bubble:
 * - Backend `/sessions` / message rows: compact 14-digit `YYYYMMDDHHmmss`;
 * - Locally cached session placeholders (created before the backend has any
 *   message row, e.g. a brand-new empty session or a side-chat child): the
 *   human-readable `YYYY-MM-DD HH:mm` written by `persona-catalog.ts` and
 *   `use-side-chat.ts`.
 *
 * `sessionFilter.parseSessionCreateTime()` already accepts both shapes for
 * date filtering; the display formatter must too, otherwise every local
 * placeholder renders as "Created: " with a blank tail.
 *
 * @param timeStr Compact 14-digit or `YYYY-MM-DD HH:mm` string
 * @param format The desired output format, e.g. 'YYYY-MM-DD HH:mm:ss'
 * @returns The formatted time string, or an empty string when the input is invalid
 */
export const formatCompactTimeString = (timeStr: string | number, format: string = 'YYYY-MM-DD HH:mm'): string => {
  if (!timeStr) return '';

  // Normalize to a string and trim leading/trailing whitespace
  const str = String(timeStr).trim();

  // Backend contract: standard 14-digit, all-numeric compact string.
  if (str.length === 14 && !isNaN(Number(str))) {
    // Pass the second argument 'YYYYMMDDHHmmss' to explicitly tell dayjs how to
    // break this string apart (non-strict: out-of-range fields roll over).
    const date = dayjs(str, 'YYYYMMDDHHmmss');
    return date.isValid() ? date.format(format) : '';
  }

  // Local placeholder contract: `YYYY-MM-DD HH:mm`. Parse in STRICT mode so a
  // malformed/partial string is rejected instead of silently rolling over.
  // Live chat rows use Date.toISOString(); older cached rows can include seconds.
  const local = /^\d{4}-\d{2}-\d{2}T/.test(str)
    ? dayjs(str)
    : dayjs(str, ['YYYY-MM-DD HH:mm', 'YYYY-MM-DD HH:mm:ss'], true);
  return local.isValid() ? local.format(format) : '';
};

/** Which i18n template a relative timestamp needs (the count carries the number). */
export type RelativeTimeKind = 'justNow' | 'minutes' | 'hours' | 'days' | 'date';

export interface RelativeTimeParts {
  kind: RelativeTimeKind;
  count: number;
  /** Parsed epoch milliseconds, used by the caller for the absolute-date fallback. */
  timestamp: number;
}

/**
 * Break a session timestamp into a language-neutral relative-time model.
 *
 * The component owns the wording (`history.time*` keys), so the four locales
 * can use their own grammar instead of string-concatenating an English suffix.
 * Three input shapes are accepted: the backend's 14-digit compact string, the
 * locally cached `YYYY-MM-DD HH:mm`, and ISO. Future timestamps clamp to "just
 * now" rather than rendering a negative count.
 *
 * @param timestamp Session creation/activity time; blank or unparseable -> null.
 * @param now Current epoch milliseconds (injectable for deterministic tests).
 * @returns The relative-time model, or null when the timestamp is unusable.
 */
export function relativeTimeParts(
  timestamp: string | number | null | undefined,
  now: number = Date.now()
): RelativeTimeParts | null {
  if (timestamp == null || timestamp === '') return null;
  let epoch: number;
  if (typeof timestamp === 'number') {
    epoch = timestamp;
  } else {
    const str = timestamp.trim();
    if (!str) return null;
    if (/^\d{14}$/.test(str)) {
      // Strict: a malformed compact string (month 13, day 32, …) must not roll
      // over into a believable future/past date.
      const compact = dayjs(str, 'YYYYMMDDHHmmss', true);
      if (!compact.isValid()) return null;
      epoch = compact.valueOf();
    } else {
      const local = dayjs(str, 'YYYY-MM-DD HH:mm', true);
      const parsed = local.isValid() ? local : dayjs(str);
      if (!parsed.isValid() || /^\d+$/.test(str)) return null;
      epoch = parsed.valueOf();
    }
  }
  if (!Number.isFinite(epoch)) return null;

  const diff = Math.max(0, now - epoch);
  const minutes = Math.floor(diff / 60_000);
  if (minutes < 1) return { kind: 'justNow', count: 0, timestamp: epoch };
  if (minutes < 60) return { kind: 'minutes', count: minutes, timestamp: epoch };
  const hours = Math.floor(diff / 3_600_000);
  if (hours < 24) return { kind: 'hours', count: hours, timestamp: epoch };
  const days = Math.floor(diff / 86_400_000);
  if (days < 30) return { kind: 'days', count: days, timestamp: epoch };
  return { kind: 'date', count: days, timestamp: epoch };
}

/** Session title length cap (counted in Unicode code points; CJK and Latin each count as 1) */
export const SESSION_TITLE_MAX_LENGTH = 30;

/**
 * Session title validity: ≤30 characters, allowing only letters (any language,
 * including Chinese/Japanese/Korean), digits, whitespace, and the three safe symbols
 * `.` `_` `-` (allowlist-based).
 * Blocks `< > " ' & ; / \` and other characters usable for XSS/injection at the input
 * side — the render layer's `{{ }}` interpolation escapes on its own, and this check
 * serves as defense in depth, guaranteeing titles never carry a payload in any
 * scenario (including possible future v-html / native DOM concatenation).
 */
const SESSION_TITLE_RE = new RegExp(`^[\\p{L}\\p{N}\\s._-]{1,${SESSION_TITLE_MAX_LENGTH}}$`, 'u');

export function isValidSessionTitle(title: string): boolean {
  return SESSION_TITLE_RE.test(title.trim());
}
