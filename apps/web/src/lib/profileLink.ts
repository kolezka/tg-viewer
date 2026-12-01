import { router, routes } from "./router.svelte";
import { hashHref } from "./hashQuery.svelte";

// The page a profile was opened from travels in `origin` so its breadcrumb can
// lead back there. Only in-app hash links are accepted.
export function currentHref(): string {
  return `#${router.current.path}${router.query ? `?${router.query}` : ""}`;
}

export function profileHref(id: string | number, origin: string = currentHref()): string {
  return hashHref("/people", { id: String(id), origin });
}

const crumbLabels: Record<string, string> = { search: "Search results", conversation: "Conversation" };

export function originCrumb(origin: string): { href: string; label: string } | null {
  if (!/^#\/[^\s]*$/.test(origin)) return null;
  const path = origin.slice(1).split("?")[0];
  const route = routes.find((r) => r.path === path);
  if (!route) return null;
  return { href: origin, label: crumbLabels[route.id] ?? route.title };
}
