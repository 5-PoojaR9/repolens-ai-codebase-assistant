import { Link } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Loader2, LogOut, MessageSquare, Plus, Settings, Trash2 } from "lucide-react";
import { api, Repo, User } from "../api";
import { keys, useChats } from "../queries";
import { cn } from "../lib/utils";
import { LangDot, Logo, mainLanguage, RepoAvatar, UserAvatar } from "./brand";
import ModeToggle from "./ModeToggle";
import ThemePicker from "./ThemePicker";
import { Button } from "./ui/button";

function ago(seconds: number): string {
  const s = Math.max(0, Date.now() / 1000 - seconds);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return `${Math.floor(s / 86400)} d ago`;
}

/** Sidebar inside a repository: back to all repositories, New chat, and this repository's chat history. */
export default function Sidebar({ repoId, repo, user, chatId, draftTitle, onOpenChat, onNewChat, onAccount, onLogout }: {
  repoId: string;
  repo: Repo | null;
  user: User;
  chatId: string | null;
  draftTitle: string | null; // first question of the open chat, before it is saved
  onOpenChat: (id: string) => void;
  onNewChat: () => void;
  onAccount: () => void;
  onLogout: () => void;
}) {
  const qc = useQueryClient();
  const list = useChats(repoId);
  const chats = list.data ?? [];
  const remove = useMutation({
    mutationFn: (id: string) => api.deleteChat(repoId, id),
    onSuccess: (_, id) => {
      qc.invalidateQueries({ queryKey: keys.chats(repoId) });
      if (id === chatId) onNewChat();
    },
  });
  // The open chat is listed even before its first save, so it never "disappears".
  const unsaved = chatId && draftTitle && !chats.some((c) => c.id === chatId);

  return (
    <aside className="sidebar flex w-[272px] shrink-0 flex-col overflow-hidden border-r border-fg/[0.06]">
      <div className="flex items-center justify-between pb-3 pl-5 pr-3 pt-5">
        <Link to="/repos" className="brand flex items-center"><Logo /></Link>
        <ModeToggle />
      </div>

      <div className="px-3">
        <Link
          to="/repos"
          className="back-home flex items-center gap-1.5 rounded-lg px-2 py-1.5 text-xs font-medium text-muted-foreground transition-colors hover:bg-fg/[0.04] hover:text-foreground"
        >
          <ArrowLeft className="h-3.5 w-3.5" />All repositories
        </Link>
        {repo && (
          <div className="current-repo mt-1.5 flex items-center gap-2.5 rounded-xl border border-fg/[0.06] bg-fg/[0.02] p-2.5">
            <RepoAvatar repo={repo} />
            <div className="min-w-0">
              <div className="truncate text-[13px] font-semibold" title={repo.source}>{repo.name}</div>
              <div className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
                <LangDot lang={mainLanguage(repo)} />
                {repo.status === "ready" && <span>· {repo.file_count} files</span>}
              </div>
            </div>
          </div>
        )}
        <Button className="primary new-chat mt-3 h-9 w-full" onClick={onNewChat}>
          <Plus />New chat
        </Button>
      </div>

      <div className="flex items-center justify-between px-5 pb-1.5 pt-5">
        <span className="text-[11px] font-semibold uppercase tracking-[0.14em] text-muted-foreground">Conversations</span>
        {chats.length > 0 && <span className="rounded-full bg-fg/[0.06] px-2 py-0.5 text-[10px] font-semibold text-muted-foreground">{chats.length}</span>}
      </div>
      <ul className="chat-list flex-1 space-y-0.5 overflow-y-auto px-3 pb-3">
        {list.isPending && <li className="flex items-center gap-2 px-2 py-2 text-xs text-muted-foreground"><Loader2 className="h-3.5 w-3.5 animate-spin" />Loading…</li>}
        {unsaved && (
          <li>
            <div className="selected flex items-center gap-2 rounded-lg bg-brand-500/[0.12] px-2.5 py-2 ring-1 ring-inset ring-brand-400/25">
              <MessageSquare className="h-3.5 w-3.5 shrink-0 text-brand-600" />
              <span className="truncate text-[13px]">{draftTitle}</span>
            </div>
          </li>
        )}
        {!list.isPending && chats.length === 0 && !unsaved && (
          <li className="px-2 py-3 text-xs leading-relaxed text-muted-foreground">
            Your conversations appear here, so you can pick up where you left off.
          </li>
        )}
        {chats.map((c) => {
          const active = c.id === chatId;
          return (
            <li key={c.id}>
              <div
                role="button"
                tabIndex={0}
                title={c.title}
                onClick={() => onOpenChat(c.id)}
                onKeyDown={(e) => e.key === "Enter" && onOpenChat(c.id)}
                className={cn(
                  "chat-item group flex cursor-pointer items-center gap-2 rounded-lg px-2.5 py-2 transition-colors hover:bg-fg/[0.05] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                  active && "selected bg-brand-500/[0.12] ring-1 ring-inset ring-brand-400/25",
                )}
              >
                <MessageSquare className={cn("h-3.5 w-3.5 shrink-0", active ? "text-brand-600" : "text-muted-foreground")} />
                <div className="min-w-0 flex-1">
                  <div className="truncate text-[13px]">{c.title}</div>
                  <div className="text-[10.5px] text-muted-foreground">{ago(c.updated_at)}</div>
                </div>
                <button
                  className="rounded-md p-1 text-muted-foreground opacity-0 transition-opacity hover:bg-destructive/15 hover:text-destructive focus:opacity-100 group-hover:opacity-100"
                  title="Delete this chat"
                  aria-label={`Delete chat ${c.title}`}
                  disabled={remove.isPending}
                  onClick={(e) => { e.stopPropagation(); remove.mutate(c.id); }}
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </button>
              </div>
            </li>
          );
        })}
      </ul>

      <div className="user-strip relative m-3 flex items-center gap-2.5 rounded-xl border border-fg/[0.06] bg-fg/[0.03] p-2.5">
        <UserAvatar name={user.name} />
        <div className="min-w-0 flex-1">
          <div className="user-name truncate text-[13px] font-semibold" title={user.email}>{user.name}</div>
          <div className="truncate text-[11px] text-muted-foreground">{user.email}</div>
        </div>
        <ThemePicker fill />
        <Button variant="ghost" size="icon" className="link-btn h-8 w-8 text-muted-foreground" onClick={onAccount} title="Account settings" aria-label="Account">
          <Settings /><span className="sr-only">Account</span>
        </Button>
        <Button variant="ghost" size="icon" className="link-btn h-8 w-8 text-muted-foreground hover:text-destructive" onClick={onLogout} title="Log out" aria-label="Log out">
          <LogOut /><span className="sr-only">Log out</span>
        </Button>
      </div>
    </aside>
  );
}
