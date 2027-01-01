<script lang="ts">
  import { onDestroy, tick, untrack } from "svelte";
  import Icon from "../components/Icon.svelte";
  import SearchFilters, { type Criterion } from "../components/SearchFilters.svelte";
  import MediaViewer from "../components/MediaViewer.svelte";
  import { api } from "../api/client";
  import { archive } from "../api/archive";
  import { extension, mediaKey, type MediaItem } from "../components/mediaKind";
  import { formatBytes, formatTimestamp, utcDate, utcTime } from "../lib/format";
  import { hashHref } from "../lib/hashQuery.svelte";
  import { profileHref } from "../lib/profileLink";
  import { pipeline } from "../lib/pipeline.svelte";
  import { router } from "../lib/router.svelte";
  import {
    convTypes,
    filtersActive,
    parseFilters,
    rangeBounds,
    rangeLabel,
    serializeFilters,
    sources,
    typeTokens,
    type ConvType,
    type Filters,
  } from "../lib/searchFilters";
  import {
    chatIcon,
    findChat,
    conversationHref,
    isOnline,
    isRecovered,
    onlineArchiveError,
    loadBase,
    versionsTitle,
    peerIndex,
    session,
    typeLabel,
    type Base,
    type Chat,
    type Row,
    type User,
  } from "../lib/searchSession";

  const PAGE = 50;
  const STEP = 20;

  const initial = parseFilters(router.params);
  let filters = $state<Filters>(initial);
  let text = $state(initial.q);
  let base = $state<Base | null>(null);
  let error = $state("");
  // Set when the synced online archive cannot be read (wrong format, damaged file).
  let onlineError = $state("");
  let loading = $state(true);

  let people = $state<User[]>([]);
  let convs = $state<Chat[]>([]);
  let msgs = $state<Row[]>([]);
  let msgTotal = $state(0);
  let peerTotals = $state<Record<string, number>>({});
  // Files come from the media catalogue in one batch; the rest stay in Media.
  let files = $state<MediaItem[]>([]);
  let fileTotal = $state(0);
  let viewing = $state<number | undefined>(undefined);
  let limit = $state(STEP);
  let fetchingMore = false;
  // Message query of the current results, reused when scrolling loads more.
  let lastPeers: string[] | null = null;
  let lastBounds: { since?: number; until?: number; source?: "local" | "online" } = {};
  let seq = 0;

  let sentinel = $state<HTMLElement>();

  // A message "by" a person is a message in the direct conversation with them;
  // the archive records no sender for group or channel posts.
  function directChats(userIds: string[], chats: Chat[]): Chat[] {
    const want = new Set(userIds);
    return chats.filter(
      (c) =>
        (c.type === "user" || c.type === "bot" || c.type === "secret") &&
        c.all_peer_ids.some((p) => want.has(p) || want.has(String(Number(p) % 2 ** 32))),
    );
  }

  const options = $derived.by<Criterion[]>(() => [
    ...typeTokens.map((t) => ({ kind: "type" as const, value: t.value, label: t.label, icon: t.icon })),
    ...(base?.chats ?? []).map((c) => ({
      kind: "chat" as const,
      value: c.id,
      label: `${c.name}${c.type === "secret" ? " (secret)" : ""}`,
      icon: chatIcon(c.type),
    })),
    ...(base?.users ?? []).map((u) => ({
      kind: "user" as const,
      value: String(u.id),
      label: u.username ? `${u.name} @${u.username}` : u.name,
      icon: "person" as const,
    })),
  ]);

  const chatName = (id: string) => findChat(base?.chats ?? [], id)?.name ?? id;
  const userName = (id: string) => base?.users.find((u) => String(u.id) === id)?.name ?? id;

  const summary = $derived(
    [
      filters.types.map((t) => typeTokens.find((x) => x.value === t)?.label ?? t).join(" / "),
      filters.chats.map(chatName).join(" / "),
      filters.users.map(userName).join(" / "),
      filters.range === "any" ? "" : rangeLabel(filters),
      filters.source ? sources.find((s) => s.value === filters.source)?.label ?? "" : "",
    ]
      .filter(Boolean)
      .map((x) => ` · ${x}`)
      .join(""),
  );

  async function run(f: Filters) {
    const mine = ++seq;
    fetchingMore = false;
    loading = true;
    error = "";
    try {
      const local = !pipeline.onlineOnly;
      const b = await loadBase(local);
      if (mine !== seq) return;
      base = b;
      const snap = session.snapshot;
      const query = serializeFilters(f);
      if (session.cameFromSearch && snap && snap.query === query) {
        ({ people, convs, msgs, msgTotal, peerTotals, limit } = snap);
        files = snap.files ?? [];
        fileTotal = snap.fileTotal ?? 0;
        lastPeers = snap.peers;
        lastBounds = snap.bounds;
        loading = false;
        session.cameFromSearch = false;
        await tick();
        requestAnimationFrame(() => window.scrollTo(0, snap.scroll));
        return;
      }
      session.cameFromSearch = false;

      const kinds = new Set(f.types);
      const anyKind = kinds.size === 0;
      const wantedConv = f.types.filter((t): t is ConvType => (convTypes as string[]).includes(t));
      const showPeople = (anyKind || kinds.has("person")) && !f.chats.length && f.range === "any" && f.source !== "online";
      const showConvs = anyKind || wantedConv.length > 0;
      // Conversation types narrow which conversations messages come from.
      const showMsgs = anyKind || kinds.has("message") || wantedConv.length > 0;
      // Files only when asked for, or alongside everything else once there is a term.
      const showFiles = kinds.has("file") || (anyKind && f.q.trim() !== "");
      const source = f.source || (local ? undefined : "online");
      const bounds = { ...rangeBounds(f, b.latest), source };
      const needle = f.q.trim().toLowerCase();

      // Conversations the chips point at: chosen chats plus direct chats with chosen people.
      const scoped = f.chats.map(id => findChat(b.chats, id)?.id ?? id);
      for (const c of directChats(f.users, b.chats)) if (!scoped.includes(c.id)) scoped.push(c.id);
      const restricted = f.chats.length > 0 || f.users.length > 0;

      const available = local || f.source !== "local";
      const convReq = available && showConvs && !(restricted && !scoped.length)
        ? api.chats({ search: f.q.trim(), type: wantedConv.join(","), ids: scoped.join(","), ...bounds })
        : Promise.resolve([] as Chat[]);

      // Messages: narrow to the scoped conversations, intersected with any conversation types.
      let peers: string[] | null = null;
      if (!available || (restricted && !scoped.length)) {
        peers = [];
      } else if (restricted || wantedConv.length) {
        const typed = wantedConv.length
          ? await api.chats({ type: wantedConv.join(","), ids: scoped.join(","), source })
          : b.chats.filter((c) => scoped.includes(c.id));
        peers = typed.flatMap((c) => c.all_peer_ids);
      }
      const msgReq = showMsgs && !(peers && !peers.length)
        ? api.messages({ search: f.q.trim(), peer_id: peers?.join(","), per_page: PAGE, offset: 0, order: "desc", ...bounds })
        : Promise.resolve(null);

      // Media filters accept only local numeric peer ids, never online:account:peer.
      const filePeers = restricted
        ? b.chats.filter((c) => scoped.includes(c.id) && c.origin !== "online").flatMap((c) => c.all_peer_ids)
        : null;
      const fileReq = local && showFiles && f.source !== "online" && !(filePeers && !filePeers.length)
        ? archive.media({ search: f.q.trim(), peer_id: filePeers?.join(","), per_page: PAGE, since: bounds.since, until: bounds.until })
        : Promise.resolve(null);

      const [c, m, fl] = await Promise.all([convReq, msgReq, fileReq]);
      if (mine !== seq) return;
      people = showPeople
        ? b.users.filter(
            (u) =>
              (!f.users.length || f.users.includes(String(u.id))) &&
              (!needle || `${u.name} ${u.username}`.toLowerCase().includes(needle)),
          )
        : [];
      convs = c;
      onlineError = m?.online_status?.state === "error" ? m.online_status.error || "Online archive is unreadable." : "";
      msgs = m?.messages ?? [];
      msgTotal = m?.total ?? 0;
      peerTotals = m?.peer_totals ?? {};
      files = fl?.media ?? [];
      fileTotal = fl?.total ?? 0;
      limit = STEP;
      lastPeers = peers;
      lastBounds = bounds;
    } catch (e) {
      if (mine !== seq) return;
      onlineError = onlineArchiveError(e);
      if (onlineError) {
        people = [];
        convs = [];
        msgs = [];
        msgTotal = 0;
        files = [];
        fileTotal = 0;
      } else error = e instanceof Error ? e.message : String(e);
    } finally {
      if (mine === seq) loading = false;
    }
  }

  async function more() {
    if (loading) return;
    const shown = people.length + convs.length + files.length + msgs.length;
    if (limit < shown) {
      limit += STEP;
      return;
    }
    if (fetchingMore || msgs.length >= msgTotal) return;
    fetchingMore = true;
    const mine = seq;
    try {
      const page = await api.messages({
        search: filters.q.trim(),
        peer_id: lastPeers?.join(","),
        per_page: PAGE,
        offset: msgs.length,
        order: "desc",
        ...lastBounds,
      });
      if (mine !== seq) return;
      const have = new Set(msgs.map((m) => m.key));
      msgs = [...msgs, ...page.messages.filter((m) => !have.has(m.key))];
      limit += STEP;
    } catch (e) {
      if (mine === seq) error = e instanceof Error ? e.message : String(e);
    } finally {
      if (mine === seq) fetchingMore = false;
    }
  }

  $effect(() => {
    void pipeline.revision;
    const f = $state.snapshot(filters);
    untrack(() => void run(f));
  });

  // Keep the URL in step with what the page shows, without adding history entries.
  function commit(next: Filters) {
    filters = next;
    router.replaceQuery(serializeFilters(next));
  }

  let typing: ReturnType<typeof setTimeout> | undefined;
  function oninput() {
    clearTimeout(typing);
    typing = setTimeout(() => commit({ ...filters, q: text }), 250);
  }
  onDestroy(() => clearTimeout(typing));

  // Back/forward or a People link changing the hash while this page stays mounted.
  $effect(() => {
    const q = router.query;
    if (q !== untrack(() => serializeFilters(filters))) {
      const next = parseFilters(new URLSearchParams(q));
      filters = next;
      text = next.q;
    }
  });

  // A fresh observer reports the sentinel's current visibility right away, so
  // re-creating it after each batch keeps loading while the end is on screen.
  $effect(() => {
    void limit;
    void msgs.length;
    if (!sentinel || loading) return;
    const io = new IntersectionObserver((es) => es.some((e) => e.isIntersecting) && void more(), { rootMargin: "200px" });
    io.observe(sentinel);
    return () => io.disconnect();
  });

  type Entry =
    | { kind: "person"; key: string; user: User }
    | { kind: "conv"; key: string; chat: Chat; children: Row[] }
    | { kind: "file"; key: string; item: MediaItem; index: number }
    | { kind: "message"; key: string; row: Row };

  const resolveChat = $derived(peerIndex(base?.chats ?? []));

  // People, then conversations, then messages; a message joins its
  // conversation's entry, creating it when the conversation itself did not match.
  const entries = $derived.by<Entry[]>(() => {
    const out: Entry[] = [];
    const groups = new Map<string, Entry & { kind: "conv" }>();
    let budget = limit;
    for (const user of people) {
      if (budget-- <= 0) return out;
      out.push({ kind: "person", key: `u:${user.id}`, user });
    }
    const group = (chat: Chat) => {
      let g = groups.get(chat.id);
      if (!g) {
        g = { kind: "conv", key: `c:${chat.id}`, chat, children: [] };
        groups.set(chat.id, g);
        out.push(g);
      }
      return g;
    };
    for (const chat of convs) {
      if (budget-- <= 0) return out;
      group(chat);
    }
    for (const [index, item] of files.entries()) {
      if (budget-- <= 0) return out;
      out.push({ kind: "file", key: `f:${mediaKey(item)}`, item, index });
    }
    for (const row of msgs) {
      if (budget-- <= 0) return out;
      const chat = resolveChat(row.peer_id);
      if (chat) group(chat).children.push(row);
      else out.push({ kind: "message", key: `m:${row.key}`, row });
    }
    return out;
  });

  const total = $derived(people.length + convs.length + fileTotal + msgTotal);
  const shown = $derived(people.length + convs.length + files.length + msgs.length);
  const exhausted = $derived(limit >= shown && msgs.length >= msgTotal);

  function matches(chat: Chat): number {
    return chat.all_peer_ids.reduce((n, p) => n + (peerTotals[p] ?? peerTotals[String(Number(p) % 2 ** 32)] ?? 0), 0);
  }

  function rememberAndGo(e: MouseEvent) {
    if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey) return;
    session.snapshot = {
      query: serializeFilters($state.snapshot(filters)),
      people: $state.snapshot(people),
      convs: $state.snapshot(convs),
      msgs: $state.snapshot(msgs),
      msgTotal,
      peerTotals: $state.snapshot(peerTotals),
      limit,
      scroll: window.scrollY,
      peers: lastPeers,
      bounds: lastBounds,
      files: $state.snapshot(files),
      fileTotal,
    };
  }

  function fileSub(item: MediaItem): string {
    const l = (item.linked_message ?? null) as { peer_name?: string; timestamp?: number } | null;
    const parts = [
      item.media_type === "deleted" ? "Purged" : extension(item),
      item.size != null ? formatBytes(item.size) : "",
      l?.peer_name ?? "Unlinked",
      l?.timestamp ? `${utcDate(l.timestamp)} · ${utcTime(l.timestamp)}` : "",
    ];
    return parts.filter(Boolean).join(" · ");
  }

  function when(row: Row): string {
    const ts = Number(row.timestamp);
    return ts ? `${utcDate(ts)} · ${utcTime(ts)}` : "Undated";
  }

  function who(row: Row, chat: Chat | undefined): string {
    if (row.outgoing) return "You";
    if (isRecovered(row)) return "Recovered text";
    if (chat && (chat.type === "group" || chat.type === "channel")) return "Sender not recorded";
    return chat?.name ?? String(row.peer_id ?? "Unknown");
  }

  function convSub(chat: Chat): string {
    const n = matches(chat);
    const label = typeLabel[chat.type] ?? "Conversation";
    if (n) return `${n} matching message${n === 1 ? "" : "s"} · ${label}`;
    const handle = chat.username ? `@${chat.username} · ` : "";
    return `${handle}${chat.message_count} archived messages · last ${formatTimestamp(chat.last_message)}`;
  }
