import { expect, test } from "bun:test";
import { type api, ApiError, type Schemas } from "../src/api/client";
import { inboxThread, pollInbox, type InboxHistory } from "../src/lib/inbox";

type Message = Schemas["InboxMessage"];
type Request = Parameters<typeof api.inboxMessages>[0];
const peer = { account: "one", peer_id: "42" };

function message(id: number, ts: number | null = 123): Message {
  return {
    key_hex: id.toString(16).padStart(4, "0"), ts, text: String(id), direction: "incoming",
    first_seen_at: 123, gone_at: null, revisions: [], media: [],
  };
}

const page = (head: number) => Array.from({ length: 100 }, (_, i) => message(head - i));

test("each refresh follows the new compound cursor through all loaded pages", async () => {
  const requests: Request[] = [];
  const updates: InboxHistory[] = [];
  const edited = { ...message(1), gone_at: 200, revisions: [{ replaced_at: 150, text: "original" }] };
  const replies = [page(101), [message(1)], page(102), [message(2), edited]];
  const thread = inboxThread(peer, (value) => updates.push(value), async (params) => {
    requests.push(params);
    return replies.shift()!;
  });
  await thread.refresh();
  await thread.loadOlder();
  expect(updates.at(-1)?.data?.length).toBe(101);
  expect(updates.at(-1)?.hasOlder).toBe(false);
  await thread.refresh();
  const latest = updates.at(-1)!.data!;
  expect(requests).toEqual([
    { ...peer, limit: 100 }, { ...peer, limit: 100, before_ts: 123, before_key: "0002" },
    { ...peer, limit: 100 }, { ...peer, limit: 100, before_ts: 123, before_key: "0003" },
  ]);
  expect(latest.map((m) => Number(m.text))).toEqual(Array.from({ length: 102 }, (_, i) => i + 1));
  expect(latest[0]).toEqual(edited);
});

test("a slow refresh cannot overwrite older messages or start a competing page fetch", async () => {
  const stale = Promise.withResolvers<Message[]>();
  const older = Promise.withResolvers<Message[]>();
  const requests: Request[] = [];
  const updates: InboxHistory[] = [];
  const thread = inboxThread(peer, (value) => updates.push(value), async (params) => {
    requests.push(params);
    if (requests.length === 1) return [...page(101).slice(0, 99), message(2, null)];
    return params.before_key ? older.promise : stale.promise;
  });
  await thread.refresh();
  const refreshing = thread.refresh();
  const paging = thread.loadOlder();
  await thread.loadOlder();
  await thread.refresh();
  expect(requests.length).toBe(3);
  expect(requests[2]).toEqual({ ...peer, limit: 100, before_ts: 0, before_key: "0002" });
  older.resolve([message(1, null)]);
  await paging;
  stale.resolve([message(999)]);
  await refreshing;
  expect(updates.at(-1)?.data?.[0]).toEqual(message(1, null));
  expect(updates.at(-1)?.data?.length).toBe(101);
});

test("switching account or peer drops late replies and older-page errors from previous selections", async () => {
  const first = Promise.withResolvers<Message[]>();
  const older = Promise.withResolvers<Message[]>();
  const requests: Request[] = [];
  const updates: InboxHistory[] = [];
  const publish = (value: InboxHistory) => updates.push(value);
  const a = inboxThread(peer, publish, () => first.promise);
  const pending = a.refresh();
  a.stop();
  const b = inboxThread({ ...peer, account: "two" }, publish, async (params) => {
    requests.push(params);
    return params.before_key ? older.promise : page(101);
  });
  await b.refresh();
  const paging = b.loadOlder();
  b.stop();
  const c = inboxThread({ account: "two", peer_id: "43" }, publish, async (params) => {
    requests.push(params);
    return [message(300)];
  });
  await c.refresh();
  const count = updates.length;
  first.resolve([message(1)]);
  older.reject(new Error("old account"));
  await Promise.all([pending, paging]);
  expect(requests.map(({ account, peer_id }) => [account, peer_id])).toEqual([["two", "42"], ["two", "42"], ["two", "43"]]);
  expect(updates.length).toBe(count);
  expect(updates.at(-1)?.data).toEqual([message(300)]);
});

test("failed pages keep the last consistent view and can be retried", async () => {
  const updates: InboxHistory[] = [];
  let fail = true;
  const thread = inboxThread(peer, (value) => updates.push(value), async (params) => {
    if (!params.before_key) return page(101);
    if (fail) throw new ApiError(503, '{"detail":"archive unavailable"}');
    return [message(1)];
  });
  await thread.refresh();
  await thread.loadOlder();
  expect(updates.at(-1)).toEqual({
    data: page(101).reverse(), hasOlder: true, loadingOlder: false, error: "archive unavailable",
  });
  fail = false;
  await thread.loadOlder();
  expect(updates.at(-1)?.error).toBeUndefined();
  expect(updates.at(-1)?.data?.length).toBe(101);
});

test("stopping a list poll drops a pending response", async () => {
  const result = Promise.withResolvers<string>();
  const updates: unknown[] = [];
  const stop = pollInbox(() => result.promise, (value) => updates.push(value));
  stop();
  result.resolve("old archive");
  await result.promise;
  expect(updates).toEqual([]);
});
