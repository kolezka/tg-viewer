import { router, type Route, type RouteId } from "./router.svelte";

// Last query string per toolbar view, so a sidebar link brings back the query
// and filters you left. The URL stays the source of truth; this only records
// it. sessionStorage: kept for the tab's lifetime (and reloads), not across tabs.
const STORAGE_KEY = "tg-viewer:view-state";
const VIEWS: RouteId[] = ["search", "people", "media"];

function read(): Record<string, string> {
  try {
    const raw = JSON.parse(sessionStorage.getItem(STORAGE_KEY) ?? "{}") as Record<string, unknown>;
    return Object.fromEntries(Object.entries(raw).filter((e): e is [string, string] => typeof e[1] === "string"));
  } catch {
    return {};
  }
}

// A profile lives on the People route but is not the People list state.
function listQuery(id: RouteId, query: string): string | null {
  if (id === "people" && new URLSearchParams(query).has("id")) return null;
  return query;
}

class ViewState {
  saved = $state<Record<string, string>>(read());

  remember(id: RouteId, query: string) {
    if (!VIEWS.includes(id)) return;
    const q = listQuery(id, query);
    if (q === null || this.saved[id] === q) return;
    this.saved = { ...this.saved, [id]: q };
    try {
      sessionStorage.setItem(STORAGE_KEY, JSON.stringify(this.saved));
    } catch {
      // Storage full or disabled: the in-memory copy still serves this page load.
    }
  }

  href(route: Route): string {
    const q = VIEWS.includes(route.id) ? this.saved[route.id] : "";
    return `#${route.path}${q ? `?${q}` : ""}`;
  }

  // Call once from a component that lives for the whole app.
  track() {
    $effect(() => this.remember(router.current.id, router.query));
  }
}

export const viewState = new ViewState();
