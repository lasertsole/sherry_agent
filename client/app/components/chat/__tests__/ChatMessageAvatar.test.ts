/**
 * The middle-column chat avatar must never render a broken-image icon when the
 * role's avatar URL cannot be resolved (missing file on disk, stale /avatar/...
 * path). An empty src or an <img> load error both fall back to the neutral
 * placeholder silhouette, and a later src change re-arms the normal URL.
 */
import { describe, it, expect } from 'vitest';
import { mount } from '@vue/test-utils';
import ChatMessageAvatar from '../ChatMessageAvatar.vue';
import { DEFAULT_PLACEHOLDER_AVATAR } from '~/composables/defaultCharacter';

function mountAvatar(src: string) {
  return mount(ChatMessageAvatar, { props: { src, alt: 'Sherry', hidden: false } });
}

describe('ChatMessageAvatar', () => {
  it('renders the placeholder when src is empty', () => {
    const wrapper = mountAvatar('');
    expect(wrapper.get('img').attributes('src')).toBe(DEFAULT_PLACEHOLDER_AVATAR);
  });

  it('renders the configured avatar src when present', () => {
    const wrapper = mountAvatar('/avatar/sherry.jpg');
    expect(wrapper.get('img').attributes('src')).toBe('/avatar/sherry.jpg');
  });

  it('falls back to the default placeholder when the avatar fails to load', async () => {
    const wrapper = mountAvatar('/avatar/missing.png');
    await wrapper.get('img').trigger('error');
    expect(wrapper.get('img').attributes('src')).toBe(DEFAULT_PLACEHOLDER_AVATAR);
  });

  it('does not loop when the placeholder itself fails to load', async () => {
    const wrapper = mountAvatar('/avatar/missing.png');
    await wrapper.get('img').trigger('error');
    await wrapper.get('img').trigger('error');
    expect(wrapper.get('img').attributes('src')).toBe(DEFAULT_PLACEHOLDER_AVATAR);
  });

  it('re-arms the new src when the role avatar changes after a failure', async () => {
    const wrapper = mountAvatar('/avatar/missing.png');
    await wrapper.get('img').trigger('error');
    expect(wrapper.get('img').attributes('src')).toBe(DEFAULT_PLACEHOLDER_AVATAR);

    await wrapper.setProps({ src: '/avatar/new-avatar.png' });
    expect(wrapper.get('img').attributes('src')).toBe('/avatar/new-avatar.png');

    await wrapper.setProps({ src: '' });
    expect(wrapper.get('img').attributes('src')).toBe(DEFAULT_PLACEHOLDER_AVATAR);
  });
});
