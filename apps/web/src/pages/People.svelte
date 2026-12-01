<script lang="ts">
  import Pagination from "../components/Pagination.svelte";
  import ScopedSearchBar from "../components/ScopedSearchBar.svelte";
  import PersonProfile from "./PeopleProfile.svelte";
  import { archive, type Person } from "../api/archive";
  import { hashHref, hashQuery } from "../lib/hashQuery.svelte";
  import { Resource } from "../lib/resource.svelte";

  const PER_PAGE = 50;

  let search = $state("");
  let debounced = $state("");
  let page = $state(1);

  let profileId = $derived(hashQuery.get("id"));
  let conversation = $derived(hashQuery.get("in"));

  $effect(() => {
    const value = search;
    const timer = setTimeout(() => (debounced = value), 250);
    return () => clearTimeout(timer);
  });

  const people = new Resource(() =>
    profileId
      ? Promise.resolve(undefined)
      : archive.people({ search: debounced, conversation, page, per_page: PER_PAGE }),
  );

  const scope = new Resource(() =>
    conversation ? archive.chats().then((all) => all.find((c) => c.id === conversation)) : Promise.resolve(undefined),
  );

  function initial(p: Person): string {
    return (p.name.trim()[0] ?? "?").toUpperCase();
  }
</script>

{#if profileId}
  <PersonProfile id={profileId} />
{:else}
  <div class="stack">
    <ScopedSearchBar
      bind:value={search}
      oninput={() => (page = 1)}
      label="Search people"
      placeholder="Search by name, @username or conversation…"
    />

    {#if conversation}
      <p class="scope">
        Recorded in <b>{scope.data?.name ?? `conversation ${conversation}`}</b>
        <a href={hashHref("/people")}>Clear</a>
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
          <a class="personrow" href={hashHref("/people", { id: p.id })}>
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
      <Pagination {page} totalPages={people.data.total_pages} onchange={(p) => (page = p)} />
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
