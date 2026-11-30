import { closeRightTab, ensureSessionList } from '../lib/app.mjs';

export default {
  id: 'F70',
  name: 'Expert card to expert session panel',
  status: 'implemented',
  async run({ ui }) {
    await ui.click('[data-test="nav-experts"]');
    await ui.find('[data-test="expert-list-panel"]', 15_000);
    await ui.find('[data-test="expert-view-session"]', 20_000);
    await ui.click('[data-test="expert-view-session"]');
    await ui.find('[data-test="expert-session-panel"]', 15_000);
    await ui.find('[data-test="expert-session-meeting"]', 10_000);
    await ui.find('[data-test="expert-session-work"]', 10_000);
    await closeRightTab(ui);
    await ensureSessionList(ui);
  }
};
