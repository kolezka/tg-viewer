<script lang="ts">
  import { captureStateLabel, clockTime, pipeline } from "../lib/pipeline.svelte";

  let capture = $derived(pipeline.capture);
  let detail = $derived(
    !capture
      ? "Waiting for the first status answer."
      : capture.state === "managed_by_launchd"
        ? "The launchd watcher agent is already running, so the server does not start a second one."
        : capture.state === "running_elsewhere"
          ? "Another watcher already holds the vault lock, so the server does not start a second one."
          : capture.state === "running"
          ? `Watching local file changes since ${clockTime(capture.started_at)}.`
          : capture.state === "starting"
            ? "Starting the file watcher."
            : "The file watcher is not running.",
  );
</script>

<div class="capture" data-testid="capture-status" data-state={capture?.state ?? "unknown"}>
  <div class="head">
    <strong>Local change capture</strong>
    <span class="badge" class:danger={capture?.state === "failed"} class:live={capture?.state === "running"}>
      {capture ? captureStateLabel[capture.state] : "Unknown"}
    </span>
  </div>
  <p class="muted" role="status">{detail}</p>
  {#if capture?.state === "failed" && capture.failure_reason}
    <p class="reason" data-testid="capture-reason">{capture.failure_reason}</p>
  {/if}
  {#if capture?.last_event_at}
    <small class="muted">Last captured event {clockTime(capture.last_event_at)}</small>
  {/if}
</div>

<style>
  .capture {
    display: grid;
    gap: 4px;
  }
  .head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
  }
  .capture p {
    margin: 0;
  }
  .badge.live {
    border-color: var(--accent);
    color: var(--accent);
  }
  .badge.danger {
    background: var(--danger);
    color: var(--paper);
  }
  .reason {
    color: var(--danger);
    font-size: 13px;
  }
</style>
