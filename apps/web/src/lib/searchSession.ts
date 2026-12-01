import { api, type Schemas } from "../api/client";

export type Chat = Schemas["Chat"];
export type User = Schemas["User"];
export type Row = Schemas["MessageRow"];

// Archive-wide lookups the search page needs for chips and parent rows.
// The loaded snapshot does not change while the page is open, so fetch once.
export interface Base {
  chats: Chat[];
  users: User[];
  latest: number | null;
}

let base: Promise<Base> | null = null;

export function loadBase(): Promise<Base> {
  base ??= Promise.all([api.chats(), api.users({ per_page: 1000 }), api.messages({ per_page: 1 })]).then(
    ([chats, users, page]) => ({ chats, users: users.users, latest: page.latest_timestamp ?? null }),
  );
  base.catch(() => (base = null));
  return base;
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
  bounds: { since?: number; until?: number };
  files?: Schemas["MediaItem"][];
  fileTotal?: number;
}

export const session: { snapshot: Snapshot | null; cameFromSearch: boolean } = {
  snapshot: null,
  cameFromSearch: false,
};

export function searchHref(): string {
  const q = session.snapshot?.query;
  return q ? `#/search?${q}` : "#/search";
}

export function conversationHref(chatId: string, key?: string): string {
  const p = new URLSearchParams({ id: chatId });
  if (key) p.set("msg", key);
  return `#/conversation?${p}`;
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
