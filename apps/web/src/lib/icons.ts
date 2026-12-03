// Stroke paths on a 24x24 grid, taken from the v23 design prototype.
export const iconPaths = {
  search: "M15 15l6 6 M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0",
  person: "M15 7a3 3 0 1 1-6 0 3 3 0 1 1 6 0 M4 21c0-9 16-9 16 0",
  media: "M3 3h18v18H3z M4 18l6-7 4 4 3-3 4 5",
  trace: "M3 12h4l3-7 4 14 3-7h4",
  logs: "M5 4h14v16H5z M8 8h8 M8 12h8 M8 16h4",
  db: "M3 6c0-5 18-5 18 0s-18 5-18 0v12c0 5 18 5 18 0V6 M3 12c0 5 18 5 18 0",
  stats: "M3 21h18 M6 17v-6 M12 17V4 M18 17V8",
  tools: "M4 7h16 M4 17h16 M9 4v6 M15 14v6",
  settings: "M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6z M19 12h2 M3 12h2 M12 3v2 M12 19v2 M17 7l1.5-1.5 M5.5 18.5L7 17 M17 17l1.5 1.5 M5.5 5.5L7 7",
  rail: "M3 4h18v16H3z M9 4v16 M16 9l-3 3 3 3",
  sun: "M12 16a4 4 0 1 0 0-8 4 4 0 0 0 0 8z M12 2v2 M12 20v2 M2 12h2 M20 12h2 M5 5l1.5 1.5 M17.5 17.5L19 19 M5 19l1.5-1.5 M17.5 6.5L19 5",
  moon: "M20 14.5A8 8 0 1 1 9.5 4a6.5 6.5 0 0 0 10.5 10.5z",
  pipeline: "M4 6h6v4H4z M14 14h6v4h-6z M10 8h4v8h0",
  chat: "M3 4h18v13H9l-6 4z",
  message: "M3 5h18v14H3z M6 9h12 M6 13h8",
  group: "M3 20c0-7 12-7 12 0 M12 7a3 3 0 1 1-6 0 3 3 0 1 1 6 0 M16 5c5 0 5 6 0 6 M17 14q5 1 5 6",
  channel: "M3 9h5l12-5v16L8 15H3z M7 16l2 5",
  bot: "M5 8h14v11H5z M12 4v4 M9 13h1 M14 13h1",
  lock: "M5 11h14v10H5z M8 11V7a4 4 0 0 1 8 0v4",
  recover: "M4 12a8 8 0 1 0 3-6.2 M4 4v5h5",
  calendar: "M3 5h18v16H3z M3 10h18 M8 3v5 M16 3v5",
} as const;

export type IconName = keyof typeof iconPaths;
