<script lang="ts" module>
  export interface MediaEntry {
    filename?: string;
    media_type?: string | null;
    mime_type?: string | null;
    account?: string;
    width?: number | null;
    height?: number | null;
  }

  type Kind = "photo" | "video" | "audio" | "sticker" | "gif" | "document";

  // Message media rows often lack media_type, so fall back to mime, then
  // extension. Extensionless secret-chat files render as images and fall back
  // to the placeholder on error, like the previous UI.
  export function resolveType(item: MediaEntry): Kind {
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
</script>

<script lang="ts">
  import Icon from "./Icon.svelte";
  import { api } from "../api/client";

  let { item, account: fallbackAccount }: { item: MediaEntry; account: string } = $props();

  let failed = $state(false);
  let kind = $derived(resolveType(item));
  let account = $derived(item.account ?? fallbackAccount);
  let url = $derived(item.filename && account ? api.mediaUrl(account, item.filename) : "");

  // Skip the black opening frame of most clips.
  function seek(e: Event) {
    const v = e.currentTarget as HTMLVideoElement;
    if (Number.isFinite(v.duration) && v.duration > 0) v.currentTime = Math.min(1, v.duration / 4);
  }
</script>

{#if url && !failed && (kind === "photo" || kind === "sticker" || kind === "gif")}
  <a class="tile" href={url} target="_blank" rel="noreferrer">
    <img src={url} alt={item.filename} loading="lazy" onerror={() => (failed = true)} />
  </a>
{:else if url && !failed && kind === "video"}
  <!-- svelte-ignore a11y_media_has_caption -->
  <video class="tile" src={url} preload="metadata" muted playsinline controls onloadedmetadata={seek} onerror={() => (failed = true)}></video>
{:else if url && !failed && kind === "audio"}
  <audio src={url} controls preload="none" onerror={() => (failed = true)}></audio>
{:else}
  <span class="missing" title={failed ? "File not found in the backup" : undefined}>
    <Icon name={kind === "video" ? "media" : kind === "document" ? "logs" : "media"} />
    <span>{item.filename || "Unnamed file"}</span>
    <small>{failed ? `${kind} · not on disk` : kind}</small>
  </span>
{/if}

<style>
  .tile {
    display: block;
    max-width: min(100%, 320px);
    margin: 4px 0;
    border-radius: 8px;
    overflow: hidden;
  }
  .tile img {
    display: block;
    width: 100%;
    max-height: 260px;
    object-fit: cover;
  }
  video.tile {
    max-height: 260px;
    background: var(--line);
  }
  audio {
    display: block;
    margin: 4px 0;
    max-width: 100%;
  }
  .missing {
    display: inline-grid;
    grid-template-columns: auto 1fr;
    column-gap: 8px;
    align-items: center;
    margin: 4px 0;
    padding: 8px 10px;
    border: 1px dashed var(--line);
    border-radius: 6px;
    color: var(--sub);
    font-size: 12px;
    overflow-wrap: anywhere;
  }
  .missing small {
    grid-column: 2;
  }
</style>
