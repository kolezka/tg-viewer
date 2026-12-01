<script lang="ts">
  import Icon from "./Icon.svelte";

  let {
    value = $bindable(""),
    placeholder,
    label,
    oninput,
  }: { value?: string; placeholder: string; label: string; oninput?: () => void } = $props();
</script>

<form class="searchbar" role="search" onsubmit={(e) => e.preventDefault()}>
  <Icon name="search" />
  <input type="search" {placeholder} aria-label={label} bind:value {oninput} />
</form>

<style>
  .searchbar {
    display: flex;
    align-items: center;
    gap: 8px;
    background: var(--paper);
    border: 1px solid var(--line);
    border-radius: 8px;
    padding: 0 0 0 12px;
    color: var(--sub);
  }
  .searchbar:focus-within {
    border-color: var(--accent);
  }
  input {
    flex: 1;
    min-width: 0;
    border: 0;
    background: transparent;
    font-size: 15px;
    padding: 12px 14px 12px 0;
    color: var(--ink);
  }
  input:focus {
    outline: none;
  }
</style>
