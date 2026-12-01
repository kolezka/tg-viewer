<script lang="ts">
  import { prefs, type Theme } from "../lib/prefs.svelte";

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
  <section class="card">
    <h2>Collection and processing</h2>
    <p class="muted">
      Placeholder. Capture mode toggles and a pipeline rerun button come later and need backend endpoints that do not
      exist yet. Run <code>./tg-viewer daemon</code> or <code>./tg-viewer full</code> from a terminal for now.
    </p>
  </section>
</div>

<style>
  select {
    margin-left: 8px;
    padding: 6px 8px;
  }
</style>
