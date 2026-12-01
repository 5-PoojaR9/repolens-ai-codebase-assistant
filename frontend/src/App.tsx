import { useCallback, useEffect, useState } from "react";
import { Link, Navigate, NavLink, Route, Routes, useLocation, useNavigate, useParams } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  ArrowRight, Bug, Cpu, Database, FileSearch, FileText, FlaskConical, GitCommitHorizontal, Lightbulb, Loader2,
  MessageSquare, PanelRightClose, PanelRightOpen, RefreshCw, SearchX, Table2,
} from "lucide-react";
import { LangDot, mainLanguage, RepoAvatar } from "./components/brand";
import { api, Repo, setSignedOutHandler, User } from "./api";
import { keys, useHealth, useMe, useRefresh, useRepos, useTree } from "./queries";
import AccountPanel from "./components/AccountPanel";
import AuthScreen from "./components/AuthScreen";
import ResetPasswordScreen from "./components/ResetPasswordScreen";
import Sidebar from "./components/Sidebar";
import ChatPanel, { QueuedPrompt, Turn } from "./components/ChatPanel";
import FindingsPanel from "./components/FindingsPanel";
import SchemaPanel from "./components/SchemaPanel";
import FileViewer, { FileTarget } from "./components/FileViewer";
import ErrorBoundary from "./components/ErrorBoundary";
import { Alert } from "./components/ui/alert";
import { Button } from "./components/ui/button";
import { cn } from "./lib/utils";
import { repoPath, Tab, TABS } from "./routes";


// Saved per user, so people sharing a browser never see each other's chats.
const chatsKey = (userId: string) => `copilot.chats.v1.${userId}`;
const lastRepoKey = (userId: string) => `copilot.lastRepo.${userId}`;

function loadChats(userId: string): Record<string, Turn[]> {
  try {
    const saved = localStorage.getItem(chatsKey(userId));
    if (saved) return JSON.parse(saved);
    // Chats saved before accounts existed go to the first account that logs in on this browser.
    const legacy = localStorage.getItem("copilot.chats.v1");
    if (legacy) {
      localStorage.setItem(chatsKey(userId), legacy);
      localStorage.removeItem("copilot.chats.v1");
      return JSON.parse(legacy);
    }
    return {};
  } catch {
    return {};
  }
}

function readLastRepo(userId: string): string | null {
  try {
    return localStorage.getItem(lastRepoKey(userId));
  } catch {
    return null;
  }
}

/** Routes: /login, /reset-password, /repos, /repos/:repoId/:tab. Anything else goes to the right home. */
export default function App() {
  const qc = useQueryClient();
  const me = useMe();
  const location = useLocation();

  useEffect(() => {
    // Any 401 (session expired, logged out elsewhere) -> forget all data and show the login page.
    setSignedOutHandler(() => {
      qc.removeQueries({ predicate: (q) => q.queryKey[0] !== "me" });
      qc.setQueryData(keys.me, null);
    });
  }, [qc]);

  if (me.isPending) {
    return (
      <div className="grid h-full place-items-center text-muted-foreground">
        <Loader2 className="h-5 w-5 animate-spin" />
      </div>
    );
  }
  if (me.isError) {
    return (
      <div className="grid h-full place-items-center p-4">
        <Alert variant="destructive" className="max-w-xl">
          Cannot reach the backend. Start it in the <code>backend</code> folder with{" "}
          <code>uvicorn app.main:app --reload --reload-dir app --timeout-graceful-shutdown 3 --port 8000</code>,
          then reload this page.
        </Alert>
      </div>
    );
  }
  const user = me.data;
  const from = (location.state as { from?: string } | null)?.from;

  return (
    <Routes>
      <Route path="/login" element={user ? <Navigate to={from || "/repos"} replace /> : <AuthScreen />} />
      <Route path="/reset-password" element={<ResetPasswordScreen />} />
      <Route
        path="/repos/:repoId?/:tab?"
        element={user ? <Workspace user={user} key={user.id} /> : <Navigate to="/login" replace state={{ from: location.pathname }} />}
      />
      <Route path="*" element={<Navigate to={user ? "/repos" : "/login"} replace />} />
    </Routes>
  );
}

