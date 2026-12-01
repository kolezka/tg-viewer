<script lang="ts">
  import { prefs, type Theme } from "../lib/prefs.svelte";
  import { api, type Schemas } from "../api/client";
  import { pipeline } from "../lib/pipeline.svelte";

  type Collection = Schemas["CollectionSettings"];
  type Key = keyof Collection;

  const switches: { key: Key; label: string; help: string }[] = [
    { key: "local_change_capture", label: "Local change capture", help: "Watch local file changes on this Mac." },
    {
      key: "telegram_account_sync",
      label: "Telegram account sync",
      help: "Separate opt-in for your own authorized account.",
    },
  ];

  let collection = $state<Collection | null>(null);
  let loadError = $state<string | undefined>(undefined);
  let saving = $state<Key | null>(null);
  let saveMessage = $state<{ ok: boolean; text: string } | null>(null);
  let runMessage = $state<{ ok: boolean; text: string } | null>(null);
  let starting = $state(false);

  api.collectionSettings().then(
    (c) => (collection = c),
    (err) => (loadError = err instanceof Error ? err.message : String(err)),
  );

  async function toggle(key: Key, value: boolean) {
    if (!collection) return;
    const previous = collection;
    // Send the whole object so each switch only ever changes its own field.
    const next = { ...collection, [key]: value };
    collection = next;
    saving = key;
    saveMessage = null;
    try {
      collection = await api.saveCollectionSettings(next);
      const label = switches.find((s) => s.key === key)?.label ?? key;
      saveMessage = { ok: true, text: `${label} saved as ${value ? "on" : "off"}. Saving starts nothing.` };
    } catch (err) {
      collection = previous;
      saveMessage = { ok: false, text: `Could not save: ${err instanceof Error ? err.message : String(err)}` };
    } finally {
      saving = null;
    }
  }

  async function runPipeline() {
    starting = true;
    runMessage = null;
    const result = await pipeline.startRun();
    runMessage = { ok: result.ok, text: result.message };
    starting = false;
  }

  const themes: { value: Theme; label: string }[] = [
    { value: "system", label: "Match system" },
    { value: "light", label: "Light" },
    { value: "dark", label: "Dark" },
  ];
</script>

<div class="stack">
  <section class="card">
    <h2>Appearance</h2>
    <p class="muted">Saved in this browser. Changing appearance does not modify archive records.</p>
    <p>
      <label>
        Theme
        <select bind:value={prefs.theme} aria-label="Theme">
          {#each themes as t (t.value)}
            <option value={t.value}>{t.label}</option>
          {/each}
        </select>
      </label>
    </p>
    <p>
      <label><input type="checkbox" bind:checked={prefs.compactSidebar} /> Compact sidebar</label>
    </p>
  </section>
  <section class="card" aria-labelledby="collection-heading">
    <h2 id="collection-heading">Collection and processing</h2>
    <p class="muted">
      Both modes are off by default and independent. Saving a switch only stores the preference on this server: it does
      not start the daemon, the file watcher or a Telegram connection.
    </p>
    {#if loadError}
      <p class="error" role="alert">Could not load /api/settings/collection: {loadError}</p>
    {:else if !collection}
      <p class="status" role="status">Loading collection settings…</p>
    {:else}
      {#each switches as sw (sw.key)}
        <div class="switchrow">
          <span>
            <strong id="{sw.key}-label">{sw.label}</strong>
            <small class="muted">{sw.help}</small>
          </span>
          <label class="switch">
            <input
              type="checkbox"
              role="switch"
              aria-labelledby="{sw.key}-label"
              data-testid={sw.key}
              checked={collection[sw.key]}
              disabled={saving !== null}
              onchange={(e) => toggle(sw.key, e.currentTarget.checked)}
            />
            <span class="state">{collection[sw.key] ? "On" : "Off"}</span>
          </label>
        </div>
      {/each}
      {#if saveMessage}
        <p class={saveMessage.ok ? "status" : "error"} role={saveMessage.ok ? "status" : "alert"}>{saveMessage.text}</p>
      {/if}
    {/if}
    <div class="run">
      <button
        type="button"
        class="primary"
        data-testid="run-pipeline"
        disabled={pipeline.running || starting}
        onclick={runPipeline}
      >
        Run full pipeline again
      </button>
      <small class="muted">
        {#if pipeline.running}
          Disabled while a run is in progress ({pipeline.label}).
        {:else}
          Runs Backup, Decrypt, Parse and Load archive. Progress shows on the <a href="#/">Dashboard</a>.
        {/if}
      </small>
    </div>
    {#if runMessage}
      <p class={runMessage.ok ? "status" : "error"} role={runMessage.ok ? "status" : "alert"} data-testid="run-message">
        {runMessage.text}
      </p>
    {/if}
  </section>
</div>

<style>
  .switchrow {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 12px;
    padding: 10px 0;
    border-bottom: 1px solid var(--line);
  }
  .switchrow span {
    display: grid;
    gap: 2px;
  }
  .switch {
    display: inline-flex;
    align-items: center;
    gap: 8px;
  }
  .switch .state {
    min-width: 2em;
    font-weight: 650;
  }
  .run {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 12px;
    margin-top: 14px;
  }
  .primary {
    border-color: var(--accent);
    color: var(--accent);
    font-weight: 650;
  }
  select {
    margin-left: 8px;
    padding: 6px 8px;
  }
</style>
