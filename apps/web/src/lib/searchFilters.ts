import type { IconName } from "./icons";

// Result kinds and conversation types a search can be narrowed to.
export type TypeToken = "person" | "user" | "bot" | "secret" | "group" | "channel" | "fts" | "message" | "file";
export type ConvType = Exclude<TypeToken, "person" | "message" | "file">;
export type RangeKey = "any" | "24h" | "7d" | "14d" | "30d" | "custom";
// Where a row comes from: the local Postbox export or the synced Telegram account archive.
export type SourceKey = "local" | "online";

export const sources: { value: SourceKey; label: string }[] = [
  { value: "local", label: "Local" },
  { value: "online", label: "Online" },
];

export const typeTokens: { value: TypeToken; label: string; icon: IconName }[] = [
  { value: "person", label: "People", icon: "person" },
  { value: "user", label: "Direct chats", icon: "chat" },
  { value: "bot", label: "Bots", icon: "bot" },
  { value: "secret", label: "Secret chats", icon: "lock" },
  { value: "group", label: "Groups", icon: "group" },
  { value: "channel", label: "Channels", icon: "channel" },
  { value: "fts", label: "Has recovered text", icon: "recover" },
  { value: "message", label: "Messages", icon: "message" },
  { value: "file", label: "Files", icon: "media" },
];

export const convTypes: ConvType[] = ["user", "bot", "secret", "group", "channel", "fts"];

export const ranges: { value: RangeKey; label: string; days?: number }[] = [
  { value: "any", label: "Any time" },
  { value: "24h", label: "Last 24 hours", days: 1 },
  { value: "7d", label: "Last 7 days", days: 7 },
  { value: "14d", label: "Last 14 days", days: 14 },
  { value: "30d", label: "Last 30 days", days: 30 },
  { value: "custom", label: "Custom range" },
];

export interface Filters {
  q: string;
  types: TypeToken[];
  chats: string[];
  users: string[];
  range: RangeKey;
  start: string; // YYYY-MM-DD, UTC, custom range only
  end: string;
  // Empty means both sources.
  source?: SourceKey | "";
}

export const emptyFilters = (q = ""): Filters => ({ q, types: [], chats: [], users: [], range: "any", start: "", end: "", source: "" });

const list = (v: string | null) => (v ? v.split(",").filter(Boolean) : []);
const isoDay = /^\d{4}-\d{2}-\d{2}$/;

export function parseFilters(p: URLSearchParams): Filters {
  const types = list(p.get("type")).filter((t): t is TypeToken => typeTokens.some((x) => x.value === t));
  const range = ranges.find((r) => r.value === p.get("range"))?.value ?? "any";
  const start = p.get("start") ?? "";
  const end = p.get("end") ?? "";
  const custom = range === "custom" && isoDay.test(start) && isoDay.test(end) && start <= end;
  return {
    q: p.get("q") ?? "",
    types,
    chats: list(p.get("chat")),
    users: list(p.get("from")),
    range: range === "custom" && !custom ? "any" : range,
    start: custom ? start : "",
    end: custom ? end : "",
    source: sources.find((s) => s.value === p.get("source"))?.value ?? "",
  };
}

export function serializeFilters(f: Filters): string {
  const p = new URLSearchParams();
  if (f.q) p.set("q", f.q);
  if (f.types.length) p.set("type", f.types.join(","));
  if (f.chats.length) p.set("chat", f.chats.join(","));
  if (f.users.length) p.set("from", f.users.join(","));
  if (f.range !== "any") p.set("range", f.range);
  if (f.range === "custom") {
    p.set("start", f.start);
    p.set("end", f.end);
  }
  if (f.source) p.set("source", f.source);
  return p.toString();
}

// Inclusive Unix-second bounds. Relative presets count back from the newest
// archived message, so an old snapshot still shows its last days of activity.
export function rangeBounds(f: Filters, latest: number | null): { since?: number; until?: number } {
  if (f.range === "custom") {
    return { since: Date.parse(`${f.start}T00:00:00Z`) / 1000, until: Date.parse(`${f.end}T00:00:00Z`) / 1000 + 86399 };
  }
  const days = ranges.find((r) => r.value === f.range)?.days;
  if (!days || latest == null) return {};
  return { since: latest - days * 86400, until: latest };
}

export function rangeLabel(f: Pick<Filters, "range" | "start" | "end">): string {
  if (f.range === "custom") return `${f.start || "…"} → ${f.end || "…"}`;
  return ranges.find((r) => r.value === f.range)?.label ?? "Any time";
}

export function filtersActive(f: Filters): boolean {
  return f.types.length > 0 || f.chats.length > 0 || f.users.length > 0 || f.range !== "any" || !!f.source;
}
