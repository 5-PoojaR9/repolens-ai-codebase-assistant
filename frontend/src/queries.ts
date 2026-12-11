/** TanStack Query hooks: every piece of server data has one cache key and one loader. */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, Repo } from "./api";

export const keys = {
  me: ["me"] as const,
  health: ["health"] as const,
  repos: ["repos"] as const,
  tree: (repoId: string) => ["tree", repoId] as const,
  file: (repoId: string, path: string) => ["file", repoId, path] as const,
  findings: (repoId: string) => ["findings", repoId] as const,
  schema: (repoId: string) => ["schema", repoId] as const,
  database: (repoId: string) => ["database", repoId] as const,
  chats: (repoId: string) => ["chats", repoId] as const,
};

/** A repo is "busy" while it is importing, syncing or setting up its test environment. */
export const isBusy = (r: Repo) => !["ready", "error"].includes(r.status) || r.test_env?.status === "creating";

export function useMe() {
  return useQuery({ queryKey: keys.me, queryFn: api.me, staleTime: Infinity, retry: 1 });
}

export function useHealth() {
  return useQuery({ queryKey: keys.health, queryFn: api.health, staleTime: 60_000 });
}

/** The user's repositories. Refreshes every 1.5 s only while one of them is busy. */
export function useRepos() {
  return useQuery({
    queryKey: keys.repos,
    queryFn: api.listRepos,
    refetchInterval: (query) => (query.state.data?.some(isBusy) ? 1500 : false),
  });
}

export function useTree(repoId: string, enabled: boolean) {
  return useQuery({ queryKey: keys.tree(repoId), queryFn: () => api.tree(repoId), enabled, staleTime: 60_000 });
}

export function useFile(repoId: string, path: string | undefined) {
  return useQuery({
    queryKey: keys.file(repoId, path ?? ""),
    queryFn: () => api.file(repoId, path!),
    enabled: !!path,
    staleTime: 60_000,
  });
}

export function useFindings(repoId: string) {
  return useQuery({ queryKey: keys.findings(repoId), queryFn: () => api.getFindings(repoId) });
}

export function useSchema(repoId: string) {
  return useQuery({ queryKey: keys.schema(repoId), queryFn: () => api.getSchema(repoId), staleTime: 60_000 });
}

export function useDatabase(repoId: string) {
  return useQuery({ queryKey: keys.database(repoId), queryFn: () => api.getDatabase(repoId) });
}

/** Saved conversations of one repository, newest first. */
export function useChats(repoId: string) {
  return useQuery({ queryKey: keys.chats(repoId), queryFn: () => api.listChats(repoId) });
}

/** Shortcut for "this data changed on the server, reload it". */
export function useRefresh() {
  const qc = useQueryClient();
  return {
    repos: () => qc.invalidateQueries({ queryKey: keys.repos }),
    findings: (repoId: string) => qc.invalidateQueries({ queryKey: keys.findings(repoId) }),
    repo: (repoId: string) =>
      Promise.all([
        qc.invalidateQueries({ queryKey: keys.repos }),
        qc.invalidateQueries({ queryKey: keys.tree(repoId) }),
        qc.invalidateQueries({ queryKey: ["file", repoId] }),
        qc.invalidateQueries({ queryKey: keys.schema(repoId) }),
      ]),
  };
}
