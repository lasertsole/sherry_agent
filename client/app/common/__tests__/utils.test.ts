import { describe, it, expect } from 'vitest';
import { formatCompactTimeString, formatToolDuration, relativeTimeParts } from '../utils';

describe('formatCompactTimeString', () => {
  it('renders the default YYYY-MM-DD HH:mm from a 14-digit compact string (minutes, not seconds)', () => {
    // Regression guard: the default format used to be 'YYYY-MM-DD HH:ss',
    // which rendered the SECONDS in the minutes' position ("20:04" for
    // 20:14:04) on every ChatBox message label.
    expect(formatCompactTimeString('20260901201404')).toBe('2026-09-01 20:14');
  });

  it('formats midnight-crossing timestamps correctly', () => {
    expect(formatCompactTimeString('20260907000650')).toBe('2026-09-07 00:06');
  });

  it('shows the local clock for live and cached message timestamps', () => {
    const live = new Date(2026, 11, 25, 14, 28, 51).toISOString();
    expect(formatCompactTimeString(live, 'HH:mm')).toBe('14:28');
    expect(formatCompactTimeString('2026-12-25 14:28:51', 'HH:mm')).toBe('14:28');
  });

  it('honors a custom format', () => {
    expect(formatCompactTimeString('20260901201404', 'YYYY/MM/DD HH:mm:ss')).toBe('2026/09/01 20:14:04');
  });

  it('returns an empty string for malformed input (empty / wrong length / non-numeric)', () => {
    expect(formatCompactTimeString('')).toBe('');
    expect(formatCompactTimeString('2026090120140')).toBe('');
    expect(formatCompactTimeString('2026090120140a')).toBe('');
    // NOTE: out-of-range fields are NOT rejected — dayjs rolls them over
    // (month 13 → next January), so '20261301201404' → '2027-01-01 20:14'.
  });

  it('renders a locally cached placeholder time (YYYY-MM-DD HH:mm) instead of blank', () => {
    // Regression guard: brand-new empty sessions / side-chat children are cached
    // locally as `YYYY-MM-DD HH:mm` before the backend has a message row. The
    // display formatter used to accept only 14-digit compact strings, so these
    // sessions rendered as "Created: " with a blank tail.
    expect(formatCompactTimeString('2026-11-29 23:22')).toBe('2026-11-29 23:22');
  });

  it('reformats a local placeholder time into the locale format', () => {
    expect(formatCompactTimeString('2026-11-29 23:22', 'YYYY/MM/DD HH:mm')).toBe('2026/11/29 23:22');
    expect(formatCompactTimeString('2026-11-29 23:22', 'MM/DD/YYYY HH:mm')).toBe('11/29/2026 23:22');
  });

  it('rejects malformed local placeholder strings in strict mode', () => {
    expect(formatCompactTimeString('2026-13-99 99:99')).toBe('');
    expect(formatCompactTimeString('2026-11-29')).toBe('');
    expect(formatCompactTimeString('not a date')).toBe('');
  });
});

describe('formatToolDuration (ZCode formatDuration rules)', () => {
  it('renders sub-second values in milliseconds', () => {
    expect(formatToolDuration(0)).toBe('0ms');
    expect(formatToolDuration(850)).toBe('850ms');
    expect(formatToolDuration(999)).toBe('999ms');
  });

  it('renders one decimal below ten seconds', () => {
    expect(formatToolDuration(1000)).toBe('1.0s');
    expect(formatToolDuration(1234)).toBe('1.2s');
    expect(formatToolDuration(9949)).toBe('9.9s');
  });

  it('renders whole seconds from ten up', () => {
    expect(formatToolDuration(12345)).toBe('12s');
    expect(formatToolDuration(60_400)).toBe('60s');
  });

  it('renders nothing when the duration is unknown', () => {
    // The card must show no badge at all on a HITL denial or an old row —
    // never a fake "0ms".
    expect(formatToolDuration(null)).toBe('');
    expect(formatToolDuration(undefined)).toBe('');
    expect(formatToolDuration(Number.NaN)).toBe('');
    expect(formatToolDuration(-5)).toBe('');
  });
});

describe('relativeTimeParts', () => {
  const NOW = new Date('2026-06-17T12:00:00').valueOf();

  it('accepts the compact, local-placeholder and ISO shapes', () => {
    expect(relativeTimeParts('20260617115930', NOW)?.kind).toBe('justNow');
    expect(relativeTimeParts('2026-06-17 11:30', NOW)).toMatchObject({ kind: 'minutes', count: 30 });
    expect(relativeTimeParts('2026-06-17T11:00:00', NOW)).toMatchObject({ kind: 'hours', count: 1 });
  });

  it('walks through minutes, hours, days and the absolute-date fallback', () => {
    expect(relativeTimeParts('20260617114500', NOW)).toMatchObject({ kind: 'minutes', count: 15 });
    expect(relativeTimeParts('20260617090000', NOW)).toMatchObject({ kind: 'hours', count: 3 });
    expect(relativeTimeParts('20260615120000', NOW)).toMatchObject({ kind: 'days', count: 2 });
    expect(relativeTimeParts('20260501120000', NOW)?.kind).toBe('date');
  });

  it('clamps future timestamps and rejects unparseable input', () => {
    expect(relativeTimeParts('20260617130000', NOW)?.kind).toBe('justNow');
    expect(relativeTimeParts('', NOW)).toBeNull();
    expect(relativeTimeParts('not-a-date', NOW)).toBeNull();
    expect(relativeTimeParts('20261321004725', NOW)).toBeNull();
  });
});
