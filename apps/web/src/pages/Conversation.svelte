<script lang="ts">
  import { tick } from "svelte";
  import ConversationPicker from "../components/ConversationPicker.svelte";
  import Icon from "../components/Icon.svelte";
  import MediaTile from "../components/MediaTile.svelte";
  import { api, ApiError } from "../api/client";
  import { utcDate, utcTime } from "../lib/format";
  import { profileHref } from "../lib/profileLink";
  import { pipeline } from "../lib/pipeline.svelte";
  import { router } from "../lib/router.svelte";
  import {
    accountOf,
    chatIcon,
    conversationHref,
    conversationOrigin,
    findChat,
    isOnline,
    isRecovered,
    loadBase,
    mediaOf,
    searchHref,
    session,
    typeLabel,
    versionsTitle,
    type Chat,
    type Row,
  } from "../lib/searchSession";

  const WINDOW = 60;

  const params = router.params;
  const chatId = params.get("id") ?? "";
  const anchor = params.get("msg") ?? "";
  const origin = conversationOrigin(params);
  const fromDashboard = origin === "dashboard";

  let chat = $state<Chat | null>(null);
  let chats = $state<Chat[]>([]);
  let rows = $state<Row[]>([]);
  let first = $state(0); // index of rows[0] in the ascending conversation
  let total = $state(0);
  let error = $state("");
  let notice = $state("");
  let loading = $state(true);
  let busy = $state(false);
  let log = $state<HTMLDivElement>();

  let peers = "";
  let displayedRevision = $state(pipeline.revision);
  const source = pipeline.onlineOnly ? "online" : undefined;
  const atStart = $derived(first === 0);
  // Group and channel rows carry no sender; only a direct chat implies one.
  const direct = $derived(chat ? !["group", "channel"].includes(chat.type) : false);
  const atEnd = $derived(first + rows.length >= total);
  // The person on the other side of a direct or secret chat, when recorded.
  let partnerId = $state("");

  async function init() {
    displayedRevision = pipeline.revision;
    loading = true;
    error = notice = partnerId = "";
    try {
      const base = await loadBase(!source);
      chats = base.chats;
      chat = findChat(chats, chatId) ?? null;
      if (!chat) {
        error = "This conversation is not in the loaded archive.";
        return;
      }
      peers = chat.all_peer_ids.join(",");
      const partner = base.users.find((u) => (u.memberships ?? []).some((m) => m.chat_id === chat?.id));
      if (direct && partner) partnerId = String(partner.id);
      let page = null;
      if (anchor) {
        try {
          page = await api.messages({ source, peer_id: peers, order: "asc", per_page: WINDOW, anchor });
        } catch (e) {
          if (!(e instanceof ApiError && e.status === 404)) throw e;
          notice = "The selected message is not in this snapshot (its key is unknown or stale). Showing the latest messages instead.";
        }
      }
      if (!page) {
        const head = await api.messages({ source, peer_id: peers, order: "asc", per_page: 1 });
        page = await api.messages({ source, peer_id: peers, order: "asc", per_page: WINDOW, offset: Math.max(0, head.total - WINDOW) });
      }
      rows = page.messages;
      first = page.offset ?? 0;
      total = page.total;
      loading = false;
      await tick();
      if (anchor && !notice) center();
      else if (log) log.scrollTop = log.scrollHeight;
    } catch (e) {
      error = e instanceof Error ? e.message : String(e);
    } finally {
      loading = false;
    }
  }
  void init();

  async function earlier() {
    if (busy || atStart || !log) return;
    busy = true;
    try {
      const start = Math.max(0, first - WINDOW);
      const page = await api.messages({ source, peer_id: peers, order: "asc", per_page: first - start, offset: start });
      const height = log.scrollHeight;
      const top = log.scrollTop;
      rows = [...page.messages, ...rows];
      first = start;
      total = page.total;
      await tick();
      // Keep the visible messages where they were.
      log.scrollTop = top + (log.scrollHeight - height);
    } catch (e) {
      error = e instanceof Error ? e.message : String(e);
    } finally {
      busy = false;
    }
  }

  async function later() {
    if (busy || atEnd) return;
    busy = true;
    try {
      const page = await api.messages({ source, peer_id: peers, order: "asc", per_page: WINDOW, offset: first + rows.length });
      const have = new Set(rows.map((r) => r.key));
      rows = [...rows, ...page.messages.filter((r) => !have.has(r.key))];
      total = page.total;
    } catch (e) {
      error = e instanceof Error ? e.message : String(e);
    } finally {
      busy = false;
    }
  }

  function onscroll() {
    if (!log || loading) return;
    if (log.scrollTop < 120) void earlier();
    else if (log.scrollHeight - log.scrollTop - log.clientHeight < 120) void later();
  }

  function center() {
    // On phones the history can extend below the viewport. Scroll both ancestors.
    log?.querySelector(".marked")?.scrollIntoView({ block: "center" });
  }

  // The selected message may have been scrolled out of the loaded window.
  async function backToSelected() {
    if (log?.querySelector(".marked")) {
      center();
      return;
    }
    busy = true;
    try {
      const page = await api.messages({ source, peer_id: peers, order: "asc", per_page: WINDOW, anchor });
      rows = page.messages;
      first = page.offset ?? 0;
      total = page.total;
      await tick();
      center();
    } catch (e) {
      error = e instanceof Error ? e.message : String(e);
    } finally {
      busy = false;
    }
  }

  // Jump to another conversation; the origin travels along so the breadcrumb still leads back.
  function switchTo(next: string) {
    if (next && next !== chatId) location.hash = conversationHref(next, undefined, origin);
  }

  function back(e: MouseEvent) {
    if (e.button !== 0 || e.metaKey || e.ctrlKey) return;
    session.cameFromSearch = true;
  }

  const dayOf = (r: Row) => {
    const ts = Number(r.timestamp);
    if (ts) return utcDate(ts);
    return isOnline(r) ? "Undated online messages" : "Undated recovered text";
  };
