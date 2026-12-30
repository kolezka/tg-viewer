<script lang="ts">
  import Icon from "./Icon.svelte";
  import { prefs } from "../lib/prefs.svelte";
  import { router } from "../lib/router.svelte";
  import { archiveCaption, pipeline } from "../lib/pipeline.svelte";

  function showPanel() {
    if (router.current.id !== "dashboard") location.hash = "#/";
    // The panel renders after the route switch; focus it once it exists.
    requestAnimationFrame(() => document.getElementById("pipeline-panel")?.scrollIntoView({ block: "start" }));
  }

  let caption = $derived(pipeline.archiveLoaded === false && pipeline.online?.state === "ok"
    ? "Online archive · no local snapshot" : archiveCaption(pipeline.archiveLoaded, pipeline.archive));
  let themeLabel = $derived(prefs.dark ? "Switch to light theme" : "Switch to dark theme");
</script>

<header>
  <nav class="crumbs" aria-label="Breadcrumb">
    <a href="#/">Workspace</a>
    <span aria-hidden="true">/</span>
    <span aria-current="page">{router.current.title}</span>
  </nav>
  {#if caption}
    <span class="cap" class:none={!pipeline.archive || !pipeline.archiveLoaded} data-testid="archive-caption">{caption}</span>
  {/if}
  <div class="actions">
    <button
      type="button"
      class="pipeline"
      class:running={pipeline.running}
      class:failed={pipeline.run?.state === "failed"}
      title="Show pipeline status on the Dashboard"
      aria-live="polite"
      data-testid="pipeline-button"
      onclick={showPanel}
    >
      <Icon name="pipeline" />
      Pipeline: {pipeline.label}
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
    flex-shrink: 0;
  }
  @media (max-width: 800px) {
    header {
      flex-wrap: wrap;
      gap: 6px 12px;
    }
    .cap {
      order: 1;
      flex-basis: 100%;
    }
    .crumbs {
      flex: 1;
      flex-wrap: wrap;
    }
    .actions {
      max-width: 60%;
    }
  }
  .crumbs a {
    color: var(--sub);
    text-decoration: none;
  }
  .crumbs a:hover {
    color: var(--accent);
  }
  .cap {
    margin-left: auto;
    color: var(--sub);
    font-weight: 500;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    min-width: 0;
  }
  .cap.none {
    font-style: italic;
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
  .pipeline.running {
    border-color: var(--accent);
    color: var(--accent);
  }
  .pipeline.failed {
    border-color: var(--danger);
    color: var(--danger);
  }
  .theme {
    display: inline-grid;
    place-items: center;
    padding: 6px;
  }
</style>
