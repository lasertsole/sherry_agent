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
    // A previously opened wide editor panel can leave the right sidebar body
    // horizontally scrolled, which makes WebKit report the run control as not
    // visible. Scroll it into the operator's view before clicking.
    const runButtons = await ui.findAll('[data-test="terminal-run"]');
    if (!runButtons.length) throw new Error('terminal run button not found');
    const run = runButtons[runButtons.length - 1];
    await ui.driver.executeScript('arguments[0].scrollIntoView({block: "nearest", inline: "nearest"})', run);
    await ui.driver.executeScript('arguments[0].click()', run);
    await ui.waitText('E2E_TERMINAL_OK', 30_000);
    await closeRightTab(ui);
  }
};
