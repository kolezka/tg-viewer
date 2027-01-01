// Minimal async resource: re-runs `load` whenever reactive inputs it reads change.
export class Resource<T> {
  data = $state<T | undefined>(undefined);
  error = $state<string | undefined>(undefined);
  loading = $state(true);
  #seq = 0;

  constructor(load: () => Promise<T>) {
    $effect(() => {
      const seq = ++this.#seq;
      const pending = load();
      this.loading = true;
      pending.then(
        (value) => {
          if (seq !== this.#seq) return;
          this.data = value;
          this.error = undefined;
          this.loading = false;
        },
        (err: unknown) => {
          if (seq !== this.#seq) return;
          this.error = err instanceof Error ? err.message : String(err);
          this.loading = false;
        },
      );
    });
  }
}
