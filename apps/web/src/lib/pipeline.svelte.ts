import { api, ApiError, onArchiveNotLoaded, type Schemas } from "../api/client";
import { invalidateSearch } from "./searchSession";

export type PipelineRun = Schemas["PipelineRun"];
export type StageStatus = Schemas["StageStatus"];
export type CaptureStatus = Schemas["CaptureStatus"];
export type ArchiveInfo = Schemas["ArchiveInfo"];

const RUNNING_POLL_MS = 1500;
const IDLE_POLL_MS = 15000;

// Single source of pipeline and capture state for the header button, the Dashboard panel,
// Settings and the "Archive not loaded" gate. Polls fast while a run is active.
class PipelineStore {
  run = $state<PipelineRun | null>(null);
  online = $state<Schemas["OnlineStatus"] | null>(null);
  revision = $state(0);
  localError = $state<string | null>(null);
  #refreshing = false;
  #queued = false;
  #lastSuccess = "";
  #mutation = 0;
  #sourceKey = "";
  localRevision = $state(0);
  #localKey = "";
  capture = $state<CaptureStatus | null>(null);
  // null until the first status answer, so pages are not gated on a guess.
  archiveLoaded = $state<boolean | null>(null);
  // Name and parser time of the loaded archive; null when none is loaded.
  archive = $state<ArchiveInfo | null>(null);
  error = $state<string | undefined>(undefined);
  // Ticks while running so the active stage's duration counts up.
  now = $state(Date.now());
  #timer: ReturnType<typeof setTimeout> | undefined;
  #ticker: ReturnType<typeof setInterval> | undefined;
  #started = false;

  get onlineOnly(): boolean {
    return this.online?.state === "ok" && (this.archiveLoaded === false || !!this.localError);
  }

  get running(): boolean {
    return this.run?.state === "running";
  }

  get label(): string {
    const run = this.run;
    if (!run) return "Idle";
    if (run.state === "cancelled") return "Stopped";
    if (run.state === "running") {
      if (run.cancel_requested) return "Stopping";
      const stage = run.stages.find((s) => s.state === "running");
      return stage ? `${stage.label} · Running` : "Running";
    }
    if (run.state === "failed") {
      const stage = run.stages.find((s) => s.state === "failed");
      return stage ? `Failed: ${stage.label}` : "Failed";
    }
    return "Done";
  }

  start() {
    if (this.#started) return;
    this.#started = true;
    onArchiveNotLoaded(() => {
      if (this.archiveLoaded !== false) {
        this.archiveLoaded = false;
        void this.refresh();
      }
    });
    void this.refresh();
  }

  async refresh() {
    // A long archive read must finish even if Settings requests another poll.
    if (this.#refreshing) {
      this.#queued = true;
      return;
    }
    this.#refreshing = true;
    clearTimeout(this.#timer);
    try {
      const mutation = this.#mutation;
      const status = await api.pipelineStatus();
      // A status request that predates a start/stop response cannot undo it.
      if (mutation !== this.#mutation) return;
      if (status.run?.state === "succeeded") this.#lastSuccess = status.run.id;
      const local = JSON.stringify([status.archive_loaded, status.archive, status.local_error, this.#lastSuccess]);
      if (local !== this.#localKey) {
        this.#localKey = local;
        this.localRevision++;
      }
      const key = JSON.stringify([local, status.online_revision, status.online]);
      if (key !== this.#sourceKey) {
        this.#sourceKey = key;
        invalidateSearch();
        this.revision++;
      }
      this.localError = status.local_error ?? null;
      this.online = status.online ?? null;
      this.run = status.run;
      this.capture = status.capture;
      this.archiveLoaded = status.archive_loaded;
      this.archive = status.archive ?? null;
      this.error = undefined;
    } catch (err) {
      this.error = err instanceof Error ? err.message : String(err);
    } finally {
      this.#refreshing = false;
      this.#syncTicker();
      if (this.#queued) {
        this.#queued = false;
        void this.refresh();
      } else {
        const fast = this.running || this.capture?.state === "starting";
        this.#timer = setTimeout(() => void this.refresh(), fast ? RUNNING_POLL_MS : IDLE_POLL_MS);
      }
    }
  }

  busy = $state(false);

  async control(action: { accounts: string[] } | { cancel: string }): Promise<string | null> {
    if (this.busy) return null;
    this.busy = true;
    try {
      this.run = "cancel" in action
        ? await api.cancelPipelineRun(action.cancel)
        : await api.startPipelineRun(action.accounts);
      this.#mutation++;
      this.#syncTicker();
      return null;
    } catch (err) {
      if (err instanceof ApiError) {
        if (err.status === 409) return "cancel" in action ? "That run has already ended." : "Another run is in progress.";
        if (err.status === 422) return "The selection is no longer available. Refresh accounts and try again.";
        if (err.status === 403) return "Use the viewer on this Mac to control a run.";
      }
      return "Could not confirm the change. Check the pipeline status before retrying.";
    } finally {
      this.busy = false;
      void this.refresh();
    }
  }

  #syncTicker() {
    if (this.running && !this.#ticker) {
      this.#ticker = setInterval(() => (this.now = Date.now()), 1000);
    } else if (!this.running && this.#ticker) {
      clearInterval(this.#ticker);
      this.#ticker = undefined;
      this.now = Date.now();
    }
  }
}

export const pipeline = new PipelineStore();

export function stageDuration(stage: StageStatus, now: number): string {
  if (!stage.started_at) return "";
  const end = stage.finished_at ? Date.parse(stage.finished_at) : now;
  const seconds = Math.max(0, Math.round((end - Date.parse(stage.started_at)) / 1000));
  if (seconds < 60) return `${seconds} s`;
  return `${Math.floor(seconds / 60)} min ${seconds % 60} s`;
}

export const captureStateLabel: Record<CaptureStatus["state"], string> = {
  stopped: "Stopped",
  starting: "Starting",
  running: "Running",
  failed: "Failed",
  managed_by_launchd: "Managed by launchd",
  running_elsewhere: "Running elsewhere",
};

export function clockTime(iso: string | null | undefined): string {
  if (!iso) return "";
  return new Date(iso).toLocaleTimeString("en-GB");
}

const snapshotDay = new Intl.DateTimeFormat("en", { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" });

// Header caption: "<archive> / <date> snapshot", using only what the API recorded.
export function archiveCaption(loaded: boolean | null, archive: ArchiveInfo | null): string {
  if (loaded === null) return "";
  if (!loaded || !archive) return "No archive loaded";
  if (!archive.parsed_at) return `${archive.name} / snapshot date not recorded`;
  return `${archive.name} / ${snapshotDay.format(new Date(archive.parsed_at))} snapshot (UTC)`;
}
