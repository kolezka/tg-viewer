<script lang="ts">
  import Pagination from "../components/Pagination.svelte";
  import ScopedSearchBar from "../components/ScopedSearchBar.svelte";
  import { api, type Schemas } from "../api/client";
  import { formatBytes, formatTimestamp } from "../lib/format";
  import { hashHref } from "../lib/hashQuery.svelte";
  import { Resource } from "../lib/resource.svelte";

  type Entry = Schemas["ForensicEntry"];
  const PER_PAGE = 60;
  const FILTERS = [
    { key: "all", label: "All" },
    { key: "tombstone", label: "Tombstones" },
    { key: "with_message", label: "With message" },
    { key: "with_log", label: "With log" },
  ] as const;
  type FilterKey = (typeof FILTERS)[number]["key"];

  let search = $state("");
  let debounced = $state("");
  let filter = $state<FilterKey>("all");
  let page = $state(1);

  $effect(() => {
    const value = search;
    const timer = setTimeout(() => (debounced = value), 250);
    return () => clearTimeout(timer);
  });

  const traces = new Resource(() =>
    api.forensics({
      tombstone_only: filter === "tombstone",
      with_message: filter === "with_message",
      with_log: filter === "with_log",
      search: debounced,
      page,
      per_page: PER_PAGE,
    }),
  );

  // Storage rows the file_id join cannot place (cache blobs, unparseable names).
  const storage = new Resource(() => api.storage({ tombstone_only: true, per_page: 1 }));

  function status(e: Entry): { label: string; tone: "danger" | "ok" | "muted" } {
    if (e.tombstone) return { label: "Tombstone: catalogued, not on disk", tone: "danger" };
    if (e.on_disk) return { label: "On disk", tone: "ok" };
    return { label: "No storage record", tone: "muted" };
  }

  function note(e: Entry): string {
    const has = (s: string) => e.sources.includes(s);
    if (e.tombstone && has("message")) return "A message still references this file and the catalogue remembers it, but the bytes are gone. The reason for absence is unknown.";
    if (e.tombstone && has("log")) return "The debug log saw this file in transit and the catalogue remembers it, but no bytes or message row survive.";
    if (e.tombstone) return "A catalogue entry survives. The reason for absence is unknown.";
    if (!has("storage")) return "Only the log or a message row knows this file id; the storage catalogue has no entry, so presence on disk cannot be judged.";
    if (!has("message")) return "Bytes are on disk but no parsed message references them.";
    return "Catalogue, disk and message agree.";
  }

  function peer(e: Entry): string {
    if (e.message) return `${e.message.peer_name ?? `peer ${e.message.peer_id}`} · ${e.message.outgoing ? "outgoing" : "incoming"}`;
    if (e.log_event?.chatId != null) return `chat ${e.log_event.chatId} (log only)`;
    return "No message reference";
  }

  function when(e: Entry): string {
    const ts = e.message?.timestamp ?? e.log_event?.date;
    return ts ? formatTimestamp(ts) : "";
  }
</script>

