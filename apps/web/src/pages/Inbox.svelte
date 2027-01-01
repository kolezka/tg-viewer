<script lang="ts">
  import { api, type Schemas } from "../api/client";
  import Icon from "../components/Icon.svelte";
  import InboxThread from "../components/InboxThread.svelte";
  import { pollInbox, type InboxResult } from "../lib/inbox";

  type Conversation = Schemas["InboxConversation"];
  const keyOf = (item: Conversation) => `${item.account}:${item.peer_id}`;

  let status = $state.raw<InboxResult<Schemas["InboxStatus"]>>({});
  let conversations = $state.raw<InboxResult<Conversation[]>>({});
  let selectedKey = $state("");
  const configured = $derived(status.data?.configured);
  const ready = $derived(configured && status.data?.ok);
  const selected = $derived(conversations.data?.find((item) => keyOf(item) === selectedKey));

  $effect(() => pollInbox(api.inboxStatus, (result) => (status = result)));
  $effect(() => {
    if (!configured) {
      conversations = {};
      selectedKey = "";
      return;
    }
    if (ready) return pollInbox(api.inboxConversations, (result) => (conversations = result));
  });
</script>

{#if status.error}
  <p class="error" role="alert">Inbox status failed: {status.error}</p>
{/if}
{#if !status.data}
  {#if !status.error}<p class="status" role="status">Loading…</p>{/if}
{:else if !status.data.configured}
  <p class="status">Inbox not configured: start the web UI with <code>--inbox DIR</code> pointing to a saved inbox archive.</p>
{:else if !status.data.ok}
  <p class="error" role="alert">Inbox archive error: {status.data.error ?? "The archive is unavailable."}</p>
{/if}
{#if ready || (configured && conversations.data)}
  <div class="inbox">
    <section class="card conversations" aria-label="Conversations">
      <h2>Conversations</h2>
      {#if conversations.error}
        <p class="error" role="alert">{conversations.error}</p>
      {:else if !conversations.data}
        <p class="status" role="status">Loading…</p>
      {:else if !conversations.data.length}
        <p class="status">No messages captured yet.</p>
      {:else}
        <ul>
          {#each conversations.data as item (keyOf(item))}
            <li>
              <button type="button" aria-pressed={selectedKey === keyOf(item)} onclick={() => (selectedKey = keyOf(item))}>
                <span class="name">
                  {#if item.secret}<span class="secret" role="img" aria-label="Secret chat" title="Secret chat"><Icon name="lock" /></span>{/if}
                  <strong>{item.name ?? item.peer_id}</strong>
                  {#if item.gone_count > 0}
                    <span class="badge deleted" title="Messages that disappeared">{item.gone_count}</span>
                  {/if}
                </span>
                <small>{item.account}</small>
                <span class="preview">{item.last_text || "attachment"}</span>
              </button>
            </li>
          {/each}
        </ul>
      {/if}
    </section>
    <section class="card thread" aria-label="Messages">
      {#if selected}
        <header>
          <h2>{selected.name ?? selected.peer_id}</h2>
          <small>{selected.account}</small>
        </header>
        {#key selectedKey}
          <InboxThread account={selected.account} peer_id={selected.peer_id} />
        {/key}
      {:else}
        <p class="status">Pick a conversation.</p>
      {/if}
    </section>
  </div>
{/if}

<style>
  .inbox {
    --inbox-gap: 0.75rem;
    display: grid;
    grid-template-columns: minmax(14rem, 27%) minmax(0, 1fr);
    gap: var(--inbox-gap);
    height: clamp(22rem, 70dvh, 56rem);
  }
  .inbox section {
    display: flex;
    flex-direction: column;
    padding: 0;
    overflow: hidden;
    overflow-wrap: anywhere;
  }
  .conversations h2,
  header {
    padding: var(--inbox-gap);
    border-bottom: 1px solid var(--line);
  }
  h2,
  ul {
    margin: 0;
  }
  header,
  .name,
  .secret {
    display: flex;
    align-items: center;
    gap: 0.4rem;
  }
  header {
    flex-wrap: wrap;
    justify-content: space-between;
  }
  .inbox p {
    margin: var(--inbox-gap);
  }
  ul {
    list-style: none;
    padding: 0;
    overflow-y: auto;
  }
  li + li {
    border-top: 1px solid var(--line);
  }
  button {
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    text-align: left;
    border: 0;
    border-radius: 0;
    padding: 0.6rem var(--inbox-gap);
    width: 100%;
  }
  button:focus-visible {
    outline-offset: -0.2rem;
  }
  button:hover {
    background: var(--bg);
  }
  button[aria-pressed="true"] {
    color: var(--accent);
    background: var(--wash);
    box-shadow: inset 0.2rem 0 var(--accent);
  }
  small,
  .preview {
    color: var(--sub);
  }
  .preview,
  button small,
  strong {
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .badge {
    margin-left: auto;
  }
  @media (max-width: 800px) {
    .inbox {
      grid-template-columns: minmax(0, 1fr);
      grid-template-rows: minmax(0, auto) minmax(0, 1fr);
      height: max(32rem, 75dvh);
    }
    .conversations {
      max-height: 13rem;
    }
  }
</style>
