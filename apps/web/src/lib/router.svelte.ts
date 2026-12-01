import type { IconName } from "./icons";

export type RouteId =
  | "dashboard"
  | "search"
  | "people"
  | "media"
  | "traces"
  | "databases"
  | "logs"
  | "tools"
  | "settings";

export interface Route {
  id: RouteId;
  path: string;
  title: string;
  icon: IconName;
  section: "Workspace" | "Evidence" | "Roadmap";
}

export const routes: Route[] = [
  { id: "dashboard", path: "/", title: "Dashboard", icon: "stats", section: "Workspace" },
  { id: "search", path: "/search", title: "Search", icon: "search", section: "Workspace" },
  { id: "people", path: "/people", title: "People", icon: "person", section: "Workspace" },
  { id: "media", path: "/media", title: "Media", icon: "media", section: "Workspace" },
  { id: "traces", path: "/traces", title: "File traces", icon: "trace", section: "Evidence" },
  { id: "logs", path: "/logs", title: "Log events", icon: "logs", section: "Evidence" },
  { id: "databases", path: "/databases", title: "Databases", icon: "db", section: "Evidence" },
  { id: "tools", path: "/tools", title: "Archive tools", icon: "tools", section: "Roadmap" },
  { id: "settings", path: "/settings", title: "Settings", icon: "settings", section: "Roadmap" },
];

export function href(route: Route): string {
  return `#${route.path}`;
}

function resolve(hash: string): Route {
  const path = hash.replace(/^#/, "").split("?")[0] || "/";
  return routes.find((r) => r.path === path) ?? routes[0];
}

class Router {
  current = $state<Route>(resolve(location.hash));

  constructor() {
    window.addEventListener("hashchange", () => {
      this.current = resolve(location.hash);
      window.scrollTo(0, 0);
    });
  }
}

export const router = new Router();
