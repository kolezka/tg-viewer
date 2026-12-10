import { useState } from "react";
import { api, ApiError, type Schemas } from "../api/client";
import { useInboxConversations, useInboxMessages, useInboxStatus } from "../api/queries";
import { formatBytes, formatTimestamp } from "../lib/format";

type Conversation = Schemas["InboxConversation"];
type Message = Schemas["InboxMessage"];
type Media = Schemas["InboxMedia"];

function errorText(error: unknown): string {
  if (error instanceof ApiError) {
    try {
      return JSON.parse(error.body).detail ?? error.message;
    } catch {
      return error.message;
    }
  }
  return String(error);
}

function clock(seconds: number): string {
  return new Date(seconds * 1000).toLocaleTimeString();
}

function MediaItem({ m }: { m: Media }) {
  if (!m.sha256) {
    return <div className="text-xs text-gray-500 italic">Attachment not on disk yet (file {m.file_id})</div>;
  }
  const url = api.inboxObjectUrl(m.sha256);
  const partial = !m.complete && (
    <div className="text-xs text-amber-700">
      {m.kind === "preview" ? "preview only, full file not captured" : `partial, ${formatBytes(m.size)} captured`}
    </div>
  );
  const mime = m.mime ?? "";
  if (mime.startsWith("image/")) {
    return (
      <div>
        <a href={url} target="_blank" rel="noreferrer">
          <img src={url} alt={m.name ?? "image"} className="max-h-72 rounded border border-gray-200" />
        </a>
        {partial}
      </div>
    );
  }
  if (mime.startsWith("video/")) {
    return (
      <div>
        <video src={url} controls className="max-h-72 rounded" />
        {partial}
      </div>
    );
  }
  if (mime.startsWith("audio/")) {
    return (
      <div>
        <audio src={url} controls />
        {partial}
      </div>
    );
  }
  return (
    <div>
      <a href={url} download={m.name ?? m.sha256} className="text-sm text-tg-primary underline">
        {m.name ?? m.sha256} ({formatBytes(m.size)})
      </a>
      {partial}
    </div>
  );
}

function Bubble({ msg }: { msg: Message }) {
  const gone = msg.gone_at != null;
  const edited = msg.revisions.length > 0;
  return (
    <div className={`max-w-[80%] rounded-lg px-3 py-2 ${gone ? "bg-red-50 border border-red-200" : "bg-gray-100"}`}>
      {msg.text && <div className="whitespace-pre-wrap break-words text-sm text-gray-900">{msg.text}</div>}
      {msg.media.length > 0 && (
        <div className="mt-1 space-y-2">
          {msg.media.map((m) => (
            <MediaItem key={m.file_id} m={m} />
          ))}
        </div>
      )}
      <div className="mt-1 flex flex-wrap gap-2 text-xs text-gray-500">
        <span>{formatTimestamp(msg.ts)}</span>
        {edited && (
          <span
            className="text-amber-700"
            title={msg.revisions.map((r) => `${clock(r.replaced_at)}: ${r.text}`).join("\n")}
          >
            edited
          </span>
        )}
        {msg.direction === "unknown" && <span title="Direction flags could not be decoded">direction unknown</span>}
        {gone && <span className="font-medium text-red-700">disappeared, first noticed at {clock(msg.gone_at!)}</span>}
      </div>
    </div>
  );
}

function ConversationList({
  items,
  selected,
  onSelect,
}: {
  items: Conversation[];
  selected: Conversation | null;
  onSelect: (c: Conversation) => void;
}) {
  if (items.length === 0) {
    return <div className="p-3 text-sm text-gray-500">No messages captured yet.</div>;
  }
  return (
    <ul className="divide-y divide-gray-100">
      {items.map((c) => {
        const active = selected?.account === c.account && selected.peer_id === c.peer_id;
        return (
          <li key={`${c.account}:${c.peer_id}`}>
            <button
              onClick={() => onSelect(c)}
              className={`w-full px-3 py-2 text-left ${active ? "bg-blue-50" : "hover:bg-gray-50"}`}
            >
              <div className="flex items-center justify-between gap-2">
                <span className="truncate text-sm font-medium text-gray-900">
                  {c.secret && <span title="Secret chat">🔒 </span>}
                  {c.name ?? c.peer_id}
                </span>
                {c.gone_count > 0 && (
                  <span className="shrink-0 rounded bg-red-100 px-1.5 text-xs text-red-700" title="Messages that disappeared">
                    {c.gone_count}
                  </span>
                )}
              </div>
              <div className="truncate text-xs text-gray-500">{c.last_text || "attachment"}</div>
            </button>
          </li>
        );
      })}
    </ul>
  );
}

export default function InboxTab() {
  const status = useInboxStatus();
  const configured = status.data?.configured === true && status.data.ok;
  const conversations = useInboxConversations(configured);
  const [selected, setSelected] = useState<Conversation | null>(null);
  const messages = useInboxMessages(selected ? { account: selected.account, peer_id: selected.peer_id } : null);

  if (status.isLoading) return <div className="text-sm text-gray-500">Loading…</div>;
  if (status.error) return <div className="text-sm text-red-700">Inbox status failed: {errorText(status.error)}</div>;
  if (!status.data?.configured) {
    return (
      <div className="text-sm text-gray-600">
        Inbox not configured: start the web UI with <code>--inbox DIR</code> (or run <code>./tg-viewer inbox</code> first so{" "}
        <code>./dm_inbox</code> exists).
      </div>
    );
  }
  if (!status.data.ok) return <div className="text-sm text-red-700">Inbox archive error: {status.data.error}</div>;

  return (
    <div className="flex h-[70vh] min-h-0 flex-col gap-4 md:flex-row">
      <div className="min-h-0 overflow-y-auto rounded border border-gray-200 md:w-72 md:shrink-0">
        {conversations.error ? (
          <div className="p-3 text-sm text-red-700">{errorText(conversations.error)}</div>
        ) : (
          <ConversationList items={conversations.data ?? []} selected={selected} onSelect={setSelected} />
        )}
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto rounded border border-gray-200 p-3">
        {!selected && <div className="text-sm text-gray-500">Pick a conversation.</div>}
        {selected && messages.error && <div className="text-sm text-red-700">{errorText(messages.error)}</div>}
        {selected && messages.data && (
          <div className="flex flex-col gap-2">
            {messages.hasNextPage && (
              <button
                onClick={() => messages.fetchNextPage()}
                disabled={messages.isFetchingNextPage}
                className="self-center rounded border border-gray-300 px-3 py-1 text-xs text-gray-700 hover:bg-gray-50"
              >
                {messages.isFetchingNextPage ? "Loading…" : "Load older"}
              </button>
            )}
            {messages.data.pages
              .flat()
              .reverse()
              .map((m) => (
                <Bubble key={m.key_hex} msg={m} />
              ))}
          </div>
        )}
      </div>
    </div>
  );
}
