/**
 * Login bridge calls (`/auth/*`).
 *
 * These go through `fetchApiRaw` rather than `fetchApi`: the login flow owns its
 * own failure contract (a wrong password is an expected outcome with a code the
 * form renders, not a generic error toast) and it needs the raw response to read
 * the backend's `{success:false, error, message}` body.
 *
 * The browser stores the session cookies itself — every call must carry
 * `credentials: 'include'` (set by the transport) and no token ever appears in
 * a body.
 *
 * @module bridge/auth
 */

import { fetchApiRaw } from '../requestApi';
import { logUtil } from '~/utils/log';

/**
 * The signed-in account as the backend reports it.
 *
 * A standalone cell exposes only the single local account; the Ingress adds the
 * username, global role and the account's default tenant.
 */
export interface AuthUser {
  id: number;
  created_at?: number;
  username?: string;
  role?: string;
  tenant_id?: string;
  /** Ingress default admin must replace the seeded password at first login. */
  must_change_password?: boolean;
}

/** `GET /auth/status`. */
export interface AuthStatus {
  /** This client must log in (enforcement is on and it is not loopback). */
  authRequired: boolean;
  /** Login protection is switched on. */
  authEnabled: boolean;
  /** An account exists. */
  hasAccount: boolean;
  /** The backend identifies accounts by username too (multi-tenant Ingress). */
  usernameRequired: boolean;
  /** The session was issued with a persistent 30-day refresh cookie. */
  remember?: boolean;
}

/** One Ingress account as returned by the admin API. */
export interface AdminUser {
  id: number;
  username: string;
  role: string;
  tenant_id: string;
  must_change_password?: boolean;
  created_at?: number;
  tenants?: string[];
}

/** One member cell of the signed-in account (`GET /auth/tenants`). */
export interface TenantInfo {
  tenant_id: string;
  role: string;
  cell_status: string;
  is_default: boolean;
}

/** The account's member cells and the browser's selected one. */
export interface TenantsPayload {
  active: string;
  tenants: TenantInfo[];
}

/** A refusal from an auth endpoint, carrying the backend's code. */
export class AuthRequestError extends Error {
  /** Backend error code (`invalid_credentials`, `password_policy`, …). */
  readonly code: string;

  constructor(code: string, message: string) {
    super(message);
    this.name = 'AuthRequestError';
    this.code = code;
  }
}

/**
 * Parse a JSON body, tolerating an empty or non-JSON response.
 * @param response
 */
async function readJson(response: Response): Promise<Record<string, unknown>> {
  try {
    return (await response.json()) as Record<string, unknown>;
  } catch {
    return {};
  }
}

/**
 * POST/PUT/DELETE a JSON body to an auth endpoint and unwrap the payload.
 * @param url
 * @param method
 * @param body
 */
async function authRequest(
  url: string,
  method: 'post' | 'put' | 'delete' | 'get',
  body?: Record<string, unknown>
): Promise<Record<string, unknown>> {
  const response = await fetchApiRaw({
    url,
    method,
    ...(body === undefined ? {} : { contentType: 'application/json', body: JSON.stringify(body) })
  });
  const payload = await readJson(response);
  if (!response.ok || payload.success === false) {
    const code = typeof payload.error === 'string' ? payload.error : `http_${response.status}`;
    const message = typeof payload.message === 'string' ? payload.message : `request failed (${response.status})`;
    throw new AuthRequestError(code, message);
  }
  return payload;
}

/** Whether this client must log in, plus the switch/account flags. */
export async function fetchAuthStatus(): Promise<AuthStatus> {
  const payload = await authRequest('/auth/status', 'get');
  return {
    authRequired: payload.auth_required === true,
    authEnabled: payload.auth_enabled === true,
    hasAccount: payload.has_account === true,
    usernameRequired: payload.username_required === true,
    remember: payload.remember === true
  };
}

/**
 * Sign in with the password; the cookies ride the response, so only the user
 * comes back.
 *
 * A multi-tenant Ingress (`username_required`) additionally identifies the
 * account by username; the single-account cell omits it.
 * @param password
 * @param username Optional account name for a multi-tenant Ingress.
 * @param remember Persist the refresh cookie for 30 days (Ingress only).
 */
