<script lang="ts">
  // Inline in a conversation (no `onopen`) or a clickable card in the Media grid.
  import Icon from "./Icon.svelte";
  import { api } from "../api/client";
  import { formatTimestamp } from "../lib/format";
  import { extension, mediaKind, type MediaLike } from "./mediaKind";

  let {
    item,
    account: fallbackAccount = "",
    onopen,
  }: {
    item: MediaLike & { linked_message?: unknown };
    account?: string;
    onopen?: () => void;
  } = $props();

  let failed = $state(false);
  let kind = $derived(mediaKind(item));
  let deleted = $derived(item.media_type === "deleted");
  let account = $derived(item.account ?? fallbackAccount);
  let url = $derived(item.filename && account ? api.mediaUrl(account, item.filename) : "");
  const linked = $derived((item.linked_message ?? null) as { peer_name?: string; timestamp?: number } | null);

  // Skip the black opening frame of most clips.
  function seek(e: Event) {
    const v = e.currentTarget as HTMLVideoElement;
    if (Number.isFinite(v.duration) && v.duration > 0) v.currentTime = Math.min(1, v.duration / 4);
  }
</script>

{#if onopen}
  <button type="button" class="mediaTile" onclick={onopen} aria-label="Open {item.filename}">
    <span class="face">
      {#if deleted}
        <span class="label danger">Purged</span>
      {:else if failed || !url}
        <span class="label">No preview</span>
      {:else if kind === "photo" || kind === "gif" || kind === "sticker"}
        <img src={url} alt="" loading="lazy" onerror={() => (failed = true)} />
      {:else if kind === "video"}
        <video src={url} preload="metadata" muted onloadedmetadata={seek} onerror={() => (failed = true)}></video>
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
{:else if url && !failed && (kind === "photo" || kind === "sticker" || kind === "gif")}
  <a class="tile" href={url} target="_blank" rel="noreferrer">
    <img src={url} alt={item.filename} loading="lazy" onerror={() => (failed = true)} />
  </a>
{:else if url && !failed && kind === "video"}
  <!-- svelte-ignore a11y_media_has_caption -->
  <video class="tile" src={url} preload="metadata" muted playsinline controls onloadedmetadata={seek} onerror={() => (failed = true)}></video>
{:else if url && !failed && kind === "audio"}
  <audio src={url} controls preload="none" onerror={() => (failed = true)}></audio>
{:else}
  <span class="missing" class:tile={failed && kind !== "audio"} title={failed ? "File not found in the backup" : undefined}>
    <Icon name={kind === "document" ? "logs" : "media"} />
    <span>{item.filename || "Unnamed file"}</span>
    <small>{failed ? `${kind} · not on disk` : kind}</small>
  </span>
{/if}

<style>
  /* Reserve the inline preview before the conversation scrolls to a message.
     Archive rows don't necessarily include the original dimensions. */
  .tile {
    display: block;
    width: 320px;
    max-width: 100%;
    aspect-ratio: 4 / 3;
    margin: 4px 0;
    border-radius: 8px;
    overflow: hidden;
  }
  .tile img {
    display: block;
    width: 100%;
    height: 100%;
    object-fit: contain;
  }
  video.tile {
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
  .missing.tile {
    display: grid;
    align-content: center;
  }

  /* Grid card variant */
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
  .face img,
  .face video {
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
  .mediaTile strong {
    font-size: 13px;
    overflow-wrap: anywhere;
  }
  .mediaTile small {
    color: var(--sub);
    font-size: 12px;
  }
</style>
