<script lang="ts">
  let {
    page,
    totalPages,
    onchange,
  }: { page: number; totalPages: number; onchange: (page: number) => void } = $props();

  let jump = $state("");
  $effect(() => {
    jump = String(page);
  });

  let pages = $derived.by(() => {
    const count = Math.min(7, totalPages);
    const start = Math.max(1, Math.min(page - 3, totalPages - count + 1));
    return Array.from({ length: count }, (_, i) => start + i);
  });

  function submitJump(event: SubmitEvent) {
    event.preventDefault();
    const n = Number.parseInt(jump, 10);
    if (!Number.isFinite(n)) return;
    const clamped = Math.max(1, Math.min(totalPages, n));
    jump = String(clamped);
    if (clamped !== page) onchange(clamped);
  }
</script>

{#if totalPages > 1}
  <nav class="pager" aria-label="Pagination">
    <button type="button" disabled={page <= 1} onclick={() => onchange(1)} aria-label="First page">«</button>
    <button type="button" disabled={page <= 1} onclick={() => onchange(page - 1)}>Prev</button>
    {#each pages as p (p)}
      <button type="button" class:on={p === page} aria-current={p === page ? "page" : undefined} onclick={() => onchange(p)}>
        {p}
      </button>
    {/each}
    <button type="button" disabled={page >= totalPages} onclick={() => onchange(page + 1)}>Next</button>
    <button type="button" disabled={page >= totalPages} onclick={() => onchange(totalPages)} aria-label="Last page">»</button>
    <span class="muted">of {totalPages.toLocaleString()}</span>
    <form onsubmit={submitJump}>
      <input type="number" min="1" max={totalPages} bind:value={jump} aria-label="Jump to page" />
      <button type="submit">Go</button>
    </form>
  </nav>
{/if}

<style>
  .pager {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: center;
    gap: 4px;
    margin-top: 16px;
  }
  .on {
    background: var(--accent);
    border-color: var(--accent);
    color: var(--paper);
  }
  form {
    display: flex;
    gap: 4px;
    margin-left: 8px;
  }
  input {
    width: 80px;
    padding: 6px 8px;
  }
</style>
