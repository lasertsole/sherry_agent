import { openToolbox, closeRightTab } from '../lib/app.mjs';

export default {
  id: 'F56',
  name: 'Operator terminal runs echo',
  status: 'implemented',
  async run({ ui }) {
    await openToolbox(ui, 'terminal');
    await ui.find('[data-test="terminal-panel"]', 15_000);
    // WebKitWebDriver's sendKeys returns before every keystroke reaches Vue;
    // a single input event is the same operator action without truncation.
    if (await ui.exists('[data-test="terminal-input"]')) {
      await ui.type('[data-test="terminal-input"]', 'echo E2E_TERMINAL_OK');
    } else {
      await ui.type('[data-test="terminal-panel"] [contenteditable="true"]', 'echo E2E_TERMINAL_OK');
    }
    await ui.click('[data-test="terminal-run"]');
    await ui.waitText('E2E_TERMINAL_OK', 30_000);
    await closeRightTab(ui);
  }
};
