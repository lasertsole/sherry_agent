import { describe, it, expect } from 'vitest';
import {
  parseSessionCreateTime,
  matchesSessionFilter,
  filterSessions,
  sortPinnedFirst,
  groupSessionsByProject
} from '../sessionFilter';

/** Local placeholder session format (the format written by SessionSidebar.handleCreateSession) */
const LOCAL_FORMAT = 'YYYY-MM-DD HH:mm';

/**
 * Constructs a minimal session record (fields relevant to SessionRecord filtering)
 * @param title
 * @param createTime
 */
function makeSession(title: string, createTime: string) {
  return { id: `${title}-${createTime}`, title, createTime };
}

describe('parseSessionCreateTime', () => {
  it('parses the compact 14-digit server format (YYYYMMDDHHmmss)', () => {
    const parsed = parseSessionCreateTime('20260621004725');
    expect(parsed).not.toBeNull();
    expect(parsed!.format('YYYY-MM-DD HH:mm:ss')).toBe('2026-06-21 00:47:25');
  });

  it('parses the local placeholder format (YYYY-MM-DD HH:mm)', () => {
    const parsed = parseSessionCreateTime('2026-06-21 00:47');
    expect(parsed).not.toBeNull();
    expect(parsed!.format(LOCAL_FORMAT)).toBe('2026-06-21 00:47');
  });

  it('falls back to tolerant ISO parsing', () => {
    const parsed = parseSessionCreateTime('2026-06-21T08:30:00');
    expect(parsed).not.toBeNull();
    expect(parsed!.format('YYYY-MM-DD HH:mm')).toBe('2026-06-21 08:30');
  });

  it('returns null for invalid or empty input', () => {
    expect(parseSessionCreateTime('')).toBeNull();
    expect(parseSessionCreateTime('not-a-date')).toBeNull();
    expect(parseSessionCreateTime('20261321004725')).toBeNull(); // 13th month in compact format
  });
});

describe('matchesSessionFilter', () => {
  const item = makeSession('Detective Notes', '20260621004725');

  it('matches case-insensitively on title and trims the keyword', () => {
    expect(matchesSessionFilter(item, 'detective', null)).toBe(true);
    expect(matchesSessionFilter(item, 'DETECTIVE', null)).toBe(true);
    expect(matchesSessionFilter(item, '  detective  ', null)).toBe(true);
    expect(matchesSessionFilter(item, 'missing', null)).toBe(false);
  });

  it('treats empty/whitespace keyword as no keyword filter', () => {
    expect(matchesSessionFilter(item, '', null)).toBe(true);
    expect(matchesSessionFilter(item, '   ', null)).toBe(true);
  });

  it('matches within the full [start, end] day range inclusively', () => {
    const range = [new Date(2026, 5, 20), new Date(2026, 5, 22)];
    expect(matchesSessionFilter(item, '', range)).toBe(true);
    // Boundary: the session's creation day at 00:00 and 23:59:59.999 must both be included.
    expect(matchesSessionFilter(makeSession('t', '20260620000000'), '', range)).toBe(true);
    expect(matchesSessionFilter(makeSession('t', '20260622235959'), '', range)).toBe(true);
    expect(matchesSessionFilter(makeSession('t', '20260619235959'), '', range)).toBe(false);
    expect(matchesSessionFilter(makeSession('t', '20260623000000'), '', range)).toBe(false);
  });

  it('combines keyword AND date range', () => {
    const range = [new Date(2026, 5, 21), new Date(2026, 5, 21)];
    expect(matchesSessionFilter(item, 'detective', range)).toBe(true);
    // Date hits but keyword misses -> excluded.
    expect(matchesSessionFilter(item, 'missing', range)).toBe(false);
    // Keyword hits but date misses -> excluded.
    expect(matchesSessionFilter(makeSession('Detective Notes', '20250101000000'), 'detective', range)).toBe(false);
  });

  it('treats a partial range [start] as lower-bound only', () => {
    const range = [new Date(2026, 5, 21)];
    expect(matchesSessionFilter(item, '', range)).toBe(true);
    expect(matchesSessionFilter(makeSession('t', '20250101000000'), '', range)).toBe(false);
  });

  it('excludes unparseable createTime only when a date filter is active', () => {
    const unparseable = makeSession('t', 'garbage');
    expect(matchesSessionFilter(unparseable, '', null)).toBe(true);
    expect(matchesSessionFilter(unparseable, 't', null)).toBe(true);
    expect(matchesSessionFilter(unparseable, '', [new Date(2026, 5, 21)])).toBe(false);
  });

  it('passes through when range is null or contains no valid dates', () => {
    expect(matchesSessionFilter(item, '', null)).toBe(true);
    expect(matchesSessionFilter(item, '', [])).toBe(true);
    expect(matchesSessionFilter(item, '', [null as unknown as Date])).toBe(true);
  });
});

