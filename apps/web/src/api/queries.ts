import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { api } from "./client";

export const useStats = () =>
  useQuery({ queryKey: ["stats"], queryFn: api.stats });

export const useDatabases = () =>
  useQuery({ queryKey: ["databases"], queryFn: api.databases });

export const useUsers = (params: Parameters<typeof api.users>[0] = {}) =>
  useQuery({ queryKey: ["users", params], queryFn: () => api.users(params) });

export const useChats = (params: Parameters<typeof api.chats>[0] = {}) =>
  useQuery({ queryKey: ["chats", params], queryFn: () => api.chats(params) });

export const useMessages = (params: Parameters<typeof api.messages>[0] = {}) =>
  useQuery({ queryKey: ["messages", params], queryFn: () => api.messages(params) });

export const useMedia = (params: Parameters<typeof api.media>[0] = {}) =>
  useQuery({ queryKey: ["media", params], queryFn: () => api.media(params) });

export const useStorage = (params: Parameters<typeof api.storage>[0] = {}) =>
  useQuery({ queryKey: ["storage", params], queryFn: () => api.storage(params) });

export const useLogs = (params: Parameters<typeof api.logs>[0] = {}) =>
  useQuery({ queryKey: ["logs", params], queryFn: () => api.logs(params) });

export const useForensics = (params: Parameters<typeof api.forensics>[0] = {}) =>
  useQuery({ queryKey: ["forensics", params], queryFn: () => api.forensics(params) });

// The inbox fills while the page is open, so it refetches on its own.
const INBOX_REFRESH_MS = 2000;

export const useInboxStatus = () =>
  useQuery({ queryKey: ["inbox-status"], queryFn: api.inboxStatus, refetchInterval: INBOX_REFRESH_MS });

export const useInboxConversations = (enabled: boolean) =>
  useQuery({
    queryKey: ["inbox-conversations"],
    queryFn: api.inboxConversations,
    refetchInterval: INBOX_REFRESH_MS,
    enabled,
  });

const INBOX_PAGE = 100;

// Newest page first; older pages follow the (ts, key) cursor of the last item,
// so messages sharing a timestamp are never skipped.
export const useInboxMessages = (params: { account: string; peer_id: string } | null) =>
  useInfiniteQuery({
    queryKey: ["inbox-messages", params],
    queryFn: ({ pageParam }) => api.inboxMessages({ ...params!, ...pageParam, limit: INBOX_PAGE }),
    initialPageParam: {} as { before_ts?: number; before_key?: string },
    getNextPageParam: (last) => {
      if (last.length < INBOX_PAGE) return undefined;
      const tail = last[last.length - 1];
      return { before_ts: tail.ts ?? 0, before_key: tail.key_hex };
    },
    refetchInterval: INBOX_REFRESH_MS,
    enabled: params !== null,
  });
