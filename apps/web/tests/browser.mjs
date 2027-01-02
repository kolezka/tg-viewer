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
      if (typeof status === 'function') return status(route);
      return route.fulfill({ json: { archive_loaded: false, capture: { state: 'stopped' }, run: null, ...status } });
    }
    const json = responses[pathname];
    if (typeof json === 'function') return json(route);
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

test('a merged peer is reachable from a saved conversation link and a search chip', async t => {
  const merged = { ...chat, id: '42', origin: 'both', online_ids: [chat.id], all_peer_ids: ['42'] };
  const page = await open(t, 'conversation?id=online%3A77%3A42', { archive_loaded: true, online }, {
    '/api/chats': [merged], '/api/users': { users: [] },
    '/api/messages': { messages: [{ ...message, peer_id: '42' }], total: 1 },
  });
  await page.locator('main :is(.bubble, .error)').first().waitFor();
  assert.match(await page.locator('main').innerText(), /zebra/);
  await page.goto('http://viewer.test/#/search?chat=online%3A77%3A42&source=online');
  await page.locator('.count').waitFor();
  assert.equal(await page.locator('.childmatch').count(), 1);
  assert.match(await page.locator('.count').innerText(), /Test chat/);
});

test('late photo previews keep the selected search result in view', async t => {
  const release = Promise.withResolvers();
  const photos = Array.from({ length: 4 }, (_, i) => ({
    key: `local:${i}`, peer_id: '42', text: `Photo ${i}`, timestamp: i + 1,
    media: [{ account: '1', filename: 'preview.png' }],
  }));
  const rows = [...photos, { ...message, peer_id: '42' }];
  const page = await open(t, `conversation?id=42&msg=${encodeURIComponent(message.key)}`, { archive_loaded: true, online }, {
    '/api/chats': [{ ...chat, id: '42', origin: 'both', all_peer_ids: ['42'] }],
    '/api/users': { users: [] }, '/api/messages': { messages: rows, total: rows.length },
    '/api/media/1/preview.png': async route => {
      await release.promise;
      return route.fulfill({ contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" width="300" height="240"/>' });
    },
  });
  const target = page.locator('.chatlog .marked');
  await target.waitFor();
  release.resolve();
  const previews = page.locator('.chatlog img');
  assert.equal(await previews.count(), photos.length);
  await previews.evaluateAll(images => Promise.all(images.map(image => image.decode())));
  const bounds = await target.evaluate(node => {
    const bubble = node.getBoundingClientRect();
    const log = node.closest('.chatlog').getBoundingClientRect();
    return { top: bubble.top, bottom: bubble.bottom, start: Math.max(0, log.top), end: Math.min(innerHeight, log.bottom) };
  });
  assert.ok(bounds.top >= bounds.start && bounds.bottom <= bounds.end, JSON.stringify(bounds));
  assert.equal(await page.evaluate(() => window.scrollY), 0, 'keep the phone navigation visible');
});

test('a missing preview does not move the message being read', async t => {
  const release = Promise.withResolvers();
  const rows = Array.from({ length: 12 }, (_, i) => ({
    ...message, key: `local:${i}`, text: `Note ${i}`, origin: 'local', peer_id: '42',
    media: i === 5 ? [{ account: '1', filename: 'missing.png' }] : [],
  }));
  const page = await open(t, 'conversation?id=42&msg=local%3A6', { archive_loaded: true }, {
    '/api/chats': [{ id: '42', type: 'user', name: 'Chat', all_peer_ids: ['42'] }],
    '/api/users': { users: [] }, '/api/messages': { messages: rows, total: rows.length },
    '/api/media/1/missing.png': async route => {
      await release.promise;
      return route.fulfill({ status: 404 });
    },
  });
  const target = page.locator('.chatlog .marked');
  await target.waitFor();
  const before = await target.boundingBox();
  release.resolve();
  await page.getByText('photo · not on disk').waitFor();
  const after = await target.boundingBox();
  assert.ok(Math.abs(before.y - after.y) < 1, JSON.stringify({ before, after }));
});

test('an Inbox poll error does not close an open thread', async t => {
  const ok = { configured: true, ok: true };
  const responses = {
    '/api/inbox/status': ok,
    '/api/inbox/conversations': [{ account: '1', peer_id: '42', name: 'Selected' }],
    '/api/inbox/messages': [{ key_hex: '01', text: 'still here', ts: 1, media: [], revisions: [] }],
  };
  const page = await open(t, 'inbox', {}, responses);
  await page.getByRole('button', { name: /Selected/ }).click();
  await page.locator('.chatlog article').waitFor();
  responses['/api/inbox/status'] = route => route.fulfill({ status: 500, body: 'temporarily unavailable' });
  await page.clock.fastForward(2100);
  await page.getByRole('alert').waitFor();
  responses['/api/inbox/status'] = ok;
  await page.clock.fastForward(2100);
  await page.getByRole('alert').waitFor({ state: 'hidden' });
  assert.match(await page.locator('main').innerText(), /still here/);
});

test('a damaged local export does not block the online search link or the thread', async t => {
  const onlyOnline = json => route => new URL(route.request().url()).searchParams.get('source') === 'online'
    ? route.fulfill({ json }) : route.fulfill({ status: 422 });
  const page = await open(t, 'search?source=online', { archive_loaded: true, local_error: 'Invalid export', online }, {
    '/api/users': route => route.fulfill({ status: 422 }),
    '/api/chats': onlyOnline([chat]), '/api/messages': onlyOnline({ messages: [message], total: 1 }),
  });
  await page.locator('main :is(.childmatch, .error:not([role=alert]))').first().waitFor();
  assert.equal(await page.locator('.childmatch').count(), 1);
  await page.locator('.childmatch').click();
  await page.locator('main :is(.bubble, .error)').first().waitFor();
  assert.match(await page.locator('main').innerText(), /zebra/);
});

test('a sync change while reading preserves the open thread until the reader refreshes', async t => {
  const status = { online, online_revision: 'first' };
  const responses = { '/api/chats': [chat], '/api/messages': { messages: [message], total: 1 } };
  const page = await open(t, 'conversation?id=online%3A77%3A42', status, responses);
  await page.locator('.bubble').waitFor();
  status.online_revision = 'next';
  responses['/api/messages'] = { messages: [{ ...message, text: 'changed' }], total: 1 };
  const updated = page.waitForResponse('**/api/pipeline/status');
  await page.clock.fastForward(16000);
  await updated;
  await page.waitForLoadState('networkidle');
  assert.match(await page.locator('.bubble').innerText(), /zebra/);
  await page.getByRole('button', { name: 'Refresh conversation' }).click();
  await page.locator('.bubble').filter({ hasText: 'changed' }).waitFor();
});

test('Settings queues a refresh rather than discarding a slow archive read', async t => {
  const pending = Promise.withResolvers();
  const started = Promise.withResolvers();
  let requests = 0;
  const page = await open(t, 'settings', async route => {
    requests++;
    if (requests === 1) {
      started.resolve();
      await pending.promise;
    }
    await route.fulfill({ json: { archive_loaded: false, online, capture: { state: 'stopped' }, run: null } });
  }, {
    '/api/settings/collection': { local_change_capture: false, telegram_account_sync: false },
    '/api/account-sync/status': { state: 'needs_login', logged_in: false, archived_messages: 1 },
  });
  await started.promise;
  await page.getByTestId('account-sync').filter({ hasText: 'Needs login' }).waitFor();
  await page.clock.fastForward(1100);
  const concurrent = requests;
  pending.resolve();
  await page.getByTestId('online-message-count').waitFor();
  await page.waitForLoadState('networkidle');
  assert.equal(concurrent, 1);
  assert.equal(requests, 2);
});

test('dashboard runs only checked accounts and can stop the same run after navigation', async t => {
  const large = '18446744073709551615';
  const choices = [{id:'1', name:'First'}, {id:large, name:'Second'}, {id:'3', name:null}];
  const status = {};
  const calls = [];
  const page = await open(t, '', status, {
    '/api/pipeline/accounts': choices,
    '/api/pipeline/runs': route => {
      calls.push(route.request().postDataJSON());
      status.run = { id: 'run1', state: 'running', account_count: 2, stages: [
        { name: 'backup', label: 'Backup', state: 'running' },
      ] };
      return route.fulfill({ status: 202, json: status.run });
    },
    '/api/pipeline/runs/run1/cancel': route => {
      calls.push(route.request().method());
      status.run = { ...status.run, state: 'cancelled', stages: [] };
      return route.fulfill({ status: 202, json: status.run });
    },
    '/api/settings/collection': { local_change_capture: false, telegram_account_sync: false },
    '/api/account-sync/status': { state: 'needs_login', logged_in: false },
  });
  await page.locator('#pipeline-panel').waitFor();
  const choose = page.getByRole('button', { name: 'Choose accounts' });
  assert.equal(await choose.count(), 1);
  await choose.click();
  const submit = page.getByTestId('run-pipeline');
  assert.ok(await submit.isDisabled());
  await page.getByRole('button', { name: 'Select all' }).click();
  await page.getByRole('button', { name: 'Clear selection' }).click();
  assert.ok(await submit.isDisabled());
  await page.getByRole('checkbox', {name:'Second'}).press('Space');
  await page.getByRole('checkbox', {name:'account-3'}).check();
  await submit.click();
  await page.getByText('Stop run').waitFor();
  assert.deepEqual(calls, [{accounts:[large, '3']}]);
  await page.goto('http://viewer.test/#/settings');
  await page.getByText('Stop run').click();
  await choose.waitFor();
  assert.match(await page.getByTestId('pipeline-button').innerText(), /Stopped/);
  assert.deepEqual(calls, [{accounts:[large, '3']}, 'POST']);
});

test('empty or outdated choices cannot start an all-account run', async t => {
  let requests = 0;
  const calls = [];
  const page = await open(t, '', {}, {
    '/api/pipeline/accounts': route => route.fulfill({json: requests++ ? [{id:'7', name:'Sample'}] : []}),
    '/api/pipeline/runs': route => {
      calls.push(route.request().postDataJSON());
      return route.fulfill({ status: 422, json: {detail:'private'} });
    },
  });
  await page.locator('#pipeline-panel').waitFor();
  const choose = page.getByText('Choose accounts', {exact:true});
  assert.equal(await choose.count(), 1);
  await choose.click();
  await page.getByText(/No local account databases/).waitFor();
  assert.equal(await page.getByTestId('run-pipeline').count(), 0);
  await page.getByText('Refresh accounts').click();
  await page.getByRole('checkbox', {name:'Sample'}).check();
  await page.getByTestId('run-pipeline').click();
  const alert = await page.getByRole('alert').innerText();
  assert.match(alert, /no longer available/);
  assert.doesNotMatch(alert, /private/);
  await page.getByRole('button', {name:'Refresh accounts'}).click();
  assert.ok(await page.getByTestId('run-pipeline').isDisabled());
  assert.deepEqual(calls, [{accounts:['7']}]);
});

test('dashboard refreshes synced data without resetting the local account picker', async t => {
  const status = { online, online_revision: 'first' };
  const responses = {
    '/api/pipeline/accounts': [{ id: '1', name: 'Sample' }],
    '/api/stats': { total_messages: 1, total_chats: 1, total_people: 1, total_media: 0, weekly_flow: {weeks: []} },
    '/api/chats': [{...chat, message_count: 1}], '/api/messages': { messages: [message], total: 1 },
  };
  const page = await open(t, '', status, responses);
  await page.getByText('Choose accounts', {exact:true}).click();
  const checkbox = page.getByRole('checkbox', {name:'Sample'});
  await checkbox.check();
  await checkbox.focus();
  status.online_revision = 'second';
  responses['/api/stats'].total_messages = 2;
  await page.clock.fastForward(16000);
  await page.getByTestId('total-Messages').filter({ hasText: '2' }).waitFor();
  assert.equal(await page.locator('fieldset input:checked').count(), 1);
  assert.ok(await checkbox.evaluate(el => el === document.activeElement));
});

for (const scenario of ['collision', 'missing', 'next page', 'deleted target', 'folded photo', 'folded alias', 'same-second reuse']) {
  test(`media links select a local attachment from the displayed account: ${scenario}`, async t => {
    const linked_message = { peer_id: '42', peer_name: 'Shared peer', timestamp: 100 };
    const item = { account: 'account-22', filename: 'same.txt', media_type: 'document', linked_message };
    if (scenario === 'deleted target') {
      item.media_type = 'deleted';
      item.deleted_target = 'cached-original';
    }
    if (scenario === 'folded photo') {
      item.filename = 'telegram-cloud-photo-size-4-123-y';
      item.thumbnail = 'telegram-cloud-photo-size-4-123-s';
    }
    if (scenario === 'folded alias') linked_message.filename = 'same.txt.bin';
    const local = { ...message, peer_id: '42', origin: 'local', _account: 'account-22' };
    const filename = scenario === 'folded photo' ? 'telegram-cloud-photo-size-4-123-m'
      : linked_message.filename ?? item.deleted_target ?? item.filename;
    const target = { ...local, key: 'right', text: 'Correct attachment', media: [{ filename }] };
    const other = { ...target, key: 'wrong', text: 'Other account', _account: 'account-11' };
    const rows = [{ ...message, peer_id: '42' }, { ...local, key: 'unrelated', media: [] }];
    if (scenario === 'collision') rows.push(other);
    if (scenario === 'folded photo') rows.push({ ...local, key: 'other-dc', media: [{ filename: 'telegram-cloud-photo-size-5-123-m' }] });
    if (scenario === 'next page') {
      rows.push(...Array.from({ length: 50 }, (_, i) => ({ ...local, key: `extra:${i}`, media: [] })));
    }
    if (scenario !== 'missing') rows.push(target);
    if (scenario === 'same-second reuse') rows.push({ ...target, key: 'later' });
    let lookup;
    const page = await open(t, 'media', { archive_loaded: true, online }, {
      '/api/chats': [
        ...(scenario === 'deleted target' ? [{ ...chat, id: '88', origin: 'local', all_peer_ids: ['88', '42'], databases: ['account-11'] }] : []),
        { ...chat, id: '42', origin: 'both', all_peer_ids: ['42'], databases: ['account-11', 'account-22', 'online:77'] },
      ],
      '/api/users': { users: [] },
      '/api/media': { media: [item], page: 1, per_page: 24, total: 1, total_pages: 1, counts: { all: 1 } },
      '/api/messages': route => {
        const p = new URL(route.request().url()).searchParams;
        lookup = p;
        const matches = rows.filter(r => (!p.has('database') || r._account === p.get('database')) &&
          (!p.has('source') || r.origin === p.get('source')));
        if (scenario === 'same-second reuse' && p.get('order') !== 'asc') matches.reverse();
        const size = Number(p.get('per_page'));
        const offset = Number(p.get('offset') ?? ((Number(p.get('page') ?? 1) - 1) * size));
        return route.fulfill({ json: { messages: matches.slice(offset, offset + size), offset, total: matches.length,
          total_pages: Math.ceil(matches.length / size) } });
      },
    });
    await page.getByRole('button', { name: `Open ${item.filename}` }).click();
    const link = page.getByRole('dialog').getByRole('link', { name: 'Shared peer' });
    const href = await link.getAttribute('href');
    assert.equal(href, scenario === 'missing' ? '#/conversation?id=42' : '#/conversation?id=42&msg=right');
    assert.equal(lookup.get('database'), item.account);
    assert.equal(lookup.get('source'), 'local');
    assert.equal(lookup.get('peer_id'), linked_message.peer_id);
    if (scenario === 'collision') {
      await link.click();
      assert.equal(await page.locator('.chatlog .marked p').innerText(), 'Correct attachment');
    }
  });
}