describe('filterSessions', () => {
  const list = [
    makeSession('Detective Notes', '20260621004725'),
    makeSession('Diary 6月', '2026-06-21 00:47'),
    makeSession('Old memory', '20250101000000'),
    makeSession('Broken', 'garbage')
  ];

  it('returns the same list reference when no filters are active', () => {
    expect(filterSessions(list, '', null)).toBe(list);
    expect(filterSessions(list, '   ', [])).toBe(list);
  });

  it('filters by keyword only', () => {
    expect(filterSessions(list, 'detective', null)).toEqual([list[0]]);
    // Both createTime formats are irrelevant to keyword filtering by date semantics; here title matching is verified.
    expect(filterSessions(list, '6月', null)).toEqual([list[1]]);
  });

  it('filters by date range only (mixed createTime formats)', () => {
    const range = [new Date(2026, 5, 21), new Date(2026, 5, 21)];
    expect(filterSessions(list, '', range)).toEqual([list[0], list[1]]);
  });

  it('combines keyword AND date range', () => {
    const range = [new Date(2026, 5, 21), new Date(2026, 5, 21)];
    expect(filterSessions(list, 'detective', range)).toEqual([list[0]]);
    expect(filterSessions(list, 'old', range)).toEqual([]);
  });
});

describe('sortPinnedFirst', () => {
  const rows = [
    makeSession('a', '2026-06-21 00:01'),
    makeSession('b', '2026-06-21 00:02'),
    makeSession('c', '2026-06-21 00:03')
  ];

  it('moves pinned rows first and keeps the order inside each group', () => {
    const sorted = sortPinnedFirst(rows, [rows[2]!.id, rows[0]!.id]);

    expect(sorted.map(row => row.title)).toEqual(['a', 'c', 'b']);
  });

  it('returns the same array reference when nothing is pinned', () => {
    expect(sortPinnedFirst(rows, [])).toBe(rows);
    expect(sortPinnedFirst(rows, ['missing'])).toBe(rows);
  });
});

describe('groupSessionsByProject', () => {
  const row = (id: string, projectDir: string | undefined, createTime: string) => ({
    ...makeSession(id, createTime),
    projectDir
  });

  it('groups by the leaf directory name and sorts newest activity first', () => {
    const groups = groupSessionsByProject(
      [
        row('old', 'C:\\work\\sherry_agent', '20260101090000'),
        row('new', '/work/sherry_agent', '20260601090000'),
        row('other', '/work/other', '20260301090000')
      ],
      'Ungrouped'
    );

    expect(groups).toHaveLength(2);
    expect(groups[0]!.name).toBe('sherry_agent');
    expect(groups[0]!.sessions.map(s => s.id)).toEqual(['new-20260601090000', 'old-20260101090000']);
    expect(groups[1]!.name).toBe('other');
  });

  it('puts unbound sessions into a single ungrouped bucket', () => {
    const groups = groupSessionsByProject(
      [row('a', '', '20260601090000'), row('b', undefined, '20260602090000')],
      '未分组项目'
    );
    expect(groups).toHaveLength(1);
    expect(groups[0]!.name).toBe('未分组项目');
    expect(groups[0]!.projectDir).toBe('');
  });

  it('merges equal leaf names into one bucket (first full path kept as the key)', () => {
    const groups = groupSessionsByProject(
      [row('a', '/a/tools', '20260601090000'), row('b', '/b/tools', '20260602090000')],
      'Ungrouped'
    );
    expect(groups).toHaveLength(1);
    expect(groups[0]!.name).toBe('tools');
    expect(groups[0]!.sessions.map(s => s.id)).toEqual(['b-20260602090000', 'a-20260601090000']);
  });

  it('orders by creation time when the created sort is requested', () => {
    const withActivity = (id: string, createTime: string, lastTime: string) => ({
      ...makeSession(id, createTime),
      projectDir: '/work/p',
      lastTime
    });
    const groups = groupSessionsByProject(
      [
        // Older session that was active most recently, vs a newer quiet one.
        withActivity('older', '20260101090000', '20260701090000'),
        withActivity('newer', '20260601090000', '20260602090000')
      ],
      'Ungrouped',
      'created'
    );
    expect(groups[0]!.sessions.map(s => s.id)).toEqual(['newer-20260601090000', 'older-20260101090000']);
  });
});
