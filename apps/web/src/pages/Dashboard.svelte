<script lang="ts">
  import { api } from "../api/client";
  import { Resource } from "../lib/resource.svelte";

  const stats = new Resource(() => api.stats());

  let totals = $derived(
    stats.data
      ? [
          { label: "Messages", value: stats.data.total_messages },
          { label: "Conversations", value: stats.data.total_chats },
          { label: "Databases", value: stats.data.total_databases },
          { label: "Decrypted", value: stats.data.decrypted_databases },
        ]
      : [],
  );
</script>

<div class="stack">
  {#if stats.loading && !stats.data}
    <p class="status" role="status">Loading archive totals…</p>
  {:else if stats.error}
    <p class="error" role="alert">Could not load /api/stats: {stats.error}</p>
  {:else if stats.data}
    <div class="totals">
      {#each totals as t (t.label)}
        <div class="card"><strong>{t.value.toLocaleString()}</strong><small class="muted">{t.label}</small></div>
      {/each}
    </div>
    <section class="card">
      <h2>Per database</h2>
      {#each Object.entries(stats.data.databases) as [name, db] (name)}
        <div class="dbrow">
          <span><code>{name}</code> <small class="muted">{db.decrypted ? "decrypted" : "encrypted"} · {db.tables} tables</small></span>
          <strong>{db.message_count.toLocaleString()}</strong>
        </div>
      {/each}
    </section>
  {/if}
  <section class="card">
    <h2>Coming next</h2>
    <p class="muted">
      Message flow, activity by conversation, recent messages and the pipeline panel from the redesign. They will read
      <code>GET /api/messages</code> and <code>GET /api/chats</code>; pipeline status needs a new endpoint.
    </p>
  </section>
</div>

<style>
  .totals {
    display: grid;
    grid-template-columns: repeat(4, 1fr);
    gap: 12px;
  }
  .totals strong {
    display: block;
    font-size: 26px;
    font-weight: 650;
  }
  .dbrow {
    display: flex;
    justify-content: space-between;
    gap: 8px;
    padding: 8px 0;
    border-bottom: 1px solid var(--line);
  }
  .dbrow:last-child {
    border-bottom: 0;
  }
  @media (max-width: 750px) {
    .totals {
      grid-template-columns: 1fr 1fr;
    }
  }
</style>
