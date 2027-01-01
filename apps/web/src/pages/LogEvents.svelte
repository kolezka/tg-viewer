<script lang="ts">
  import Pagination from "../components/Pagination.svelte";
  import { api, type Schemas } from "../api/client";
  import { formatBytes } from "../lib/format";
  import { Resource } from "../lib/resource.svelte";

  const EVENT_TYPES = [
    { key: "", label: "All" },
    { key: "encrypted_message", label: "Encrypted msg" },
    { key: "upload_part", label: "Uploads" },
    { key: "download_file", label: "Downloads" },
    { key: "download_request", label: "Dl requests" },
    { key: "pending_removed", label: "Sent acks" },
    { key: "secret_chat_update", label: "Secret chat" },
  ];
  const PER_PAGE = 80;

  let search = $state("");
  let debouncedSearch = $state("");
  let eventType = $state("");
  let ghostOnly = $state(false);
  let page = $state(1);

  $effect(() => {
    const value = search;
    const timer = setTimeout(() => (debouncedSearch = value), 250);
    return () => clearTimeout(timer);
  });

  const logs = new Resource(() =>
    api.logs({ event_type: eventType, ghost_only: ghostOnly, search: debouncedSearch, page, per_page: PER_PAGE }),
  );

  function setFilter(apply: () => void) {
    apply();
    page = 1;
  }

  type LogEvent = Schemas["LogEvent"];
  type Data = Record<string, unknown>;

  // Log `data` fields are loosely typed; coerce for display.
  const str = (v: unknown) => (v == null ? "" : String(v));
  const num = (v: unknown) => (typeof v === "number" ? v : undefined);

  function isGhost(ev: LogEvent): boolean {
    return ev.event === "encrypted_message" && ev.in_db === false;
  }

  function describe(ev: LogEvent): string {
    const d = (ev.data ?? {}) as Data;
    switch (ev.event) {
      case "encrypted_message": {
        const file = d.file as Data | null | undefined;
        const chat = `chatId=${str(d.chatId ?? d.chat_id)}`;
        if (!file) return `${chat} · text only`;
        return `${chat} · file id=${str(file.id)} dc=${str(file.dcId ?? file.dc_id)} size=${formatBytes(num(file.size))} kf=${str(file.keyFingerprint ?? file.key_fingerprint)}`;
      }
      case "upload_part":
        return `fileId=${str(d.fileId ?? d.file_id)} part=${str(d.filePart ?? d.file_part)} bytes=${formatBytes(num(d.bytes_size))}`;
      case "download_file":
      case "download_request":
        return `id=${str(d.fileId ?? d.file_id ?? d.id)} size=${formatBytes(num(d.size ?? d.bytes_size))}`;
      case "pending_removed":
        return `chatId=${str(d.chatId ?? d.chat_id)} msg=${str(d.msg_index_a ?? d.msgIndexA)}_${str(d.msg_index_b ?? d.msgIndexB)}`;
      default:
        return JSON.stringify(d).slice(0, 200);
    }
  }
</script>

<section class="consolebox">
  <div class="consolehead">
    <b>EVENT CONSOLE</b>
    <small>MTProto debug logs · envelope metadata only, payloads are truncated on disk</small>
  </div>
  <div class="consolefilters">
    <input
      type="search"
      placeholder="Filter by source file or data…"
      aria-label="Filter events"
      bind:value={search}
      oninput={() => (page = 1)}
    />
    <label class="ghost">
      <input type="checkbox" checked={ghostOnly} onchange={(e) => setFilter(() => (ghostOnly = e.currentTarget.checked))} />
      Ghost only
    </label>
  </div>
  <div class="chips" role="group" aria-label="Event type">
    {#each EVENT_TYPES as t (t.key)}
      <button
        type="button"
        class:on={eventType === t.key}
        aria-pressed={eventType === t.key}
        onclick={() => setFilter(() => (eventType = t.key))}
      >
        {t.label}
        <span>{t.key ? (logs.data?.counts?.[t.key] ?? 0) : (logs.data?.total ?? 0)}</span>
      </button>
    {/each}
  </div>

  {#if logs.error}
    <p class="error" role="alert">Could not load /api/logs: {logs.error}</p>
  {:else if logs.loading && !logs.data}
    <p role="status">Loading events…</p>
  {:else if logs.data}
    <div class="rows" class:stale={logs.loading}>
      {#each logs.data.events as ev, i (`${ev.source_file}:${ev.source_line}:${i}`)}
        <div class="logline" class:ghostline={isGhost(ev)}>
          <time>{ev.log_timestamp}</time>
          <b class="ev-{ev.event}">{ev.event}</b>
          <span>
            {describe(ev)}
            {#if isGhost(ev)}<span class="badge danger">GHOST</span>{/if}
          </span>
        </div>
      {:else}
        <p>No events match these filters.</p>
      {/each}
    </div>
    <small role="status">
      {logs.data.events.length} of {logs.data.total.toLocaleString()} events · page {logs.data.page} of {Math.max(1, logs.data.total_pages)}
    </small>
    <Pagination {page} totalPages={logs.data.total_pages} onchange={(p) => (page = p)} />
  {/if}
</section>
<p class="muted note">
  Parsed from <code>logs/log-*.txt</code> in the backup. An <code>encrypted_message</code> keeps the file id, access hash,
  DC, size and key fingerprint even when the t7 row is gone; those rows are marked <b>GHOST</b>.
</p>

<style>
  .consolebox {
    background: var(--console-bg);
    color: var(--console-ink);
    border-radius: 8px;
    padding: 16px;
    font: 13px/1.6 ui-monospace, SFMono-Regular, Menlo, monospace;
  }
  .consolebox small,
  .consolebox time {
    color: var(--console-sub);
  }
  .consolehead,
  .consolefilters {
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 8px 12px;
  }
  .consolefilters {
    justify-content: flex-start;
    margin: 12px 0 8px;
  }
  .consolefilters input[type="search"] {
    flex: 1;
    min-width: 200px;
    color: #e3edf6;
    background: var(--console-field);
    border: 1px solid var(--console-field-line);
    padding: 8px;
  }
  .ghost {
    display: inline-flex;
    gap: 6px;
    align-items: center;
  }
  .chips {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    margin-bottom: 12px;
  }
  .chips button {
    background: var(--console-field);
    border-color: var(--console-field-line);
    color: var(--console-ink);
    border-radius: 999px;
    padding: 4px 10px;
    font-size: 12px;
  }
  .chips button span {
    opacity: 0.7;
    margin-left: 4px;
  }
  .chips button.on {
    background: #92b3ff;
    border-color: #92b3ff;
    color: #101827;
  }
  .rows.stale {
    opacity: 0.6;
  }
  .logline {
    display: grid;
    grid-template-columns: 23ch 18ch 1fr;
    gap: 10px;
    padding: 6px 0;
    border-bottom: 1px solid var(--console-line);
    overflow-wrap: anywhere;
  }
  .ghostline {
    background: #3b2226;
  }
  .ev-encrypted_message {
    color: #adc9ff;
  }
  .ev-upload_part {
    color: #ffd289;
  }
  .ev-download_file,
  .ev-download_request {
    color: #99d9c1;
  }
  .badge {
    margin-left: 8px;
  }
  .error {
    margin: 8px 0;
  }
  .note {
    margin-top: 12px;
  }
  @media (max-width: 650px) {
    .logline {
      grid-template-columns: 1fr 1fr;
    }
    .logline span:last-child {
      grid-column: 1 / -1;
    }
  }
</style>
