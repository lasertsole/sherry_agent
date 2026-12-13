/**
 * Recovery: a corrupt localStorage mirror of an app flag must fall through to
 * the Dexie row instead of throwing (the flag controls first-run flows).
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';

const db = vi.hoisted(() => ({
  readAppFlag: vi.fn(),
  writeAppFlag: vi.fn(async () => undefined)
}));

vi.mock('@/composables/db', () => ({
  readAppFlag: db.readAppFlag,
  writeAppFlag: db.writeAppFlag
}));

import { getAppFlag } from '../use-app-flags';
import { cover } from './helpers/recovery-coverage';

beforeEach(() => {
  window.localStorage.clear();
  db.readAppFlag.mockReset().mockResolvedValue(undefined);
});

describe('recovery: app flag mirror', () => {
  it('falls back to the Dexie row when the mirror holds invalid JSON', async () => {
    window.localStorage.setItem('appFlag:onboarding_completed', '{broken');
    db.readAppFlag.mockResolvedValue(true);

    await expect(getAppFlag<boolean>('onboarding_completed')).resolves.toBe(true);
    expect(db.readAppFlag).toHaveBeenCalledWith('onboarding_completed');

    cover('frontend.appflag.corrupt_mirror_fallback', {
      layer: 'frontend',
      fault: 'corrupt JSON in the localStorage mirror of an app flag',
      expected: 'ignore the mirror and read the Dexie row'
    });
  });

  it('reads as undefined (never throws) when both stores are broken', async () => {
    window.localStorage.setItem('appFlag:onboarding_completed', '{broken');
    db.readAppFlag.mockRejectedValue(new Error('indexeddb blocked'));

    await expect(getAppFlag('onboarding_completed')).resolves.toBeUndefined();
  });
});
