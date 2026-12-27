/** Write the scenario-coverage shard after each scenario test file finishes. */
import { afterAll } from 'vitest';
import { writeScenarioShard } from './helpers/scenario-coverage';

afterAll(() => {
  writeScenarioShard();
});
