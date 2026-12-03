import type { Schemas } from "../api/client";

export type MediaItem = Schemas["MediaItem"];
export type MediaKind = "photo" | "video" | "audio" | "gif" | "sticker" | "document";

// Message media rows (Search, Conversation) carry a subset of MediaItem and
// often lack media_type, so the resolver accepts the loose shape too.
export interface MediaLike {
  filename?: string;
  media_type?: string | null;
  mime_type?: string | null;
  account?: string;
}

// Same resolution order as the removed React MediaTile: declared type, then MIME, then extension.
export function mediaKind(item: MediaLike): MediaKind {
  const t = (item.media_type ?? "").toLowerCase();
  if (t === "photo" || t === "video" || t === "audio" || t === "sticker" || t === "gif") return t;
  if (t === "avatar") return "photo";
  if (t === "deleted") return "document";
  const mime = (item.mime_type ?? "").toLowerCase();
  if (mime.startsWith("image/gif")) return "gif";
  if (mime.startsWith("image/")) return "photo";
  if (mime.startsWith("video/")) return "video";
  if (mime.startsWith("audio/")) return "audio";
  const name = (item.filename ?? "").toLowerCase();
  if (/\.(jpe?g|png|webp|heic|bmp)$/.test(name)) return "photo";
  if (/\.gif$/.test(name)) return "gif";
  if (/\.(mp4|webm|mov|m4v|mkv|avi)$/.test(name)) return "video";
  if (/\.(mp3|m4a|ogg|opus|wav|aac|flac)$/.test(name)) return "audio";
  if (/^(secret-)?file-/.test(name)) return "photo";
  return "document";
}

export function extension(item: MediaLike): string {
  const m = /\.([a-z0-9]{1,5})$/i.exec(item.filename ?? "");
  if (m) return m[1].toUpperCase();
  const sub = (item.mime_type ?? "").split("/")[1];
  return sub ? sub.toUpperCase() : "FILE";
}

export function mediaKey(item: MediaItem): string {
  return `${item.account}/${item.filename}`;
}
