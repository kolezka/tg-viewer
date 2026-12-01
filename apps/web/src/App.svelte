<script lang="ts">
  import Header from "./components/Header.svelte";
  import Sidebar from "./components/Sidebar.svelte";
  import Dashboard from "./pages/Dashboard.svelte";
  import Databases from "./pages/Databases.svelte";
  import LogEvents from "./pages/LogEvents.svelte";
  import Placeholder from "./pages/Placeholder.svelte";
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
  // Dashboard and Settings stay usable without an archive: they hold the pipeline controls.
  let gated = $derived(
    pipeline.archiveLoaded === false && router.current.id !== "dashboard" && router.current.id !== "settings",
  );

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
      {#key `${gated}:${router.current.id === "conversation" ? router.query : router.current.id}`}
        {#if gated}
          <ArchiveNotLoaded />
        {:else if router.current.id === "dashboard"}
          <Dashboard />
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
        {:else}
          <Placeholder route={router.current.id} />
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
