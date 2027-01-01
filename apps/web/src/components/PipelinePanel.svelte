<script lang="ts">
  import { clockTime, pipeline, stageDuration } from "../lib/pipeline.svelte";
  import PipelineControls from "./PipelineControls.svelte";
  import CaptureStatus from "./CaptureStatus.svelte";

  // Shown before any run exists, so the four stages are visible as Waiting.
  const placeholder = ["Backup", "Decrypt", "Parse", "Load archive"];

  const stateLabel: Record<string, string> = {
    waiting: "Waiting",
    running: "Running",
    done: "Done",
    failed: "Failed",
    cancelled: "Stopped",
    skipped: "Skipped",
  };

  let run = $derived(pipeline.run);
  let summary = $derived(!run
    ? "Start a local snapshot when you’re ready."
    : run.state === "running" ? `Started ${clockTime(run.started_at)}. You can keep browsing.`
    : run.state === "cancelled" ? `Stopped ${clockTime(run.finished_at)}. No new archive loaded.`
    : run.state === "failed" ? `Failed ${clockTime(run.finished_at)}. No new archive loaded.`
    : `Archive loaded ${clockTime(run.finished_at)}.`);
</script>

<section class="card" id="pipeline-panel" aria-labelledby="pipeline-heading">
  <div class="head">
    <h2 id="pipeline-heading">Pipeline status</h2>
    <span class="badge" class:danger={run?.state === "failed"}>{pipeline.label}</span>
  </div>
  <p class="muted" role="status">
    {summary}
    {#if run?.account_count}{run.account_count} {run.account_count === 1 ? "account" : "accounts"}.{/if}
  </p>
  <PipelineControls />
  {#if pipeline.error}
    <p class="error" role="alert">Could not read /api/pipeline/status: {pipeline.error}</p>
  {/if}
  <ol class="stages">
    {#if run}
      {#each run.stages as stage (stage.name)}
        <li class="stage {stage.state}" data-stage={stage.name} data-state={stage.state}>
          <span class="dot" aria-hidden="true"></span>
          <strong>{stage.label}</strong>
          <span class="state">{stateLabel[stage.state] ?? stage.state}</span>
          {#if stage.started_at}
            <small class="muted">
              started {clockTime(stage.started_at)} · {stageDuration(stage, pipeline.now)}
            </small>
          {/if}
          {#if stage.state === "failed" && stage.failure_reason}
            <p class="reason">{stage.failure_reason}</p>
          {/if}
        </li>
      {/each}
    {:else}
      {#each placeholder as label (label)}
        <li class="stage waiting" data-state="waiting">
          <span class="dot" aria-hidden="true"></span>
          <strong>{label}</strong>
          <span class="state">Waiting</span>
        </li>
      {/each}
    {/if}
  </ol>
  <div class="capture-block">
    <CaptureStatus />
  </div>
</section>

<style>
  #pipeline-panel {
    min-width: 0;
    overflow-wrap: anywhere;
  }
  .head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
  }
  .head h2 {
    margin: 0;
  }
  .capture-block {
    margin-top: 12px;
    padding-top: 12px;
    border-top: 1px solid var(--line);
  }
  .badge.danger {
    background: var(--danger);
    color: var(--paper);
  }
  .stages {
    list-style: none;
    margin: 8px 0;
    padding: 0;
    display: grid;
    gap: 2px;
  }
  .stage {
    display: grid;
    grid-template-columns: 14px minmax(90px, auto) auto 1fr;
    align-items: center;
    column-gap: 10px;
    padding: 8px 0;
    border-bottom: 1px solid var(--line);
  }
  .stage:last-child {
    border-bottom: 0;
  }
  .stage small {
    justify-self: end;
  }
  .dot {
    width: 10px;
    height: 10px;
    border-radius: 50%;
    border: 2px solid var(--line);
  }
  .running .dot {
    border-color: var(--accent);
    background: var(--wash);
    animation: pulse 1.2s ease-in-out infinite;
  }
  .done .dot {
    background: var(--accent);
    border-color: var(--accent);
  }
  .failed .dot {
    background: var(--danger);
    border-color: var(--danger);
  }
  .skipped .dot {
    border-style: dashed;
  }
  .state {
    font-size: 12px;
    font-weight: 650;
    color: var(--sub);
  }
  .running .state {
    color: var(--accent);
  }
  .failed .state {
    color: var(--danger);
  }
  .reason {
    grid-column: 2 / -1;
    margin: 4px 0 0;
    color: var(--danger);
    font-size: 13px;
  }
  @keyframes pulse {
    50% {
      opacity: 0.4;
    }
  }
  @media (prefers-reduced-motion: reduce) {
    .running .dot {
      animation: none;
    }
  }
  @media (max-width: 600px) {
    .stage {
      grid-template-columns: 14px 1fr auto;
    }
    .stage small {
      grid-column: 2 / -1;
      justify-self: start;
    }
  }
</style>
