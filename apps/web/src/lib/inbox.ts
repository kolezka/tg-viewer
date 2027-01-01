import { api, ApiError, type Schemas } from "../api/client";

export const INBOX_REFRESH_MS = 2000;
const PAGE_SIZE = 100;
type Message = Schemas["InboxMessage"];
type Peer = Pick<Schemas["InboxConversation"], "account" | "peer_id">;

function errorText(error: unknown): string {
  if (error instanceof ApiError) {
    try {
      const detail = JSON.parse(error.body)?.detail;
      if (typeof detail === "string" && detail) return detail;
    } catch {
      return error.message;
    }
  }
  return error instanceof Error ? error.message : String(error);
}

export type InboxResult<T> = { data?: T; error?: string };

export function pollInbox<T>(request: () => Promise<T>, publish: (result: InboxResult<T>) => void) {
  let data: T | undefined;
  let stopped = false;
  let busy = false;
  async function refresh() {
    if (busy || stopped) return;
    busy = true;
    try {
      data = await request();
    } catch (error) {
      if (!stopped) publish({ data, error: errorText(error) });
      return;
    } finally {
      busy = false;
    }
    if (!stopped) publish({ data });
  }
  void refresh();
  const timer = setInterval(refresh, INBOX_REFRESH_MS);
  return () => {
    stopped = true;
    clearInterval(timer);
  };
}

export type InboxHistory = InboxResult<Message[]> & { hasOlder: boolean; loadingOlder: boolean };

export function inboxThread(
  { account, peer_id }: Peer,
  publish: (history: InboxHistory) => void,
  request = api.inboxMessages,
) {
  let pages: Message[][] = [];
  let history: InboxHistory = { hasOlder: false, loadingOlder: false };
  let generation = 0;
  let stopped = false;
  let busy = false;

  async function load(older: boolean) {
    // A user paging back takes priority over an in-flight background refresh.
    if (stopped || (older ? !history.hasOlder || history.loadingOlder : busy)) return;
    const current = ++generation;
    busy = true;
    if (older) {
      history = { ...history, loadingOlder: true, error: undefined };
      publish(history);
    }

    // Rebuild every loaded page from fresh cursors before replacing the view.
    // New arrivals can move the page boundaries, even within a single second.
    const next = older ? [...pages] : [];
    const depth = older ? pages.length + 1 : Math.max(1, pages.length);
    try {
      while (next.length < depth) {
        const tail = next.at(-1)?.at(-1);
        const cursor = tail ? { before_ts: tail.ts ?? 0, before_key: tail.key_hex } : {};
        const page = await request({ account, peer_id, ...cursor, limit: PAGE_SIZE });
        if (current !== generation) return;
        next.push(page);
        if (page.length < PAGE_SIZE) break;
      }
      pages = next;
      history = { data: pages.flat().reverse(), hasOlder: pages.at(-1)?.length === PAGE_SIZE, loadingOlder: false };
    } catch (error) {
      if (current !== generation) return;
      history = { ...history, error: errorText(error), loadingOlder: false };
    }
    busy = false;
    publish(history);
  }

  return {
    refresh: () => load(false),
    loadOlder: () => load(true),
    stop: () => {
      stopped = true;
      generation++;
    },
  };
}
