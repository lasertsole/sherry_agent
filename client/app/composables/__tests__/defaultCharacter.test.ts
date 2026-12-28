import { describe, it, expect } from 'vitest';
import {
  DEFAULT_USER_AVATAR,
  DEFAULT_AI_AVATAR,
  DEFAULT_USER_NAME,
  DEFAULT_AI_NAME,
  DEFAULT_CHARACTER
} from '../defaultCharacter';

describe('defaultCharacter constants', () => {
  it('exposes the neutral placeholder avatar served from the frontend public/ dir', () => {
    expect(DEFAULT_USER_AVATAR).toBe('/avatar/default.svg');
    expect(DEFAULT_AI_AVATAR).toBe('/avatar/default.svg');
  });

  it('carries blank default display names (Pure names nobody)', () => {
    expect(DEFAULT_USER_NAME).toBe('');
    expect(DEFAULT_AI_NAME).toBe('');
  });

  it('assembles the full DEFAULT_CHARACTER snapshot with matching fields', () => {
    expect(DEFAULT_CHARACTER).toEqual({
      userName: DEFAULT_USER_NAME,
      userAvatar: DEFAULT_USER_AVATAR,
      aiName: DEFAULT_AI_NAME,
      aiAvatar: DEFAULT_AI_AVATAR
    });
  });
});
