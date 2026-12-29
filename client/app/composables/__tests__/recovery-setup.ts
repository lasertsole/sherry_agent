/** Write the recovery-coverage shard after each recovery test file finishes. */
import { afterAll } from 'vitest';
import { writeRecoveryShard } from './helpers/recovery-coverage';

afterAll(() => {
  writeRecoveryShard();
});
