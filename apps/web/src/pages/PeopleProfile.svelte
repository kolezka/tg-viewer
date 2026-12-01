<script lang="ts">
  import { archive } from "../api/archive";
  import { hashHref, hashQuery } from "../lib/hashQuery.svelte";
  import { originCrumb } from "../lib/profileLink";
  import { viewState } from "../lib/viewState.svelte";
  import { routes } from "../lib/router.svelte";
  import { Resource } from "../lib/resource.svelte";

  let { id }: { id: string } = $props();

  const person = new Resource(() => archive.person(id));

  // Back to the page the profile was opened from, else the People list as last left.
  const peopleRoute = routes.find((r) => r.id === "people")!;
  const crumb = $derived(originCrumb(hashQuery.get("origin")) ?? { href: viewState.href(peopleRoute), label: "People" });

  const typeLabel: Record<string, string> = { user: "Direct chat", bot: "Bot chat", secret: "Secret chat" };
</script>

<nav class="crumb" aria-label="Breadcrumb">
  <a href={crumb.href}>{crumb.label}</a>
  <span aria-hidden="true">/</span>
  <span>{person.data?.name ?? id}</span>
</nav>

{#if person.error}
  <p class="error" role="alert">
    {person.error.startsWith("HTTP 404") ? "This person is not recorded in the loaded snapshot." : `Could not load /api/users/${id}: ${person.error}`}
  </p>
{:else if person.loading && !person.data}
  <p role="status">Loading profile…</p>
{:else if person.data}
  {@const p = person.data}
  <article class="card profile">
    <header>
      <span class="avatar" aria-hidden="true">{(p.name.trim()[0] ?? "?").toUpperCase()}</span>
      <div>
        <h2>{p.name}</h2>
        {#if p.username}<p class="muted">@{p.username}</p>{/if}
      </div>
      <a class="primary" href={hashHref("/search", { from: p.id })}>View messages by {p.name}</a>
    </header>

    <dl>
      <div><dt>User id</dt><dd><code>{p.id}</code></dd></div>
      <div><dt>Username</dt><dd>{p.username ? `@${p.username}` : "Not recorded"}</dd></div>
      <div><dt>Phone</dt><dd>{p.phone || "Not recorded"}</dd></div>
      <div><dt>Account</dt><dd><code>{p.database}</code></dd></div>
      <div><dt>Kind</dt><dd>{p.is_bot ? "Bot" : "Person"}</dd></div>
    </dl>

    <h3>Conversations in this snapshot</h3>
    {#if (p.memberships ?? []).length}
      <ul class="memberships">
        {#each p.memberships ?? [] as m (m.chat_id)}
          <li>
            <div>
              <strong>{typeLabel[m.type] ?? m.type}</strong>
              <small class="muted">{m.message_count.toLocaleString()} messages · id <code>{m.chat_id}</code></small>
            </div>
            <span class="links">
              <a href={hashHref("/conversation", { id: m.chat_id })}>Open conversation</a>
              <a href={hashHref("/people", { in: m.chat_id })}>People in it</a>
            </span>
          </li>
        {/each}
      </ul>
    {:else}
      <p class="muted">No direct or secret conversation with this person is recorded.</p>
    {/if}
    <p class="muted note">
      Group membership is not recorded in this archive. Messages in groups do not carry a sender, so the groups this
      person belongs to cannot be listed.
    </p>
    <p class="muted note">Profile fields come from the peer table at capture time, not the live account.</p>
  </article>
{/if}

<style>
  .crumb {
    display: flex;
    gap: 6px;
    margin-bottom: 12px;
    color: var(--sub);
  }
  .profile header {
    display: flex;
    gap: 14px;
    align-items: center;
    flex-wrap: wrap;
  }
  .profile header > div {
    flex: 1;
    min-width: 0;
  }
  h2 {
    margin: 0;
  }
  header p {
    margin: 2px 0 0;
  }
  .avatar {
    width: 56px;
    height: 56px;
    border-radius: 50%;
    display: grid;
    place-items: center;
    background: var(--wash);
    color: var(--accent);
    font-size: 22px;
    font-weight: 700;
  }
  .primary {
    background: var(--accent);
    color: var(--paper);
    border-radius: 8px;
    padding: 10px 14px;
    text-decoration: none;
    font-weight: 600;
  }
  dl {
    display: flex;
    flex-wrap: wrap;
    gap: 12px 28px;
    margin: 18px 0;
  }
  dt {
    font-size: 11px;
    color: var(--sub);
    text-transform: uppercase;
    letter-spacing: 0.04em;
  }
  dd {
    margin: 2px 0 0;
  }
  .memberships {
    list-style: none;
    padding: 0;
    margin: 0;
    border: 1px solid var(--line);
    border-radius: 8px;
  }
  .memberships li {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 12px;
    padding: 10px 12px;
    border-bottom: 1px solid var(--line);
    flex-wrap: wrap;
  }
  .memberships li:last-child {
    border-bottom: 0;
  }
  .memberships li > div {
    display: grid;
  }
  .links {
    display: flex;
    gap: 14px;
  }
  .note {
    font-size: 13px;
  }
</style>