<section class="evidence stack">
  <p class="lead">
    Compare what the catalogue records with what the snapshot actually contains. Each row joins the storage catalogue,
    the MTProto debug log and parsed message rows by file id. Tombstones come first.
  </p>

  <ScopedSearchBar
    bind:value={search}
    oninput={() => (page = 1)}
    label="Search file traces"
    placeholder="Search by filename, conversation or file id…"
  />

  <div class="chips" role="group" aria-label="Trace filter">
    {#each FILTERS as f (f.key)}
      <button
        type="button"
        class:on={filter === f.key}
        aria-pressed={filter === f.key}
        onclick={() => {
          filter = f.key;
          page = 1;
        }}
      >
        {f.label}
        <span>{traces.data?.counts?.[f.key] ?? 0}</span>
      </button>
    {/each}
  </div>

  {#if traces.error}
    <p class="error" role="alert">Could not load /api/forensics: {traces.error}</p>
  {:else if traces.loading && !traces.data}
    <p role="status">Loading file traces…</p>
  {:else if traces.data}
    <p class="eyebrow" role="status">
      {traces.data.total.toLocaleString()} file ids · page {traces.data.page} of {Math.max(1, Math.ceil(traces.data.total / PER_PAGE))}
    </p>
    <div class:stale={traces.loading}>
      {#each traces.data.items as e (`${e.account}:${e.file_id}`)}
        {@const s = status(e)}
        <details class="inspect" class:tomb={e.tombstone}>
          <summary>
            <span class="title">
              <b>{e.filenames[0] ?? `file id ${e.file_id}`}</b>
              {#if e.filenames.length > 1}<small>+{e.filenames.length - 1} aliases</small>{/if}
              <span class="status-{s.tone}">{s.label}</span>
            </span>
            <small>{formatBytes(e.size_bytes)} · {peer(e)}{when(e) ? ` · ${when(e)}` : ""}</small>
          </summary>
          <dl>
            <div><dt>Catalogue entry</dt><dd>{e.sources.includes("storage") ? "Present" : "Absent"}</dd></div>
            <div><dt>Recorded size</dt><dd>{formatBytes(e.size_bytes)}</dd></div>
            <div><dt>On disk</dt><dd>{e.sources.includes("storage") ? (e.on_disk ? "Yes" : "No") : "Unknown"}</dd></div>
            <div>
              <dt>Message reference</dt>
              <dd>
                {#if e.message}
                  {e.message.peer_name ?? e.message.peer_id} · {formatTimestamp(e.message.timestamp)}
                  <a href={hashHref("/conversation", { id: String(e.message.peer_id) })}>Open conversation</a>
                {:else}
                  None
                {/if}
              </dd>
            </div>
            <div><dt>File id</dt><dd><code>{e.file_id}</code></dd></div>
            <div><dt>Evidence sources</dt><dd>{e.sources.join(", ")}</dd></div>
            {#if e.log_event}
              <div>
                <dt>Log envelope</dt>
                <dd>
                  dc {e.log_event.dcId ?? "?"} · size {formatBytes(e.log_event.size)} · chat {e.log_event.chatId ?? "?"}
                  · <code>{e.log_event.source_file}:{e.log_event.source_line}</code>
                </dd>
              </div>
            {/if}
            {#if e.filenames.length > 1}
              <div><dt>Filenames</dt><dd>{#each e.filenames as f (f)}<code>{f}</code> {/each}</dd></div>
            {/if}
          </dl>
          <p class="note">{note(e)}</p>
        </details>
      {:else}
        <p class="muted">No file traces match these filters.</p>
      {/each}
    </div>
    <Pagination {page} totalPages={Math.ceil(traces.data.total / PER_PAGE)} onchange={(p) => (page = p)} />
  {/if}

  <p class="muted footnote">
    The storage catalogue comes from Telegram's plaintext sidecar databases; the log keeps envelope metadata only.
    {#if storage.data}
      {storage.data.total.toLocaleString()} catalogue rows are not on disk in total; rows whose filename carries no file id
      (cache blobs) cannot be joined and are not listed here.
    {/if}
    A tombstone shows that bytes are missing, not who removed them or why.
  </p>
</section>

<style>
  .lead {
    margin: 0;
  }
  .eyebrow {
    font-size: 11px;
    color: var(--sub);
    margin: 0;
    text-transform: uppercase;
    letter-spacing: 0.04em;
  }
  .chips {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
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
  .chips button span {
    color: var(--sub);
    margin-left: 4px;
  }
  .chips button.on {
    background: var(--wash);
    border-color: var(--accent);
    color: var(--accent);
  }
  .stale {
    opacity: 0.6;
  }
  .inspect {
    background: var(--paper);
    border: 1px solid var(--line);
    border-radius: 8px;
    padding: 14px;
    margin-top: 8px;
  }
  .inspect.tomb {
    border-left: 4px solid var(--danger);
  }
  summary {
    display: flex;
    justify-content: space-between;
    gap: 12px;
    cursor: pointer;
    flex-wrap: wrap;
  }
  .title {
    display: flex;
    gap: 8px;
    align-items: baseline;
    flex-wrap: wrap;
    min-width: 0;
  }
  .title b {
    overflow-wrap: anywhere;
  }
  summary small {
    color: var(--sub);
  }
  .status-danger {
    color: var(--danger);
    font-weight: 600;
    font-size: 13px;
  }
  .status-ok {
    color: var(--accent);
    font-size: 13px;
  }
  .status-muted {
    color: var(--sub);
    font-size: 13px;
  }
  dl {
    display: flex;
    flex-wrap: wrap;
    gap: 12px 24px;
    margin: 14px 0 0;
  }
  dt {
    font-size: 11px;
    color: var(--sub);
  }
  dd {
    margin: 2px 0 0;
    overflow-wrap: anywhere;
  }
  .note {
    margin: 12px 0 0;
    font-size: 13px;
    color: var(--sub);
  }
  .footnote {
    font-size: 13px;
  }
</style>
