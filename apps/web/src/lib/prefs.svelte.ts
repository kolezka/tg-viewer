// Persisted UI preferences. index.html reads the same key before first paint.
const STORAGE_KEY = "tg-viewer:prefs";

export type Theme = "light" | "dark" | "system";

interface StoredPrefs {
  theme: Theme;
  compactSidebar: boolean;
}

function readStored(): StoredPrefs {
  const fallback: StoredPrefs = { theme: "system", compactSidebar: false };
  try {
    const raw = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? "{}") as Partial<StoredPrefs>;
    return {
      theme: raw.theme === "light" || raw.theme === "dark" ? raw.theme : "system",
      compactSidebar: raw.compactSidebar === true,
    };
  } catch {
    return fallback;
  }
}

const systemDark = window.matchMedia("(prefers-color-scheme: dark)");

class Prefs {
  theme = $state<Theme>("system");
  compactSidebar = $state(false);
  #systemIsDark = $state(systemDark.matches);

  constructor() {
    const stored = readStored();
    this.theme = stored.theme;
    this.compactSidebar = stored.compactSidebar;
    systemDark.addEventListener("change", (e) => (this.#systemIsDark = e.matches));
  }

  get dark(): boolean {
    return this.theme === "dark" || (this.theme === "system" && this.#systemIsDark);
  }

  toggleTheme(): void {
    this.theme = this.dark ? "light" : "dark";
  }

  toggleSidebar(): void {
    this.compactSidebar = !this.compactSidebar;
  }

  persist(): void {
    const value: StoredPrefs = { theme: this.theme, compactSidebar: this.compactSidebar };
    localStorage.setItem(STORAGE_KEY, JSON.stringify(value));
  }
}

export const prefs = new Prefs();
