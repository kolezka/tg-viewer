<script lang="ts">
  import { onDestroy } from "svelte";
  import { api, ApiError, type Schemas } from "../api/client";
  import { clockTime, pipeline } from "../lib/pipeline.svelte";

  type Status = Schemas["AccountSyncStatus"];

  let { enabled }: { enabled: boolean } = $props();

  let status = $state<Status | null>(null);
  // What the viewer reads from the archive; independent of login, so logged-out archives stay reachable.
  const online = $derived(pipeline.online);
  let request = 0;
  let stopped = false;
  let loadError = $state<string | undefined>(undefined);
  let busy = $state(false);
  let message = $state<{ ok: boolean; text: string } | null>(null);
  // Form fields stay in this component only; they are cleared after each submit.
  let apiId = $state("");
  let apiHash = $state("");
  let phone = $state("");
  let code = $state("");
  let password = $state("");
  let timer: ReturnType<typeof setTimeout> | undefined;

  const stateLabel: Record<Status["state"], string> = {
    idle: "Idle",
    needs_login: "Needs login",
    syncing: "Syncing",
    listening: "Listening",
    error: "Error",
  };

  function errorText(err: unknown): string {
    if (err instanceof ApiError) {
      try {
        const detail = (JSON.parse(err.body) as { detail?: { message?: string } | unknown[] }).detail;
        if (detail && !Array.isArray(detail) && typeof detail === "object" && detail.message) return detail.message;
        if (Array.isArray(detail)) return "Check the fields and try again.";
      } catch {
        /* fall through */
      }
      return `HTTP ${err.status}`;
    }
    return err instanceof Error ? err.message : String(err);
  }

  async function refresh() {
    if (stopped || busy) return;
    const mine = ++request;
    clearTimeout(timer);
    try {
      const next = await api.accountSyncStatus();
      if (mine !== request) return;
      if (next.archived_messages !== status?.archived_messages || next.live_updates !== status?.live_updates) {
        void pipeline.refresh();
      }
      status = next;
      loadError = undefined;
    } catch (err) {
      if (mine !== request) return;
      loadError = errorText(err);
    }
    const fast = status?.state === "syncing" || status?.state === "listening";
    timer = setTimeout(() => void refresh(), fast ? (status?.state === "syncing" ? 1000 : 3000) : 10000);
  }

  // A switch flip in Settings changes the run state: poll again soon after it.
  $effect(() => {
    void enabled;
    const t = setTimeout(() => void refresh(), 300);
    return () => clearTimeout(t);
  });

  onDestroy(() => {
    stopped = true;
    request++;
    clearTimeout(timer);
  });
  void refresh();

  async function act(run: () => Promise<Status>, ok?: string) {
    request++;
    busy = true;
    message = null;
    try {
      status = await run();
      if (ok) message = { ok: true, text: ok };
    } catch (err) {
      message = { ok: false, text: errorText(err) };
    } finally {
      busy = false;
      void refresh();
    }
  }

  async function sendLogin(e: SubmitEvent) {
    e.preventDefault();
    const body = { api_id: apiId.trim(), api_hash: apiHash.trim(), phone: phone.trim() };
    await act(() => api.accountSyncLogin(body), "Telegram sent a login code to your Telegram app or by SMS.");
    apiHash = "";
  }

  async function sendCode(e: SubmitEvent) {
    e.preventDefault();
    const value = code.trim();
    code = "";
    await act(() => api.accountSyncCode(value));
  }

  async function sendPassword(e: SubmitEvent) {
    e.preventDefault();
    const value = password;
    password = "";
    await act(() => api.accountSyncPassword(value));
  }

  let percent = $derived(
    status && status.dialogs_total ? Math.round((100 * status.dialogs_done) / status.dialogs_total) : 0,
  );
</script>

