<script lang="ts">
  import Icon from "./Icon.svelte";
  import { prefs } from "../lib/prefs.svelte";
  import { router } from "../lib/router.svelte";

  let themeLabel = $derived(prefs.dark ? "Switch to light theme" : "Switch to dark theme");
</script>

<header>
  <nav class="crumbs" aria-label="Breadcrumb">
    <a href="#/">Workspace</a>
    <span aria-hidden="true">/</span>
    <span aria-current="page">{router.current.title}</span>
  </nav>
  <div class="actions">
    <!-- Placeholder until the backend exposes pipeline state. -->
    <button type="button" class="pipeline" disabled title="Pipeline status is not wired to the API yet">
      <Icon name="pipeline" />
      Pipeline: Idle
    </button>
    <button type="button" class="theme" aria-label={themeLabel} title={themeLabel} onclick={() => prefs.toggleTheme()}>
      <Icon name={prefs.dark ? "sun" : "moon"} />
    </button>
  </div>
</header>

<style>
  header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 12px;
    border-bottom: 1px solid var(--line);
    padding: 10px 3vw;
    background: var(--paper);
    font-size: 12px;
    font-weight: 550;
  }
  .crumbs {
    display: flex;
    gap: 8px;
    align-items: center;
    min-width: 0;
  }
  .crumbs a {
    color: var(--sub);
    text-decoration: none;
  }
  .crumbs a:hover {
    color: var(--accent);
  }
  .actions {
    display: flex;
    gap: 8px;
    align-items: center;
  }
  .pipeline {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    font-size: 12px;
  }
  .pipeline:disabled {
    cursor: default;
    opacity: 1;
    color: var(--sub);
  }
  .theme {
    display: inline-grid;
    place-items: center;
    padding: 6px;
  }
</style>
