// Endpoints used by People, Media, File traces and Archive tools.
// Kept apart from client.ts so parallel page work does not collide there.
import { ApiError, type Schemas } from "./client";

declare const TG_VIEWER_API_BASE: string;
const base = typeof TG_VIEWER_API_BASE === "undefined" ? "" : TG_VIEWER_API_BASE.replace(/\/+$/, "");

async function get<T>(path: string, params: Record<string, string | number | boolean | undefined> = {}): Promise<T> {
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === "" || v === false) continue;
    u.set(k, String(v));
  }
  const q = u.toString();
  const res = await fetch(`${base}${path}${q ? `?${q}` : ""}`);
  if (!res.ok) throw new ApiError(res.status, await res.text());
  return (await res.json()) as T;
}

export type Person = Schemas["User"];
export type Membership = Schemas["Membership"];

export const archive = {
  people: (params: { search?: string; conversation?: string; page?: number; per_page?: number }) =>
    get<Schemas["UsersPage"]>("/api/users", params),
  person: (id: string) => get<Person>(`/api/users/${encodeURIComponent(id)}`),
  chats: (params: { search?: string; type?: string } = {}) => get<Schemas["Chat"][]>("/api/chats", params),
  ghosts: (params: { kind?: string; search?: string; page?: number; per_page?: number }) =>
    get<Schemas["GhostPage"]>("/api/ghosts", params),
  exportData: () => get<Schemas["ExportData"]>("/api/export-data"),
  exportDataUrl: `${base}/api/export-data`,
};
