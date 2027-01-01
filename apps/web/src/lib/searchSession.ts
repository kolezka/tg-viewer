import { api, ApiError, type Schemas } from "../api/client";

export type Chat = Schemas["Chat"];
export type User = Schemas["User"];
export type Row = Schemas["MessageRow"];

// Archive-wide lookups the search page needs for chips and parent rows.
// Shared until the pipeline replaces the snapshot or the sync archive changes.
export interface Base {
  chats: Chat[];
  users: User[];
  latest: number | null;
}

let base: Promise<Base> | null = null;

export function loadBase(local = true): Promise<Base> {
  if (base) return base;
  const people = local ? api.users({ per_page: 1000 }).then((page) => page.users) : Promise.resolve([]);
  const source = local ? undefined : "online";
  const pending = Promise.all([api.chats({ source }), people, api.messages({ per_page: 1, source })]).then(
    ([chats, users, page]) => ({ chats, users, latest: page.latest_timestamp ?? null }),
  );
  base = pending;
  pending.catch(() => {
    if (base === pending) base = null;
  });
  return pending;
}

export function findChat(chats: Chat[], id: string): Chat | undefined {
  return chats.find(c => c.id === id || c.online_ids?.includes(id));
}

export function invalidateSearch() {
  base = null;
  if (session.snapshot) session.lastQuery = session.snapshot.query;
  session.snapshot = null;
  session.cameFromSearch = false;
}

// Results and scroll position of the last search, so returning from a
// conversation shows the same stream at the same place.
export interface Snapshot {
  query: string;
  people: User[];
  convs: Chat[];
  msgs: Row[];
  msgTotal: number;
  peerTotals: Record<string, number>;
  limit: number;
  scroll: number;
  peers: string[] | null;
  bounds: { since?: number; until?: number; source?: "local" | "online" };
  files?: Schemas["MediaItem"][];
  fileTotal?: number;
}

export const session: { snapshot: Snapshot | null; lastQuery?: string; cameFromSearch: boolean } = {
  snapshot: null,
  cameFromSearch: false,
};

export function searchHref(): string {
  const q = session.snapshot?.query ?? session.lastQuery;
  return q ? `#/search?${q}` : "#/search";
}

// Pages a conversation can be opened from. Search is the default and keeps
// the URL free of an origin param; other origins name themselves.
export type ConversationOrigin = "search" | "dashboard";

export function conversationHref(chatId: string, key?: string, origin: ConversationOrigin = "search"): string {
  const p = new URLSearchParams({ id: chatId });
  if (key) p.set("msg", key);
  if (origin !== "search") p.set("from", origin);
  return `#/conversation?${p}`;
}

export function conversationOrigin(params: URLSearchParams): ConversationOrigin {
  return params.get("from") === "dashboard" ? "dashboard" : "search";
}

export const typeLabel: Record<string, string> = {
  user: "Direct chat",
  bot: "Bot",
  secret: "Secret chat",
  group: "Group",
  channel: "Channel",
  other: "Conversation",
};

export const typeIcon = {
  user: "chat",
  bot: "bot",
  secret: "lock",
  group: "group",
  channel: "channel",
  other: "chat",
} as const;

export function chatIcon(type: string) {
  return typeIcon[type as keyof typeof typeIcon] ?? "chat";
}

// Map a message's peer_id to its conversation. FTS rows carry the bare peer
// id without the namespace hi-word, so fall back to the low 32 bits.
export function peerIndex(chats: Chat[]): (peer: unknown) => Chat | undefined {
  const exact = new Map<string, Chat>();
  const low = new Map<string, Chat>();
  for (const c of chats) {
    for (const p of c.all_peer_ids) {
      if (!exact.has(p)) exact.set(p, c);
      const n = Number(p);
      if (Number.isSafeInteger(n)) {
        const k = String(n % 2 ** 32);
        if (!low.has(k)) low.set(k, c);
      }
    }
  }
  return (peer) => {
    const k = String(peer ?? "");
    return exact.get(k) ?? low.get(k);
  };
}

export function mediaOf(m: Row): { filename?: string; media_type?: string; mime_type?: string; account?: string }[] {
  const media = (m as Record<string, unknown>).media;
  return Array.isArray(media) ? media.filter((x) => x && typeof x === "object") : [];
}

export function accountOf(m: Row): string {
  const a = (m as Record<string, unknown>)._account;
  return typeof a === "string" ? a : "";
}

export function isRecovered(m: Row): boolean {
  return (m as Record<string, unknown>).source === "fts";
}

// Rows synced from the Telegram account archive, next to the local export.
export function isOnline(m: Row): boolean {
  return m.origin === "online";
}

export function versionsTitle(m: Row): string {
  const prior = m.prior_versions ?? [];
  if (!prior.length) return "Edited after it was first synced";
  return `Earlier text: ${prior.map((v) => `"${v.text}"`).join(", ")}`;
}

// The online archive is unreadable: message pages carry the reason in
// online_status, and source=online requests answer 503 online_archive_error.
export function onlineArchiveError(e: unknown): string {
  if (!(e instanceof ApiError) || e.status !== 503) return "";
  try {
    const d = (JSON.parse(e.body) as { detail?: { code?: string; message?: string } }).detail;
    return d?.code === "online_archive_error" ? d.message ?? "Online archive is unreadable." : "";
  } catch {
    return "";
  }
}
