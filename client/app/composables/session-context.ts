import type { InjectionKey, Ref } from 'vue';
import { inject, provide } from 'vue';

/**
 * Session-id context shared across the home shell's descendant tree.
 *
 * The value is the same computed the shell derives from `route.params.sid`,
 * so injecting it is equivalent to re-parsing the route in each panel while
 * avoiding repeated `useRoute()` wiring. Consumers mounted outside the shell
 * (e.g. bare-Vitest component tests) fall back to their own route parsing.
 */
export const SessionContextKey: InjectionKey<Readonly<Ref<string>>> = Symbol('sessionContext');

/**
 * Provide the shell's active session id to descendants.
 * @param sid
 */
export function provideSessionContext(sid: Readonly<Ref<string>>): void {
  provide(SessionContextKey, sid);
}

/** Read the injected session id, or `undefined` when no provider is present. */
export function useSessionContext(): Readonly<Ref<string>> | undefined {
  return inject(SessionContextKey, undefined);
}