function Workspace({ user }: { user: User }) {
  const navigate = useNavigate();
  const qc = useQueryClient();
  const { repoId, tab: tabParam } = useParams();
  const tab: Tab = TABS.includes(tabParam as Tab) ? (tabParam as Tab) : "chat";

  const reposQuery = useRepos();
  const repos = reposQuery.data ?? [];
  const health = useHealth().data;
  const [chats, setChats] = useState<Record<string, Turn[]>>(() => loadChats(user.id));
  const [showAccount, setShowAccount] = useState(false);
  const [target, setTarget] = useState<FileTarget | null>(null);
  const [showFiles, setShowFiles] = useState(true);
  const [queued, setQueued] = useState<QueuedPrompt | null>(null);

  const repo = repos.find((r) => r.id === repoId) ?? null;
  const usable = repo?.status === "ready" || repo?.status === "syncing";
  const tree = useTree(repoId ?? "", !!repo && repo.status === "ready");

  // /repos with no repo chosen: open the one used last time (or the newest ready one).
  useEffect(() => {
    if (repoId || !reposQuery.isSuccess || repos.length === 0) return;
    const last = readLastRepo(user.id);
    const pick = repos.find((r) => r.id === last) ?? repos.find((r) => r.status === "ready");
    if (pick) navigate(repoPath(pick.id), { replace: true });
  }, [repoId, reposQuery.isSuccess, repos, user.id, navigate]);

  // Normalise /repos/:id and unknown tabs to /repos/:id/chat.
  useEffect(() => {
    if (repoId && tabParam !== tab) navigate(repoPath(repoId, tab), { replace: true });
  }, [repoId, tabParam, tab, navigate]);

  useEffect(() => {
    if (!repoId) return;
    try {
      localStorage.setItem(lastRepoKey(user.id), repoId);
    } catch {
      /* storage unavailable */
    }
    setTarget(null);
    setQueued(null);
  }, [repoId, user.id]);

  useEffect(() => {
    try {
      const clean = Object.fromEntries(
        Object.entries(chats).map(([k, v]) => [k, v.filter((t) => !t.pending).slice(-50)]),
      );
      localStorage.setItem(chatsKey(user.id), JSON.stringify(clean));
    } catch {
      /* storage full or unavailable */
    }
  }, [chats, user.id]);

  const setTurns = useCallback((id: string, updater: (t: Turn[]) => Turn[]) => {
    setChats((c) => ({ ...c, [id]: updater(c[id] ?? []) }));
  }, []);

  const openFile = useCallback((t: FileTarget) => {
    setShowFiles(true);
    setTarget(t);
  }, []);

  const askInChat = (text: string, mode: QueuedPrompt["mode"]) => {
    setQueued({ text, mode });
    if (repoId) navigate(repoPath(repoId, "chat"));
  };

  const logout = async () => {
    try {
      await api.logout();
    } finally {
      qc.clear();
      qc.setQueryData(keys.me, null);
      navigate("/login", { replace: true });
    }
  };

  return (
    <div className="app app-backdrop flex h-full overflow-hidden">
      <Sidebar
        repos={repos}
        loading={reposQuery.isPending}
        selectedId={repoId ?? null}
        user={user}
        onAccount={() => setShowAccount(true)}
        onLogout={logout}
      />
      <AccountPanel
        open={showAccount}
        user={user}
        onClose={() => setShowAccount(false)}
        onDeleted={() => {
          qc.clear();
          qc.setQueryData(keys.me, null);
          navigate("/login", { replace: true });
        }}
      />
      <main className="main flex min-w-0 flex-1 flex-col">
        <ErrorBoundary resetKey={repoId}>
          {health && !health.llm_configured && (
            <Alert variant="warning" className="rounded-none border-x-0 border-t-0">
              No API key for <code>{health.provider}</code>. Add it to <code>backend/.env</code> and restart the backend.
            </Alert>
          )}

          {!repoId && <Welcome repos={repos} loading={reposQuery.isPending} />}

          {repoId && reposQuery.isSuccess && !repo && (
            <div className="welcome mx-auto mt-24 max-w-md space-y-4 px-6 text-center">
              <div className="mx-auto grid h-14 w-14 place-items-center rounded-2xl border border-white/10 bg-white/[0.03]">
                <SearchX className="h-6 w-6 text-muted-foreground" />
              </div>
              <h2 className="text-2xl font-semibold tracking-tight">Repository not found</h2>
              <p className="text-muted-foreground">It may have been deleted, or it belongs to another account.</p>
              <Button asChild variant="outline"><Link to="/repos">Back to your repositories</Link></Button>
            </div>
          )}

          {repo && !usable && (
            <div className="welcome mx-auto mt-24 w-full max-w-lg px-6">
              <div className="glass edge-light space-y-5 rounded-2xl p-7 shadow-2xl shadow-black/40">
                <div className="flex items-center gap-3">
                  <RepoAvatar repo={repo} className="h-11 w-11 text-base" />
                  <div className="min-w-0">
                    <h2 className="truncate text-lg font-semibold">{repo.name}</h2>
                    <p className="text-xs text-muted-foreground">{repo.status === "error" ? "Import failed" : "Preparing your repository"}</p>
                  </div>
                </div>
                {repo.status === "error" ? (
                  <Alert variant="destructive">{repo.error}</Alert>
                ) : (
                  <div className="space-y-2.5">
                    <div className="flex items-center justify-between text-sm">
                      <span className="flex items-center gap-2 text-muted-foreground">
                        <Loader2 className="h-4 w-4 animate-spin text-neon-300" />{repo.message}
                      </span>
                      <span className="font-mono text-xs text-foreground/80">{repo.progress}%</span>
                    </div>
                    <div className="h-2 overflow-hidden rounded-full bg-white/[0.06]">
                      <div className="h-full rounded-full bg-gradient-to-r from-neon-500 to-neon-400 transition-all duration-500" style={{ width: `${repo.progress}%` }} />
                    </div>
                    <p className="text-xs text-muted-foreground">
                      Reading files, splitting them into functions and classes, and building the search index.
                    </p>
                  </div>
                )}
              </div>
            </div>
          )}

          {repo && usable && (
            <>
              <header className="topbar flex flex-wrap items-center justify-between gap-3 border-b border-white/[0.06] bg-black/10 px-5 py-3 backdrop-blur-xl">
                <div className="topbar-left flex min-w-0 flex-wrap items-center gap-4">
                  <div className="flex min-w-0 items-center gap-3">
                    <RepoAvatar repo={repo} className="h-9 w-9" />
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <strong className="truncate text-[15px] font-semibold tracking-tight">{repo.name}</strong>
                        <span className="inline-flex items-center gap-1 rounded-full bg-success/10 px-2 py-0.5 text-[10px] font-semibold text-success ring-1 ring-inset ring-success/20">
                          <span className="h-1.5 w-1.5 rounded-full bg-success" />Indexed
                        </span>
                      </div>
                      <div className="mt-0.5 hidden items-center gap-2.5 text-[11px] text-muted-foreground xl:flex">
                        <LangDot lang={mainLanguage(repo)} />
                        <span>{repo.file_count} files</span>
                        {repo.commit && <span className="inline-flex items-center gap-1 font-mono"><GitCommitHorizontal className="h-3 w-3" />{repo.commit.slice(0, 7)}</span>}
                        {health && <span className="inline-flex items-center gap-1"><Cpu className="h-3 w-3" />{health.model}</span>}
                      </div>
                    </div>
                  </div>
                  <nav className="view-tabs inline-flex rounded-xl border border-white/[0.06] bg-black/25 p-1" aria-label="Views">
                    <TabLink to={repoPath(repo.id, "chat")} icon={<MessageSquare />} label="Chat" />
                    <TabLink to={repoPath(repo.id, "findings")} icon={<FileSearch />} label="Findings" />
                    <TabLink to={repoPath(repo.id, "schema")} icon={<Table2 />} label="Schema" />
                  </nav>
                </div>
                <div className="topbar-actions flex items-center gap-2">
                  {repo.source_type === "github" && <SyncControl repo={repo} />}
                  {target && (
                    <Button variant="outline" size="sm" onClick={() => setTarget(null)}>All files</Button>
                  )}
                  <Button variant="outline" size="sm" onClick={() => setShowFiles((s) => !s)}>
                    {showFiles ? <PanelRightClose /> : <PanelRightOpen />}
                    {showFiles ? "Hide code" : "Show code"}
                  </Button>
                </div>
              </header>
              <div className={cn("workspace grid min-h-0 flex-1", showFiles ? "md:grid-cols-[minmax(0,1.1fr)_minmax(0,1fr)]" : "grid-cols-1")}>
                {/* Chat stays mounted while another tab is shown, so a running answer is not cancelled. */}
                <div className="pane flex min-h-0 min-w-0 flex-col border-r border-white/[0.06]" hidden={tab !== "chat"}>
                  <ChatPanel
                    key={repo.id}
                    repo={repo}
                    turns={chats[repo.id] ?? []}
                    setTurns={setTurns}
                    onCite={openFile}
                    queued={queued}
                    onQueuedConsumed={() => setQueued(null)}
                    openFile={target?.path ?? null}
                    onShowFindings={() => navigate(repoPath(repo.id, "findings"))}
                  />
                </div>
                {tab === "findings" && (
                  <div className="pane flex min-h-0 min-w-0 flex-col border-r border-white/[0.06]">
                    <FindingsPanel key={repo.id} repoId={repo.id} onOpen={openFile} onAsk={(t) => askInChat(t, "bugs")} />
                  </div>
                )}
                {tab === "schema" && (
                  <div className="pane flex min-h-0 min-w-0 flex-col border-r border-white/[0.06]">
                    <SchemaPanel key={repo.id} repoId={repo.id} onOpen={openFile} onAsk={(t) => askInChat(t, "sql")} />
                  </div>
                )}
                {showFiles && (
                  <FileViewer repoId={repo.id} files={tree.data ?? []} target={target} onOpen={setTarget} />
                )}
              </div>
            </>
          )}
        </ErrorBoundary>
      </main>
    </div>
  );
}