</script>

{#if fromDashboard}
  <nav class="crumb" aria-label="Back to dashboard">
    <a href="#/">Dashboard</a>
    <span aria-hidden="true">/</span>
    <span aria-current="page">{chat?.name ?? "Conversation"}</span>
  </nav>
{:else}
<nav class="crumb" aria-label="Back to search">
  <a href={searchHref()} onclick={back}>Search results</a>
  <span aria-hidden="true">/</span>
  <span aria-current="page">{chat?.name ?? "Conversation"}</span>
</nav>
{/if}

{#if displayedRevision !== pipeline.revision}
  <p role="status">Saved messages changed. <button type="button" disabled={busy || loading} onclick={init}>Refresh conversation</button></p>
{/if}
{#if error}
  <p class="error">{error}</p>
{:else}
  {#if notice}<p class="status" role="status">{notice}</p>{/if}
  <section class="chatpane">
    <div class="chathead">
      <Icon name={chatIcon(chat?.type ?? "")} />
      {#if chat && chats.length > 1}
        <ConversationPicker {chats} current={chat} onpick={switchTo} />
      {:else}
        <strong>{chat?.name ?? "Loading…"}</strong>
      {/if}
      {#if chat}
        <span class="badge">{typeLabel[chat.type] ?? "Conversation"}</span>
        {#if chat.has_fts}<span class="badge" title="Recovered full-text rows exist">FTS</span>{/if}
        {#if chat.origin === "online"}<span class="badge online" title="Only in the synced Telegram account archive">Online</span>
        {:else if chat.origin === "both"}<span class="badge online" title="{chat.online_count} messages come from the synced Telegram account archive">Local + online</span>{/if}
        {#if chat.username}<small>@{chat.username}</small>{/if}
      {/if}
      <small class="meta">{total} messages · read-only archive · times in UTC</small>
      {#if anchor && !notice}
        <button type="button" class="recenter" onclick={backToSelected}>Back to selected message</button>
      {/if}
    </div>
    <div class="chatlog" role="region" aria-label="Conversation history" tabindex="-1" bind:this={log} {onscroll}>
      {#if loading}
        <p class="edge">Loading…</p>
      {:else}
        <p class="edge">
          {#if atStart}Start of conversation{:else}<button type="button" onclick={earlier} disabled={busy}>Load earlier messages</button>{/if}
        </p>
        {#each rows as row, i (row.key)}
          {#if i === 0 || dayOf(rows[i - 1]) !== dayOf(row)}
            <div class="daydivider">{dayOf(row)}</div>
          {/if}
          <div class="bubble {row.outgoing ? 'sent' : 'received'}" class:marked={row.key === anchor} class:deleted={row.deleted} data-origin={row.origin}>
            {#if row.key === anchor}<small class="selLabel">Selected message</small>{/if}
            <strong>{#if !row.outgoing && !isRecovered(row) && partnerId}<a class="sender" href={profileHref(partnerId)}>{chat?.name}</a>{:else}{row.outgoing ? "You" : isRecovered(row) ? "Recovered text" : direct ? chat?.name : "Sender not recorded"}{/if}</strong>
            {#each mediaOf(row) as item, j (j)}
              <MediaTile {item} account={accountOf(row)} />
            {/each}
            {#if row.text}<p>{row.text}</p>{/if}
            <time>
              {#if isRecovered(row)}<span class="badge">FTS</span>{/if}
              {#if isOnline(row)}<span class="badge online" title="Synced from the Telegram account">Online</span>{/if}
              {#if row.deleted}<span class="badge deleted" title="Recorded as deleted on Telegram; the text is kept">Deleted</span>{/if}
              {#if row.edited}<span class="badge" title={versionsTitle(row)}>Edited</span>{/if}
              {Number(row.timestamp) ? utcTime(Number(row.timestamp)) : "no timestamp"}
            </time>
          </div>
        {/each}
        <p class="edge">
          {#if atEnd}End of conversation{:else}<button type="button" onclick={later} disabled={busy}>Load later messages</button>{/if}
        </p>
      {/if}
    </div>
  </section>
{/if}

<style>
  .crumb {
    display: flex;
    align-items: center;
    gap: 8px;
    margin: 0 0 14px;
    font-weight: 600;
  }
  .crumb a {
    text-decoration: none;
  }
  .crumb a:hover {
    text-decoration: underline;
  }
  .chatpane {
    background: var(--paper);
    border: 1px solid var(--line);
    border-radius: 12px;
    overflow: hidden;
  }
  .chathead {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
    padding: 12px 16px;
    border-bottom: 1px solid var(--line);
  }
  .chathead strong {
    font-size: 16px;
  }
  .chathead small {
    color: var(--sub);
  }
  .meta {
    margin-left: auto;
  }
  .recenter {
    font-size: 12px;
    padding: 4px 8px;
  }
  .chatlog {
    --header-space: 230px;
    display: flex;
    flex-direction: column;
    gap: 6px;
    padding: 12px clamp(12px, 4vw, 48px);
    background: var(--bg);
    height: clamp(300px, calc(100dvh - var(--header-space)), 900px);
    overflow-y: auto;
    overscroll-behavior: contain;
  }
  @media (max-width: 800px) {
    .chatlog {
      /* The navigation moves above the chat and the message controls wrap. */
      --header-space: 20rem;
    }
  }
  .chatlog > :global(*) {
    flex-shrink: 0;
  }
  .edge {
    align-self: center;
    color: var(--sub);
    font-size: 12px;
    margin: 4px 0;
  }
  .daydivider {
    align-self: center;
    font-size: 11px;
    color: var(--sub);
    margin: 5px 0;
  }
  .bubble {
    max-width: min(76%, 640px);
    padding: 8px 13px;
    border: 1px solid var(--line);
    overflow-wrap: anywhere;
  }
  .bubble.received {
    align-self: flex-start;
    border-radius: 14px 14px 14px 3px;
    background: var(--paper);
  }
  .bubble.sent {
    align-self: flex-end;
    border-radius: 14px 14px 3px 14px;
    background: var(--wash);
  }
  .bubble strong,
  .bubble time {
    display: block;
    font-size: 11px;
  }
  .bubble strong {
    color: var(--accent);
  }
  .sender {
    color: inherit;
  }
  .bubble time {
    text-align: right;
    color: var(--sub);
  }
  .bubble p {
    margin: 2px 0;
    white-space: pre-wrap;
  }
  .bubble.deleted {
    border-style: dashed;
    border-color: var(--danger);
  }
  .bubble.marked {
    outline: 2px solid var(--accent);
  }
  .selLabel {
    display: block;
    color: var(--accent);
    font-weight: 650;
    margin-bottom: 4px;
    font-size: 12px;
  }
</style>
