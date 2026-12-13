/**
 * Short-TTL upload dedupe over the REAL Dexie singleton (fake-indexeddb).
 *
 * `import 'fake-indexeddb/auto'` MUST stay first: `../db` creates the Dexie
 * singleton at module scope. The DB is wiped and reopened per test (Dexie 4
 * refuses to auto-reopen after `delete()`).
 */
import 'fake-indexeddb/auto';
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { db } from '../db';
import { UPLOAD_CACHE_TTL_MS, uploadWithCache } from '../bridge/upload-cache';

beforeEach(async () => {
  await db.delete();
  await db.open();
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const okResponse = (json: unknown) => ({ ok: true, status: 200, json: async () => json }) as unknown as Response;

async function sha256Hex(bytes: Uint8Array): Promise<string> {
  const digest = await crypto.subtle.digest('SHA-256', bytes);
  return Array.from(new Uint8Array(digest))
    .map(byte => byte.toString(16).padStart(2, '0'))
    .join('');
}

describe('uploadWithCache', () => {
  it('reuses the URL for byte-identical payloads inside the TTL', async () => {
    const fetchMock = vi.fn().mockResolvedValue(okResponse({ success: true, url: 'http://x/i.png' }));
    vi.stubGlobal('fetch', fetchMock);
    const bytes = new TextEncoder().encode('same image');

    const first = await uploadWithCache(bytes, 'image', 's1', 'image/png');
    const second = await uploadWithCache(bytes.slice(), 'image', 's1', 'image/png');

    expect(first).toBe('http://x/i.png');
    expect(second).toBe(first);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('uploads different bytes separately', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(okResponse({ success: true, url: 'http://x/a.png' }))
      .mockResolvedValueOnce(okResponse({ success: true, url: 'http://x/b.png' }));
    vi.stubGlobal('fetch', fetchMock);

    const first = await uploadWithCache(new TextEncoder().encode('one'), 'image', 's1', 'image/png');
    const second = await uploadWithCache(new TextEncoder().encode('two'), 'image', 's1', 'image/png');

    expect([first, second]).toEqual(['http://x/a.png', 'http://x/b.png']);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it('re-uploads after the cached row expires', async () => {
    const bytes = new TextEncoder().encode('expired');
    const hash = await sha256Hex(bytes);
    await db.uploadCache.put({
      sha256: hash,
      url: 'http://x/stale.png',
      session_id: 's1',
      created_at: Date.now() - UPLOAD_CACHE_TTL_MS - 1
    });
    const fetchMock = vi.fn().mockResolvedValue(okResponse({ success: true, url: 'http://x/fresh.png' }));
    vi.stubGlobal('fetch', fetchMock);

    const url = await uploadWithCache(bytes, 'image', 's1', 'image/png');

    expect(url).toBe('http://x/fresh.png');
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const rows = await db.uploadCache.where('sha256').equals(hash).toArray();
    expect(rows.map(row => row.url)).toEqual(['http://x/fresh.png']);
  });

  it('does not cache a failed upload', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce({ ok: false, status: 500, json: async () => ({}) })
      .mockResolvedValueOnce(okResponse({ success: true, url: 'http://x/retry.png' }));
    vi.stubGlobal('fetch', fetchMock);
    const bytes = new TextEncoder().encode('retry');

    await expect(uploadWithCache(bytes, 'image', 's1', 'image/png')).rejects.toThrow('HTTP 500');
    await expect(uploadWithCache(bytes, 'image', 's1', 'image/png')).resolves.toBe('http://x/retry.png');
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });
});

// ── recovery matrix: upload cache + resume ──────────────────────────────────
import { cover as coverRecovery } from './helpers/recovery-coverage';

describe('recovery: upload cache is best-effort and resumable', () => {
  it('uploads despite a broken IndexedDB cache', async () => {
    vi.spyOn(db.uploadCache, 'where').mockImplementation(() => {
      throw new Error('blocked');
    });
    vi.spyOn(db.uploadCache, 'add').mockRejectedValue(new Error('quota exceeded'));
    vi.spyOn(db.uploadCache, 'update').mockRejectedValue(new Error('quota exceeded'));
    const fetchMock = vi.fn().mockResolvedValue(okResponse({ success: true, url: 'http://x/i.png' }));
    vi.stubGlobal('fetch', fetchMock);

    const url = await uploadWithCache(new TextEncoder().encode('bytes'), 'image', 's1', 'image/png');

    expect(url).toBe('http://x/i.png');
    expect(fetchMock).toHaveBeenCalledTimes(1);
    coverRecovery('frontend.upload.cache_fail_open', {
      layer: 'frontend',
      fault: 'every Dexie upload-cache operation rejects',
      expected: 'the upload still succeeds with one network attempt'
    });
  });

  it('resumes an interrupted upload recorded in the cache', async () => {
    const bytes = new TextEncoder().encode('resume me');
    const hash = await sha256Hex(bytes);
    await db.uploadCache.add({
      sha256: hash,
      url: '',
      session_id: 's1',
      created_at: Date.now(),
      file_name: 'i.png',
      total_chunks: 1,
      upload_id: 'u1',
      status: 'uploading'
    } as never);
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/upload/status')) {
        return okResponse({ ok: true, received_chunks: 1, total_chunks: 1 });
      }
      if (url.includes('/upload/complete')) {
        return okResponse({ ok: true, url: 'http://x/resumed.png' });
      }
      throw new Error(`unexpected ${url}`);
    });
    vi.stubGlobal('fetch', fetchMock);

    const url = await uploadWithCache(bytes, 'image', 's1', 'image/png');

    expect(url).toBe('http://x/resumed.png');
    expect(fetchMock.mock.calls.some(([input]) => String(input).includes('/upload/status'))).toBe(true);
    coverRecovery('frontend.upload.resume_after_reload', {
      layer: 'frontend',
      fault: 'reload left an upload row in status=uploading with an upload_id',
      expected: 'resume from /upload/status instead of beginning a new upload'
    });
  });
});