function TabLink({ to, icon, label }: { to: string; icon: React.ReactNode; label: string }) {
  return (
    <NavLink
      to={to}
      className={({ isActive }) =>
        cn(
          "inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-[13px] font-medium transition-all [&_svg]:size-4",
          isActive
            ? "active bg-white/[0.08] text-foreground shadow-sm ring-1 ring-inset ring-white/10 [&_svg]:text-neon-300"
            : "text-muted-foreground hover:text-foreground",
        )
      }
    >
      {icon}
      {label}
    </NavLink>
  );
}

function Welcome({ repos, loading }: { repos: Repo[]; loading: boolean }) {
  return (
    <div className="welcome relative flex-1 overflow-y-auto">
      <div className="bg-grid pointer-events-none absolute inset-x-0 top-0 h-[420px] [mask-image:linear-gradient(to_bottom,black,transparent)]" />
      <div className="relative mx-auto w-full max-w-5xl space-y-10 px-8 py-14">
        <div className="space-y-4">
          <div className="inline-flex items-center gap-2 rounded-full border border-neon-400/20 bg-neon-500/10 px-3 py-1 text-xs font-medium text-neon-200">
            <span className="h-1.5 w-1.5 rounded-full bg-neon-400" />Workspace
          </div>
          <h1 className="text-4xl font-bold tracking-tight">
            <span className="text-gradient">Good to see you.</span>
          </h1>
          <p className="max-w-2xl text-base text-muted-foreground">
            {repos.length > 0
              ? "Pick up where you left off, or import another repository from the panel on the left."
              : "Import a GitHub repository or upload a ZIP from the panel on the left to get started."}
          </p>
        </div>

        {loading && <p className="flex items-center gap-2 text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" />Loading your repositories…</p>}
        {repos.length > 0 && (
          <section className="space-y-3">
            <h2 className="text-sm font-semibold uppercase tracking-[0.12em] text-muted-foreground">Your repositories</h2>
            <div className="repo-cards grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
              {repos.map((r) => (
                <Link
                  key={r.id}
                  to={repoPath(r.id)}
                  className="repo-card glass edge-light group flex flex-col gap-4 rounded-2xl p-5 transition-all hover:-translate-y-0.5 hover:border-neon-400/30 hover:shadow-xl hover:shadow-neon-900/20"
                >
                  <div className="flex items-center gap-3">
                    <RepoAvatar repo={r} className="h-10 w-10 text-sm" />
                    <div className="min-w-0 flex-1">
                      <strong className="block truncate">{r.name}</strong>
                      <span className="text-xs capitalize text-muted-foreground">{r.source_type === "github" ? "GitHub" : "ZIP upload"}</span>
                    </div>
                    <ArrowRight className="h-4 w-4 text-muted-foreground transition-all group-hover:translate-x-0.5 group-hover:text-foreground" />
                  </div>
                  <div className="flex items-center gap-3 text-xs text-muted-foreground">
                    <LangDot lang={mainLanguage(r)} />
                    <span>{r.status === "ready" ? `${r.file_count} files` : r.status}</span>
                    {r.chunk_count > 0 && <span>{r.chunk_count} chunks</span>}
                  </div>
                </Link>
              ))}
            </div>
          </section>
        )}

        <section className="space-y-3">
          <h2 className="text-sm font-semibold uppercase tracking-[0.12em] text-muted-foreground">What you can do</h2>
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
            {[
              { icon: MessageSquare, title: "Ask anything", text: "Plain-English questions, answers with clickable line citations.", tint: "text-neon-300 bg-neon-500/10" },
              { icon: Bug, title: "Find bugs", text: "Bug, security and performance review in any language, saved to Findings.", tint: "text-rose-300 bg-rose-500/10" },
              { icon: Lightbulb, title: "Explain code", text: "Complex functions explained step by step.", tint: "text-amber-300 bg-amber-500/10" },
              { icon: FileText, title: "Write docs", text: "READMEs and docstrings generated from the real code.", tint: "text-sky-300 bg-sky-500/10" },
              { icon: FlaskConical, title: "Unit tests", text: "Tests that are generated, run and fixed until they pass.", tint: "text-emerald-300 bg-emerald-500/10" },
              { icon: Database, title: "SQL", text: "Queries checked against the repository's real schema.", tint: "text-neon-300 bg-neon-500/10" },
            ].map(({ icon: Icon, title, text, tint }) => (
              <div key={title} className="rounded-2xl border border-white/[0.06] bg-white/[0.02] p-5">
                <span className={cn("mb-3 grid h-9 w-9 place-items-center rounded-lg", tint)}><Icon className="h-[18px] w-[18px]" /></span>
                <div className="font-semibold">{title}</div>
                <p className="mt-1 text-sm leading-relaxed text-muted-foreground">{text}</p>
              </div>
            ))}
          </div>
        </section>
      </div>
    </div>
  );
}

