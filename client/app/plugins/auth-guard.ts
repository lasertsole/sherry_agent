/**
 * Global login guard, registered from a plugin.
 *
 * Nuxt's own spelling for a global route middleware is `middleware/*.global.ts`,
 * which the repo's naming hook forbids; a plugin can register exactly the same
 * thing with `addRouteMiddleware(..., { global: true })` and stays kebab-case.
 * The handler is exported so the guard's decisions are unit-testable without
 * Nuxt.
 *
 * The decision comes from the backend (`/auth/status`), never from a token in
 * JS: `auth_required` is true only when protection is on, an account exists and
 * this client is not exempt. A loopback browser (the desktop app, a local dev
 * session) therefore never sees the login page.
 *
 * `/login` is the only public page: reaching it while signed in (or while the
 * backend SAID no login is required) bounces to /home so a stale bookmark
 * cannot strand the user on a form that has nothing to do.
 *
 * The plugin also listens for `auth:session-lost` (the transport announcing a
 * session the backend refused): the current page may not navigate again for a
 * long time, and without this the user would sit on a screen that only 401s.
 */

import type { RouteMiddleware } from '#app';

/**
 * The connecting splash waits for the first WebSocket success (or a 20s timer).
 * On an Ingress the login form is served by HTTP, so the splash would hide it
 * until the socket connects — and the redirect to `/login` would be queued
 * behind a splash that itself waits on the session the form must create. Once
 * the backend has answered `auth_required`, lift the splash so the form and
 * the navigation to it are visible immediately.
 */
function liftSplashForLogin(): void {
  if (typeof useConnectionStore !== 'function') return;
  try {
    const connection = useConnectionStore();
    if (connection) connection.initialConnectDone = true;
  } catch {
    // No active Pinia instance (bare unit stubs): nothing to lift.
  }
}

export const authGuard: RouteMiddleware = async to => {
  const auth = useAuthStore();
  await auth.checkAuthStatus();

  const onLoginPage = to.path === '/login';

  if (auth.authRequired === false) {
    // The backend ANSWERED that nothing enforces a login for this client:
    // /login is pointless.
    if (onLoginPage && to.query?.force !== '1') return navigateTo('/home');
    return;
  }

  if (auth.authRequired === null) {
    // No verdict yet (the probe could not be answered): never bounce a user away
    // from /login on a guess — that is what made an expired session unreachable.
    return;
  }

  if (onLoginPage) {
    // Enforcement is on: a live session going to /login means "already in".
    if (auth.user) return navigateTo('/home');
    const current = await auth.fetchUser();
    if (current) return navigateTo('/home');
    liftSplashForLogin();
    return;
  }

  // Enforcement is on and the user is not signed in: try the cookie session
  // once (a page reload has no store state yet), then ask for the password.
  if (!auth.user) {
    const current = await auth.fetchUser();
    if (!current) {
      liftSplashForLogin();
      return navigateTo('/login');
    }
  }
};

export default defineNuxtPlugin(() => {
  addRouteMiddleware('auth-guard', authGuard, { global: true });

  // A refused session must reach the login form even when nothing navigates:
  // drop the stale user, then route there (once per event — the transport emits
  // per failed call, and a burst of them must not stack navigations).
  let redirecting = false;
  on('auth:session-lost', () => {
    const auth = useAuthStore();
    auth.markSessionLost();
    if (redirecting || window.location.pathname === '/login') return;
    redirecting = true;
    void Promise.resolve(navigateTo('/login')).finally(() => {
      redirecting = false;
    });
  });
});
