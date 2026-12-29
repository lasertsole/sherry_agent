import { ensureSession, ensureSessionList, openHome } from '../lib/app.mjs';

export default {
  id: 'F69',
  name: 'Meeting expert rail and drill-down drawer',
  status: 'implemented',
  async run({ ui, sid }) {
    // F68 leaves the app on the full-page Super-Agent console. Return to the
    // chat shell first so the shared left-nav is present.
    await openHome(ui, sid);
    await ui.click('[data-test="nav-meetings"]');
    await ui.find('[data-test="meeting-list-panel"]', 15_000);
    await ui.find('[data-test="meeting-card"]', 20_000);
    await ui.click('[data-test="meeting-card"]');
    await ui.find('[data-test="meeting-page"]', 20_000);
    await ui.find('[data-test="meeting-mode-badge"]', 10_000);

    await ui.click('[data-test^="meeting-expert-"]');
    await ui.find('[data-test="expert-session-drawer"]', 10_000);
    await ui.find('[data-test="expert-session-transcript"]', 10_000);
    await ui.click('[data-test="expert-session-close"]');
    await ui.waitGone('[data-test="expert-session-drawer"]', 10_000);

    await ui.click('[data-test="meeting-back"]');
    await ui.find('[data-test="session-sidebar"]', 15_000);
    sid = await ensureSession(ui);
    await ensureSessionList(ui);
    return sid;
  }
};
