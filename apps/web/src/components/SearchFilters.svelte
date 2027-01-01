<script lang="ts" module>
  import type { IconName } from "../lib/icons";

  // One selectable criterion in the chip field: a result type, a conversation or a person.
  export interface Criterion {
    kind: "type" | "chat" | "user";
    value: string;
    label: string;
    icon: IconName;
  }
</script>

<script lang="ts">
  import Icon from "./Icon.svelte";
  import { utcDate } from "../lib/format";
  import { rangeLabel, ranges, sources, type Filters, type RangeKey, type SourceKey } from "../lib/searchFilters";

  let {
    filters,
    options,
    latest,
    onapply,
    dates = true,
    sourceFacet = false,
    placeholder = "Find a type, conversation or person…",
    hint = "",
  }: {
    filters: Filters;
    options: Criterion[];
    latest: number | null;
    onapply: (next: Filters) => void;
    // People and Media reuse the popover with fewer criteria; People has no date scope.
    dates?: boolean;
    // Search only: narrow to the local export or the synced online archive.
    sourceFacet?: boolean;
    placeholder?: string;
    hint?: string;
  } = $props();

  const id = (c: Pick<Criterion, "kind" | "value">) => `${c.kind}:${c.value}`;

  // Draft state, copied from the applied filters each time the popover opens.
  let picked = $state<string[]>([]);
  let range = $state<RangeKey>("any");
  let source = $state<SourceKey | "">("");
  let start = $state("");
  let end = $state("");
  let issue = $state("");
  let text = $state("");
  let listOpen = $state(false);
  let active = $state(-1);
  let menuOpen = $state(false);
  let calOpen = $state(false);
  let pickingEnd = $state(false);
  let month = $state(0); // UTC ms of the first day of the shown month

  let box: HTMLDivElement;
  let input: HTMLInputElement;
  let trigger = $state<HTMLButtonElement>();

  const byId = $derived(new Map(options.map((o) => [id(o), o])));
  const chosen = $derived(picked.map((p) => byId.get(p)).filter((c): c is Criterion => !!c));
  const suggestions = $derived(
    options
      .filter((o) => !picked.includes(id(o)) && o.label.toLowerCase().includes(text.trim().toLowerCase()))
      .slice(0, 60),
  );

  function load() {
    picked = [
      ...filters.types.map((v) => `type:${v}`),
      ...filters.chats.map((v) => `chat:${v}`),
      ...filters.users.map((v) => `user:${v}`),
    ];
    range = filters.range;
    source = filters.source ?? "";
    start = filters.start;
    end = filters.end;
    issue = "";
    text = "";
    listOpen = menuOpen = calOpen = false;
  }

  function ontoggle(e: ToggleEvent) {
    if (e.newState === "open") load();
  }

  function add(c: Criterion) {
    picked = [...picked, id(c)];
    text = "";
    active = -1;
    input.focus();
  }

  function remove(key: string) {
    picked = picked.filter((p) => p !== key);
    input.focus();
  }

  function onkey(e: KeyboardEvent) {
    if (e.key === "Escape" && listOpen) {
      // Close the list, not the whole popover.
      e.preventDefault();
      e.stopPropagation();
      listOpen = false;
      active = -1;
      return;
    }
    if (e.key === "Backspace" && !text && picked.length) {
      picked = picked.slice(0, -1);
      listOpen = true;
      return;
    }
    if (!["Enter", "ArrowDown", "ArrowUp"].includes(e.key)) return;
    e.preventDefault();
    listOpen = true;
    if (!suggestions.length) return;
    if (e.key === "Enter") {
      add(suggestions[Math.max(active, 0)]);
      return;
    }
    const n = suggestions.length;
    active = (active + (e.key === "ArrowDown" ? 1 : -1) + n) % n;
    document.getElementById(`crit-opt-${active}`)?.scrollIntoView({ block: "nearest" });
  }

  function chooseRange(v: RangeKey) {
    range = v;
    issue = "";
    menuOpen = false;
    if (v !== "custom") {
      calOpen = false;
      trigger?.focus();
      return;
    }
    const base = start || (latest ? utcDate(latest) : new Date().toISOString().slice(0, 10));
    const d = new Date(`${base}T00:00:00Z`);
    month = Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), 1);
    pickingEnd = false;
    calOpen = true;
  }

  function shift(n: number) {
    const d = new Date(month);
    d.setUTCMonth(d.getUTCMonth() + n);
    month = d.getTime();
  }

  const monthName = new Intl.DateTimeFormat("en", { month: "long", year: "numeric", timeZone: "UTC" });
  const cells = $derived.by(() => {
    const d = new Date(month);
    const y = d.getUTCFullYear();
    const m = d.getUTCMonth();
    const blanks = (d.getUTCDay() + 6) % 7;
    const count = new Date(Date.UTC(y, m + 1, 0)).getUTCDate();
    return {
      blanks,
      days: Array.from({ length: count }, (_, i) => new Date(Date.UTC(y, m, i + 1)).toISOString().slice(0, 10)),
    };
  });

  function pickDay(d: string) {
    issue = "";
    if (!pickingEnd || d < start) {
      start = d;
      end = "";
      pickingEnd = true;
      return;
    }
    end = d;
    pickingEnd = false;
    calOpen = false;
    trigger?.focus();
  }

  function apply(e: SubmitEvent) {
    e.preventDefault();
    if (range === "custom" && (!start || !end || start > end)) {
      issue = "Choose both dates, with the start on or before the end.";
      return;
    }
    const of = (kind: Criterion["kind"]) => chosen.filter((c) => c.kind === kind).map((c) => c.value);
    onapply({
      q: filters.q,
      types: of("type") as Filters["types"],
      chats: of("chat"),
      users: of("user"),
      range,
      start: range === "custom" ? start : "",
      end: range === "custom" ? end : "",
      source: sourceFacet ? source : (filters.source ?? ""),
    });
    box.hidePopover();
  }

  function clear() {
    onapply({ ...filters, types: [], chats: [], users: [], range: "any", start: "", end: "", source: sourceFacet ? "" : filters.source });
    box.hidePopover();
  }

  function onfocusout(e: FocusEvent) {
    const next = e.relatedTarget as Node | null;
    if (!next || !(e.currentTarget as HTMLElement).contains(next)) listOpen = false;
  }
