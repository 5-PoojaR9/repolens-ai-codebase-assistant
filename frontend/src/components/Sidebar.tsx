import { useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { FileArchive, FolderGit2, Github, Loader2, LogOut, Plus, RotateCcw, Settings, Trash2, Upload } from "lucide-react";
import { api, Repo, User } from "../api";
import { keys, useRefresh } from "../queries";
import { repoPath } from "../routes";
import { cn } from "../lib/utils";
import { LangDot, Logo, mainLanguage, RepoAvatar, UserAvatar } from "./brand";
import { Alert } from "./ui/alert";
import { Button } from "./ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "./ui/dialog";
import { Input } from "./ui/input";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "./ui/tabs";

interface Props {
  repos: Repo[];
  loading: boolean;
  selectedId: string | null;
  user: User;
  onAccount: () => void;
  onLogout: () => void;
}

export default function Sidebar({ repos, loading, selectedId, user, onAccount, onLogout }: Props) {
  const navigate = useNavigate();
  const refresh = useRefresh();
  const qc = useQueryClient();
  const [url, setUrl] = useState("");
  const [branch, setBranch] = useState("");
  const [fileName, setFileName] = useState<string | null>(null);
  const [toDelete, setToDelete] = useState<Repo | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  const add = useMutation({
    mutationFn: (action: () => Promise<Repo>) => action(),
    onSuccess: (repo) => {
      refresh.repos();
      navigate(repoPath(repo.id));
      setUrl("");
      setBranch("");
      setFileName(null);
      if (fileRef.current) fileRef.current.value = "";
    },
  });
  const retry = useMutation({ mutationFn: (id: string) => api.retryRepo(id), onSuccess: () => refresh.repos() });
  const remove = useMutation({
    mutationFn: (id: string) => api.deleteRepo(id),
    onSuccess: (_, id) => {
      setToDelete(null);
      // Drop it from the cached list right away, so /repos cannot re-open it as "last used".
      qc.setQueryData<Repo[]>(keys.repos, (list) => list?.filter((r) => r.id !== id));
      refresh.repos();
      if (id === selectedId) navigate("/repos", { replace: true });
    },
  });
  const error = (add.error ?? retry.error) as Error | null;

  return (
    <aside className="sidebar flex w-[280px] shrink-0 flex-col overflow-hidden border-r border-white/[0.06] bg-black/20 backdrop-blur-xl">
      <Link to="/repos" className="brand flex items-center px-5 pb-4 pt-5">
        <Logo />
      </Link>

      <section className="add-repo mx-3 rounded-xl border border-white/[0.06] bg-white/[0.02] p-3">
        <div className="mb-2.5 flex items-center gap-2 px-0.5 text-xs font-semibold text-foreground/90">
          <Plus className="h-3.5 w-3.5 text-neon-300" />New repository
        </div>
        <Tabs defaultValue="github">
          <TabsList className="tabs h-9 w-full">
            <TabsTrigger value="github" className="py-1 text-xs"><Github className="mr-1.5 h-3.5 w-3.5" />GitHub</TabsTrigger>
            <TabsTrigger value="zip" className="py-1 text-xs"><Upload className="mr-1.5 h-3.5 w-3.5" />ZIP upload</TabsTrigger>
          </TabsList>
          <TabsContent value="github" className="mt-2.5">
            <form
              className="flex flex-col gap-2"
              onSubmit={(e) => {
                e.preventDefault();
                if (url.trim()) add.mutate(() => api.addGithub(url.trim(), branch.trim()));
              }}
            >
              <Input id="repo-url" className="h-9" placeholder="https://github.com/owner/repo" value={url} onChange={(e) => setUrl(e.target.value)} />
              <Input id="repo-branch" className="h-9" placeholder="Branch (optional)" value={branch} onChange={(e) => setBranch(e.target.value)} />
              <Button size="sm" className="primary h-9" disabled={add.isPending || !url.trim()}>
                {add.isPending ? <><Loader2 className="animate-spin" />Adding…</> : "Import repository"}
              </Button>
            </form>
          </TabsContent>
          <TabsContent value="zip" className="mt-2.5">
            <form
              className="flex flex-col gap-2"
              onSubmit={(e) => {
                e.preventDefault();
                const file = fileRef.current?.files?.[0];
                if (file) add.mutate(() => api.uploadZip(file));
              }}
            >
              <label
                htmlFor="repo-zip"
                className="flex cursor-pointer flex-col items-center gap-1.5 rounded-lg border border-dashed border-white/15 bg-black/20 px-3 py-4 text-center transition-colors hover:border-primary/50 hover:bg-primary/5"
              >
                <FileArchive className="h-5 w-5 text-neon-300" />
                <span className="max-w-full truncate text-xs font-medium">{fileName ?? "Choose a .zip file"}</span>
                <span className="text-[11px] text-muted-foreground">Your project folder, zipped</span>
              </label>
              <input
                id="repo-zip"
                ref={fileRef}
                type="file"
                accept=".zip"
                className="sr-only"
                onChange={(e) => setFileName(e.target.files?.[0]?.name ?? null)}
              />
              <Button size="sm" className="primary h-9" disabled={add.isPending}>
                {add.isPending ? <><Loader2 className="animate-spin" />Uploading…</> : "Upload ZIP"}
              </Button>
            </form>
          </TabsContent>
        </Tabs>
        {error && <Alert variant="destructive" className="mt-2 text-xs">{error.message}</Alert>}
      </section>

      <div className="flex items-center justify-between px-5 pb-2 pt-5">
        <span className="text-[11px] font-semibold uppercase tracking-[0.12em] text-muted-foreground">Repositories</span>
        {repos.length > 0 && (
          <span className="rounded-full bg-white/[0.06] px-2 py-0.5 text-[10px] font-semibold text-muted-foreground">{repos.length}</span>
        )}
      </div>
      <ul className="repo-list flex-1 space-y-1 overflow-y-auto px-3 pb-3">
        {loading && <li className="px-2 py-1.5 text-muted-foreground">Loading…</li>}
        {!loading && repos.length === 0 && (
          <li className="mx-1 flex flex-col items-center gap-2 rounded-xl border border-dashed border-white/10 px-4 py-6 text-center">
            <FolderGit2 className="h-6 w-6 text-muted-foreground" />
            <span className="text-xs text-muted-foreground">No repositories yet.<br />Import one above to get started.</span>
          </li>
        )}
        {repos.map((r) => {
          const selected = r.id === selectedId;
          const busy = !["ready", "error"].includes(r.status);
          return (
            <li key={r.id}>
              <div
                role="button"
                tabIndex={0}
                onClick={() => navigate(repoPath(r.id))}
                onKeyDown={(e) => e.key === "Enter" && navigate(repoPath(r.id))}
                className={cn(
                  "repo-item group relative flex cursor-pointer gap-3 rounded-xl px-2.5 py-2.5 transition-all hover:bg-white/[0.04] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                  selected && "selected bg-gradient-to-r from-neon-500/[0.14] to-transparent ring-1 ring-inset ring-neon-400/25",
                )}
              >
                {selected && <span className="absolute -left-3 top-3 h-6 w-1 rounded-r-full bg-neon-400" />}
                <RepoAvatar repo={r} />
                <div className="min-w-0 flex-1">
                  <div className="flex items-center justify-between gap-2">
                    <span className="repo-name truncate text-[13px] font-semibold" title={r.source}>{r.name}</span>
                    <button
                      className="icon-btn rounded-md p-1 text-muted-foreground opacity-0 transition-opacity hover:bg-destructive/15 hover:text-destructive focus:opacity-100 group-hover:opacity-100"
                      title="Delete repository"
                      onClick={(e) => {
                        e.stopPropagation();
                        setToDelete(r);
                      }}
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  </div>
                  {r.status === "ready" && (
                    <div className="repo-meta mt-0.5 flex items-center gap-2 text-[11px] text-muted-foreground">
                      <LangDot lang={mainLanguage(r)} />
                      <span>·</span>
                      <span>{r.file_count} files · {r.chunk_count} chunks</span>
                    </div>
                  )}
                  {r.status === "error" && (
                    <div className="repo-meta mt-1 space-y-1.5 text-[11px] text-destructive [overflow-wrap:anywhere]">
                      <div>Failed: {r.error}</div>
                      <Button
                        variant="outline"
                        size="xs"
                        className="retry-btn"
                        onClick={(e) => {
                          e.stopPropagation();
                          retry.mutate(r.id);
                        }}
                      >
                        <RotateCcw />Retry
                      </Button>
                    </div>
                  )}
                  {busy && (
                    <>
                      <div className="repo-meta mt-0.5 flex items-center gap-1.5 truncate text-[11px] text-muted-foreground">
                        <Loader2 className="h-3 w-3 shrink-0 animate-spin text-neon-300" />
                        <span className="truncate">{r.message}</span>
                      </div>
                      <div className="mt-1.5 h-1 overflow-hidden rounded-full bg-white/[0.06]">
                        <div className="h-full rounded-full bg-gradient-to-r from-neon-500 to-neon-400 transition-all" style={{ width: `${r.progress}%` }} />
                      </div>
                    </>
                  )}
                </div>
              </div>
            </li>
          );
        })}
      </ul>

      <div className="user-strip m-3 flex items-center gap-2.5 rounded-xl border border-white/[0.06] bg-white/[0.03] p-2.5">
        <UserAvatar name={user.name} />
        <div className="min-w-0 flex-1">
          <div className="user-name truncate text-[13px] font-semibold" title={user.email}>{user.name}</div>
          <div className="truncate text-[11px] text-muted-foreground">{user.email}</div>
        </div>
        <Button variant="ghost" size="icon" className="link-btn h-8 w-8 text-muted-foreground" onClick={onAccount} title="Account settings" aria-label="Account">
          <Settings /><span className="sr-only">Account</span>
        </Button>
        <Button variant="ghost" size="icon" className="link-btn h-8 w-8 text-muted-foreground hover:text-destructive" onClick={onLogout} title="Log out" aria-label="Log out">
          <LogOut /><span className="sr-only">Log out</span>
        </Button>
      </div>

      <Dialog open={!!toDelete} onOpenChange={(open) => !open && setToDelete(null)}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <div className="mb-2 grid h-11 w-11 place-items-center rounded-full bg-destructive/15 ring-8 ring-destructive/5">
              <Trash2 className="h-5 w-5 text-destructive" />
            </div>
            <DialogTitle>Delete “{toDelete?.name}”?</DialogTitle>
            <DialogDescription>
              This removes the code, its search index and all its findings. This cannot be undone.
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
    </aside>
  );
}
