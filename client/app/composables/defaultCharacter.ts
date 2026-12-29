/**
 * Built-in default character display info (avatar + name).
 *
 * The Pure built-in names nobody and ships no persona avatar: all defaults point
 * to the neutral placeholder (`/avatar/default.svg`), so new sessions render
 * without a character persona.
 */

/** Structure of the built-in default character info (same as `CachedCharacter` minus `session_id`). */
export interface DefaultCharacterInfo {
  userName: string;
  /** base64 data URL or the `/avatar/xxx.jpg` relative URL (default) */
  userAvatar: string;
  aiName: string;
  /** base64 data URL or the `/avatar/xxx.jpg` relative URL (default) */
  aiAvatar: string;
}

/** User default avatar relative URL (neutral placeholder). */
export const DEFAULT_USER_AVATAR = '/avatar/default.svg';

/** Assistant default avatar relative URL (neutral placeholder). */
export const DEFAULT_AI_AVATAR = '/avatar/default.svg';

/**
 * Neutral placeholder avatar (`client/public/avatar/default.svg`): the gray
 * head-and-shoulders silhouette a phone shows for an unknown caller.
 *
 * Every render site falls back to it when a role has no avatar of its own — an
 * EMPTY avatar field means "no avatar", never "no image": the role tab's reset
 * button clears the field to it, and the Pure preset carries empty avatars so
 * the plain assistant shows the placeholder on both sides.
 */
export const DEFAULT_PLACEHOLDER_AVATAR = '/avatar/default.svg';

/** User default name (blank: nobody is named in the Pure built-in). */
export const DEFAULT_USER_NAME = '';

/** Assistant default name (blank: nobody is named in the Pure built-in). */
export const DEFAULT_AI_NAME = '';

/** Built-in default character info. */
export const DEFAULT_CHARACTER: DefaultCharacterInfo = {
  userName: DEFAULT_USER_NAME,
  userAvatar: DEFAULT_USER_AVATAR,
  aiName: DEFAULT_AI_NAME,
  aiAvatar: DEFAULT_AI_AVATAR
};
