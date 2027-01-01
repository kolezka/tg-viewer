import { untrack } from "svelte";
import { router } from "./router.svelte";
import { parseFilters, serializeFilters, type Filters } from "./searchFilters";

// Query, filters and extra params of a People or Media toolbar, kept in the
// URL (so it is shareable) and read back from it on back/forward.
export class ToolbarState {
  filters = $state<Filters>(parseFilters(router.params));
  extra = $state<Record<string, string>>({});
  text = $state("");
  #typing: ReturnType<typeof setTimeout> | undefined;

  constructor(private readonly keys: string[] = []) {
    this.extra = this.#readExtra(router.params);
    this.text = this.filters.q;
    // Back/forward or a link changing the hash while the page stays mounted.
    $effect(() => {
      const q = router.query;
      if (q === untrack(() => this.query)) return;
      const p = new URLSearchParams(q);
      const filters = parseFilters(p);
      this.filters = filters;
      this.extra = this.#readExtra(p);
      this.text = filters.q;
    });
    $effect(() => () => clearTimeout(this.#typing));
  }

  #readExtra(p: URLSearchParams): Record<string, string> {
    return Object.fromEntries(this.keys.map((k) => [k, p.get(k) ?? ""]));
  }

  get query(): string {
    const p = new URLSearchParams(serializeFilters(this.filters));
    for (const k of this.keys) if (this.extra[k]) p.set(k, this.extra[k]);
    return p.toString();
  }

  commit(filters: Filters, extra: Record<string, string> = this.extra) {
    this.filters = filters;
    this.extra = extra;
    router.replaceQuery(this.query);
  }

  // Debounced from the search input.
  oninput = () => {
    clearTimeout(this.#typing);
    this.#typing = setTimeout(() => this.commit({ ...this.filters, q: this.text }, { ...this.extra, page: "" }), 250);
  };
}
