// Exercise the built UI without starting the API, Telegram or a real pipeline.
import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import { chromium } from 'playwright-core';

let browser;
before(async () => {
  const executablePath = process.env.CHROME_BIN;
  browser = await chromium.launch(executablePath ? { executablePath } : { channel: 'chrome' });
});
after(async () => browser?.close());

const online = { state: 'ok', conversations: 1, messages: 1, accounts: ['77'], edited: 0, deleted: 0 };
const chat = { id: 'online:77:42', type: 'user', name: 'Test chat', all_peer_ids: ['online:77:42'], origin: 'online' };
const message = { key: 'online:77:42:1', peer_id: chat.id, text: 'zebra', origin: 'online', timestamp: 100 };

async function open(t, path, status, responses = {}) {
  const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
  page.setDefaultTimeout(5000);
  const errors = new Set();
  page.on('pageerror', e => errors.add(e.message));
  t.after(async () => {
    await page.close();
    assert.deepEqual([...errors], []);
  });
  await page.clock.install();
  await page.route('**/*', route => {
    const { pathname } = new URL(route.request().url());
    if (pathname === '/') return route.fulfill({ path: 'dist/index.html' });
    if (pathname.startsWith('/assets/')) return route.fulfill({ path: `dist${pathname}` });
    if (pathname === '/api/pipeline/status') {
      return route.fulfill({ json: { archive_loaded: false, capture: { state: 'stopped' }, run: null, ...status } });
    }
    const json = responses[pathname];
    if (json !== undefined) return route.fulfill({ json });
    errors.add(`Unexpected request: ${pathname}`);
    return route.fulfill({ status: 404 });
  });
  await page.goto(`http://viewer.test/#/${path}`);
  return page;
}

test('phone header keeps the archive caption clear of the current route', async t => {
  const page = await open(t, 'inbox', { online }, { '/api/inbox/status': { configured: false } });
  const caption = await page.getByTestId('archive-caption').boundingBox();
  const title = await page.locator('.crumbs [aria-current]').boundingBox();
  assert.ok(caption.y >= title.y + title.height || caption.x >= title.x + title.width, JSON.stringify({ caption, title }));
  assert.match(await page.locator('main').innerText(), /Inbox not configured/);
});

test('a reordered search link and a People query do not retrigger their own effects', async t => {
  const page = await open(t, 'search?chat=online%3A77%3A42&q=zebra', { archive_loaded: true, online }, {
    '/api/chats': [chat], '/api/users': { users: [], total: 0 }, '/api/messages': { messages: [message], total: 1 },
  });
  await page.locator('.childmatch').waitFor();
  assert.equal(await page.getByRole('searchbox').first().inputValue(), 'zebra');
  await page.goto('http://viewer.test/#/people?page=1&q=Ann');
  await page.getByRole('searchbox', { name: 'Search people' }).waitFor();
  assert.equal(await page.getByRole('searchbox', { name: 'Search people' }).inputValue(), 'Ann');
});

test('a local load refreshes online-only search and a failed run keeps the loaded snapshot', async t => {
  const status = { online };
  const responses = { '/api/chats': [chat], '/api/messages': { messages: [message], total: 1 } };
  const page = await open(t, 'search?source=online', status, responses);
  await page.locator('main :is(.childmatch, [data-testid="archive-not-loaded"])').first().waitFor();
  assert.equal(await page.locator('.childmatch').count(), 1);
  assert.match(await page.locator('main').innerText(), /Test chat/);
  responses['/api/users'] = { users: [], total: 0 };
  responses['/api/chats'] = [{ ...chat, id: '42', all_peer_ids: ['42'], name: 'Merged chat', origin: 'local' }];
  responses['/api/messages'] = { messages: [{ ...message, peer_id: '42' }], total: 1 };
  status.archive_loaded = true;
  status.run = { id: '1', state: 'succeeded', stages: [] };
  await page.clock.fastForward(16000);
  await page.locator('.childmatch[href*="id=42"]').waitFor();
  assert.match(await page.locator('main').innerText(), /Merged chat/);
  status.run = { id: '2', state: 'failed', stages: [] };
  await page.clock.fastForward(16000);
  await page.getByTestId('pipeline-button').filter({ hasText: 'Failed' }).waitFor();
  assert.match(await page.locator('main').innerText(), /Merged chat/);
});

test('another edit with unchanged totals replaces the result without losing input focus', async t => {
  const status = { online: { ...online, edited: 1 }, online_revision: 'first' };
  const responses = { '/api/chats': [chat], '/api/messages': { messages: [message], total: 1 } };
  const page = await open(t, 'search?source=online', status, responses);
  await page.locator('.childmatch').waitFor();
  const input = page.getByRole('searchbox').first();
  await input.focus();
  status.online_revision = 'second';
  responses['/api/messages'] = { messages: [{ ...message, text: 'updated' }], total: 1 };
  const refreshed = page.waitForResponse('**/api/pipeline/status');
  await page.clock.fastForward(16000);
  await refreshed;
  await page.waitForLoadState('networkidle');
  assert.match(await page.locator('.childmatch').innerText(), /updated/);
  assert.equal(await input.evaluate(el => el === document.activeElement), true);
});
