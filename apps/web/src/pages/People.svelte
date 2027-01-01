<script lang="ts">
  import Pagination from "../components/Pagination.svelte";
  import SearchFilters, { type Criterion } from "../components/SearchFilters.svelte";
  import ScopedSearchBar from "../components/ScopedSearchBar.svelte";
  import PersonProfile from "./PeopleProfile.svelte";
  import { archive, type Person } from "../api/archive";
  import { hashQuery } from "../lib/hashQuery.svelte";
  import { profileHref } from "../lib/profileLink";
  import { Resource } from "../lib/resource.svelte";
  import { chatIcon, loadBase, type Base } from "../lib/searchSession";
  import { ToolbarState } from "../lib/toolbarState.svelte";

  const PER_PAGE = 50;
  // Only direct and secret chats record who is in them.
  const DIRECT = new Set(["user", "bot", "secret"]);

  // `in` is the older single-conversation link (profiles used it); it joins the chat filter.
  const bar = new ToolbarState(["page", "in"]);
  let base = $state<Base | null>(null);
  loadBase().then((b) => (base = b), () => {});

  let profileId = $derived(hashQuery.get("id"));
  let page = $derived(Math.max(1, Number(bar.extra.page) || 1));
  let chats = $derived([...new Set([...bar.filters.chats, ...(bar.extra.in ? [bar.extra.in] : [])])]);

  const people = new Resource(() =>
    profileId
      ? Promise.resolve(undefined)
      : archive.people({ search: bar.filters.q, conversation: chats.join(","), page, per_page: PER_PAGE }),
  );

  const options = $derived<Criterion[]>(
    (base?.chats ?? [])
      .filter((c) => c.origin !== "online" && DIRECT.has(c.type))
      .map((c) => ({
        kind: "chat",
        value: c.id,
        label: `${c.name}${c.type === "secret" ? " (secret)" : ""}`,
        icon: chatIcon(c.type),
      })),
  );
  const chatName = (id: string) => base?.chats.find((c) => c.id === id)?.name ?? `conversation ${id}`;

  function initial(p: Person): string {
    return (p.name.trim()[0] ?? "?").toUpperCase();
  }
</script>

{#if profileId}
  <PersonProfile id={profileId} />
{:else}
  <div class="stack">
    <div class="toolbar">
      <ScopedSearchBar
        bind:value={bar.text}
        oninput={bar.oninput}
        label="Search people"
        placeholder="Search by name, @username or conversation…"
      />
      <SearchFilters
        filters={bar.filters}
        {options}
        latest={null}
        dates={false}
        placeholder="Find a conversation…"
        hint="Only direct and secret chats record who is in them; group membership is not recorded."
        onapply={(f) => bar.commit({ ...f, q: bar.text, types: [], users: [], range: "any", start: "", end: "" }, { page: "", in: "" })}
      />
    </div>

    {#if chats.length}
      <p class="scope">
        Recorded in <b>{chats.map(chatName).join(" / ")}</b>
        <button type="button" class="linkish" onclick={() => bar.commit({ ...bar.filters, chats: [] }, { page: "", in: "" })}>Clear</button>
      </p>
    {/if}

    {#if people.error}
      <p class="error" role="alert">Could not load /api/users: {people.error}</p>
    {:else if people.loading && !people.data}
      <p role="status">Loading people…</p>
    {:else if people.data}
      <p class="streamnote" role="status">
        {people.data.total.toLocaleString()} {people.data.total === 1 ? "person" : "people"}
      </p>
      <div class="list" class:stale={people.loading}>
        {#each people.data.users as p (p.id)}
          <a class="personrow" href={profileHref(p.id)}>
            <span class="avatar" aria-hidden="true">{initial(p)}</span>
            <span class="who">
              <strong>{p.name}</strong>
              <small>
                {#if p.username}@{p.username}{/if}
                {#if p.username && p.phone} · {/if}
                {#if p.phone}{p.phone}{/if}
                {#if p.is_bot}<span class="badge">bot</span>{/if}
              </small>
            </span>
            <span class="memberships">
              {#each (p.memberships ?? []).slice(0, 3) as m (m.chat_id)}
                <span class="chip">{m.type === "secret" ? "Secret chat" : "Direct chat"} · {m.message_count}</span>
              {/each}
            </span>
          </a>
        {:else}
          <p class="muted empty">No people match. Try a different name, username or conversation.</p>
        {/each}
      </div>
      <Pagination {page} totalPages={people.data.total_pages} onchange={(p) => bar.commit(bar.filters, { ...bar.extra, page: p > 1 ? String(p) : "" })} />
      <p class="muted note">
        Memberships list the private and secret conversations this snapshot records with each person. Group membership
        is not recorded in this archive.
      </p>
    {/if}
  </div>
{/if}

<style>
  .streamnote {
    margin: 0;
    color: var(--sub);
    font-size: 13px;
  }
  .toolbar {
    display: flex;
    align-items: stretch;
    gap: 6px;
  }
  .toolbar > :global(form) {
    flex: 1;
  }
  .linkish {
    border: 0;
    background: none;
    padding: 0;
    color: var(--accent);
    text-decoration: underline;
    cursor: pointer;
    font: inherit;
  }
  .scope {
    margin: 0;
    display: flex;
    gap: 10px;
    align-items: baseline;
  }
  .list {
    background: var(--paper);
    border: 1px solid var(--line);
    border-radius: 8px;
    overflow: hidden;
  }
  .stale {
    opacity: 0.6;
  }
  .personrow {
    display: flex;
    align-items: center;
    gap: 12px;
    padding: 12px;
    border-bottom: 1px solid var(--line);
    color: inherit;
    text-decoration: none;
  }
  .personrow:last-child {
    border-bottom: 0;
  }
  .personrow:hover {
    background: var(--wash);
  }
  .avatar {
    width: 36px;
    height: 36px;
    border-radius: 50%;
    display: grid;
    place-items: center;
    background: var(--wash);
    color: var(--accent);
    font-weight: 700;
    flex: none;
  }
  .who {
    display: grid;
    min-width: 0;
    flex: 1;
  }
  .who small {
    color: var(--sub);
    overflow-wrap: anywhere;
  }
  .memberships {
    display: flex;
    flex-wrap: wrap;
    gap: 4px;
    justify-content: flex-end;
  }
  .chip {
    background: var(--wash);
    border-radius: 4px;
    font-size: 12px;
    padding: 2px 6px;
    white-space: nowrap;
  }
  .empty {
    padding: 12px;
    margin: 0;
  }
  .note {
    font-size: 13px;
  }
  @media (max-width: 600px) {
    .memberships {
      display: none;
    }
  }
</style>
