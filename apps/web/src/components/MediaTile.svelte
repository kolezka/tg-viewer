<script lang="ts">
  import { api } from "../api/client";
  import { formatTimestamp } from "../lib/format";
  import { extension, mediaKind, type MediaItem } from "./mediaKind";

  let { item, onopen }: { item: MediaItem; onopen: () => void } = $props();

  let kind = $derived(mediaKind(item));
  let deleted = $derived(item.media_type === "deleted");
  let src = $derived(api.mediaUrl(item.account, item.filename));
  let broken = $state(false);
  const linked = $derived((item.linked_message ?? null) as { peer_name?: string; timestamp?: number } | null);

  function seek(e: Event) {
    const v = e.currentTarget as HTMLVideoElement;
    if (Number.isFinite(v.duration)) v.currentTime = Math.min(1, v.duration / 4);
  }
</script>

<button type="button" class="mediaTile" onclick={onopen} aria-label="Open {item.filename}">
  <span class="face">
    {#if deleted}
      <span class="label danger">Purged</span>
    {:else if broken}
      <span class="label">No preview</span>
    {:else if kind === "photo" || kind === "gif" || kind === "sticker"}
      <img {src} alt="" loading="lazy" onerror={() => (broken = true)} />
    {:else if kind === "video"}
      <video src={src} preload="metadata" muted onloadedmetadata={seek} onerror={() => (broken = true)}></video>
      <span class="play" aria-hidden="true">▶</span>
    {:else if kind === "audio"}
      <span class="label">Audio</span>
    {:else}
      <span class="label">{extension(item)}</span>
    {/if}
  </span>
  <strong>{item.filename}</strong>
  <small>{extension(item)} · {linked?.peer_name ?? "unlinked"}{linked?.timestamp ? ` · ${formatTimestamp(linked.timestamp)}` : ""}</small>
</button>

<style>
  .mediaTile {
    display: grid;
    gap: 4px;
    padding: 8px;
    border: 1px solid var(--line);
    border-radius: 8px;
    background: var(--paper);
    color: inherit;
    text-align: left;
    cursor: pointer;
    font: inherit;
    min-width: 0;
  }
  .mediaTile:hover {
    border-color: var(--accent);
  }
  .face {
    position: relative;
    height: 110px;
    background: var(--wash);
    border-radius: 4px;
    display: grid;
    place-items: center;
    overflow: hidden;
  }
  img,
  video {
    width: 100%;
    height: 100%;
    object-fit: cover;
  }
  .play {
    position: absolute;
    font-size: 22px;
    color: var(--paper);
    text-shadow: 0 0 6px #0008;
  }
  .label {
    font-size: 12px;
    font-weight: 700;
    color: var(--accent);
    letter-spacing: 0.04em;
  }
  .label.danger {
    color: var(--danger);
  }
  strong {
    font-size: 13px;
    overflow-wrap: anywhere;
  }
  small {
    color: var(--sub);
    font-size: 12px;
  }
</style>
