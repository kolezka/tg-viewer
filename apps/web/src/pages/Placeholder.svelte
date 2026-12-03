<script lang="ts">
  import type { RouteId } from "../lib/router.svelte";

  let { route }: { route: RouteId } = $props();

  const plans: Partial<Record<RouteId, { what: string; endpoints: string[] }>> = {
    search: {
      what: "One search across people, conversations, messages and files, with type, conversation, sender and date filters.",
      endpoints: ["GET /api/messages?search=", "GET /api/users?search=", "GET /api/chats?search=", "GET /api/media?search="],
    },
    people: {
      what: "Directory of recorded senders with usernames and the groups they appear in, linking to their messages.",
      endpoints: ["GET /api/users", "GET /api/chats?user_id="],
    },
    media: {
      what: "Gallery of catalogued media with previews, type filters and a viewer.",
      endpoints: ["GET /api/media", "GET /api/media/{account_id}/{filename}"],
    },
    traces: {
      what: "Files joined across the storage catalog, MTProto logs and message rows. Tombstones (catalogued but not on disk) first.",
      endpoints: ["GET /api/forensics", "GET /api/storage?tombstone_only=true"],
    },
    tools: {
      what: "Snapshot comparison, integrity verification and offline export workflows.",
      endpoints: ["GET /api/ghosts", "GET /api/export-data"],
    },
  };

  let plan = $derived(plans[route]);
</script>

<section class="card">
  <span class="badge">Placeholder</span>
  {#if plan}
    <p>{plan.what}</p>
    <h2>Will use</h2>
    <ul>
      {#each plan.endpoints as e (e)}
        <li><code>{e}</code></li>
      {/each}
    </ul>
  {:else}
    <p>This page is not built yet.</p>
  {/if}
</section>
