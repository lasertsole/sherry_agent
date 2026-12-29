import { fileURLToPath } from 'node:url';
import baseConfig from './vitest.config.ts';

/**
 * Scenario matrix: only the scenario cells, with a setup file that writes the
 * coverage shard the backend/frontend ratchet gate consumes. The base config is
 * spread rather than merged: Vitest's `mergeConfig` concatenates arrays and
 * would re-run the whole unit suite.
 */
const base = baseConfig as any;

export default {
  ...base,
  test: {
    ...base.test,
    include: ['app/**/*.scenario.test.ts'],
    setupFiles: [
      'app/composables/__tests__/setup.ts',
      fileURLToPath(new URL('./app/composables/__tests__/scenario-setup.ts', import.meta.url))
    ]
  }
};
