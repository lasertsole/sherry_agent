// Run from client after pnpm build. Uses a disposable profile and intercepted local fixtures.
import { chromium } from '@playwright/test';
import { spawn } from 'node:child_process';
import { mkdirSync, writeFileSync } from 'node:fs';
import { setTimeout as delay } from 'node:timers/promises';
const tag = process.argv[2] || 'sample';
if (!/^[a-z0-9-]+$/i.test(tag)) throw new Error('Invalid run name');
const out = '../temp/redesign/' + tag;
mkdirSync(out, { recursive: true });
const url = 'http://127.0.0.1:34783/home';
// On Windows Nitro's traced dependencies can omit pnpm symlinks. Resolve missing
// packages from the same local install for this preview only.
const hook = `import {registerHooks} from 'node:module';
import {pathToFileURL} from 'node:url';
registerHooks({resolve(id,ctx,next){try{return next(id,ctx)}catch(e){
if(e.code!=='ERR_MODULE_NOT_FOUND'||id.startsWith('.'))throw e;
return next(id,{...ctx,parentURL:pathToFileURL(process.cwd()+'/node_modules/.pnpm/probe.mjs').href})
}}})`;
const server = spawn(
  process.execPath,
  ['--import', 'data:text/javascript,' + encodeURIComponent(hook), '.output/server/index.mjs'],
  {
    env: {
      ...process.env,
      NODE_PATH: process.cwd() + '/node_modules/.pnpm/node_modules',
      NITRO_HOST: '127.0.0.1',
      NITRO_PORT: '34783'
    },
    windowsHide: true,
    stdio: 'inherit'
  }
);
let browser;
try {
  for (let i = 0; i < 40; i++) {
    if (server.exitCode !== null) throw new Error('Preview failed to start');
    if (await fetch(url).catch(() => null)) break;
    await delay(150);
  }
  browser = await chromium.launch({ channel: 'chrome' });
  for (let index = 0; index < Number(process.argv[3] || 1); index++) {
    const page = await browser.newPage({
      viewport: { width: 1440, height: 900 },
      locale: 'zh-CN',
      colorScheme: 'light'
    });
    page.setDefaultTimeout(15000);
    page.on('pageerror', e => console.log(e.message.slice(0, 120)));
    await page.addInitScript(() => {
      localStorage.setItem('appFlag:onboarding_completed', 'true');
      window.tasks = [];
      new PerformanceObserver(l => window.tasks.push(...l.getEntries().map(e => e.duration))).observe({
        type: 'longtask'
      });
    });
    const cdp = await page.context().newCDPSession(page);
    const test = id => page.locator('[data-test="' + id + '"]');
    const shot = async name => {
      if (!index) await page.screenshot({ path: out + '/' + name + '.png' });
    };
    const metrics = {};
    const time = async fn => {
      const start = performance.now();
      await fn();
      return Math.round(performance.now() - start);
    };
    // Synthetic, read-only API fixtures. No requests to the user's model.
    await page.route('**/*:8080/**', route => {
      const u = new URL(route.request().url()),
        sid = u.searchParams.get('session_id');
      const json =
        u.pathname === '/sessions'
          ? ['A', 'B'].map(session_id => ({
              session_id,
              title: 'Fixture ' + session_id,
              last_time: '2026-01-02 14:00:00'
            }))
          : u.pathname === '/get_history_by_turn_page'
            ? Array.from({ length: 400 }, (_, i) => ({
                session_id: sid,
                id: i + 1 + (sid === 'B' ? 500 : 0),
                turn_num: 1 + (i >> 1),
                role: i % 2 ? 'ai' : 'human',
                content:
                  i % 2
                    ? '**阅读测试**  先核对项目目录与配置，再检查任务进度。\n\n这是本地测试夹具中的第 ' +
                      (1 + (i >> 1)) +
                      ' 条回复。'
                    : '帮我整理一下工作区的项目进度。',
                timestamp: '2026-01-02 14:00:00'
              }))
            : [];
      return route.fulfill({
        json,
        headers: { 'access-control-allow-origin': url.split('/home')[0], 'access-control-allow-credentials': 'true' }
      });
    });
    let sent = 0;
    await page.routeWebSocket('**/*:8080/**', ws =>
      ws.onMessage(async raw => {
        const frame = JSON.parse(String(raw));
        if (frame.event === 'ping') {
          ws.send(JSON.stringify({ event: 'pong' }));
          return;
        }
        if (!frame.multi_modal_message) return;
        const send = (event, more = {}) =>
          ws.send(
            JSON.stringify({
              event,
              turn_id: 'fixture-turn',
              session_id: frame.session_id,
              message_ids: [frame.msg_id],
              ...more
            })
          );
        send('turn_started');
        for (let i = 0; i < 240; i++) {
          send('chunk', { type: 'text', seq: i + 1, content: i === 239 ? 'fixture-end' : '样本 ' });
          sent++;
          await delay(5);
        }
        send('done');
      })
    );
    await page.goto(url);
    await test('session-list-panel').waitFor();
    metrics.ready = await page.evaluate(() => Math.round(performance.now()));
    await delay(850);
    metrics.resources = await page.evaluate(() =>
      performance
        .getEntriesByType('resource')
        .filter(r => /\.(js|css)$/.test(r.name))
        .map(r => [r.name.split('/').pop(), r.transferSize, r.decodedBodySize])
        .sort((a, b) => b[1] - a[1])
    );
    await shot('home');
    if (!index)
      console.log(
        await page.evaluate(() =>
          ['--ink', '--muted', '--accent', '--canvas', '--surface'].map(k =>
            getComputedStyle(document.documentElement).getPropertyValue(k)
          )
        )
      );
    console.log(
      page.url(),
      await page
        .locator('body')
        .innerText()
        .then(s => s.slice(0, 200)),
      metrics.ready
    );
    metrics.palette = await time(async () => {
      await page.keyboard.press('Control+k');
      await test('command-palette-input').waitFor();
    });
    await test('command-palette-input').waitFor();
    await delay(250);
    await shot('palette');
    await page.keyboard.press('Escape');
    await delay(260);
    for (const sid of ['A', 'B', 'A']) {
      const warm = page.url().endsWith('/B');
      metrics[warm ? 'warm' : sid] = await time(async () => {
        await page
          .getByText('Fixture ' + sid, { exact: true })
          .first()
          .click();
        await page.waitForURL('**/home/' + sid);
        await page.locator('[contenteditable]').first().waitFor();
      });
      await delay(400);
    }
    await delay(3200);
    await shot('chat');
    const edit = page.locator('[contenteditable]').first();
    await edit.click();
    metrics.input = await time(async () => {
      await page.keyboard.insertText('草稿');
      await edit.getByText('草稿').or(page.locator('[contenteditable]:has-text("草稿")')).first().waitFor();
    });
    metrics.scroll = await page.evaluate(async () => {
      const box = document.querySelector('[data-test="chat-column"] [data-index]')?.parentElement.parentElement;
      if (!box) return null;
      window.tasks = [];
      for (let i = 0; i < 90; i++) {
        box.scrollTop = box.scrollHeight * (1 - i / 100);
        await new Promise(requestAnimationFrame);
      }
      return [box.scrollHeight, ...window.tasks];
    });
    const menu = page.locator('[data-test="toolbar-right"] button[title*="菜单"],[data-test="workbench-menu"]');
    const open = async kind => {
      await menu.first().click();
      await test('settings-menu-' + kind).click();
    };
    for (const i of [0, 1, 2, 3, 4, 5, 6]) {
      await menu.first().click();
      await delay(250);
      metrics['stats' + i] = await time(async () => {
        await test('settings-menu-stats').click();
        await page.locator('aside .p-selectbutton').first().waitFor();
      });
      await delay(350);
      if (!i) await shot('stats');
      await test('tab-close-stats').click();
      await delay(240);
      await cdp.send('HeapProfiler.collectGarbage');
      metrics['dom' + i] = await cdp.send('Memory.getDOMCounters');
      metrics['heap' + i] = (await cdp.send('Runtime.getHeapUsage')).usedSize;
    }
    await open('systemConfig');
    await delay(3800);
    await shot('config');
    writeFileSync(out + '/' + index + '.json', JSON.stringify(metrics, null, 2));
    if (!index && tag !== 'baseline') {
      await page.emulateMedia({ colorScheme: 'dark' });
      await delay(450);
      await shot('config-dark');
      await test('tab-close-systemConfig').click();
      await delay(450);
      await shot('chat-dark');
      await menu.first().click();
      await delay(380);
      await shot('menu-dark');
      await page.keyboard.press('Escape');
      await delay(350);
      for (const [width, height] of [
        [1920, 1080],
        [1280, 800],
        [800, 600],
        [390, 720]
      ]) {
        await page.setViewportSize({ width, height });
        await delay(780);
        await shot('chat-' + width);
        if (width === 800) {
          await open('systemConfig');
          await delay(1300);
          await shot('settings-800');
          await test('tab-close-systemConfig').click();
          await delay(480);
        }
      }
      await page.setViewportSize({ width: 1440, height: 900 });
      await delay(600);
      await page
        .locator('.wb-return')
        .first()
        .click({ timeout: 1000 })
        .catch(() => {});
      await delay(350);
      await edit.fill('流式输出测试');
      await page.evaluate(() => {
        window.tasks = [];
      });
      await page.locator('.sendActions .send').first().click();
      await page.getByText('fixture-end', { exact: false }).first().waitFor();
      await delay(200);
      metrics.stream = {
        sent,
        rendered: await page.getByText('fixture-end', { exact: false }).count(),
        tasks: await page.evaluate(() => window.tasks)
      };
      console.log(metrics.stream);
      if (sent !== 240 || metrics.stream.rendered !== 1) throw new Error('Incomplete fixture stream');
      await shot('stream');
      await page.addInitScript(() => localStorage.removeItem('ui'));
      await page.goto(url);
      await test('chat-column').waitFor();
      await delay(800);
      await shot('home-dark');
      await page.goto(new URL('/Icons', url).href);
      await page.locator('.icon-catalog').waitFor();
      await shot('icons');
    }
    await page.context().close();
    writeFileSync(out + '/' + index + '.json', JSON.stringify(metrics, null, 2));
  }
} finally {
  await browser?.close();
  server.kill();
}
