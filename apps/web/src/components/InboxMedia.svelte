<script lang="ts">
  import { api, type Schemas } from "../api/client";
  import { formatBytes } from "../lib/format";

  let { media }: { media: Schemas["InboxMedia"] } = $props();
  let failed = $state("");
</script>

<div class="attachment">
  {#if !media.sha256}
    <small>Attachment not on disk yet (file {media.file_id})</small>
  {:else}
    {@const url = api.inboxObjectUrl(media.sha256)}
    {#if failed !== url && media.mime?.startsWith("image/")}
      <a href={url} target="_blank" rel="noreferrer">
        <img src={url} alt={media.name ?? "image"} loading="lazy" onerror={() => (failed = url)} />
      </a>
    {:else if failed !== url && media.mime?.startsWith("video/")}
      <!-- svelte-ignore a11y_media_has_caption (archived videos do not include caption tracks) -->
      <video src={url} controls playsinline preload="metadata" onerror={() => (failed = url)}></video>
    {:else if failed !== url && media.mime?.startsWith("audio/")}
      <audio src={url} controls preload="none" onerror={() => (failed = url)}></audio>
    {:else}
      {#if failed === url}<small>Preview unavailable.</small>{/if}
      <a href={url} download={media.name ?? media.sha256}>{media.name ?? media.sha256} ({formatBytes(media.size)})</a>
    {/if}
    {#if !media.complete}
      <small>{media.kind === "preview" ? "preview only, full file not captured" : `partial, ${formatBytes(media.size)} captured`}</small>
    {/if}
  {/if}
</div>

<style>
  .attachment {
    margin: 0.4rem 0;
  }
  img,
  video,
  audio {
    display: block;
    max-width: 100%;
    max-height: 18rem;
    border-radius: 0.4rem;
  }
  small {
    display: block;
    color: var(--sub);
  }
</style>
