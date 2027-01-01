<script lang="ts">
  import Header from "./components/Header.svelte";
  import Sidebar from "./components/Sidebar.svelte";
  import Dashboard from "./pages/Dashboard.svelte";
  import PipelinePanel from "./components/PipelinePanel.svelte";
  import Databases from "./pages/Databases.svelte";
  import LogEvents from "./pages/LogEvents.svelte";
  import Inbox from "./pages/Inbox.svelte";
  import Settings from "./pages/Settings.svelte";
  import Search from "./pages/Search.svelte";
  import Conversation from "./pages/Conversation.svelte";
  import People from "./pages/People.svelte";
  import Media from "./pages/Media.svelte";
  import FileTraces from "./pages/FileTraces.svelte";
  import ArchiveTools from "./pages/ArchiveTools.svelte";
  import { prefs } from "./lib/prefs.svelte";
  import { router } from "./lib/router.svelte";
  import { pipeline } from "./lib/pipeline.svelte";
  import ArchiveNotLoaded from "./components/ArchiveNotLoaded.svelte";

  pipeline.start();
  // Inbox and Settings are independent of snapshot replacement. Keep their
  // selected thread and form state intact while reloading archive views.
  const independent = $derived(router.current.id === "inbox" || router.current.id === "settings");
  const messages = $derived(router.current.id === "search" || router.current.id === "conversation");
  const gated = $derived(!independent && router.current.id !== "dashboard" && pipeline.archiveLoaded === false
    && !(messages && pipeline.online?.state === "ok"));
  const page = $derived(router.current.id === "conversation" ? `conversation:${router.query}` : router.current.id);

  // Keep the search input and local account picker mounted across sync updates.
  const revision = $derived(independent || page === "search" || page === "dashboard" ? 0 : pipeline.localRevision);

  $effect(() => {
    const root = document.documentElement;
    root.classList.toggle("dark", prefs.dark);
    root.classList.toggle("rail", prefs.compactSidebar);
    prefs.persist();
  });

  $effect(() => {
    document.title = `${router.current.title} | tg-viewer`;
  });
</script>

<div id="shell">
  <Sidebar />
  <div class="column">
    <Header />
    <main>
      {#if router.current.id !== "conversation"}<h1>{router.current.title}</h1>{/if}
      {#key `${page}:${revision}`}
        {#if !independent && pipeline.archiveLoaded === null && !pipeline.error}
          <p role="status">Loading archive status…</p>
        {:else if gated}
          <ArchiveNotLoaded />
        {:else if router.current.id === "dashboard"}
          <div class="stack">
            {#key pipeline.revision}
              <Dashboard />
            {/key}
            <PipelinePanel />
          </div>
        {:else if router.current.id === "databases"}
          <Databases />
        {:else if router.current.id === "logs"}
          <LogEvents />
        {:else if router.current.id === "search"}
          <Search />
        {:else if router.current.id === "conversation"}
          <Conversation />
        {:else if router.current.id === "settings"}
          <Settings />
        {:else if router.current.id === "people"}
          <People />
        {:else if router.current.id === "media"}
          <Media />
        {:else if router.current.id === "traces"}
          <FileTraces />
        {:else if router.current.id === "tools"}
          <ArchiveTools />
        {:else if router.current.id === "inbox"}
          <Inbox />
        {/if}
      {/key}
    </main>
  </div>
</div>

<style>
  #shell {
    display: grid;
    grid-template-columns: 198px minmax(0, 1fr);
    min-height: 100vh;
  }
  @media (min-width: 801px) {
    :global(.rail) #shell {
      grid-template-columns: 58px minmax(0, 1fr);
    }
  }
  @media (max-width: 800px) {
    #shell {
      display: block;
    }
  }
  .column {
    min-width: 0;
  }
  main {
    padding: 18px 3vw 24px;
    max-width: 1510px;
  }
  @media (max-width: 800px) {
    main {
      padding: 12px;
    }
  }
</style>
