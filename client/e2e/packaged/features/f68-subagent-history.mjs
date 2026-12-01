import { ensureSession, openHome } from '../lib/app.mjs';
import { seedBrowserFixtures } from '../lib/seed.mjs';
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
  async run({ ui, sid }) {
    await openHome(ui, sid);
    sid = await ensureSession(ui);
    // Seed the global run cache while still on the chat route; the console
    // reads this cache on mount and a fresh session has no API-returned runs.
    await seedBrowserFixtures(ui, sid);
    await openSuperagent(ui);

    await ui.find('[data-test="superagent-run-console"]', 20_000);
    await ui.find('[data-test="superagent-history-rail"]', 10_000);

    // The detail pane is intentionally empty until a run is selected. Assert
    // the empty state first, then open the seeded run and verify its tabs.
    if (await ui.exists('[data-test="superagent-run-select"]')) {
      await ui.find('[data-test="superagent-detail-empty"]', 10_000);
      await ui.click('[data-test="superagent-run-select"]');
      await ui.find('[data-test="superagent-detail-tabs"]', 10_000);
      for (const tab of ['chat', 'trajectory', 'summary', 'steer']) {
        await ui.find(`[data-test="superagent-detail-tab-${tab}"]`, 10_000);
      }
      await ui.find('[data-test="superagent-detail-chat"]', 10_000);
      const hasContent = await ui.exists('[data-test="superagent-detail-chat-message"]');
      const hasEmpty = await ui.exists('[data-test="superagent-detail-chat-empty"]');
      const hasError = await ui.exists('[data-test="superagent-detail-chat-error"]');
      if (!hasContent && !hasEmpty && !hasError) {
        throw new Error('run detail shows neither chat messages nor an explicit state');
      }
    } else {
      await ui.find('[data-test="superagent-runs-empty"]', 10_000);
      await ui.find('[data-test="superagent-detail-empty"]', 10_000);
    }

    // This feature navigates away from the chat shell; restore it explicitly
    // so F69/F70 can use the normal left-nav again.
    sid = await openHome(ui, sid);
    return sid;
  }
};