<div class="account" data-testid="account-sync" data-state={status?.state ?? "unknown"}>
  <div class="head">
    <strong>Telegram account sync</strong>
    <span class="badge" class:danger={status?.state === "error"} class:live={status?.state === "syncing" || status?.state === "listening"}>
      {status ? stateLabel[status.state] : "Unknown"}
    </span>
  </div>
  {#if online?.state === "error"}
    <p class="error" role="alert" data-testid="online-archive-error">Online archive error: {online.error}</p>
  {:else if online?.messages}
    <p class="muted" data-testid="online-view-summary">
      <strong data-testid="online-message-count">{online.messages.toLocaleString()}</strong> online messages in
      {online.conversations.toLocaleString()} conversations in the saved archive.
      <a href="#/search?source=online" data-testid="view-online-messages">View online messages</a>
    </p>
  {/if}
  {#if status?.fake_client}
    <p class="fake" data-testid="account-sync-fake">Test mode: synthetic Telegram client, no network.</p>
  {/if}
  {#if loadError}
    <p class="error" role="alert">Could not load /api/account-sync/status: {loadError}</p>
  {:else if !status}
    <p class="muted" role="status">Loading account sync status…</p>
  {:else}
    {#if status.logged_in}
      <p class="muted" role="status" data-testid="account-sync-summary">
        Logged in{status.account_name ? ` as ${status.account_name}` : ""}. Archive holds
        <strong data-testid="account-sync-count">{status.archived_messages}</strong> messages in
        {status.archived_conversations} fully synced conversations.
        {#if !enabled && status.state !== "syncing"}Turn the switch on to sync.{/if}
      </p>
    {:else if status.login_step === "code"}
      <form onsubmit={sendCode} data-testid="account-sync-code-form">
        <p class="muted">Enter the login code Telegram just sent you.</p>
        <label>Login code <input bind:value={code} inputmode="numeric" autocomplete="one-time-code" required /></label>
        <div class="buttons">
          <button type="submit" class="primary" disabled={busy}>Verify code</button>
          <button type="button" disabled={busy} onclick={() => act(() => api.accountSyncCancelLogin())}>Cancel</button>
        </div>
      </form>
    {:else if status.login_step === "password"}
      <form onsubmit={sendPassword} data-testid="account-sync-password-form">
        <p class="muted">This account has two-step verification. Enter its password.</p>
        <label>Password <input type="password" bind:value={password} autocomplete="current-password" required /></label>
        <div class="buttons">
          <button type="submit" class="primary" disabled={busy}>Log in</button>
          <button type="button" disabled={busy} onclick={() => act(() => api.accountSyncCancelLogin())}>Cancel</button>
        </div>
      </form>
    {:else}
      <form onsubmit={sendLogin} data-testid="account-sync-login-form">
        <p class="muted">
          Log in once to create a new session for this app. Get api_id and api_hash at
          <a href="https://my.telegram.org/apps" target="_blank" rel="noreferrer">my.telegram.org</a> under API
          development tools. They are stored with the session in a private folder next to the settings file, never in
          responses or logs.
        </p>
        <label>api_id <input bind:value={apiId} inputmode="numeric" autocomplete="off" required /></label>
        <label>api_hash <input type="password" bind:value={apiHash} autocomplete="off" required /></label>
        <label>Phone <input type="tel" bind:value={phone} placeholder="+48..." autocomplete="tel" required /></label>
        <div class="buttons">
          <button type="submit" class="primary" disabled={busy}>Send login code</button>
        </div>
      </form>
    {/if}

    {#if status.state === "listening"}
      <p class="status" role="status" data-testid="account-sync-listening">
        {status.reconnecting ? "Reconnecting to Telegram, then catching up missed messages." : "Listening for updates"}
        {#if status.listening_since}since {clockTime(status.listening_since)}{/if}.
        <span data-testid="account-sync-last-update">
          {status.last_update_at
            ? `Last update ${clockTime(status.last_update_at)} (${status.live_updates} this session).`
            : "No update received yet."}
        </span>
      </p>
    {/if}
    {#if status.observation_gaps || status.unresolved_deletions}
      <p class="muted" data-testid="account-sync-gaps">
        {#if status.observation_gaps}{status.observation_gaps} recorded observation gaps (edits or deletions in those windows
          may be missing).{/if}
        {#if status.unresolved_deletions}{status.unresolved_deletions} deletions could not be tied to one chat and are
          recorded as unresolved.{/if}
      </p>
    {/if}
    {#if status.state === "syncing" || status.dialogs_total}
      <div class="progress" data-testid="account-sync-progress">
        <span>
          {status.state === "syncing" ? "Syncing" : status.state === "listening" ? "Backfill" : "Last run"}:
          {status.dialogs_done} of {status.dialogs_total} chats
          {#if status.finished_at && status.state !== "syncing" && status.state !== "listening"}, finished {clockTime(status.finished_at)}{/if}
        </span>
        <progress max="100" value={percent}></progress>
        <ul>
          {#each status.dialogs as d, i (i)}
            <li class={d.state}>
              <span>{d.title}</span>
              <span>{d.state === "error" ? d.error : `${d.messages} messages, ${d.state}`}</span>
            </li>
          {/each}
        </ul>
      </div>
    {/if}
    {#if status.last_error}
      <p class="reason" data-testid="account-sync-reason">{status.last_error}</p>
    {/if}
    {#if status.logged_in}
      <div class="buttons">
        <button
          type="button"
          disabled={busy || status.state === "syncing" || status.state === "listening" || !enabled}
          data-testid="account-sync-run"
          onclick={() => act(() => api.accountSyncStart())}>Sync now</button
        >
        <button type="button" disabled={busy} data-testid="account-sync-logout" onclick={() => act(() => api.accountSyncLogout(), "Logged out. The session file was deleted.")}
          >Log out</button
        >
      </div>
    {/if}
  {/if}
  {#if message}
    <p class={message.ok ? "status" : "error"} role={message.ok ? "status" : "alert"} data-testid="account-sync-message">
      {message.text}
    </p>
  {/if}
</div>

<style>
  .account {
    display: grid;
    gap: 6px;
  }
  .head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
  }
  .account p {
    margin: 0;
  }
  form {
    display: grid;
    gap: 6px;
    max-width: 460px;
  }
  label {
    display: grid;
    gap: 2px;
    font-size: 13px;
  }
  input {
    padding: 6px 8px;
  }
  .buttons {
    display: flex;
    gap: 8px;
    flex-wrap: wrap;
  }
  .primary {
    border-color: var(--accent);
    color: var(--accent);
    font-weight: 650;
  }
  .badge.live {
    border-color: var(--accent);
    color: var(--accent);
  }
  .badge.danger {
    background: var(--danger);
    color: var(--paper);
  }
  .fake {
    font-weight: 650;
    color: var(--sub);
  }
  .reason,
  li.error {
    color: var(--danger);
    font-size: 13px;
  }
  progress {
    width: 100%;
  }
  ul {
    list-style: none;
    margin: 0;
    padding: 0;
    font-size: 13px;
  }
  li {
    display: flex;
    justify-content: space-between;
    gap: 8px;
    padding: 2px 0;
  }
</style>
