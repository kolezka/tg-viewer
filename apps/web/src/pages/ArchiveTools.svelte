<script lang="ts">
  import Pagination from "../components/Pagination.svelte";
  import { archive } from "../api/archive";
  import { formatTimestamp } from "../lib/format";
  import { hashHref } from "../lib/hashQuery.svelte";
  import { pipeline } from "../lib/pipeline.svelte";
  import { Resource } from "../lib/resource.svelte";

  const KINDS = [
    { key: "removed", label: "Absent now" },
    { key: "added", label: "New" },
    { key: "modified", label: "Changed" },
  ];
  const PER_PAGE = 20;

  let kind = $state("removed");
  let page = $state(1);

  const ghosts = new Resource(() => archive.ghosts({ kind, page, per_page: PER_PAGE }));

  type Side = { text?: string };
  const oldText = (item: unknown) => ((item as { old?: Side }).old?.text ?? "");
</script>

<p class="lead">
  Inspect saved data without changing it. Results describe the captured data, not what happened on Telegram's servers.
</p>

<div class="toolguide">
  <article class="card" id="compare">
    <h2>Compare snapshots</h2>
    <p>Lists messages that are absent, new or changed between the previous capture and this one.</p>
    <dl>
      <dt>Input</dt>
      <dd>Two parsed snapshots. The parser diffs against the previous one automatically.</dd>
      <dt>Result</dt>
      <dd>Rows grouped as absent now, new, or changed (old and new wording).</dd>
      <dt>Limit</dt>
      <dd>A missing row is not proof of deletion: retention, a different account selection or a parse failure look the same.</dd>
    </dl>
    <small>Live below via <code>GET /api/ghosts</code>. Any two snapshots: <code>./tg-viewer ghosts OLD NEW</code></small>
  </article>

  <article class="card" id="verify">
    <h2>Verify integrity</h2>
    <p>Recomputes file digests and compares them with the manifest saved at capture time.</p>
    <dl>
      <dt>Input</dt>
      <dd>A snapshot directory and its <code>snapshot-manifest.json</code>.</dd>
      <dt>Result</dt>
      <dd>Match, or the list of files that differ or are missing. Optional RFC 3161 timestamp check.</dd>
      <dt>Limit</dt>
      <dd>A match shows the bytes are unchanged since the manifest. It does not establish who created the archive.</dd>
    </dl>
    <small>CLI only: <code>./tg-viewer verify SNAPSHOT</code>, <code>./tg-viewer verify-timestamp SNAPSHOT</code></small>
  </article>

  <article class="card" id="export">
    <h2>Export messages</h2>
    <p>Writes parsed messages to a portable report for review outside the viewer.</p>
    <dl>
      <dt>Input</dt>
      <dd>A parsed <code>messages.json</code> (or one conversation file) from this snapshot.</dd>
      <dt>Result</dt>
      <dd>HTML, Markdown or CSV. Refuses to overwrite an existing file. Attachments are not copied.</dd>
      <dt>Limit</dt>
      <dd>Exports are plaintext. Store them with the same protection as the backup.</dd>
    </dl>
    <small>
      CLI: <code>PYTHONPATH=apps python3 -m tg_core.offline_export messages.json --format html --output report.html</code>.
      Raw JSON of everything loaded: <a href={archive.exportDataUrl} download="tg-viewer-export.json">download /api/export-data</a>
      (large; the whole parsed dataset).
    </small>
  </article>

  <article class="card" id="receipt">
    <h2>Archive receipt</h2>
    <p>Records a digest of one conversation so a later copy can be checked against it.</p>
    <dl>
      <dt>Input</dt>
      <dd>An archive database, an account and a peer.</dd>
      <dt>Result</dt>
      <dd>A receipt file; <code>compare</code> exits 0 on match, 1 on difference, 2 on error.</dd>
      <dt>Limit</dt>
      <dd>Covers the selected conversation only.</dd>
    </dl>
    <small>CLI only: <code>python3 -m tg_core.archive_receipt create|compare archive.sqlite --account A --peer P receipt</code></small>
  </article>

  <article class="card" id="sync">
    <h2>Optional online sync</h2>
    {#if pipeline.online?.state === "error"}
      <p class="error" role="alert">Online archive error: {pipeline.online.error}</p>
    {:else if pipeline.online?.state === "ok"}
      <p role="status">{pipeline.online.messages.toLocaleString()} messages in {pipeline.online.conversations.toLocaleString()} conversations.</p>
      <p><a href="#/search?source=online">View online messages</a></p>
    {:else}
      <p>No synced archive is available in this view.</p>
    {/if}
    <small>Reading saved messages needs no login. Manage optional Telegram account sync in <a href="#/settings">Settings</a>.</small>
  </article>
</div>

<section class="card diff" aria-labelledby="diff-title">
  <h2 id="diff-title">Snapshot comparison results</h2>
  {#if ghosts.data?.previous_snapshot}
    <p class="muted">Compared with <code>{ghosts.data.previous_snapshot}</code></p>
  {/if}
  <div class="chips" role="group" aria-label="Difference kind">
    {#each KINDS as k (k.key)}
      <button
        type="button"
        class:on={kind === k.key}
        aria-pressed={kind === k.key}
        onclick={() => {
          kind = k.key;
          page = 1;
        }}>{k.label}</button
      >
    {/each}
  </div>

  {#if ghosts.error}
    <p class="error" role="alert">Could not load /api/ghosts: {ghosts.error}</p>
  {:else if ghosts.loading && !ghosts.data}
    <p role="status">Loading comparison…</p>
  {:else if ghosts.data}
    {#if ghosts.data.total === 0}
      <p class="muted">
        {ghosts.data.previous_snapshot
          ? "No rows of this kind between the two captures."
          : "No previous snapshot was found, so there is nothing to compare yet."}
      </p>
    {:else}
      <p class="muted" role="status">{ghosts.data.total.toLocaleString()} {ghosts.data.total === 1 ? "row" : "rows"}</p>
      <ul class="rows">
        {#each ghosts.data.items as g, i (`${g.peer_id}:${g.timestamp}:${i}`)}
          <li>
            <div class="meta">
              <a href={hashHref("/conversation", { id: g.peer_id ?? undefined })}>{g.peer_name ?? `peer ${g.peer_id}`}</a>
              <small>{formatTimestamp(g.timestamp)}{g.outgoing == null ? "" : g.outgoing ? " · outgoing" : " · incoming"}</small>
            </div>
            {#if kind === "modified"}
              <p><del>{oldText(g)}</del></p>
            {/if}
            <p>{g.text || "(no text)"}</p>
          </li>
        {/each}
      </ul>
      <Pagination {page} totalPages={Math.ceil(ghosts.data.total / PER_PAGE)} onchange={(p) => (page = p)} />
    {/if}
  {/if}
</section>

<style>
  .lead {
    margin-top: 0;
  }
  .toolguide {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
    gap: 12px;
  }
  .toolguide h2 {
    margin: 0 0 6px;
    font-size: 17px;
  }
  .toolguide p {
    margin: 0 0 10px;
  }
  dl {
    margin: 0 0 10px;
    display: grid;
    grid-template-columns: max-content 1fr;
    gap: 4px 10px;
  }
  dt {
    font-size: 11px;
    color: var(--sub);
    text-transform: uppercase;
    letter-spacing: 0.04em;
    padding-top: 2px;
  }
  dd {
    margin: 0;
  }
  small {
    color: var(--sub);
    overflow-wrap: anywhere;
  }
  .diff {
    margin-top: 16px;
  }
  .diff h2 {
    margin-top: 0;
  }
  .chips {
    display: flex;
    gap: 6px;
    flex-wrap: wrap;
    margin-bottom: 10px;
  }
  .chips button {
    border: 1px solid var(--line);
    background: var(--paper);
    color: inherit;
    border-radius: 999px;
    padding: 5px 12px;
    font: inherit;
    font-size: 13px;
    cursor: pointer;
  }
  .chips button.on {
    background: var(--wash);
    border-color: var(--accent);
    color: var(--accent);
  }
  .rows {
    list-style: none;
    padding: 0;
    margin: 0;
  }
  .rows li {
    border-top: 1px solid var(--line);
    padding: 10px 0;
  }
  .rows p {
    margin: 4px 0 0;
  }
  .meta {
    display: flex;
    gap: 10px;
    align-items: baseline;
    flex-wrap: wrap;
  }
  del {
    color: var(--sub);
  }
</style>
