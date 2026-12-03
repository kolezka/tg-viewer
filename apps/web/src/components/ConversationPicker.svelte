<script lang="ts">
  import { tick } from "svelte";
  import Icon from "./Icon.svelte";
  import { chatIcon, typeLabel, type Chat } from "../lib/searchSession";

  let {
    chats,
    current,
    onpick,
  }: {
    chats: Chat[];
    current: Chat;
    onpick: (id: string) => void;
  } = $props();

  let open = $state(false);
  let text = $state("");
  let active = $state(-1);
  let trigger = $state<HTMLButtonElement>();
  let input = $state<HTMLInputElement>();

  const label = (c: Chat) => c.name || c.id;
  const matches = $derived.by(() => {
    const needle = text.trim().toLowerCase();
    return needle ? chats.filter((c) => label(c).toLowerCase().includes(needle)) : chats;
  });

  async function show() {
    open = true;
    text = "";
    active = Math.max(0, chats.findIndex((c) => c.id === current.id));
    await tick();
    input?.focus();
    scrollToActive();
  }

  function hide(refocus = true) {
    open = false;
    active = -1;
    if (refocus) trigger?.focus();
  }

  function pick(c: Chat | undefined) {
    if (!c) return;
    hide();
    if (c.id !== current.id) onpick(c.id);
  }

  function scrollToActive() {
    document.getElementById(`conv-opt-${active}`)?.scrollIntoView({ block: "nearest" });
  }

  function onkey(e: KeyboardEvent) {
    if (e.key === "Escape") {
      e.preventDefault();
      hide();
      return;
    }
    if (e.key === "Enter") {
      e.preventDefault();
      pick(matches[Math.max(active, 0)]);
      return;
    }
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
    e.preventDefault();
    const n = matches.length;
    if (!n) return;
    active = (active + (e.key === "ArrowDown" ? 1 : -1) + n) % n;
    scrollToActive();
  }

  function onfocusout(e: FocusEvent) {
    const next = e.relatedTarget as Node | null;
    if (open && (!next || !(e.currentTarget as HTMLElement).contains(next))) hide(false);
  }
</script>

<div class="picker" {onfocusout}>
  <button
    type="button"
    class="current"
    aria-label={`Conversation: ${label(current)}. Switch conversation`}
    aria-haspopup="listbox"
    aria-expanded={open}
    bind:this={trigger}
    onclick={() => (open ? hide() : void show())}
    onkeydown={(e) => {
      if (!open && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
        e.preventDefault();
        void show();
      }
    }}
  >
    <span class="name">{label(current)}</span>
    <span aria-hidden="true">⌄</span>
  </button>
  {#if open}
    <div class="panel">
      <input
        bind:this={input}
        bind:value={text}
        type="search"
        autocomplete="off"
        role="combobox"
        aria-label="Filter conversations by name"
        aria-expanded="true"
        aria-autocomplete="list"
        aria-controls="conv-opts"
        aria-activedescendant={active >= 0 && active < matches.length ? `conv-opt-${active}` : undefined}
        placeholder="Find a conversation…"
        oninput={() => (active = matches.length ? 0 : -1)}
        onkeydown={onkey}
      />
      <div class="choices" id="conv-opts" role="listbox" aria-label="Conversations">
        {#each matches as c, i (c.id)}
          <button
            type="button"
            id={`conv-opt-${i}`}
            role="option"
            aria-selected={i === active}
            aria-current={c.id === current.id ? "true" : undefined}
            tabindex="-1"
            class:active={i === active}
            title={label(c)}
            onmousedown={(e) => e.preventDefault()}
            onclick={() => pick(c)}
          >
            <Icon name={chatIcon(c.type)} />
            <span class="name">{label(c)}</span>
            <small>{typeLabel[c.type] ?? "Conversation"}</small>
          </button>
        {:else}
          <span class="none">No conversation matches</span>
        {/each}
      </div>
      <small class="count" aria-live="polite">{matches.length} of {chats.length} conversations</small>
    </div>
  {/if}
</div>

<style>
  .picker {
    position: relative;
    max-width: min(65%, 420px);
  }
  .current {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    max-width: 100%;
    font: 600 16px system-ui;
    color: var(--ink);
    background: var(--paper);
    border: 0;
    padding: 2px 4px;
  }
  .name {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .panel {
    position: absolute;
    z-index: 5;
    top: calc(100% + 4px);
    left: 0;
    width: min(360px, 90vw);
    background: var(--paper);
    border: 1px solid var(--line);
    border-radius: 8px;
    box-shadow: 0 10px 40px #0002;
    padding: 8px;
  }
  .panel input {
    width: 100%;
    box-sizing: border-box;
    margin: 0 0 6px;
  }
  .choices {
    max-height: 300px;
    overflow: auto;
  }
  .choices button {
    display: flex;
    align-items: center;
    gap: 6px;
    width: 100%;
    text-align: left;
    border: 0;
    background: transparent;
  }
  .choices button small {
    margin-left: auto;
    color: var(--sub);
    white-space: nowrap;
  }
  .choices button:hover,
  .choices .active {
    background: var(--wash);
  }
  .choices [aria-current="true"] .name {
    color: var(--accent);
    font-weight: 650;
  }
  .choices :global(.icon) {
    width: 15px;
    height: 15px;
    flex-shrink: 0;
  }
  .none,
  .count {
    display: block;
    padding: 6px 8px;
    color: var(--sub);
    font-size: 12px;
  }
</style>
