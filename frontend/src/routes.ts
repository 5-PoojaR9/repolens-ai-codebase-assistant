/** Page addresses of the app (React Router). */
export const TABS = ["chat", "findings", "schema"] as const;
export type Tab = (typeof TABS)[number];

/** e.g. /repos/cce86ec0e08f/findings */
export const repoPath = (repoId: string, tab: Tab = "chat") => `/repos/${repoId}/${tab}`;