</script>

<button class="filtericon" type="button" aria-label="Search filters" title="Search filters" popovertarget="filterbox">
  <Icon name="tools" />
</button>

<div popover="auto" id="filterbox" bind:this={box} {ontoggle}>
  <form onsubmit={apply}>
    <h2>Search filters</h2>
    <div class="multi" {onfocusout}>
      <label for="crit-input">Filter by</label>
      <div class="field">
        {#each chosen as c (id(c))}
          <button type="button" class="token" title={c.label} aria-label={`Remove ${c.label}`} onclick={() => remove(id(c))}>
            <Icon name={c.icon} /><span>{c.label}</span><span aria-hidden="true">×</span>
          </button>
        {/each}
        <input
          id="crit-input"
          bind:this={input}
          bind:value={text}
          autocomplete="off"
          role="combobox"
          aria-expanded={listOpen}
          aria-autocomplete="list"
          aria-controls="crit-opts"
          aria-activedescendant={listOpen && active >= 0 ? `crit-opt-${active}` : undefined}
          {placeholder}
          onfocus={() => (listOpen = true)}
          oninput={() => {
            listOpen = true;
            active = -1;
          }}
          onkeydown={onkey}
        />
      </div>
      {#if listOpen}
        <div class="choices" id="crit-opts" role="listbox" aria-multiselectable="true">
          {#each suggestions as c, i (id(c))}
            <button
              type="button"
              id={`crit-opt-${i}`}
              role="option"
              aria-selected={i === active}
              tabindex="-1"
              class:active={i === active}
              title={c.label}
              onmousedown={(e) => e.preventDefault()}
              onclick={() => add(c)}
            >
              <Icon name={c.icon} /><span>{c.label}</span>
            </button>
          {:else}
            <span class="none">No more matches</span>
          {/each}
        </div>
      {/if}
    </div>

    {#if hint}<small class="hint">{hint}</small>{/if}

    {#if dates}
    <div class="datewrap">
      <button
        type="button"
        class="rangetrigger"
        aria-label="Date range"
        aria-expanded={menuOpen}
        bind:this={trigger}
        onclick={() => {
          menuOpen = !menuOpen;
          calOpen = false;
        }}
      >
        <Icon name="calendar" />
        <span class="rangelabel">{rangeLabel({ range, start, end })}</span>
        <span aria-hidden="true">⌄</span>
      </button>
      {#if menuOpen}
        <div class="rangemenu">
          {#each ranges as r (r.value)}
            <button type="button" aria-pressed={range === r.value} onclick={() => chooseRange(r.value)}>
              <span>{r.value === "custom" ? `${r.label}…` : r.label}</span>
              <span aria-hidden="true">{range === r.value ? "✓" : ""}</span>
            </button>
          {/each}
        </div>
      {/if}
      {#if calOpen}
        <div class="cal">
          <div class="calhead">
            <button type="button" aria-label="Previous month" onclick={() => shift(-1)}>‹</button>
            <strong>{monthName.format(month)}</strong>
            <button type="button" aria-label="Next month" onclick={() => shift(1)}>›</button>
          </div>
          <small class="calhint">{pickingEnd ? `Choose end date · ${start}` : "Choose start date"} (UTC)</small>
          <div class="daygrid">
            {#each ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"] as w (w)}<small>{w}</small>{/each}
            {#each { length: cells.blanks }, i (i)}<span></span>{/each}
            {#each cells.days as d (d)}
              <button
                type="button"
                aria-label={d}
                class:edge={d === start || d === end}
                class:between={!!start && !!end && d > start && d < end}
                onclick={() => pickDay(d)}>{Number(d.slice(8))}</button
              >
            {/each}
          </div>
        </div>
      {/if}
      {#if range !== "any" && range !== "custom" && latest}
        <small class="hint">Counted back from the newest archived message, {utcDate(latest)} UTC.</small>
      {:else if range === "custom"}
        <small class="hint">Whole UTC days, both ends included.</small>
      {/if}
    </div>
    {/if}

    {#if sourceFacet}
      <fieldset class="sourcefacet">
        <legend>Source</legend>
        <div class="segments">
          {#each [{ value: "" as const, label: "All" }, ...sources] as s (s.value)}
            <label class:on={source === s.value}>
              <input type="radio" name="filter-source" value={s.value} checked={source === s.value} onchange={() => (source = s.value)} />
              {s.label}
            </label>
          {/each}
        </div>
      </fieldset>
    {/if}

    <p class="issue" role="alert">{issue}</p>
    <div class="actions">
      <button type="button" onclick={clear}>Clear filters</button>
      <button type="submit" class="primary">Apply filters</button>
    </div>
  </form>
</div>

<style>
  .sourcefacet {
    border: 0;
    margin: 12px 0 0;
    padding: 0;
  }
  .sourcefacet legend {
    font-size: 12px;
    margin-bottom: 6px;
  }
  .segments {
    display: inline-flex;
    border: 1px solid var(--line);
    border-radius: 8px;
    overflow: hidden;
  }
  .segments label {
    padding: 6px 12px;
    cursor: pointer;
    font-size: 13px;
  }
  .segments label + label {
    border-left: 1px solid var(--line);
  }
  .segments label.on {
    background: var(--wash);
    font-weight: 600;
  }
  .segments input {
    position: absolute;
    opacity: 0;
    pointer-events: none;
  }
  .segments label:has(input:focus-visible) {
    outline: 2px solid var(--focus);
    outline-offset: -2px;
  }
  .filtericon {
    anchor-name: --filters;
    width: 48px;
    display: grid;
    place-items: center;
    border-radius: 8px;
  }
  #filterbox {
    width: min(380px, 94vw);
    max-height: 80vh;
    overflow: auto;
    background: var(--paper);
    color: var(--ink);
    border: 1px solid var(--line);
    border-radius: 8px;
    padding: 18px;
    box-shadow: 0 10px 40px #0002;
  }
  @supports (top: anchor(bottom)) {
    #filterbox {
      position-anchor: --filters;
      inset: auto;
      top: anchor(bottom);
      right: anchor(right);
      margin: 5px 0 0;
      /* The popover starts below the toolbar; keep its bottom on screen. */
      max-height: calc(100dvh - 200px);
    }
  }
  label {
    display: block;
    font-size: 13px;
    margin-bottom: 3px;
  }
  .multi {
    position: relative;
    margin-bottom: 12px;
  }
  .field {
    background: var(--paper);
    border: 1px solid var(--line);
    border-radius: 5px;
    display: flex;
    flex-wrap: wrap;
    gap: 4px;
    padding: 4px;
  }
  .field input {
    width: 100px;
    flex: 1;
    min-width: 85px;
    border: 0;
    margin: 0;
    padding: 5px;
  }
  .token,
  .choices button {
    display: inline-flex;
    align-items: center;
    gap: 6px;
  }
  .token {
    font-size: 12px;
    background: var(--wash);
    padding: 3px 6px;
  }
  .multi :global(.icon) {
    width: 15px;
    height: 15px;
  }
  /* Overlay, so closing the list on blur does not shift the controls below. */
  .choices {
    position: absolute;
    z-index: 2;
    left: 0;
    right: 0;
    background: var(--paper);
    box-shadow: 0 6px 18px #0002;
    max-height: 170px;
    overflow: auto;
    border: 1px solid var(--line);
    border-top: 0;
    padding: 3px;
  }
  .choices button {
    width: 100%;
    text-align: left;
    border: 0;
    background: transparent;
  }
  .choices button:hover,
  .choices .active {
    background: var(--wash);
  }
  .none {
    display: block;
    padding: 6px 8px;
    color: var(--sub);
  }
  .datewrap {
    margin: 12px 0;
  }
  .rangetrigger,
  .rangemenu button,
  .calhead {
    width: 100%;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
  }
  .rangetrigger {
    padding: 9px 10px;
  }
  .rangelabel {
    flex: 1;
    text-align: left;
  }
  .rangemenu,
  .cal {
    border: 1px solid var(--line);
    border-radius: 7px;
    background: var(--paper);
    padding: 5px;
    margin-top: 3px;
  }
  .rangemenu button {
    border: 0;
    padding: 6px 9px;
    background: transparent;
  }
  .rangemenu button:hover,
  .between {
    background: var(--wash);
  }
  .rangemenu [aria-pressed="true"] {
    color: var(--accent);
    font-weight: 650;
  }
  .calhead button {
    font-size: 17px;
    border: 0;
    background: transparent;
  }
  .calhint {
    display: block;
    margin: 5px;
    color: var(--sub);
    font-size: 12px;
  }
  .daygrid {
    display: grid;
    grid-template-columns: repeat(7, 1fr);
    gap: 2px;
    text-align: center;
  }
  .daygrid small {
    color: var(--sub);
    font-size: 11px;
  }
  .daygrid button {
    border: 0;
    padding: 5px;
    background: transparent;
  }
  .daygrid button.between {
    background: var(--wash);
  }
  .daygrid button.edge {
    background: var(--accent);
    color: var(--paper);
  }
  .hint {
    display: block;
    color: var(--sub);
    font-size: 12px;
    margin-top: 6px;
  }
  .issue {
    color: var(--danger);
    min-height: 1em;
    margin: 4px 0 8px;
  }
  /* Pinned above the suggestion overlay, so Apply stays reachable while the list is open. */
  .actions {
    position: sticky;
    bottom: -18px;
    z-index: 3;
    display: flex;
    gap: 8px;
    margin: 0 -18px -18px;
    padding: 10px 18px 18px;
    background: var(--paper);
    border-top: 1px solid var(--line);
  }
  .primary {
    background: var(--accent);
    color: var(--paper);
    border-color: var(--accent);
  }
</style>
