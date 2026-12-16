import { useCallback, useEffect, useRef, useState } from "react";
import { Link, Navigate, NavLink, Route, Routes, useLocation, useNavigate, useParams } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  Cpu, FileSearch, GitCommitHorizontal, Loader2, MessageSquare, PanelLeftOpen, PanelRightClose, PanelRightOpen, RefreshCw, SearchX, Table2,
} from "lucide-react";
import { LangDot, mainLanguage, RepoAvatar } from "./components/brand";
import { api, Repo, setSignedOutHandler, User } from "./api";
import { keys, useHealth, useMe, useRefresh, useRepos, useTree } from "./queries";
import { markSignedOut, shouldEndShortSession } from "./session";
import AccountPanel from "./components/AccountPanel";
import AuthScreen from "./components/AuthScreen";
import ResetPasswordScreen from "./components/ResetPasswordScreen";
import Sidebar from "./components/Sidebar";
import ChatPanel, { QueuedPrompt, Turn } from "./components/ChatPanel";
import Home from "./components/Home";
import FindingsPanel from "./components/FindingsPanel";
import ResizeHandle, { Closed } from "./components/ResizeHandle";
import SchemaPanel from "./components/SchemaPanel";
import FileViewer, { FileTarget } from "./components/FileViewer";
import ErrorBoundary from "./components/ErrorBoundary";
import { Alert } from "./components/ui/alert";
import { Button } from "./components/ui/button";
import { cn } from "./lib/utils";
import { repoPath, Tab, TABS } from "./routes";


// Chats are saved on the server (chat history). Before that they lived in this browser's
// storage, one per repository: those are uploaded once as history entries (see Workspace).
const legacyChatsKey = (userId: string) => `copilot.chats.v1.${userId}`;
// Which conversation is open in each repository (a per-browser convenience).
const activeChatKey = (userId: string) => `copilot.activeChat.${userId}`;

const newChatId = () =>
  Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join("");

function readJson<T>(key: string, fallback: T): T {
  try {
    const raw = localStorage.getItem(key);
    return raw ? (JSON.parse(raw) as T) : fallback;
  } catch {
    return fallback;
  }
}

function writeJson(key: string, value: unknown) {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch {
    /* storage full or unavailable */
  }
}

function loadLegacyChats(userId: string): Record<string, Turn[]> {
  const own = readJson<Record<string, Turn[]> | null>(legacyChatsKey(userId), null);
  if (own) return own;
  return readJson<Record<string, Turn[]>>("copilot.chats.v1", {}); // from before accounts existed
}