function timeAgo(iso: string): string {
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return `${Math.floor(s / 86400)} d ago`;
}

/** "Sync" button for GitHub repos, with live progress and the last result. */
function SyncControl({ repo }: { repo: Repo }) {
  const refresh = useRefresh();
  const sync = useMutation({ mutationFn: () => api.syncRepo(repo.id), onSuccess: () => refresh.repos() });
  const s = repo.last_sync;
  const syncing = repo.status === "syncing";

  // When a sync finishes, the code may have changed: reload the file tree, files and schema.
  const [wasSyncing, setWasSyncing] = useState(syncing);
  useEffect(() => {
    if (wasSyncing && !syncing) refresh.repo(repo.id);
    setWasSyncing(syncing);
  }, [syncing]); // eslint-disable-line react-hooks/exhaustive-deps

  let note = "";
  if (syncing) note = repo.message;
  else if (s?.error) note = `Sync failed: ${s.error}`;
  else if (s?.up_to_date) note = `Up to date · checked ${timeAgo(s.at)}`;
  else if (s?.counts) {
    const c = s.counts;
    note = `Synced ${timeAgo(s.at)}: ${c.modified} changed, ${c.added} added, ${c.removed} removed · ${s.chunks_embedded} chunks re-embedded`;
  }
  const error = sync.error ? (sync.error as Error).message : null;
  return (
    <div className="sync flex min-w-0 items-center gap-2">
      {(note || error) && (
        <span className={cn("sync-note hidden max-w-xs truncate text-xs xl:inline", s?.error || error ? "text-destructive" : "text-muted-foreground")} title={note}>
          {error ?? note}
        </span>
      )}
      <Button
        variant="outline"
        size="sm"
        disabled={syncing || sync.isPending}
        title="Pull the latest commit from GitHub and re-index only the files that changed"
        onClick={() => sync.mutate()}
      >
        <RefreshCw className={cn(syncing && "animate-spin")} />
        {syncing ? `Syncing ${repo.progress}%` : "Sync"}
      </Button>
    </div>
  );
}
