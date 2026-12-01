<script lang="ts">
  import { untrack } from "svelte";
  import MediaTile from "../components/MediaTile.svelte";
  import MediaViewer from "../components/MediaViewer.svelte";
  import ScopedSearchBar from "../components/ScopedSearchBar.svelte";
  import { api } from "../api/client";
  import { mediaKey, type MediaItem } from "../components/mediaKind";

  const PER_PAGE = 24;
  // Avatars and purged files are hidden from "All" by the API; they keep their own filters.
  const TYPES = [
    { key: "", label: "All" },
    { key: "photo", label: "Photos" },
    { key: "video", label: "Videos" },
    { key: "audio", label: "Audio" },
    { key: "document", label: "Documents" },
    { key: "sticker", label: "Stickers" },
    { key: "gif", label: "GIFs" },
    { key: "avatar", label: "Avatars" },
    { key: "deleted", label: "Purged" },
  ];

  let search = $state("");
  let debounced = $state("");
  let type = $state("");

  let items = $state<MediaItem[]>([]);
  let total = $state(0);
  let counts = $state<Record<string, number>>({});
  let nextPage = $state(1);
  let done = $state(false);
  let loading = $state(false);
  let error = $state<string | undefined>(undefined);
  let open = $state<number | undefined>(undefined);
  let sentinel = $state<HTMLElement>();

  let seen = new Set<string>();
  let generation = 0;

  $effect(() => {
    const value = search;
    const timer = setTimeout(() => (debounced = value), 250);
    return () => clearTimeout(timer);
  });

  // A filter change starts a new generation; responses from older ones are dropped.
  $effect(() => {
    void debounced;
    void type;
    untrack(reset);
  });

  function reset() {
    generation++;
    seen = new Set();
    items = [];
    total = 0;
    nextPage = 1;
    done = false;
    loading = false;
    error = undefined;
    open = undefined;
    void loadMore();
  }

  async function loadMore() {
    if (loading || done) return;
    const gen = generation;
    loading = true;
    try {
      const page = await api.media({ search: debounced, type, page: nextPage, per_page: PER_PAGE });
      if (gen !== generation) return;
      const fresh = page.media.filter((m) => {
        const key = mediaKey(m);
        if (seen.has(key)) return false;
        seen.add(key);
        return true;
      });
      items = [...items, ...fresh];
      total = page.total;
      counts = page.counts;
      nextPage = page.page + 1;
      done = page.page >= page.total_pages || page.media.length === 0;
      error = undefined;
    } catch (err) {
      if (gen === generation) error = err instanceof Error ? err.message : String(err);
    } finally {
      if (gen === generation) loading = false;
    }
  }

  $effect(() => {
    if (!sentinel) return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) void loadMore();
      },
      { rootMargin: "100px" },
    );
    observer.observe(sentinel);
    return () => observer.disconnect();
  });

  // The sentinel can stay visible after a page lands; keep filling until it leaves the viewport.
  $effect(() => {
    void items.length;
    if (loading || done || !sentinel) return;
    const rect = sentinel.getBoundingClientRect();
    if (rect.top < window.innerHeight + 100) untrack(() => void loadMore());
  });
</script>

<div class="stack">
  <ScopedSearchBar bind:value={search} label="Search media" placeholder="Search files by name, type or conversation…" />

  <div class="chips" role="group" aria-label="Media type">
    {#each TYPES as t (t.key)}
      <button type="button" class:on={type === t.key} aria-pressed={type === t.key} onclick={() => (type = t.key)}>
        {t.label}
        <span>{counts[t.key || "all"] ?? 0}</span>
      </button>
    {/each}
  </div>

  {#if error}
    <p class="error" role="alert">Could not load /api/media: {error} <button type="button" onclick={loadMore}>Retry</button></p>
  {/if}

  <div class="mediaGrid">
    {#each items as item, i (mediaKey(item))}
      <MediaTile {item} onopen={() => (open = i)} />
    {/each}
  </div>

  <p class="tail" role="status" bind:this={sentinel}>
    {#if loading}
      Loading files… {items.length} of {total.toLocaleString()}
    {:else if items.length === 0 && done}
      No matching files.
    {:else if done}
      End of gallery · {items.length.toLocaleString()} files
    {:else}
      {items.length} of {total.toLocaleString()} files
    {/if}
  </p>
</div>

{#if open !== undefined && items[open]}
  <MediaViewer
    item={items[open]}
    onclose={() => (open = undefined)}
    onprev={open > 0 ? () => (open = open! - 1) : undefined}
    onnext={open < items.length - 1 ? () => (open = open! + 1) : undefined}
  />
{/if}

<style>
  .chips {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
  }
  .chips button {
    border: 1px solid var(--line);
    background: var(--paper);
    color: inherit;
    border-radius: 999px;
    padding: 5px 12px;
    font: inherit;
    font-size: 13px;
    cursor: pointer;
  }
  .chips button span {
    color: var(--sub);
    margin-left: 4px;
  }
  .chips button.on {
    background: var(--wash);
    border-color: var(--accent);
    color: var(--accent);
  }
  .mediaGrid {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(min(100%, 190px), 1fr));
    gap: 12px;
  }
  .tail {
    color: var(--sub);
    font-size: 13px;
    text-align: center;
    padding: 12px 0;
  }
</style>
