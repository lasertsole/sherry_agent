import { ensureSession, ensureSessionList } from '../lib/app.mjs';
import { sleep } from '../lib/driver.mjs';

/** Navigate to the Super-Agent console without hard-coding the locale prefix. */
async function openSuperagent(ui) {
  const pathname = await ui.pathname();
  const match = String(pathname).match(/^\/([a-z]{2})(?:\/|$)/i);
  const prefix = match && match[1] !== 'home' ? `/${match[1]}` : '';
  await ui.execute(`window.location.href = '${prefix}/superagent'`);
  await ui.find('#__nuxt', 60_000);
  await sleep(800);
}

export default {
  id: 'F68',
  name: 'Super-Agent run history and chat drill-down',
  status: 'implemented',
  async run({ ui }) {
    await ensureSession(ui);
    await openSuperagent(ui);

    await ui.find('[data-test="superagent-run-console"]', 20_000);
    await ui.find('[data-test="superagent-history-rail"]', 10_000);
    await ui.find('[data-test="superagent-detail-tabs"]', 10_000);
    for (const tab of ['chat', 'trajectory', 'summary', 'steer']) {
      await ui.find(`[data-test="superagent-detail-tab-${tab}"]`, 10_000);
    }

    // A seeded run is optional: the console must still expose a clear empty
    // state, and a run (when present) must open its own chat pane.
    if (await ui.exists('[data-test="superagent-run-select"]')) {
      await ui.click('[data-test="superagent-run-select"]');
      await ui.find('[data-test="superagent-detail-chat"]', 10_000);
      const hasContent = await ui.exists('[data-test="superagent-detail-chat-message"]');
      const hasEmpty = await ui.exists('[data-test="superagent-detail-chat-empty"]');
      const hasError = await ui.exists('[data-test="superagent-detail-chat-error"]');
      if (!hasContent && !hasEmpty && !hasError) {
        throw new Error('run detail shows neither chat messages nor an explicit state');
      }
    } else {
      await ui.find('[data-test="superagent-runs-empty"]', 10_000);
    }

    await ensureSessionList(ui);
  }
};
