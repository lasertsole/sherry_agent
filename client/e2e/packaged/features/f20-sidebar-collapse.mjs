import assert from 'node:assert/strict';
import { sleep } from '../lib/driver.mjs';

const LEFT_TOGGLE = '[data-test="toolbar-left"] button[aria-label^="';
const SIDEBAR = '[data-test="session-sidebar"]';

/**
 * The collapsed sidebar stays mounted and is hidden by a zero-width overflow
 * container, so its child DOM nodes still report displayed in WebKit. Assert
 * the actual rendered width instead of waiting for the child to disappear.
 */
async function sidebarWidth(ui) {
  return ui.driver.executeScript(
    `const el = document.querySelector('[data-test="session-sidebar"]');
     return el ? el.getBoundingClientRect().width : -1;`
  );
}

async function waitSidebarWidth(ui, predicate, timeout = 8_000) {
  const started = Date.now();
  let width = -1;
  while (Date.now() - started < timeout) {
    width = await sidebarWidth(ui);
    if (predicate(width)) return width;
    await sleep(200);
  }
  throw new Error(`sidebar width did not reach expected state: ${width}`);
}

/** Click the left toolbar toggle, not the identically labelled right one. */
async function clickLeftToggle(ui, label) {
  await ui.click(`${LEFT_TOGGLE}${label}"]`);
}

export default {
  id: 'F20',
  name: 'Collapse and expand the left sidebar',
  status: 'implemented',
  async run({ ui }) {
    const expandedWidth = await sidebarWidth(ui);
    assert.ok(expandedWidth > 1, `sidebar should start expanded, got ${expandedWidth}`);

    await clickLeftToggle(ui, 'Collapse sidebar');
    await waitSidebarWidth(ui, width => width <= 1);

    await clickLeftToggle(ui, 'Expand sidebar');
    const restoredWidth = await waitSidebarWidth(ui, width => width > 1);
    assert.ok(restoredWidth > 1, `sidebar should be restored, got ${restoredWidth}`);
    await ui.find('[data-test="sidebar-title-row"]', 8_000);
    assert.ok(await ui.exists(SIDEBAR), 'session sidebar should still be mounted after restore');
  }
};
