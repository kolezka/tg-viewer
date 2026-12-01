<script lang="ts">
  import Icon from "../components/Icon.svelte";
  import { api, type Schemas } from "../api/client";
  import { Resource } from "../lib/resource.svelte";

  const list = new Resource(() => api.databases());

  // Detail payloads can be large, so fetch each one only when its panel opens.
  let details = $state<Record<string, Schemas["DatabaseDetail"] | string>>({});

  async function onToggle(name: string, event: Event) {
    const open = (event.currentTarget as HTMLDetailsElement).open;
    if (!open || details[name] !== undefined) return;
    try {
      details[name] = await api.database(name);
    } catch (err) {
      details[name] = err instanceof Error ? err.message : String(err);
    }
  }
</script>

<section class="card evidence">
  <p>Decrypted Postbox databases loaded from the parsed export.</p>
  {#if list.loading && !list.data}
    <p class="status" role="status">Loading databases…</p>
  {:else if list.error}
    <p class="error" role="alert">Could not load /api/databases: {list.error}</p>
  {:else if list.data && list.data.length === 0}
    <p class="status">No databases in this export.</p>
  {:else if list.data}
    <div class="eyebrow">{list.data.length} {list.data.length === 1 ? "DATABASE" : "DATABASES"}</div>
    {#each list.data as db, i (db.name)}
      <details class="inspect" open={i === 0} ontoggle={(e) => onToggle(db.name, e)}>
        <summary>
          <span><Icon name="db" /> <b>{db.name}</b></span>
          <span class="badge" class:danger={!db.decrypted}>{db.decrypted ? "Decrypted" : "Not decrypted"}</span>
        </summary>
        <dl>
          <div><dt>Messages</dt><dd>{db.message_count.toLocaleString()}</dd></div>
          <div><dt>Tables</dt><dd>{db.tables.length ? db.tables.join(", ") : "none"}</dd></div>
          {#if typeof details[db.name] === "object"}
            {@const d = details[db.name] as Schemas["DatabaseDetail"]}
            <div><dt>Peers</dt><dd>{d.peers.length.toLocaleString()}</dd></div>
            <div><dt>Conversations</dt><dd>{d.conversations.length.toLocaleString()}</dd></div>
            <div><dt>Media catalog</dt><dd>{d.media_catalog.length.toLocaleString()}</dd></div>
          {/if}
        </dl>
        {#if typeof details[db.name] === "string"}
          <p class="error" role="alert">Could not load details: {details[db.name]}</p>
        {:else if details[db.name] === undefined}
          <p class="muted">Loading details…</p>
        {/if}
      </details>
    {/each}
  {/if}
</section>

<style>
  .eyebrow,
  dt {
    font-size: 11px;
    color: var(--sub);
  }
  .inspect {
    margin-top: 8px;
    background: var(--paper);
    border: 1px solid var(--line);
    border-radius: 8px;
    padding: 14px;
  }
  summary {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    cursor: pointer;
  }
  summary span:first-child {
    display: inline-flex;
    align-items: center;
    gap: 8px;
  }
  dl {
    display: flex;
    flex-wrap: wrap;
    gap: 24px;
    margin: 12px 0 0;
  }
  dd {
    margin: 2px 0;
    overflow-wrap: anywhere;
  }
</style>
