import { closeRightTab, ensureSessionList, openHome } from '../lib/app.mjs';

export default {
  id: 'F70',
  name: 'Expert card to expert session panel',
  status: 'implemented',
  async run({ ui, sid }) {
    // Always start from the chat shell; the previous feature may have left a
    // full-page route where the left-nav buttons do not exist.
    sid = await openHome(ui, sid);
    await ui.click('[data-test="nav-experts"]');
    await ui.find('[data-test="expert-list-panel"]', 15_000);
    await ui.find('[data-test="expert-view-session"]', 20_000);
    await ui.click('[data-test="expert-view-session"]');
    await ui.find('[data-test="expert-session-panel"]', 15_000);
    await ui.find('[data-test="expert-session-meeting"]', 10_000);
    await ui.find('[data-test="expert-session-work"]', 10_000);
    await closeRightTab(ui);
    await ensureSessionList(ui);
    return sid;
  }
};
