<script lang="ts">
  import { api } from "../api/client";
  import { formatBytes, formatDuration, formatTimestamp } from "../lib/format";
  import { conversationHref, loadBase, mediaOf, peerIndex } from "../lib/searchSession";
  import { mediaKind, type MediaItem } from "./mediaKind";

  let {
    item,
    onclose,
    onprev,
    onnext,
  }: { item: MediaItem; onclose: () => void; onprev?: () => void; onnext?: () => void } = $props();

  let dialog: HTMLDialogElement;
  let kind = $derived(mediaKind(item));
  let deleted = $derived(item.media_type === "deleted");
  let src = $derived(api.mediaUrl(item.account, item.filename));
  const linked = $derived(
    (item.linked_message ?? null) as { peer_id?: number | string; peer_name?: string; timestamp?: number } | null,
  );

  // The catalogue links a file by peer and time only; find that message's key
  // so the conversation opens centered on it.
  let linkHref = $state("");
  $effect(() => {
    const l = linked;
    const names = [item.filename, item.deleted_target].filter(Boolean);
    linkHref = "";
    if (l?.peer_id == null) return;
    let live = true;
    void (async () => {
      const chat = peerIndex((await loadBase()).chats)(l.peer_id);
      if (!chat) return;
      let key: string | undefined;
      if (typeof l.timestamp === "number") {
        const page = await api.messages({
          peer_id: chat.all_peer_ids.join(","),
          since: l.timestamp,
          until: l.timestamp,
          per_page: 50,
        });
        const rows = page.messages;
        key = (rows.find((r) => mediaOf(r).some((m) => names.includes(m.filename ?? ""))) ?? rows[0])?.key;
      }
      if (live) linkHref = conversationHref(chat.id, key);
    })().catch(() => {});
    return () => (live = false);
  });

  $effect(() => {
    dialog.showModal();
    return () => dialog.close();
  });

  function onkeydown(e: KeyboardEvent) {
    if (e.key === "ArrowLeft" && onprev) onprev();
    if (e.key === "ArrowRight" && onnext) onnext();
  }
</script>

<dialog
  bind:this={dialog}
  class="viewer"
  aria-label="Media viewer: {item.filename}"
  oncancel={(e) => {
    e.preventDefault();
    onclose();
  }}
  onclick={(e) => e.target === dialog && onclose()}
  {onkeydown}
>
  <header>
    <strong>{item.filename}</strong>
    <button type="button" onclick={onclose} aria-label="Close viewer">Close</button>
  </header>

  <div class="stage">
    {#if deleted}
      <div class="purged">
        <b>Media purged by Telegram</b>
        <p>The catalogue still lists this {item.mime_type || "file"}, but its bytes are gone.</p>
        {#if item.deleted_target}<p>Former target: <code>{item.deleted_target}</code></p>{/if}
      </div>
    {:else if kind === "photo" || kind === "gif" || kind === "sticker"}
      <img {src} alt={item.filename} />
    {:else if kind === "video"}
      <!-- svelte-ignore a11y_media_has_caption -->
      <video {src} controls preload="metadata"></video>
    {:else if kind === "audio"}
      <audio {src} controls preload="metadata"></audio>
    {:else}
      <div class="purged">
        <b>No inline preview for this document</b>
        <p>Download it to open with a local application.</p>
      </div>
    {/if}
  </div>

  <footer>
    <dl>
      <div><dt>Type</dt><dd>{item.media_type || kind}{item.mime_type ? ` (${item.mime_type})` : ""}</dd></div>
      <div><dt>Size</dt><dd>{item.size != null ? formatBytes(item.size) : "Unknown"}</dd></div>
      {#if item.duration}<div><dt>Duration</dt><dd>{formatDuration(item.duration)}</dd></div>{/if}
      {#if item.width && item.height}<div><dt>Dimensions</dt><dd>{item.width} × {item.height}</dd></div>{/if}
      <div>
        <dt>Linked message</dt>
        <dd>
          {#if linkHref}<a href={linkHref} onclick={onclose}>{linked?.peer_name ?? "Open message"}</a>{:else}{linked?.peer_name ?? "Unlinked"}{/if}{linked?.timestamp ? ` · ${formatTimestamp(linked.timestamp)}` : ""}
        </dd>
      </div>
      <div><dt>Account</dt><dd><code>{item.account}</code></dd></div>
    </dl>
    <span class="actions">
      {#if onprev}<button type="button" onclick={onprev}>Previous</button>{/if}
      {#if onnext}<button type="button" onclick={onnext}>Next</button>{/if}
      {#if !deleted}<a href={src} download={item.filename}>Download</a>{/if}
    </span>
  </footer>
</dialog>

<style>
  .viewer {
    width: min(960px, 94vw);
    max-height: 92vh;
    border: 1px solid var(--line);
    border-radius: 10px;
    padding: 0;
    background: var(--paper);
    color: var(--ink);
  }
  .viewer::backdrop {
    background: #0009;
  }
  header,
  footer {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 12px;
    padding: 12px 16px;
    flex-wrap: wrap;
  }
  header strong {
    overflow-wrap: anywhere;
  }
  .stage {
    display: grid;
    place-items: center;
    background: var(--bg);
    min-height: 240px;
    padding: 12px;
  }
  img,
  video {
    max-width: 100%;
    max-height: 62vh;
    image-rendering: auto;
  }
  img {
    min-width: 240px;
    object-fit: contain;
  }
  audio {
    width: min(480px, 100%);
  }
  .purged {
    text-align: center;
    max-width: 420px;
  }
  dl {
    display: flex;
    flex-wrap: wrap;
    gap: 8px 24px;
    margin: 0;
  }
  dt {
    font-size: 11px;
    color: var(--sub);
  }
  dd {
    margin: 0;
  }
  .actions {
    display: flex;
    gap: 10px;
    align-items: center;
  }
</style>
