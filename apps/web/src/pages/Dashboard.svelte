<script lang="ts">
  import { api } from "../api/client";
  import { utcDate, utcTime } from "../lib/format";
  import { Resource } from "../lib/resource.svelte";
  import { pipeline } from "../lib/pipeline.svelte";
  import { conversationHref, isOnline, isRecovered, peerIndex, type Chat, type Row } from "../lib/searchSession";
  import PipelinePanel from "../components/PipelinePanel.svelte";

  const TOP_CONVERSATIONS = 6;
  const RECENT = 5;
  const BAR_PX = 75;

  const available = $derived(pipeline.archiveLoaded !== false || pipeline.online?.state === "ok");
  const stats = new Resource(() => available ? api.stats() : Promise.resolve(null));
  const chats = new Resource(() => available ? api.chats() : Promise.resolve(null));
  const recent = new Resource(() => available ? api.messages({ order: "desc", per_page: RECENT }) : Promise.resolve(null));

  let totals = $derived(
    stats.data
      ? [
          {
            label: "Messages",
            value: stats.data.total_messages,
            note: stats.data.online_messages ? `incl. ${stats.data.online_messages.toLocaleString()} online` : "",
          },
          {
            label: "Conversations",
            value: stats.data.total_chats,
            note: stats.data.online_chats ? `incl. ${stats.data.online_chats.toLocaleString()} online only` : "",
          },
          { label: "People", value: stats.data.total_people, note: "" },
          { label: "Media files", value: stats.data.total_media, note: "" },
        ]
      : [],
  );

  let flow = $derived(stats.data?.weekly_flow);
  let peak = $derived(Math.max(1, ...(flow?.weeks ?? []).flatMap((w) => [w.sent, w.received])));
  let unknownDated = $derived((flow?.weeks ?? []).reduce((n, w) => n + w.unknown_direction, 0));

  let top = $derived((chats.data ?? []).slice(0, TOP_CONVERSATIONS));
  // Share of all parsed rows, so the bars read the same as the Messages total.
  let share = $derived(Math.max(stats.data?.total_messages ?? 0, ...top.map((c) => c.message_count), 1));

  let chatOf = $derived(peerIndex(chats.data ?? []));

  function when(row: Row): string {
    const ts = Number(row.timestamp);
    return ts > 0 ? `${utcDate(ts)} · ${utcTime(ts)}` : "Undated";
  }

  function sender(row: Row, chat: Chat | undefined): string {
    if (row.outgoing === true) return "You";
    if (isRecovered(row)) return "Recovered text";
    if (chat && !["group", "channel"].includes(chat.type)) return chat.name;
    return "Sender not recorded";
  }
</script>

