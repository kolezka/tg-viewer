<script lang="ts">
  import { pipeline } from "../lib/pipeline.svelte";
</script>

<section class="card notloaded" role="status" aria-live="polite" data-testid="archive-not-loaded">
  <h2>Waiting for a local archive</h2>
  {#if pipeline.online?.state === "error"}
    <p class="error" role="alert">Online archive error: {pipeline.online.error}</p>
  {:else if pipeline.online?.state === "ok"}
    <p><a href="#/search?source=online">Search the online archive</a>. This page needs a local snapshot.</p>
  {/if}
  <p class="muted">
    {#if pipeline.running}
      A pipeline run is in progress ({pipeline.label}). This page loads once Load archive finishes.
    {:else}
      <a href="#/">Choose accounts on the Dashboard</a> to start a run, or open the viewer with an
      existing <code>parsed_data</code> directory.
    {/if}
  </p>
  {#if pipeline.running}<p><a href="#/">See pipeline status on the Dashboard</a></p>{/if}
</section>

<style>
  .notloaded {
    border-left: 3px solid var(--accent);
  }
  .notloaded h2 {
    margin-top: 0;
  }
</style>