</script>

{#snippet rowBadges(row: Row)}
  {#if isOnline(row)} <span class="badge online" title="Synced from the Telegram account">Online</span>{/if}
  {#if row.deleted} <span class="badge deleted" title="Recorded as deleted on Telegram; the text is kept">Deleted</span>{/if}
  {#if row.edited} <span class="badge" title={versionsTitle(row)}>Edited</span>{/if}
{/snippet}

<div class="searchbar">
  <input
    type="search"
    aria-label="Search people, conversations, messages or files"
    placeholder="Search people, conversations, messages or files…"
    bind:value={text}
    {oninput}
  />
  <SearchFilters {filters} {options} sourceFacet latest={base?.latest ?? null} onapply={(f) => commit({ ...f, q: text })} />
</div>

{#if filters.users.length}
  <p class="streamnote">Messages from a person come from your direct conversation with them. The archive does not record who posted in groups or channels.</p>
{/if}

{#if pipeline.onlineOnly && pipeline.localError}
  <p class="error" role="alert">{pipeline.localError}. Showing synced messages only.</p>
{:else if pipeline.archiveLoaded === false}
  <p class="muted" role="status">Only synced messages are available. Local results, people and files need a snapshot.</p>
{/if}
{#if onlineError}
  <p class="error" role="alert" data-testid="online-archive-error">Online archive error: {onlineError}</p>
{/if}
{#if error}
  <p class="error">Could not load results: {error}</p>
{:else if loading && !entries.length}
  <p class="streamnote">Searching…</p>
{:else}
  <p class="streamnote count">
    {total} match{total === 1 ? "" : "es"}{summary}
    {#if filtersActive(filters) && filters.range !== "any" && filters.range !== "custom" && base?.latest}
      <span class="muted">(newest message {utcDate(base.latest)} UTC)</span>
    {/if}
  </p>
  <div class="stream" aria-busy={loading}>
    {#each entries as entry (entry.key)}
      {#if entry.kind === "person"}
        <a class="entry" href={profileHref(entry.user.id)} onclick={rememberAndGo}>
          <span class="glyph person"><Icon name="person" /></span>
          <span class="body">
            <strong>{entry.user.name}</strong>
            <small>{entry.user.username ? `@${entry.user.username} · ` : ""}Recorded peer · {entry.user.database}</small>
          </span>
          <em>Person</em>
        </a>
      {:else if entry.kind === "conv"}
        <div class="threadmatch">
          <a class="entry" href={conversationHref(entry.chat.id)} onclick={rememberAndGo}>
            <span class="glyph"><Icon name={chatIcon(entry.chat.type)} /></span>
            <span class="body">
              <strong>{entry.chat.name}</strong>
              <small>{convSub(entry.chat)}</small>
            </span>
            {#if entry.chat.has_fts}<span class="badge" title="Recovered full-text rows exist for this conversation">FTS</span>{/if}
            {#if entry.chat.origin === "online"}<span class="badge online" title="Only in the synced Telegram account archive">Online</span>
            {:else if entry.chat.origin === "both"}<span class="badge online" title="Local export and synced Telegram account archive">Local + online</span>{/if}
            <em>{typeLabel[entry.chat.type] ?? "Conversation"}</em>
          </a>
          <div class="children">
            {#each entry.children as row (row.key)}
              <a class="childmatch" href={conversationHref(entry.chat.id, row.key)} onclick={rememberAndGo}>
                <small>{when(row)} · {who(row, entry.chat)}{#if isRecovered(row)} <span class="badge">FTS</span>{/if}{@render rowBadges(row)}</small>
                <strong>{row.text || "(media only)"}</strong>
              </a>
            {/each}
          </div>
        </div>
      {:else if entry.kind === "file"}
        <button type="button" class="entry" onclick={() => (viewing = entry.index)}>
          <span class="glyph"><Icon name="media" /></span>
          <span class="body">
            <strong>{entry.item.filename}</strong>
            <small>{fileSub(entry.item)}</small>
          </span>
          <em>File</em>
        </button>
        {#if entry.index === files.length - 1 && fileTotal > files.length}
          <a class="entry more" href={hashHref("/media", { q: filters.q.trim() })}>
            <span class="body"><small>{fileTotal - files.length} more matching files in Media</small></span>
          </a>
        {/if}
      {:else}
        <div class="entry plain">
          <span class="glyph message"><Icon name="message" /></span>
          <span class="body">
            <strong>{entry.row.text || "(media only)"}</strong>
            <small>{when(entry.row)} · peer {entry.row.peer_id}{#if isRecovered(entry.row)} <span class="badge">FTS</span>{/if}{@render rowBadges(entry.row)}</small>
          </span>
          <em>Message</em>
        </div>
      {/if}
    {/each}
  </div>
  {#if viewing !== undefined && files[viewing]}
    <MediaViewer
      item={files[viewing]}
      onclose={() => (viewing = undefined)}
      onprev={viewing > 0 ? () => (viewing = viewing! - 1) : undefined}
      onnext={viewing < files.length - 1 ? () => (viewing = viewing! + 1) : undefined}
    />
  {/if}
  <p class="streamnote" role="status" bind:this={sentinel}>
    {#if !entries.length}
      No matches. Try another term or clear filters.
    {:else if exhausted}
      End of results
    {:else}
      Scroll for more results
    {/if}
  </p>
{/if}

<style>
  .searchbar {
    display: flex;
    align-items: stretch;
    gap: 6px;
  }
  .searchbar input {
    flex: 1;
    margin: 0;
    border-radius: 8px;
    font-size: 15px;
    padding: 12px 14px;
  }
  .streamnote {
    margin: 12px 0;
    color: var(--sub);
  }
  .stream {
    background: var(--paper);
    border: 1px solid var(--line);
    border-radius: 8px;
    overflow: hidden;
  }
  .entry {
    display: flex;
    width: 100%;
    align-items: center;
    gap: 12px;
    border-bottom: 1px solid var(--line);
    text-align: left;
    padding: 10px 14px;
    color: inherit;
    text-decoration: none;
  }
  button.entry {
    border-width: 0 0 1px;
    border-radius: 0;
    background: none;
    font: inherit;
    cursor: pointer;
  }
  .entry.more {
    padding-left: 60px;
  }
  a.entry:hover,
  button.entry:hover {
    background: var(--wash);
  }
  .body {
    min-width: 0;
    flex: 1;
  }
  .entry strong,
  .entry small {
    display: block;
    overflow-wrap: anywhere;
  }
  .entry small,
  .childmatch small {
    font-size: 12px;
    color: var(--sub);
  }
  .entry em {
    font: 600 11px system-ui;
    color: var(--sub);
    font-style: normal;
  }
  .glyph {
    display: grid;
    place-items: center;
    flex: none;
    width: 34px;
    height: 34px;
    border-radius: 8px;
    background: var(--wash);
    color: var(--accent);
  }
  .glyph.person {
    border-radius: 50%;
  }
  .glyph.message {
    background: none;
    color: var(--sub);
  }
  .threadmatch {
    border-bottom: 1px solid var(--line);
  }
  .threadmatch > .entry {
    border-bottom: 0;
  }
  .children:not(:empty) {
    margin: 0 12px 8px 30px;
    border-left: 2px solid var(--line);
    padding-left: 12px;
  }
  .childmatch {
    display: block;
    width: 100%;
    text-align: left;
    border-bottom: 1px solid var(--line);
    padding: 7px;
    color: inherit;
    text-decoration: none;
  }
  .childmatch:last-child {
    border-bottom: 0;
  }
  .childmatch:hover {
    background: var(--wash);
  }
  .childmatch small,
  .childmatch strong {
    display: block;
  }
  .childmatch strong {
    font-weight: 500;
    overflow-wrap: anywhere;
  }
</style>
