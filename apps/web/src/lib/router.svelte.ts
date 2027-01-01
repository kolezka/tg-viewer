import type { IconName } from "./icons";

export type RouteId =
  | "dashboard"
  | "search"
  | "inbox"
  | "people"
  | "media"
  | "traces"
  | "databases"
  | "logs"
  | "tools"
  | "settings"
  | "conversation";

export interface Route {
  id: RouteId;
  path: string;
  title: string;
  icon: IconName;
  section: "Workspace" | "Evidence" | "Manage";
  // Reached only from another page; kept out of the sidebar, which marks `parent` instead.
  parent?: RouteId;
}

export const routes: Route[] = [
  { id: "dashboard", path: "/", title: "Dashboard", icon: "stats", section: "Workspace" },
  { id: "inbox", path: "/inbox", title: "Inbox", icon: "chat", section: "Workspace" },
  { id: "search", path: "/search", title: "Search", icon: "search", section: "Workspace" },
  { id: "people", path: "/people", title: "People", icon: "person", section: "Workspace" },
  { id: "media", path: "/media", title: "Media", icon: "media", section: "Workspace" },
  { id: "traces", path: "/traces", title: "File traces", icon: "trace", section: "Evidence" },
  { id: "logs", path: "/logs", title: "Log events", icon: "logs", section: "Evidence" },
  { id: "databases", path: "/databases", title: "Databases", icon: "db", section: "Evidence" },
  { id: "tools", path: "/tools", title: "Archive tools", icon: "tools", section: "Manage" },
  { id: "settings", path: "/settings", title: "Settings", icon: "settings", section: "Manage" },
  { id: "conversation", path: "/conversation", title: "Conversation", icon: "chat", section: "Workspace", parent: "search" },
];

export function href(route: Route): string {
  return `#${route.path}`;
}

function resolve(hash: string): Route {
  const path = hash.replace(/^#/, "").split("?")[0] || "/";
  return routes.find((r) => r.path === path) ?? routes[0];
}

function query(hash: string): string {
  const i = hash.indexOf("?");
  return i < 0 ? "" : hash.slice(i + 1);
}

class Router {
  current = $state<Route>(resolve(location.hash));
  // Raw query string after `?` in the hash; parse with URLSearchParams.
  query = $state(query(location.hash));

  constructor() {
    window.addEventListener("hashchange", () => {
      this.current = resolve(location.hash);
      this.query = query(location.hash);
      window.scrollTo(0, 0);
    });
  }

  // Update the query without a history entry or scroll reset (e.g. while typing).
  replaceQuery(next: string) {
    const path = this.current.path;
    history.replaceState(history.state, "", `#${path}${next ? `?${next}` : ""}`);
    this.query = next;
  }

  get params(): URLSearchParams {
    return new URLSearchParams(this.query);
  }
}

export const router = new Router();
