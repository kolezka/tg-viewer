<script lang="ts">
  import Icon from "./Icon.svelte";
  import { prefs } from "../lib/prefs.svelte";
  import { router, routes, type Route } from "../lib/router.svelte";
  import { viewState } from "../lib/viewState.svelte";

  const sections = Object.entries(
    routes.reduce<Record<string, Route[]>>((acc, r) => {
      if (!r.parent) (acc[r.section] ??= []).push(r);
      return acc;
    }, {}),
  );

  // Search, People and Media links return to the query and filters last used there.
  viewState.track();

  const active = (r: Route) => router.current.id === r.id || router.current.parent === r.id;

  let toggleLabel = $derived(prefs.compactSidebar ? "Expand sidebar" : "Collapse sidebar");
</script>

<nav id="sideNav" aria-label="Main navigation">
  <div class="navhead">
    <b>tg-viewer</b>
    <button
      type="button"
      class="railToggle"
      aria-controls="sideNav"
      aria-expanded={!prefs.compactSidebar}
      aria-label={toggleLabel}
      title={toggleLabel}
      onclick={() => prefs.toggleSidebar()}
    >
      <Icon name="rail" flip={prefs.compactSidebar} />
    </button>
  </div>
  {#each sections as [section, items] (section)}
    <small>{section.toUpperCase()}</small>
    {#each items as route (route.id)}
      <a
        href={viewState.href(route)}
        class:on={active(route)}
        aria-current={active(route) ? "page" : undefined}
        title={route.title}
        aria-label={route.title}
      >
        <Icon name={route.icon} />
        <span class="navlabel">{route.title}</span>
      </a>
    {/each}
  {/each}
</nav>

<style>
  nav {
    background: var(--nav-bg);
    color: var(--nav-ink);
    padding: 21px 12px;
    position: sticky;
    top: 0;
    height: 100vh;
    overflow-y: auto;
  }
  .navhead {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 16px;
  }
  .navhead b {
    display: block;
    font-size: 21px;
    font-weight: 720;
    margin: 0 6px;
  }
  .railToggle {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 36px;
    min-height: 36px;
    padding: 6px;
    background: none;
    border: 0;
    color: inherit;
  }
  small {
    display: block;
    font-size: 11px;
    color: var(--nav-sub);
    margin: 20px 10px 5px;
  }
  a {
    display: flex;
    align-items: center;
    gap: 10px;
    width: 100%;
    padding: 8px 10px;
    border-radius: 5px;
    color: inherit;
    text-decoration: none;
  }
  a:hover {
    background: var(--nav-hover);
  }
  a.on {
    background: var(--nav-on);
    color: white;
    box-shadow: inset 3px 0 var(--nav-on-edge);
  }
  :global(.rail) .navlabel,
  :global(.rail) small,
  :global(.rail) .navhead b {
    display: none;
  }
  :global(.rail) .navhead {
    justify-content: center;
  }
  :global(.rail) a {
    justify-content: center;
    min-height: 38px;
  }
  @media (min-width: 801px) {
    :global(.rail) nav {
      padding-inline: 7px;
    }
  }
  @media (max-width: 800px) {
    nav {
      display: flex;
      gap: 5px;
      overflow: auto;
      padding: 7px;
      height: auto;
      position: static;
    }
    .navhead {
      margin: 0;
    }
    .navhead b,
    small {
      display: none;
    }
    a {
      width: auto;
      white-space: nowrap;
    }
  }
</style>
