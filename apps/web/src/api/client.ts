import type { components } from "./types";

declare const TG_VIEWER_API_BASE: string;
const base = typeof TG_VIEWER_API_BASE === "undefined" ? "" : TG_VIEWER_API_BASE.replace(/\/+$/, "");

// The API deliberately permits only reads across origins, even with CORS configured.
export const crossOrigin = !!base && new URL(base, location.href).origin !== location.origin;

export type Schemas = components["schemas"];

export class ApiError extends Error {
  constructor(public status: number, public body: string) {
    super(`HTTP ${status}: ${body}`);
  }
}

// Data endpoints answer 503 {"detail": {"code": "archive_not_loaded"}} in
// WebUI-first mode before a pipeline run has loaded an archive.
export function isArchiveNotLoaded(status: number, body: string): boolean {
  if (status !== 503) return false;
  try {
    return (JSON.parse(body) as { detail?: { code?: string } }).detail?.code === "archive_not_loaded";
  } catch {
    return false;
  }
}

const notLoadedListeners = new Set<() => void>();

// Lets the pipeline store learn about the state from any page's request, even
// before its first status poll returns.
export function onArchiveNotLoaded(listener: () => void): () => void {
  notLoadedListeners.add(listener);
  return () => notLoadedListeners.delete(listener);
}

export async function checkResponse(res: Response): Promise<Response> {
  if (res.ok) return res;
  const body = await res.text();
  if (isArchiveNotLoaded(res.status, body)) for (const l of notLoadedListeners) l();
  throw new ApiError(res.status, body);
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await checkResponse(await fetch(base + path, init));
  return (await res.json()) as T;
}

const json = (method: string, body: unknown): RequestInit => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

export const api = {
  stats: () => request<Schemas["Stats"]>("/api/stats"),
  pipelineStatus: () => request<Schemas["PipelineStatus"]>("/api/pipeline/status"),
  pipelineAccounts: () => request<Schemas["PipelineAccount"][]>("/api/pipeline/accounts"),
  startPipelineRun: (accounts: string[]) =>
    request<Schemas["PipelineRun"]>("/api/pipeline/runs", json("POST", { accounts })),
  cancelPipelineRun: (id: string) =>
    request<Schemas["PipelineRun"]>(`/api/pipeline/runs/${encodeURIComponent(id)}/cancel`, json("POST", {})),
  collectionSettings: () => request<Schemas["CollectionSettings"]>("/api/settings/collection"),
  saveCollectionSettings: (settings: Schemas["CollectionSettings"]) =>
    request<Schemas["CollectionSettings"]>("/api/settings/collection", json("PUT", settings)),
  // Telegram account sync: login steps never echo the submitted secrets.
  accountSyncStatus: () => request<Schemas["AccountSyncStatus"]>("/api/account-sync/status"),
  accountSyncLogin: (body: Schemas["LoginStart"]) =>
    request<Schemas["AccountSyncStatus"]>("/api/account-sync/login", json("POST", body)),
  accountSyncCode: (code: string) =>
    request<Schemas["AccountSyncStatus"]>("/api/account-sync/login/code", json("POST", { code })),
  accountSyncPassword: (password: string) =>
    request<Schemas["AccountSyncStatus"]>("/api/account-sync/login/password", json("POST", { password })),
  accountSyncCancelLogin: () => request<Schemas["AccountSyncStatus"]>("/api/account-sync/login/cancel", json("POST", {})),
  accountSyncLogout: () => request<Schemas["AccountSyncStatus"]>("/api/account-sync/logout", json("POST", {})),
  accountSyncStart: () => request<Schemas["AccountSyncStatus"]>("/api/account-sync/runs", json("POST", {})),
  databases: () => request<Schemas["DatabaseSummary"][]>("/api/databases"),
  database: (name: string) =>
    request<Schemas["DatabaseDetail"]>(`/api/database/${encodeURIComponent(name)}`),
  users: (params: { search?: string; page?: number; per_page?: number } = {}) =>
    request<Schemas["UsersPage"]>(`/api/users?${qs(params)}`),
  chats: (params: {
    search?: string;
    type?: string;
    user_id?: string;
    ids?: string;
    since?: number;
    until?: number;
    source?: "local" | "online" | "";
  } = {}) =>
    request<Schemas["Chat"][]>(`/api/chats?${qs(params)}`),
  messages: (params: {
    page?: number;
    per_page?: number;
    database?: string;
    search?: string;
    peer_id?: string;
    since?: number;
    until?: number;
    order?: "asc" | "desc";
    offset?: number;
    anchor?: string;
    source?: "local" | "online" | "";
  } = {}) => request<Schemas["MessagesPage"]>(`/api/messages?${qs(params)}`),
  media: (params: {
    search?: string;
    type?: string;
    account?: string;
    page?: number;
    per_page?: number;
  } = {}) => request<Schemas["MediaPage"]>(`/api/media?${qs(params)}`),
  mediaUrl: (account: string, filename: string) =>
    `${base}/api/media/${encodeURIComponent(account)}/${encodeURIComponent(filename)}`,
  storage: (params: {
    tombstone_only?: boolean;
    source?: string;
    search?: string;
    page?: number;
    per_page?: number;
  } = {}) => request<Schemas["StoragePage"]>(`/api/storage?${qs(params)}`),
  logs: (params: {
    event_type?: string;
    ghost_only?: boolean;
    peer_id?: string;
    account?: string;
    search?: string;
    page?: number;
    per_page?: number;
  } = {}) => request<Schemas["LogEventPage"]>(`/api/logs?${qs(params)}`),
  forensics: (params: {
    tombstone_only?: boolean;
    with_message?: boolean;
    with_log?: boolean;
    account?: string;
    search?: string;
    page?: number;
    per_page?: number;
  } = {}) => request<Schemas["ForensicPage"]>(`/api/forensics?${qs(params)}`),
  inboxStatus: () => request<Schemas["InboxStatus"]>("/api/inbox/status"),
  inboxConversations: () => request<Schemas["InboxConversation"][]>("/api/inbox/conversations"),
  inboxMessages: (params: {
    account: string;
    peer_id: string;
    before_ts?: number;
    before_key?: string;
    limit?: number;
  }) =>
    request<Schemas["InboxMessage"][]>(`/api/inbox/messages?${qs(params)}`),
  inboxObjectUrl: (sha256: string) => `${base}/api/inbox/object/${sha256}`,
};

function qs(params: Record<string, string | number | boolean | undefined>): string {
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === "" || v === false) continue;
    u.set(k, String(v));
  }
  return u.toString();
}