<div class="stack dash">
  {#if !available}
    {#if pipeline.online?.state === "error"}
      <p class="error" role="alert">Online archive error: {pipeline.online.error}</p>
    {/if}
  {:else if stats.loading && !stats.data}
    <p class="status" role="status">Loading archive totals…</p>
  {:else if stats.error}
    <p class="error" role="alert">Could not load /api/stats: {stats.error}</p>
  {:else if stats.data && flow}
    <div class="totals">
      {#each totals as t (t.label)}
        <div class="card" data-testid="total-{t.label}">
          <strong>{t.value.toLocaleString()}</strong><small class="muted">{t.label}</small>
          {#if t.note}<small class="muted online-note">{t.note}</small>{/if}
        </div>
      {/each}
    </div>
    {#if stats.data.online?.state === "error"}
      <p class="error" role="alert" data-testid="online-archive-error">
        Online archive error: {stats.data.online.error || "the synced archive is unreadable"}. Totals show the local export only.
      </p>
    {/if}

    <div class="dashcols">
      <section class="card" aria-labelledby="flow-title">
        <h2 id="flow-title">Message flow</h2>
        <p class="muted">Weekly message counts · ISO weeks, {flow.timezone}</p>
        {#if flow.weeks.length}
          <div class="legend"><span class="key received">● Received</span> <span class="key sent">● Sent</span></div>
          <div class="weeks">
            {#each flow.weeks as w (w.week)}
              <div
                class="week"
                role="img"
                aria-label="Week of {w.start}: {w.received} received, {w.sent} sent{w.unknown_direction
                  ? `, ${w.unknown_direction} direction not recorded`
                  : ''}"
              >
                <div class="bars">
                  <i class="received" style="height:{(w.received / peak) * BAR_PX}px" title="{w.received} received"></i>
                  <i class="sent" style="height:{(w.sent / peak) * BAR_PX}px" title="{w.sent} sent"></i>
                </div>
                <small title={w.week}>{w.start.slice(5)}</small>
              </div>
            {/each}
          </div>
        {:else}
          <p class="status">No dated messages in this archive.</p>
        {/if}
        {#if unknownDated || flow.undated_total}
          <p class="note muted">
            Not in the bars:
            {#if unknownDated}{unknownDated.toLocaleString()} dated without a recorded direction{/if}{#if unknownDated && flow.undated_total};
            {/if}{#if flow.undated_total}{flow.undated_total.toLocaleString()} without a date ({flow.undated_sent} sent,
              {flow.undated_received} received, {flow.undated_unknown_direction} direction not recorded){/if}.
          </p>
        {/if}
      </section>

      <section class="card" aria-labelledby="activity-title">
        <h2 id="activity-title">Activity by conversation</h2>
        <p class="muted">Share of archived messages</p>
        {#if chats.error}
          <p class="error" role="alert">Could not load /api/chats: {chats.error}</p>
        {:else if chats.loading && !chats.data}
          <p class="status" role="status">Loading conversations…</p>
        {:else if top.length}
          {#each top as c (c.id)}
            <a class="roomstat" href={conversationHref(c.id, undefined, "dashboard")}>
              <span>{c.name}</span>
              <strong>{c.message_count.toLocaleString()}</strong>
              <progress value={c.message_count} max={share} aria-label="{c.name}: {c.message_count} messages"></progress>
            </a>
          {/each}
        {:else}
          <p class="status">No conversations in this archive.</p>
        {/if}
      </section>
    </div>

    <section class="card" aria-labelledby="recent-title">
      <h2 id="recent-title">Recent messages</h2>
      <p class="muted">Latest archived messages · times in UTC</p>
      {#if recent.error}
        <p class="error" role="alert">Could not load /api/messages: {recent.error}</p>
      {:else if recent.loading && !recent.data}
        <p class="status" role="status">Loading messages…</p>
      {:else if recent.data?.messages.length}
        {#each recent.data.messages as row (row.key)}
          {@const chat = chatOf(row.peer_id)}
          {#if chat}
            <a class="latest" href={conversationHref(chat.id, row.key, "dashboard")}>
              <span
                ><b>{sender(row, chat)}</b> · {chat.name}{#if isOnline(row)} <span class="badge online">Online</span>{/if}{#if row.deleted}
                  <span class="badge deleted">Deleted</span>{/if}<small>{row.text || "(media only)"}</small></span
              >
              <time>{when(row)}</time>
            </a>
          {:else}
            <div class="latest">
              <span><b>{sender(row, undefined)}</b> · Conversation not in index<small>{row.text || "(media only)"}</small></span>
              <time>{when(row)}</time>
            </div>
          {/if}
        {/each}
      {:else}
        <p class="status">No messages in this archive.</p>
      {/if}
    </section>

    {#if pipeline.archiveLoaded}
    <section class="card">
      <h2>Per database</h2>
      {#each Object.entries(stats.data.databases) as [name, db] (name)}
        <div class="dbrow">
          <span><code>{name}</code> <small class="muted">{db.decrypted ? "decrypted" : "encrypted"} · {db.tables} tables</small></span>
          <strong>{db.message_count.toLocaleString()}</strong>
        </div>
      {/each}
      <small class="muted">{stats.data.decrypted_databases} of {stats.data.total_databases} databases decrypted</small>
    </section>
    {/if}
  {/if}
  <PipelinePanel />
</div>

<style>
  .online-note {
    display: block;
    font-size: 11px;
  }
  .dash h2 {
    margin: 0 0 6px;
  }
  .dash p {
    margin: 0 0 6px;
    font-size: 12px;
  }
  .totals,
  .dashcols {
    display: grid;
    gap: 12px;
  }
  .totals {
    grid-template-columns: repeat(4, 1fr);
  }
  .dashcols {
    grid-template-columns: 1.4fr 1fr;
  }
  .totals strong {
    display: block;
    font-size: 26px;
    font-weight: 650;
  }
  .legend {
    font-size: 12px;
  }
  .key.received {
    color: var(--accent);
  }
  .key.sent {
    color: var(--sub);
  }
  .weeks,
  .bars {
    display: flex;
    align-items: flex-end;
    gap: 3px;
  }
  .weeks {
    justify-content: space-around;
    margin-top: 20px;
    overflow-x: auto;
  }
  .week {
    text-align: center;
  }
  .week small {
    color: var(--sub);
    font-size: 11px;
  }
  .bars {
    height: 82px;
    justify-content: center;
  }
  .bars i {
    width: 9px;
    border-radius: 3px 3px 0 0;
  }
  .bars i.received {
    background: var(--accent);
  }
  .bars i.sent {
    background: var(--sub);
  }
  .note {
    margin-top: 10px;
  }
  .roomstat {
    display: grid;
    grid-template-columns: 1fr auto;
    margin-top: 8px;
    color: inherit;
    text-decoration: none;
  }
  .roomstat:hover span {
    text-decoration: underline;
  }
  .roomstat progress {
    grid-column: span 2;
    width: 100%;
    height: 5px;
    accent-color: var(--accent);
  }
  .latest {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 9px 0;
    border-bottom: 1px solid var(--line);
    color: inherit;
    text-decoration: none;
  }
  a.latest:hover b {
    text-decoration: underline;
  }
  .latest small {
    display: block;
    color: var(--sub);
    overflow-wrap: anywhere;
  }
  .latest time {
    white-space: nowrap;
    color: var(--sub);
    font-size: 12px;
  }
  .dbrow {
    display: flex;
    justify-content: space-between;
    gap: 8px;
    padding: 8px 0;
    border-bottom: 1px solid var(--line);
  }
  @media (max-width: 750px) {
    .totals {
      grid-template-columns: 1fr 1fr;
    }
    .dashcols {
      grid-template-columns: 1fr;
    }
    .latest {
      flex-wrap: wrap;
    }
  }
</style>
