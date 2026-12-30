<script lang="ts">
  import { onMount, tick } from "svelte";
  import { formatTimestamp } from "../lib/format";
  import { inboxThread, INBOX_REFRESH_MS, type InboxHistory } from "../lib/inbox";
  import InboxMedia from "./InboxMedia.svelte";

  let { account, peer_id }: { account: string; peer_id: string } = $props();
  let history = $state.raw<InboxHistory>();
  let log: HTMLDivElement;
  let loadOlder: () => Promise<void>;
  const clock = (seconds: number) => new Date(seconds * 1000).toLocaleTimeString();

  async function show(next: InboxHistory) {
    const { scrollHeight, scrollTop, clientHeight } = log;
    const prepended = history?.loadingOlder && !next.loadingOlder && !next.error;
    const atEnd = !history?.data || scrollHeight - scrollTop - clientHeight <= 1;
    history = next;
    await tick();
    if (!log) return;
    if (prepended) log.scrollTop = scrollTop + log.scrollHeight - scrollHeight;
    else if (atEnd) log.scrollTop = log.scrollHeight;
  }

  // The parent keys this thread by account and peer, not the refreshed list row.
  onMount(() => {
    const thread = inboxThread({ account, peer_id }, show);
    loadOlder = thread.loadOlder;
    void thread.refresh();
    const timer = setInterval(thread.refresh, INBOX_REFRESH_MS);
    return () => {
      clearInterval(timer);
      thread.stop();
    };
  });
</script>

{#if history?.error}<p class="error" role="alert">{history.error}</p>{/if}
<!-- svelte-ignore a11y_no_noninteractive_tabindex (keyboard users can scroll the transcript) -->
<div class="chatlog" role="region" aria-label="Conversation history" tabindex="0" bind:this={log}>
  {#if history?.data}
    {#if history.hasOlder}
      <button type="button" onclick={() => loadOlder()} disabled={history.loadingOlder}>
        {history.loadingOlder ? "Loading…" : "Load older"}
      </button>
    {/if}
    {#each history.data as msg (msg.key_hex)}
      <article class="bubble" class:gone={msg.gone_at != null}>
        {#if msg.text}<p>{msg.text}</p>{/if}
        {#each msg.media as media}
          <InboxMedia {media} />
        {/each}
        <footer>
          <time>{formatTimestamp(msg.ts)}</time>
          {#if msg.direction === "unknown"}<span title="Direction flags could not be decoded">direction unknown</span>{/if}
          {#if msg.gone_at != null}<strong>disappeared, first noticed at {clock(msg.gone_at)}</strong>{/if}
          {#if msg.revisions.length}
            <details>
              <summary title={msg.revisions.map((r) => `${clock(r.replaced_at)}: ${r.text}`).join("\n")}>edited</summary>
              {#each msg.revisions as revision}
                <p><time>{clock(revision.replaced_at)}</time>: {revision.text}</p>
              {/each}
            </details>
          {/if}
        </footer>
      </article>
    {:else}
      <p class="status">No messages in this conversation.</p>
    {/each}
  {:else if !history?.error}
    <p class="status" role="status">Loading…</p>
  {/if}
</div>

<style>
  .chatlog {
    flex: 1;
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: 0.5rem;
    padding: var(--inbox-gap);
    background: var(--bg);
    overflow-y: auto;
  }
  .chatlog:focus-visible {
    outline: 0.15rem solid var(--focus);
    outline-offset: -0.15rem;
  }
  button {
    align-self: center;
  }
  .bubble {
    max-width: min(85%, 40rem);
    padding: 0.5rem 0.8rem;
    background: var(--paper);
    border: 1px solid var(--line);
    border-radius: 0.9rem 0.9rem 0.9rem 0.2rem;
  }
  .gone {
    background: var(--danger-wash);
    border-color: var(--danger);
  }
  .bubble p {
    white-space: pre-wrap;
    margin: 0.125rem 0;
  }
  footer {
    display: flex;
    flex-wrap: wrap;
    gap: 0.25rem 0.6rem;
    font-size: 0.75rem;
    color: var(--sub);
  }
  strong {
    color: var(--danger);
  }
  summary {
    color: var(--accent);
    cursor: pointer;
  }
  details[open] {
    flex-basis: 100%;
  }
  @media (max-width: 800px) {
    .bubble {
      max-width: 100%;
    }
  }
</style>