/** Routes: /login, /reset-password, /repos, /repos/:repoId/:tab. Anything else goes to the right home. */
export default function App() {
  const qc = useQueryClient();
  const me = useMe();
  const location = useLocation();
  // A sign-in without "Keep me signed in" ends when no RepoLens tab is open any more (session.ts).
  const [sessionChecked, setSessionChecked] = useState(false);
  const sessionCheckRan = useRef(false);
  useEffect(() => {
    if (me.data === undefined) return;
    if (!me.data || sessionCheckRan.current) return setSessionChecked(true);
    sessionCheckRan.current = true;
    shouldEndShortSession().then(async (end) => {
      if (end) {
        try {
          await api.logout();
        } catch {
          /* already gone */
        }
        markSignedOut();
        qc.setQueryData(keys.me, null);
      }
      setSessionChecked(true);
    });
  }, [me.data, qc]);

  useEffect(() => {
    // Any 401 (session expired, logged out elsewhere) -> forget all data and show the login page.
    setSignedOutHandler(() => {
      qc.removeQueries({ predicate: (q) => q.queryKey[0] !== "me" });
      qc.setQueryData(keys.me, null);
    });
  }, [qc]);

  if (me.isPending || (me.data && !sessionChecked)) {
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
  const [chats, setChats] = useState<Record<string, Turn[]>>({}); // loaded conversations, by chat id
  const [activeChat, setActiveChat] = useState<Record<string, string>>(() => readJson(activeChatKey(user.id), {}));
  const chatRepo = useRef<Record<string, string>>({}); // chat id -> repository id
  const dirty = useRef(new Set<string>());              // chats changed since they were last saved
  const [showAccount, setShowAccount] = useState(false);
  const [target, setTarget] = useState<FileTarget | null>(null);
  const [closed, setClosed] = useState<Closed>(null); // a pane dragged (or switched) shut
  const showLeft = useCallback(() => setClosed((c) => (c === "left" ? null : c)), []);
  const [queued, setQueued] = useState<QueuedPrompt | null>(null);

  const repo = repos.find((r) => r.id === repoId) ?? null;
  const usable = repo?.status === "ready" || repo?.status === "syncing";
  const tree = useTree(repoId ?? "", !!repo && repo.status === "ready");

  // Normalise /repos/:id and unknown tabs to /repos/:id/chat.
  useEffect(() => {
    if (repoId && tabParam !== tab) navigate(repoPath(repoId, tab), { replace: true });
  }, [repoId, tabParam, tab, navigate]);

  useEffect(() => {
    setTarget(null);
    setQueued(null);
  }, [repoId]);

  // ---- chat history
  const chatId = repoId ? activeChat[repoId] ?? null : null;
  if (repoId && chatId) chatRepo.current[chatId] = repoId;

  // Every repository has an open conversation; a new one exists only in memory until its first answer.
  const createChat = useCallback((rid: string) => {
    const id = newChatId();
    setChats((c) => ({ ...c, [id]: [] })); // new: nothing to load from the server
    setActiveChat((a) => ({ ...a, [rid]: id }));
  }, []);
  useEffect(() => {
    if (repoId && !activeChat[repoId]) createChat(repoId);
  }, [repoId, activeChat, createChat]);
  useEffect(() => writeJson(activeChatKey(user.id), activeChat), [activeChat, user.id]);

  // Load the open conversation from the server (a brand-new one is simply not found: empty).
  useEffect(() => {
    if (!repoId || !chatId || chats[chatId]) return;
    let cancelled = false;
    const done = (turns: Turn[]) => !cancelled && setChats((c) => (c[chatId] ? c : { ...c, [chatId]: turns }));
    api.getChat(repoId, chatId).then((c) => done(c.turns as Turn[]), () => done([]));
    return () => { cancelled = true; };
  }, [repoId, chatId]); // eslint-disable-line react-hooks/exhaustive-deps

  // Save changed conversations shortly after an answer finishes (never while one is streaming).
  useEffect(() => {
    const ready = [...dirty.current].filter((id) => chats[id]?.length && !chats[id].some((t) => t.pending));
    if (!ready.length) return;
    const timer = setTimeout(() => {
      for (const id of ready) {
        const rid = chatRepo.current[id];
        if (!rid) continue;
        dirty.current.delete(id);
        api.saveChat(rid, id, chats[id]).then(
          () => qc.invalidateQueries({ queryKey: keys.chats(rid) }),
          () => dirty.current.add(id), // retried on the next change
        );
      }
    }, 600);
    return () => clearTimeout(timer);
  }, [chats, qc]);

  // One-time move of chats kept in this browser (before chat history) to the server.
  useEffect(() => {
    if (!reposQuery.isSuccess) return;
    const legacy = loadLegacyChats(user.id);
    const entries = Object.entries(legacy).filter(([rid, t]) => t?.length && repos.some((r) => r.id === rid));
    const clear = () => {
      try {
        localStorage.removeItem(legacyChatsKey(user.id));
        localStorage.removeItem("copilot.chats.v1");
      } catch {
        /* unavailable */
      }
    };
    if (!entries.length) return void (Object.keys(legacy).length && clear());
    const moved: Record<string, string> = {};
    Promise.allSettled(entries.map(([rid, turns]) => {
      const id = newChatId();
      moved[rid] = id;
      return api.saveChat(rid, id, turns.filter((t) => !t.pending));
    })).then((results) => {
      if (results.every((r) => r.status === "fulfilled")) clear();
      setActiveChat((a) => ({ ...a, ...moved }));
      entries.forEach(([rid]) => qc.invalidateQueries({ queryKey: keys.chats(rid) }));
    });
  }, [reposQuery.isSuccess]); // eslint-disable-line react-hooks/exhaustive-deps

  const setTurns = useCallback((id: string, updater: (t: Turn[]) => Turn[]) => {
    dirty.current.add(id);
    setChats((c) => ({ ...c, [id]: updater(c[id] ?? []) }));
  }, []);

  // Opening a chat from the sidebar always shows the Chat tab.
  const openChat = (id: string) => {
    if (!repoId) return;
    setActiveChat((a) => ({ ...a, [repoId]: id }));
    showLeft();
    if (tab !== "chat") navigate(repoPath(repoId, "chat"));
  };
  const startNewChat = () => {
    if (!repoId) return;
    createChat(repoId);
    showLeft();
    if (tab !== "chat") navigate(repoPath(repoId, "chat"));
  };

  const openFile = useCallback((t: FileTarget) => {
    setClosed((c) => (c === "code" ? null : c));
    setTarget(t);
  }, []);

  const closeFile = useCallback(() => setTarget(null), []);

  const askInChat =(text: string, mode: QueuedPrompt["mode"]) => {
    setQueued({ text, mode });
    showLeft();
    if (repoId) navigate(repoPath(repoId, "chat"));
  };

  const logout = async () => {
    markSignedOut();
    try {
      await api.logout();
    } finally {
      qc.clear();
      qc.setQueryData(keys.me, null);
      navigate("/login", { replace: true });
    }
  };

  const accountPanel = (
    <AccountPanel
        open={showAccount}
        user={user}
        onClose={() => setShowAccount(false)}
        onDeleted={() => {
          markSignedOut();
          qc.clear();
          qc.setQueryData(keys.me, null);
          navigate("/login", { replace: true });
        }}
      />
  );

  // /repos: the home page (import + your repositories). No sidebar.
  if (!repoId) {
    return (
      <div className="app app-backdrop flex h-full overflow-hidden">
        {accountPanel}
        <Home user={user} repos={repos} loading={reposQuery.isPending} onAccount={() => setShowAccount(true)} onLogout={logout} />
      </div>
    );
  }

  // /repos/:id/...: inside one repository, with its chat history on the left.
  const draft = chatId ? chats[chatId]?.find((t) => t.role === "user")?.content : undefined;
  return (
    <div className="app app-backdrop flex h-full overflow-hidden">
      <Sidebar
        repoId={repoId}
        repo={repo}
        user={user}
        chatId={chatId}
        draftTitle={draft ? draft.replace(/\s+/g, " ").slice(0, 70) : null}
        onOpenChat={openChat}
        onNewChat={startNewChat}
        onAccount={() => setShowAccount(true)}
        onLogout={logout}
      />
      {accountPanel}
      <main className="main flex min-w-0 flex-1 flex-col">
        <ErrorBoundary resetKey={repoId}>
          {health && !health.llm_configured && (
            <Alert variant="warning" className="rounded-none border-x-0 border-t-0">
              No API key for <code>{health.provider}</code>. Add it to <code>backend/.env</code> and restart the backend.
            </Alert>
          )}

          {repoId && reposQuery.isSuccess && !repo && (
            <div className="welcome mx-auto mt-24 max-w-md space-y-4 px-6 text-center">
              <div className="mx-auto grid h-14 w-14 place-items-center rounded-2xl border border-fg/10 bg-fg/[0.03]">
                <SearchX className="h-6 w-6 text-muted-foreground" />
              </div>
              <h2 className="text-2xl font-semibold tracking-tight">Repository not found</h2>
              <p className="text-muted-foreground">It may have been deleted, or it belongs to another account.</p>
              <Button asChild variant="outline"><Link to="/repos">Back to your repositories</Link></Button>
            </div>
          )}

          {repo && !usable && (
            <div className="welcome mx-auto mt-24 w-full max-w-lg px-6">
              <div className="glass edge-light space-y-5 rounded-2xl p-7 shadow-2xl shadow-black/[0.07]">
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
                        <Loader2 className="h-4 w-4 animate-spin text-brand-600" />{repo.message}
                      </span>
                      <span className="font-mono text-xs text-foreground/80">{repo.progress}%</span>
                    </div>
                    <div className="h-2 overflow-hidden rounded-full bg-fg/[0.06]">
                      <div className="h-full rounded-full bg-brand-600 transition-all duration-500" style={{ width: `${repo.progress}%` }} />
                    </div>
                    <p className="text-xs text-muted-foreground">
                      Parsing source files into functions and classes and building the semantic search index.
                    </p>
                  </div>
                )}
              </div>
            </div>
          )}

          {repo && usable && (
            <>
              <header className="topbar flex flex-wrap items-center justify-between gap-3 border-b border-fg/[0.06] bg-page/70 px-5 py-3 backdrop-blur-xl">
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
                  <nav className="view-tabs inline-flex rounded-xl border border-fg/[0.06] bg-page/70 p-1" aria-label="Views">
                    <TabLink onClick={showLeft} to={repoPath(repo.id, "chat")} icon={<MessageSquare />} label="Chat" />
                    <TabLink onClick={showLeft} to={repoPath(repo.id, "findings")} icon={<FileSearch />} label="Findings" />
                    <TabLink onClick={showLeft} to={repoPath(repo.id, "schema")} icon={<Table2 />} label="Schema" />
                  </nav>
                </div>
                <div className="topbar-actions flex items-center gap-2">
                  {repo.source_type === "github" && <SyncControl repo={repo} />}
                  <Button variant="outline" size="sm" onClick={() => setClosed(closed ? null : "code")}>
                    {closed === "left" ? <PanelLeftOpen /> : closed ? <PanelRightOpen /> : <PanelRightClose />}
                    {closed === "left" ? `Show ${tab}` : closed ? "Show code" : "Hide code"}
                  </Button>
                </div>
              </header>
              <div className={cn(
                "workspace relative grid min-h-0 flex-1 md:grid-cols-[var(--left-width)_minmax(0,1fr)]",
                // Sizes: see ResizeHandle. Closed panes have no width; while dragging the line can go anywhere.
                closed === "left" ? "[--left-width:0%] md:[&>.pane]:invisible"
                  : closed === "code" ? "[--left-width:100%]"
                  : "[--left-width:clamp(min(280px,45%),var(--split,52%),100%-min(180px,35%))]",
                "data-[dragging]:[--left-width:var(--split)] [&[data-dragging]>.file-panel>*]:min-w-[var(--min-code)] [&[data-dragging]>.pane>*]:min-w-[var(--min-left)]",
                "[&>.file-panel]:overflow-hidden [&>.pane]:overflow-hidden",
              )}>
                {/* Chat stays mounted while another tab is shown, so a running answer is not cancelled. */}
                <div className="pane flex min-h-0 min-w-0 flex-col border-r border-fg/[0.06]" hidden={tab !== "chat"}>
                  {chatId && (
                  <ChatPanel
                    key={chatId}
                    repo={repo}
                    chatId={chatId}
                    turns={chats[chatId] ?? []}
                    setTurns={setTurns}
                    onCite={openFile}
                    queued={queued}
                    onQueuedConsumed={() => setQueued(null)}
                    openFile={target?.path ?? null}
                    onShowFindings={() => navigate(repoPath(repo.id, "findings"))}
                  />
                  )}
                </div>
                {tab === "findings" && (
                  <div className="pane flex min-h-0 min-w-0 flex-col border-r border-fg/[0.06]">
                    <FindingsPanel key={repo.id} repoId={repo.id} onOpen={openFile} onAsk={(t) => askInChat(t, "bugs")} />
                  </div>
                )}
                {tab === "schema" && (
                  <div className="pane flex min-h-0 min-w-0 flex-col border-r border-fg/[0.06]">
                    <SchemaPanel key={repo.id} repoId={repo.id} onOpen={openFile} onAsk={(t) => askInChat(t, "sql")} />
                  </div>
                )}
                {closed !== "code" && (
                  <FileViewer repoId={repo.id} files={tree.data ?? []} target={target} onOpen={setTarget} onBack={closeFile} />
                )}
                <ResizeHandle closed={closed} onClosed={setClosed} />
              </div>
            </>
          )}
        </ErrorBoundary>
      </main>
    </div>
  );
}

function TabLink({ to, icon, label, onClick }: { to: string; icon: React.ReactNode; label: string; onClick: () => void }) {
  return (
    <NavLink
      to={to}
      onClick={onClick}
      className={({ isActive }) =>
        cn(
          "inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-[13px] font-medium transition-all [&_svg]:size-4",
          isActive
            ? "active bg-fg/[0.08] text-foreground shadow-sm ring-1 ring-inset ring-fg/10 [&_svg]:text-brand-600"
            : "text-muted-foreground hover:text-foreground",
        )
      }
    >
      {icon}
      {label}
    </NavLink>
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