export async function loginRequest(
  password: string,
  username?: string,
  remember = false
): Promise<{ user: AuthUser; expiresIn: number; remember: boolean }> {
  const payload = await authRequest('/auth/login', 'post', {
    password,
    ...(username ? { username } : {}),
    ...(remember ? { remember: true } : {})
  });
  return {
    user: payload.user as AuthUser,
    expiresIn: Number(payload.expires_in ?? 0),
    remember: payload.remember === true
  };
}

/** Rotate the session (refresh cookie only; no body). */
export async function refreshRequest(): Promise<{ user: AuthUser; expiresIn: number }> {
  const payload = await authRequest('/auth/refresh', 'post');
  return { user: payload.user as AuthUser, expiresIn: Number(payload.expires_in ?? 0) };
}

/** Revoke the session and clear the cookies. */
export async function logoutRequest(): Promise<void> {
  await authRequest('/auth/logout', 'post');
}

/** The signed-in user, or `null` when the session is gone. */
export async function fetchMe(): Promise<AuthUser | null> {
  try {
    const payload = await authRequest('/auth/me', 'get');
    return (payload.user as AuthUser) ?? null;
  } catch (e) {
    logUtil.e('[auth] fetchMe failed:', e);
    return null;
  }
}

/**
 * First-time setup: set THE password (there is one account) and enable
 * protection. Refused with `account_exists` once one is configured.
 * @param password
 */
export async function setupAccountRequest(password: string): Promise<AuthUser> {
  const payload = await authRequest('/auth/account', 'put', { password });
  return payload.user as AuthUser;
}

/**
 * Replace the password (the current one is required).
 * @param options
 * @param options.password
 * @param options.newPassword
 */
export async function updateAccountRequest(options: { password: string; newPassword: string }): Promise<AuthUser> {
  const payload = await authRequest('/auth/account', 'put', {
    password: options.password,
    new_password: options.newPassword
  });
  return payload.user as AuthUser;
}

/**
 * Turn login protection back on for an existing account (password required).
 * @param password
 */
export async function enableAuthRequest(password: string): Promise<void> {
  await authRequest('/auth/account', 'put', { password, enabled: true });
}

/**
 * Turn login protection off (requires the current password).
 * @param password
 */
export async function disableAuthRequest(password: string): Promise<void> {
  await authRequest('/auth/account', 'delete', { password });
}

/** Mint a single-use WebSocket handshake ticket. */
export async function fetchWsTicket(): Promise<string> {
  const payload = await authRequest('/auth/ws-ticket', 'get');
  return String(payload.ticket ?? '');
}

/** The signed-in account's member cells plus the currently selected one. */
export async function fetchTenants(): Promise<TenantsPayload> {
  const payload = await authRequest('/auth/tenants', 'get');
  const rows = Array.isArray(payload.tenants) ? payload.tenants : [];
  return {
    active: String(payload.active ?? ''),
    tenants: rows as TenantInfo[]
  };
}

/**
 * Select the member cell this browser uses (sets the Ingress cookie).
 * @param tenantId
 */
export async function switchTenantRequest(tenantId: string): Promise<void> {
  await authRequest('/auth/tenant', 'post', { tenant_id: tenantId });
}

/** Cancel 30-day auto-login (revoke refresh cookie; current session continues). */
export async function revokeRememberRequest(): Promise<void> {
  await authRequest('/auth/remember/revoke', 'post');
}

/** List Ingress accounts (admin only). */
export async function fetchAdminUsers(): Promise<AdminUser[]> {
  const payload = await authRequest('/auth/admin/users', 'get');
  return (Array.isArray(payload.users) ? payload.users : []) as AdminUser[];
}

/**
 * Provision an Ingress account and its cell (admin only).
 * @param options
 * @param options.username
 * @param options.password
 * @param options.role
 * @param options.tenantId
 */
export async function createAdminUserRequest(options: {
  username: string;
  password: string;
  role: 'user' | 'admin';
  tenantId?: string;
}): Promise<AdminUser> {
  const payload = await authRequest('/auth/admin/users', 'post', {
    username: options.username,
    password: options.password,
    role: options.role,
    ...(options.tenantId ? { tenant_id: options.tenantId } : {})
  });
  return payload.user as AdminUser;
}

/**
 * Delete an Ingress account (admin only).
 * @param userId
 */
export async function deleteAdminUserRequest(userId: number): Promise<void> {
  await authRequest(`/auth/admin/users/${userId}`, 'delete');
}
