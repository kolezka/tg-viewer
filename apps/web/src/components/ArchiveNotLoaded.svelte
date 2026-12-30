<script lang="ts">
  import { pipeline } from "../lib/pipeline.svelte";
</script>

<section class="card notloaded" role="status" aria-live="polite" data-testid="archive-not-loaded">
  <h2>Archive not loaded yet, see pipeline status</h2>
  {#if pipeline.online?.state === "error"}
    <p class="error" role="alert">Online archive error: {pipeline.online.error}</p>
  {:else if pipeline.online?.state === "ok"}
    <p><a href="#/search?source=online">Search the online archive</a>. This page needs a local snapshot.</p>
  {/if}
  <p class="muted">
    The server started without a parsed archive, so this page has nothing to show.
    {#if pipeline.running}
      A pipeline run is in progress ({pipeline.label}). This page loads once Load archive finishes.
    {:else}
      Start a run with <a href="#/settings">Run full pipeline again</a> in Settings, or start the server with an
      existing <code>parsed_data</code> directory.
    {/if}
  </p>
  <p><a href="#/">See pipeline status on the Dashboard</a></p>
</section>

<style>
  .notloaded {
    border-left: 3px solid var(--accent);
  }
  .notloaded h2 {
    margin-top: 0;
  }
</style>
