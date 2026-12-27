/** Team registry store: mock CRUD + host context + session binding shape. */
import { describe, it, expect, beforeEach } from 'vitest';
import { setActivePinia, createPinia } from 'pinia';
import { useTeamRegistryStore } from '../team-registry';

describe('stores/team-registry — mock CRUD', () => {
  beforeEach(() => setActivePinia(createPinia()));

  it('loads the seeded team in mock mode', async () => {
    const store = useTeamRegistryStore();
    await store.loadAll();
    expect(store.teams.length).toBeGreaterThan(0);
    expect(store.loading).toBe(false);
    expect(store.error).toBeNull();
  });

  it('creates, updates and removes a team', async () => {
    const store = useTeamRegistryStore();
    await store.loadAll();
    const config = store.newConfig();
    config.name = 'qa-team';
    config.members = ['reviewer-expert'];
    await store.create(config);
    expect(store.byName.has('qa-team')).toBe(true);

    await store.update('qa-team', { description: 'updated' });
    expect(store.byName.get('qa-team')?.description).toBe('updated');

    await store.remove('qa-team');
    expect(store.byName.has('qa-team')).toBe(false);
  });

  it('idempotent create does not duplicate a name', async () => {
    const store = useTeamRegistryStore();
    await store.loadAll();
    const config = store.newConfig();
    config.name = 'web-team';
    await store.create(config);
    expect(store.teams.filter(team => team.name === 'web-team')).toHaveLength(1);
  });

  it('returns a deterministic host context in mock mode', async () => {
    const store = useTeamRegistryStore();
    await store.loadAll();
    const ctx = await store.hostContext('web-team');
    expect(ctx?.team).toBe('web-team');
    expect(ctx?.members.length).toBe(2);
    expect(ctx?.missing).toEqual([]);
  });

  it('does not bind a session while in mock mode', async () => {
    const store = useTeamRegistryStore();
    await store.loadAll();
    expect(await store.bindSession('s1', 'web-team')).toBe(false);
  });
});
