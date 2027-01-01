// Reactive view of the `?key=value` part of the location hash (e.g. `#/people?id=101`).
function parse(): URLSearchParams {
  const hash = location.hash;
  const i = hash.indexOf("?");
  return new URLSearchParams(i === -1 ? "" : hash.slice(i + 1));
}

class HashQuery {
  params = $state<URLSearchParams>(parse());

  constructor() {
    window.addEventListener("hashchange", () => (this.params = parse()));
  }

  get(key: string): string {
    return this.params.get(key) ?? "";
  }
}

export const hashQuery = new HashQuery();

/** Build `#<path>?<params>` while dropping empty values. */
export function hashHref(path: string, params: Record<string, string | number | undefined> = {}): string {
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === "") continue;
    u.set(k, String(v));
  }
  const q = u.toString();
  return `#${path}${q ? `?${q}` : ""}`;
}
