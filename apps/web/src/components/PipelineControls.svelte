<script lang="ts">
  import { api, ApiError, crossOrigin, type Schemas } from "../api/client";
  import { pipeline } from "../lib/pipeline.svelte";

  let accounts = $state<Schemas["PipelineAccount"][] | null>(null);
  let selected = $state<string[]>([]);
  let loading = $state(false);
  let error = $state<string | null>(null);

  async function discover() {
    loading = true;
    selected = [];
    accounts = null;
    error = null;
    try {
      accounts = await api.pipelineAccounts();
    } catch (err) {
      error = err instanceof ApiError && err.status === 403
        ? "Open the viewer on this Mac to choose local accounts."
        : "Could not read the local accounts. Check access to Telegram’s data folder and retry.";
    } finally {
      loading = false;
    }
  }

  async function start() {
    if (!selected.length || pipeline.running) return;
    error = await pipeline.control({ accounts: [...selected] });
    if (!error) {
      selected = [];
      accounts = null;
    }
  }

  async function stop() {
    const run = pipeline.run;
    if (run?.state === "running") error = await pipeline.control({ cancel: run.id });
  }
</script>

{#if crossOrigin}
  <p class="muted">Pipeline controls are read-only here. Open the viewer served by the API on this Mac to start or stop a run.</p>
{:else if pipeline.running}
  <div class="actions">
    <button type="button" disabled={pipeline.busy || pipeline.run?.cancel_requested} onclick={stop}>
      {pipeline.run?.cancel_requested ? "Stopping…" : "Stop run"}
    </button>
    <small class="muted">Stopping keeps the current view. Files already written stay on disk.</small>
  </div>
{:else if accounts?.length}
  <fieldset disabled={pipeline.busy}>
    <legend>Local accounts to back up and decrypt</legend>
    {#each accounts as account (account.id)}
      <label>
        <input type="checkbox" value={account.id} bind:group={selected} />
        <span><strong>{account.name || "Local account"}</strong> <code>account-{account.id}</code></span>
      </label>
    {/each}
    <div class="actions">
      <button class="primary" type="button" data-testid="run-pipeline" disabled={!selected.length} onclick={start}>
        {pipeline.busy ? "Starting…" : "Run in background"}
      </button>
      <span class="muted">{selected.length} of {accounts.length} selected</span>
      {#if accounts.length > 1}
        <button type="button" onclick={() => selected = selected.length === accounts?.length ? [] : (accounts ?? []).map(a => a.id)}>
          {selected.length === accounts.length ? "Clear selection" : "Select all"}
        </button>
      {/if}
      <button type="button" onclick={discover}>Refresh accounts</button>
    </div>
    <small class="muted">Quit Telegram first. Only selected account folders are copied. Shared metadata and logs may cover other accounts. A successful run replaces the local view.</small>
  </fieldset>
{:else}
  {#if accounts}
    <p role="status">No local account databases found. Check the Telegram installation and account filter on this Mac.</p>
  {/if}
  <button class="primary" type="button" onclick={discover} disabled={loading || pipeline.busy}>
    {loading ? "Looking for accounts…" : accounts || error ? "Refresh accounts" : "Choose accounts"}
  </button>
{/if}
{#if error}<p class="error" role="alert">{error}</p>{/if}

<style>
  fieldset {
    min-width: 0;
    margin: 0;
    padding: 0;
    border: 0;
  }
  legend { padding: 0; font-weight: 650; }
  label, .actions {
    display: flex;
    align-items: center;
    gap: 8px;
  }
  label {
    padding: 10px 0;
    border-bottom: 1px solid var(--line);
    cursor: pointer;
  }
  label:has(:checked) { background: var(--wash); }
  input { accent-color: var(--accent); }
  code { color: var(--sub); }
  .actions { flex-wrap: wrap; margin: 12px 0; }
  .primary { color: var(--paper); background: var(--accent); border-color: var(--accent); font-weight: 650; }
  @media (max-width: 600px) {
    code { display: block; }
    button { min-height: 44px; }
    .primary { flex-basis: 100%; }
  }
</style>
