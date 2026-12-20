import { fileURLToPath } from 'node:url';
import baseConfig from './vitest.config.ts';

/**
 * Recovery matrix: only the recovery cells, with a setup file that writes the
 * coverage shard the backend/frontend ratchet gate consumes.
 *
 * The base config is spread rather than merged: Vitest's `mergeConfig`
 * concatenates arrays, so `mergeConfig(base, {...})` kept the base `include`
 * (`app/**\/*.{test,spec}.ts`) and the "recovery" run executed the whole unit
 * suite.
 */
const base = baseConfig as any;

export default {
  ...base,
  test: {
    ...base.test,
    include: [
      'app/**/*.recovery.test.ts',
      'app/composables/__tests__/messages.test.ts',
      'app/composables/__tests__/upload-cache.test.ts',
      'app/composables/__tests__/agent-socket-resume.test.ts'
    ],
    setupFiles: [
      'app/composables/__tests__/setup.ts',
      fileURLToPath(new URL('./app/composables/__tests__/recovery-setup.ts', import.meta.url))
    ]
  }
};
