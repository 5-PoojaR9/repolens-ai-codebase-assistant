import { useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ArrowRight, FolderGit2, Github, Loader2, LogOut, RotateCcw, Settings, Trash2, Upload } from "lucide-react";
import { api, Repo, User } from "../api";
import { keys, useRefresh } from "../queries";
import { repoPath } from "../routes";
import { LangDot, Logo, mainLanguage, RepoAvatar, UserAvatar } from "./brand";
import ImportRepo from "./ImportRepo";
import ModeToggle from "./ModeToggle";
import ThemePicker from "./ThemePicker";
import { Alert } from "./ui/alert";
import { Button } from "./ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "./ui/dialog";

function greeting(): string {
  const h = new Date().getHours();
  return h < 5 ? "Good evening" : h < 12 ? "Good morning" : h < 17 ? "Good afternoon" : "Good evening";
}

/** Home page after login: import a repository, and the list of your repositories. */
export default function Home({ user, repos, loading, onAccount, onLogout }: {
  user: User;
  repos: Repo[];
  loading: boolean;
  onAccount: () => void;
  onLogout: () => void;
}) {
  const qc = useQueryClient();
  const refresh = useRefresh();
  const [toDelete, setToDelete] = useState<Repo | null>(null);
  const retry = useMutation({ mutationFn: (id: string) => api.retryRepo(id), onSuccess: () => refresh.repos() });
  const remove = useMutation({
    mutationFn: (id: string) => api.deleteRepo(id),
    onSuccess: (_, id) => {
      setToDelete(null);
      qc.setQueryData<Repo[]>(keys.repos, (list) => list?.filter((r) => r.id !== id));
      refresh.repos();
    },
  });

  return (
    <div className="home flex min-h-0 flex-1 flex-col overflow-y-auto px-6 py-5 sm:px-8 lg:overflow-hidden">
      <header className="home-header flex items-center justify-between">
        <Link to="/repos" className="brand"><Logo /></Link>
        <div className="user-strip flex items-center gap-2 rounded-xl border border-fg/[0.06] bg-fg/[0.03] py-1.5 pl-2 pr-1.5">
          <UserAvatar name={user.name} className="h-7 w-7" />
          <span className="user-name hidden max-w-[180px] truncate text-[13px] font-semibold sm:inline" title={user.email}>{user.name}</span>
          <ModeToggle />
          <ThemePicker />
          <Button variant="ghost" size="icon" className="h-8 w-8 text-muted-foreground" onClick={onAccount} title="Account settings" aria-label="Account">
            <Settings />
          </Button>
          <Button variant="ghost" size="icon" className="h-8 w-8 text-muted-foreground hover:text-destructive" onClick={onLogout} title="Log out" aria-label="Log out">
            <LogOut />
          </Button>
        </div>
      </header>

      <div className="mt-6 space-y-1.5">
        <h1 className="text-3xl font-medium tracking-tight sm:text-[38px] sm:leading-[1.1]">
          {greeting()}, <span className="text-gradient italic">{user.name.split(" ")[0]}</span>
        </h1>
        <p className="text-[15px] text-muted-foreground">
          Select a repository to continue, or import a new one.
        </p>
      </div>

      {/* A slim import bar, then the repositories filling the rest of the screen. Only the
          repository list scrolls (inside its panel) when there are more than fit. */}
      <div className="mt-5 flex min-h-0 flex-1 flex-col gap-5">
        <ImportRepo />

        <section className="repos-panel glass flex min-h-0 flex-1 flex-col rounded-2xl p-5">
          <div className="mb-4 flex items-center gap-2">
            <h2 className="text-xl font-medium">Repositories</h2>
            {repos.length > 0 && <span className="rounded-full bg-fg/[0.06] px-2 py-0.5 text-[11px] font-semibold text-muted-foreground">{repos.length}</span>}
          </div>
          <div className="min-h-0 flex-1 overflow-y-auto pr-1">
            {loading && <p className="flex items-center gap-2 text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" />Loading your repositories…</p>}
            {!loading && repos.length === 0 && (
              <div className="flex h-full min-h-[200px] flex-col items-center justify-center gap-2 rounded-xl border border-dashed border-fg/10 px-4 text-center">
                <FolderGit2 className="h-7 w-7 text-muted-foreground" />
                <span className="text-sm text-muted-foreground">No repositories yet. Import your first one to get started.</span>
              </div>
            )}
            <div className="repo-cards flex flex-col gap-3">
              {repos.map((r) => (
                <RepoCard key={r.id} repo={r} onRetry={() => retry.mutate(r.id)} onDelete={() => setToDelete(r)} />
              ))}
            </div>
            {retry.error && <Alert variant="destructive" className="mt-3">{(retry.error as Error).message}</Alert>}
          </div>
        </section>
      </div>

      <Dialog open={!!toDelete} onOpenChange={(open) => !open && setToDelete(null)}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <div className="mb-2 grid h-11 w-11 place-items-center rounded-full bg-destructive/15 ring-8 ring-destructive/5">
              <Trash2 className="h-5 w-5 text-destructive" />
            </div>
            <DialogTitle>Delete “{toDelete?.name}”?</DialogTitle>
            <DialogDescription>
              This permanently removes the source code, search index, conversations and findings for this repository.
            </DialogDescription>
          </DialogHeader>
          {remove.error && <Alert variant="destructive">{(remove.error as Error).message}</Alert>}
          <DialogFooter>
            <Button variant="outline" onClick={() => setToDelete(null)}>Cancel</Button>
            <Button variant="destructive" className="confirm-delete" disabled={remove.isPending}
              onClick={() => toDelete && remove.mutate(toDelete.id)}>
              {remove.isPending ? "Deleting…" : "Delete repository"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

function RepoCard({ repo: r, onRetry, onDelete }: { repo: Repo; onRetry: () => void; onDelete: () => void }) {
  const busy = !["ready", "error"].includes(r.status);
  return (
    <div className="repo-card glass edge-light group relative flex flex-col gap-4 rounded-2xl p-5 transition-all hover:-translate-y-0.5 hover:border-brand-400/30 hover:shadow-xl hover:shadow-brand-900/20">
      <Link to={repoPath(r.id)} className="absolute inset-0 z-0 rounded-2xl" aria-label={`Open ${r.name}`} />
      <div className="pointer-events-none relative flex items-center gap-3">
        <RepoAvatar repo={r} className="h-10 w-10 text-sm" />
        <div className="min-w-0 flex-1">
          <strong className="repo-name block truncate" title={r.source}>{r.name}</strong>
          <span className="inline-flex items-center gap-1 text-xs text-muted-foreground">
            {r.source_type === "github" ? <><Github className="h-3 w-3" />GitHub</> : <><Upload className="h-3 w-3" />ZIP upload</>}
          </span>
        </div>
        <button
          className="icon-btn pointer-events-auto relative z-10 rounded-md p-1.5 text-muted-foreground opacity-0 transition-opacity hover:bg-destructive/15 hover:text-destructive focus:opacity-100 group-hover:opacity-100"
          title="Delete repository"
          aria-label={`Delete ${r.name}`}
          onClick={onDelete}
        >
          <Trash2 className="h-4 w-4" />
        </button>
        {r.status === "ready" && <ArrowRight className="h-4 w-4 text-muted-foreground transition-all group-hover:translate-x-0.5 group-hover:text-foreground" />}
      </div>

      {r.status === "ready" && (
        <div className="repo-meta pointer-events-none relative flex items-center gap-3 text-xs text-muted-foreground">
          <LangDot lang={mainLanguage(r)} />
          <span>{r.file_count} files</span>
          <span>{r.chunk_count} chunks</span>
          {r.keyword_only && (
            <span className="pointer-events-auto text-amber-600 dark:text-amber-400"
              title="The free daily limit for search by meaning was used up during the import. Keyword search works; delete and import it again tomorrow for search by meaning.">
              keyword search only
            </span>
          )}
        </div>
      )}
      {busy && (
        <div className="pointer-events-none relative space-y-1.5">
          <div className="flex items-center justify-between gap-2 text-xs text-muted-foreground">
            <span className="flex min-w-0 items-center gap-1.5"><Loader2 className="h-3 w-3 shrink-0 animate-spin text-brand-600" /><span className="truncate">{r.message}</span></span>
            <span className="font-mono">{r.progress}%</span>
          </div>
          <div className="h-1.5 overflow-hidden rounded-full bg-fg/[0.06]">
            <div className="h-full rounded-full bg-brand-600 transition-all" style={{ width: `${r.progress}%` }} />
          </div>
        </div>
      )}
      {r.status === "error" && (
        <div className="repo-meta relative z-10 space-y-2 text-xs text-destructive [overflow-wrap:anywhere]">
          <div className="pointer-events-none line-clamp-3">Failed: {r.error}</div>
          <Button variant="outline" size="xs" className="retry-btn" onClick={onRetry}><RotateCcw />Retry</Button>
        </div>
      )}
    </div>
  );
}
