/**
 * The auth store: status flags, login/logout, account changes, error codes.
 *
 * The store owns no token — the session is an HttpOnly cookie — so what these
 * tests pin is the state machine: status flags drive the guard, a login starts
 * the refresh timer, failures land in `errorCode`/`errorMessage` for the form,
 * and logout drops the user even when the revoke call fails.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { setActivePinia } from 'pinia';
import { createTestingPinia } from '@pinia/testing';
import { useAuthStore } from '@/stores/auth';
import { clearSessionRefresh, hasScheduledRefresh } from '@/composables/use-auth-refresh';

const bridge = vi.hoisted(() => ({
  fetchAuthStatus: vi.fn(),
  loginRequest: vi.fn(),
  logoutRequest: vi.fn(),
  fetchMe: vi.fn(),
  setupAccountRequest: vi.fn(),
  updateAccountRequest: vi.fn(),
  disableAuthRequest: vi.fn(),
  enableAuthRequest: vi.fn(),
  fetchTenants: vi.fn(),
  switchTenantRequest: vi.fn(),
  fetchWsTicket: vi.fn(),
  revokeRememberRequest: vi.fn(),
  fetchAdminUsers: vi.fn(),
  createAdminUserRequest: vi.fn(),
  deleteAdminUserRequest: vi.fn()
}));

vi.mock('~/composables/bridge/auth', () => bridge);

describe('useAuthStore', () => {
  beforeEach(() => {
    setActivePinia(createTestingPinia({ stubActions: false }));
    // Drive the REAL store through the auto-imported symbol (see setup.ts).
    vi.stubGlobal('useAuthStore', () => useAuthStore());
    Object.values(bridge).forEach(fn => fn.mockReset());
    // The scheduler is consumed by the store as a module-bound auto-import, so
    // it is observed through the REAL module's state instead of a stub.
    clearSessionRefresh();
    bridge.fetchAuthStatus.mockResolvedValue({
      authRequired: false,
      authEnabled: false,
      hasAccount: false
    });
  });

  it('applies the status flags and remembers that it checked', async () => {
    const store = useAuthStore();
    expect(store.authRequired).toBeNull();

    await store.checkAuthStatus();

    expect(store.authRequired).toBe(false);
    expect(store.usernameRequired).toBe(false);
    expect(store.checked).toBe(true);
  });

  it('passes the username through when the backend requires one', async () => {
    bridge.fetchAuthStatus.mockResolvedValue({
      authRequired: true,
      authEnabled: true,
      hasAccount: true,
      usernameRequired: true
    });
    bridge.loginRequest.mockResolvedValue({ user: { id: 1 }, expiresIn: 60 });
    const store = useAuthStore();
    await store.checkAuthStatus();

    expect(store.usernameRequired).toBe(true);
    expect(await store.login('hunter2-long', 'alice')).toBe(true);
    expect(bridge.loginRequest).toHaveBeenCalledWith('hunter2-long', 'alice', false);
  });

  it('passes remember through and tracks the persistent session', async () => {
    bridge.loginRequest.mockResolvedValue({ user: { id: 1 }, expiresIn: 60, remember: true });
    const store = useAuthStore();
    expect(await store.login('hunter2-long', 'alice', true)).toBe(true);
    expect(bridge.loginRequest).toHaveBeenCalledWith('hunter2-long', 'alice', true);
    expect(store.rememberEnabled).toBe(true);
  });

  it('caches the probe unless forced', async () => {
    const store = useAuthStore();
    await store.checkAuthStatus();
    await store.checkAuthStatus();
    expect(bridge.fetchAuthStatus).toHaveBeenCalledTimes(1);

    await store.checkAuthStatus(true);
    expect(bridge.fetchAuthStatus).toHaveBeenCalledTimes(2);
  });

  it('a probe that could not be answered decides nothing and stays retryable', async () => {
    // The verdict is UNKNOWN (not "no login required"): the guard must not bounce
    // /login on a failed probe, and the next navigation must probe again.
    bridge.fetchAuthStatus.mockRejectedValue(new Error('offline'));
    const store = useAuthStore();

    await store.checkAuthStatus();

    expect(store.authRequired).toBeNull();
    expect(store.checked).toBe(false);

    bridge.fetchAuthStatus.mockResolvedValue({
      authRequired: true,
      authEnabled: true,
      hasAccount: true
    });
    await store.checkAuthStatus();

    expect(store.authRequired).toBe(true);
    expect(store.checked).toBe(true);
  });

  it('markSessionLost() drops the stale user and demands a login', async () => {
    bridge.fetchAuthStatus.mockResolvedValue({ authRequired: true, authEnabled: true, hasAccount: true });
    bridge.fetchMe.mockResolvedValue({ id: 1, username: 'admin' });
    const store = useAuthStore();
    await store.checkAuthStatus();
    await store.fetchUser();
    expect(store.user?.username).toBe('admin');

    store.markSessionLost();

    expect(store.user).toBeNull();
    expect(store.authRequired).toBe(true);
  });

  it('logs in, stores the user and schedules the rotation', async () => {
    bridge.loginRequest.mockResolvedValue({
      user: { id: 1, username: 'admin' },
      expiresIn: 43200
    });
    const store = useAuthStore();

    expect(await store.login('admin', 'hunter2-long')).toBe(true);

    expect(store.user).toEqual({ id: 1, username: 'admin' });
    expect(store.authRequired).toBe(false);
    expect(hasScheduledRefresh()).toBe(true);
  });

  it('keeps the failure code for the form and schedules nothing', async () => {
    const failure = Object.assign(new Error('invalid username or password'), {
      code: 'invalid_credentials'
    });
    bridge.loginRequest.mockRejectedValue(failure);
    const store = useAuthStore();

    expect(await store.login('admin', 'nope')).toBe(false);

    expect(store.errorCode).toBe('invalid_credentials');
    expect(store.errorMessage).toContain('invalid username or password');
    expect(store.user).toBeNull();
    expect(hasScheduledRefresh()).toBe(false);
  });

  it('drops the session on logout even when the revoke call fails', async () => {
    bridge.loginRequest.mockResolvedValue({ user: { id: 1, username: 'a' }, expiresIn: 60 });
    bridge.logoutRequest.mockRejectedValue(new Error('offline'));
    const store = useAuthStore();
    await store.login('a', 'hunter2-long');

    await store.logout();

    expect(store.user).toBeNull();
    expect(store.authRequired).toBe(true);
    expect(hasScheduledRefresh()).toBe(false);
  });

  it('sets up the first account and marks protection enabled', async () => {
    bridge.setupAccountRequest.mockResolvedValue({ id: 1, username: 'admin' });
    const store = useAuthStore();

    expect(await store.setupAccount('admin', 'hunter2-long')).toBe(true);

    expect(store.hasAccount).toBe(true);
    expect(store.authEnabled).toBe(true);
    expect(store.user?.username).toBe('admin');
  });

  it('surfaces the backend code when a password change is refused', async () => {
    bridge.updateAccountRequest.mockRejectedValue(
      Object.assign(new Error('the current password is incorrect'), { code: 'invalid_password' })
    );
    const store = useAuthStore();

    expect(await store.updateAccount('wrong', undefined, 'brand-new-pass')).toBe(false);
    expect(store.errorCode).toBe('invalid_password');
  });

  it('disables and re-enables protection', async () => {
    bridge.disableAuthRequest.mockResolvedValue(undefined as never);
    bridge.enableAuthRequest.mockResolvedValue(undefined as never);
    const store = useAuthStore();
    store.authEnabled = true;

    expect(await store.disableAuth('hunter2-long')).toBe(true);
    expect(store.authEnabled).toBe(false);
    expect(hasScheduledRefresh()).toBe(false);

    expect(await store.enableAuth('hunter2-long')).toBe(true);
    expect(store.authEnabled).toBe(true);
  });

  it('fetchUser reads the cookie session and clears it when gone', async () => {
    const store = useAuthStore();
    bridge.fetchMe.mockResolvedValueOnce({ id: 2, username: 'b' });
    expect((await store.fetchUser())?.username).toBe('b');

    bridge.fetchMe.mockResolvedValueOnce(null);
    expect(await store.fetchUser()).toBeNull();
    expect(store.user).toBeNull();
  });

  it('loads member cells and switches the active one without a reload in tests', async () => {
    bridge.fetchTenants.mockResolvedValue({
      active: 'team-a',
      tenants: [
        { tenant_id: 'team-a', role: 'owner', cell_status: 'running', is_default: true },
        { tenant_id: 'team-b', role: 'member', cell_status: 'stopped', is_default: false }
      ]
    });
    bridge.switchTenantRequest.mockResolvedValue(undefined);
    const store = useAuthStore();

    await store.loadTenants();

    expect(store.tenants).toHaveLength(2);
    expect(store.activeTenant).toBe('team-a');
    expect(await store.switchTenant('team-b', false)).toBe(true);
    expect(bridge.switchTenantRequest).toHaveBeenCalledWith('team-b');
    expect(store.activeTenant).toBe('team-b');
  });

  it('hides the tenant list on a standalone cell and after logout', async () => {
    bridge.fetchTenants.mockRejectedValue(new Error('not found'));
    const store = useAuthStore();
    await store.loadTenants();
    expect(store.tenants).toEqual([]);

    store.tenants = [{ tenant_id: 'team-a', role: 'owner', cell_status: 'running', is_default: true }];
    store.activeTenant = 'team-a';
    bridge.logoutRequest.mockResolvedValue(undefined);
    await store.logout();
    expect(store.tenants).toEqual([]);
    expect(store.activeTenant).toBe('');
  });

  it('clearError empties the rendered failure', async () => {
    const store = useAuthStore();
    store.errorCode = 'x';
    store.errorMessage = 'y';

    store.clearError();

    expect(store.errorCode).toBeNull();
    expect(store.errorMessage).toBeNull();
  });

  it('revokes persistent auto-login and clears the local flag without dropping the session', async () => {
    const store = useAuthStore();
    store.rememberEnabled = true;
    store.user = { id: 1, username: 'admin' };
    bridge.revokeRememberRequest.mockResolvedValue(undefined);

    expect(await store.revokeRemember()).toBe(true);
    expect(bridge.revokeRememberRequest).toHaveBeenCalledTimes(1);
    expect(store.rememberEnabled).toBe(false);
    expect(store.user).toEqual({ id: 1, username: 'admin' });
  });

  it('keeps rememberEnabled when the revoke call fails', async () => {
    const store = useAuthStore();
    store.rememberEnabled = true;
    bridge.revokeRememberRequest.mockRejectedValue(new Error('offline'));

    expect(await store.revokeRemember()).toBe(false);
    expect(store.rememberEnabled).toBe(true);
    expect(store.errorCode).toBe('revoke_remember_failed');
  });

  it('loads, creates and deletes admin accounts, refreshing the list after each write', async () => {
    const store = useAuthStore();
    bridge.fetchAdminUsers
      .mockResolvedValueOnce([{ id: 1, username: 'admin', role: 'admin', tenant_id: 'admin' }])
      .mockResolvedValueOnce([
        { id: 1, username: 'admin', role: 'admin', tenant_id: 'admin' },
        { id: 2, username: 'alice', role: 'user', tenant_id: 'alice' }
      ])
      .mockResolvedValueOnce([{ id: 1, username: 'admin', role: 'admin', tenant_id: 'admin' }]);
    bridge.createAdminUserRequest.mockResolvedValue({ id: 2 });
    bridge.deleteAdminUserRequest.mockResolvedValue(undefined);

    await store.loadAdminUsers();
    expect(store.adminUsers.map(u => u.username)).toEqual(['admin']);

    expect(await store.adminCreateUser({ username: 'alice', password: 'hunter2-long', role: 'user' })).toBe(true);
    expect(bridge.createAdminUserRequest).toHaveBeenCalledWith({
      username: 'alice',
      password: 'hunter2-long',
      role: 'user'
    });
    expect(store.adminUsers.map(u => u.username)).toEqual(['admin', 'alice']);

    expect(await store.adminDeleteUser(2)).toBe(true);
    expect(bridge.deleteAdminUserRequest).toHaveBeenCalledWith(2);
    expect(store.adminUsers.map(u => u.username)).toEqual(['admin']);
  });

  it('surfaces the backend error code when admin creation is refused', async () => {
    const store = useAuthStore();
    bridge.createAdminUserRequest.mockRejectedValue(Object.assign(new Error('limit reached'), { code: 'user_limit' }));

    expect(await store.adminCreateUser({ username: 'overflow', password: 'hunter2-long', role: 'user' })).toBe(false);
    expect(store.errorCode).toBe('user_limit');
    expect(store.adminUsers).toEqual([]);
  });
});
