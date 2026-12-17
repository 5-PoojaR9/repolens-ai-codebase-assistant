import { useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import rehypeHighlight from "rehype-highlight";
import { useMutation } from "@tanstack/react-query";
import {
  Play,
  ArrowUp, Bot, Bug, Check, ClipboardList, Copy, Database, Download, FileText, FlaskConical, Lightbulb, Loader2,
  MessageSquare, Search, Sparkles, Square,
} from "lucide-react";
import { AgentEvent, api, ChatMessage, Mode, Repo, SqlCheck, streamChat, TestRun } from "../api";
import { useHealth, useRefresh } from "../queries";
import { cn } from "../lib/utils";
import type { FileTarget } from "./FileViewer";
import SqlCheckCard from "./SqlCheckCard";
import TestRunCard from "./TestRunCard";
import { Alert } from "./ui/alert";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Textarea } from "./ui/textarea";

export interface Step {
  name: string;
  args: Record<string, unknown>;
  preview?: string;
}

export interface QueuedPrompt {
  text: string;
  mode: Mode;
}

export interface Turn {
  role: "user" | "assistant";
  content: string;
  mode?: Mode;
  steps?: Step[];
  error?: string;
  pending?: boolean;
  testRuns?: TestRun[];
  sqlChecks?: SqlCheck[];
  draft?: string; // answer text streaming in, replaced by `content` when complete
  findingsAdded?: {
    count: number; titles: string[]; unconfirmed?: number;
    duplicates?: string[]; rejected?: { title: string; reason: string }[];
  };
}

const MODES: { id: Mode; label: string; hint: string; examples: string[] }[] = [
  { id: "ask", label: "Ask", hint: "Ask anything about the codebase",
    examples: ["What does this project do and how is it structured?"] },
  { id: "explain", label: "Explain", hint: "Explain a function, class or file",
    examples: ["Explain the main entry point step by step"] },
  { id: "bugs", label: "Find bugs", hint: "Bug, security & performance review",
    examples: ["Find the bugs in this project."] },
  { id: "docs", label: "Docs", hint: "Generate documentation",
    examples: ["Generate a README for this repository"] },
  { id: "tests", label: "Tests", hint: "Generate unit tests and run them",
    examples: ["Write unit tests for the core business logic and run them"] },
  { id: "sql", label: "SQL", hint: "Generate SQL checked against the repo's real schema",
    examples: ["Write a SQL query for the 10 most recent records with their related data"] },
];

const MODE_ICON: Record<Mode, typeof Bug> = {
  ask: MessageSquare, explain: Lightbulb, bugs: Bug, docs: FileText, tests: FlaskConical, sql: Database,
};

const CITATION =/^([\w@.\-/]+\.\w+|Dockerfile|Makefile):(\d+)(?:[-‐-–](\d+))?$/;

function toolLabel(s: Step): string {
  const a = s.args;
  switch (s.name) {
    case "search_code": return `Searching: "${a.query}"`;
    case "read_file": return `Reading ${a.path}${a.start_line ? `:${a.start_line}-${a.end_line ?? ""}` : ""}`;
    case "grep": return `Grep /${a.pattern}/${a.file_glob ? ` in ${a.file_glob}` : ""}`;
    case "find_symbol": return `Finding symbol ${a.name}`;
    case "list_files": return `Listing ${a.directory || "repository"}`;
    case "scan_secrets": return "Scanning for hard-coded secrets";
    case "run_tests": return `Running tests ${a.test_path ?? ""}`;
    case "get_schema": return `Reading database schema${a.table_filter ? ` (${a.table_filter})` : ""}`;
    case "review_code": return `Reading part ${a.part} of ${a.of}: ${a.code}`;
    case "review_wait": return `The AI's free limit per minute is used up: waiting ${a.seconds} seconds`;
    case "check_review": return "Checking every issue against the real code";
    case "validate_sql": return "Validating SQL against the schema";
    default: return `${s.name}(${JSON.stringify(a)})`;
  }
}

const FIND_BUGS = "Find the bugs in this project.";
/** In a Find bugs report with files left to read (backend: review.py); shown as the Continue button. */
const CONTINUE_HINT = "▶️ **Continue** reads the rest.";

/** A Find bugs report: the bugs, with "To check yourself" and "What was read" folded up. */
function Report({ text, onCite }: { text: string; onCite: (t: FileTarget) => void }) {
  const [main, ...folded] = text.replace(CONTINUE_HINT, "").split(/^## (?=To check yourself \(\d+\)$|What was read$)/m);
  return (
    <>
      <Markdown text={main} onCite={onCite} />
      {folded.map((part) => {
        const end = part.indexOf("\n");
        const title = part.slice(0, end).trim();
        return (
          <details key={title.replace(/\d+/, "")} className="folded mt-3 rounded-lg border border-fg/10 bg-fg/[0.02] px-3 py-2">
            <summary className="cursor-pointer select-none text-[13px] text-muted-foreground hover:text-foreground">
              {title.replace(/^To check yourself \((\d+)\)$/, "$1 to check yourself")}
            </summary>
            <div className="mt-2"><Markdown text={part.slice(end)} onCite={onCite} /></div>
          </details>
        );
      })}
    </>
  );
}

/** Where a running code review is: "Reading part 23 of 88 · 3 bugs found so far". */
function ReviewProgress({ steps }: { steps: Step[] }) {
  const at = [...steps].reverse().find((s) => s.name === "review_code");
  if (!at) return null;
  const { part, of, found } = at.args as { part: number; of: number; found: number };
  const last = steps[steps.length - 1];
  return (
    <div className="review-progress mt-4 rounded-lg border border-fg/10 bg-fg/[0.02] px-3 py-2.5 text-[13px]" role="status">
      <div className="flex items-center gap-2">
        <Loader2 className="h-3.5 w-3.5 animate-spin text-brand-600" />
        {last.name === "review_code" ? `Reading part ${part} of ${of}` : toolLabel(last)}
        {found > 0 && ` · ${found} bug${found === 1 ? "" : "s"} found so far`}
      </div>
      <div className="mt-2 h-1 overflow-hidden rounded-full bg-fg/10">
        <div className="h-full rounded-full bg-brand-500 transition-all" style={{ width: `${(100 * (part - 1)) / of}%` }} />
      </div>
    </div>
  );
}

function useCopy() {
  const [copied, setCopied] = useState(false);
  const copy = (text: string) => {
    navigator.clipboard.writeText(text).catch(() => {});
    setCopied(true);
    setTimeout(() => setCopied(false), 1200);
  };
  return { copied, copy };
}

function Markdown({ text, onCite }: { text: string; onCite: (t: FileTarget) => void }) {
  return (
    <div className="answer">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        rehypePlugins={[rehypeHighlight]}
        components={{
          code({ className, children, ...props }) {
            const raw = String(children).trim();
            const m = !className && CITATION.exec(raw);
            if (m) {
              return (
                <button className="citation" onClick={() => onCite({ path: m[1], start: +m[2], end: m[3] ? +m[3] : +m[2] })}>
                  {raw}
                </button>
              );
            }
            return <code className={className} {...props}>{children}</code>;
          },
          pre({ children }) {
            return <CodeBlock>{children}</CodeBlock>;
          },
          // Never load images from an answer: text hidden in an imported repository could make the
          // AI write an image link that sends parts of the chat to someone else's website.
          img({ alt }) {
            return <span className="text-muted-foreground">[image{alt ? `: ${alt}` : ""} not loaded]</span>;
          },
        }}
      >
        {text}
      </ReactMarkdown>
    </div>
  );
}

function CodeBlock({ children }: { children: React.ReactNode }) {
  const ref = useRef<HTMLPreElement>(null);
  const { copied, copy } = useCopy();
  return (
    <div className="code-block group relative my-3">
      <Button
        variant="secondary"
        size="xs"
        className="copy-btn absolute right-2 top-2 opacity-60 group-hover:opacity-100"
        onClick={() => copy(ref.current?.innerText ?? "")}
      >
        {copied ? <Check /> : <Copy />}
        {copied ? "Copied" : "Copy"}
      </Button>
      <pre ref={ref} className="overflow-x-auto rounded-lg border bg-code p-3.5 text-[13px] leading-relaxed">{children}</pre>
    </div>
  );
}

/** If the answer wraps one whole Markdown document in a ```markdown fence, return just that. */
function extractDocument(answer: string): string {
  // The document contains its own ``` blocks (install commands, examples), so take everything
  // from the opening ```markdown line to the LAST closing fence, not the first one.
  const open = answer.match(/^```(?:markdown|md)[^\n]*\n/m);
  if (!open || open.index === undefined) return answer;
  const start = open.index + open[0].length;
  const end = answer.lastIndexOf("\n```");
  if (end <= start) return answer;
  const doc = answer.slice(start, end);
  return doc.length > answer.length * 0.5 ? doc.trimEnd() + "\n" : answer;
}

function suggestFileName(answer: string, mode: Mode | undefined, repoName: string): string {
  const doc = extractDocument(answer);
  if (mode === "docs" && /^#\s+\S/m.test(doc) && /install|usage|getting started|setup/i.test(doc)) return "README.md";
  const heading = doc.match(/^#{1,2}\s+(.+)$/m)?.[1];
  const base = (heading ?? `${repoName}-${mode ?? "answer"}`).toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
  return `${base.slice(0, 50) || "answer"}.md`;
}

/** Copy / download an answer as Markdown. */
function AnswerActions({ turn, repoName }: { turn: Turn; repoName: string }) {
  const { copied, copy } = useCopy();
  const doc = extractDocument(turn.content);
  const name = turn.mode === "bugs" && turn.content.includes("## What was read")
    ? "bug-report.md" : suggestFileName(turn.content, turn.mode, repoName);
  return (
    <div className="answer-actions mt-2 flex flex-wrap gap-1.5">
      <Button variant="ghost" size="xs" onClick={() => copy(doc)}>
        {copied ? <Check /> : <Copy />}
        {copied ? "Copied" : "Copy"}
      </Button>
      <Button
        variant="ghost"
        size="xs"
        title={doc !== turn.content ? "Downloads the generated document only" : "Downloads the whole answer"}
        onClick={() => {
          const url = URL.createObjectURL(new Blob([doc], { type: "text/markdown" }));
          const a = Object.assign(document.createElement("a"), { href: url, download: name });
          a.click();
          URL.revokeObjectURL(url);
        }}
      >
        <Download />Download {name}
      </Button>
    </div>
  );
}

/** What happened to each issue of a Find bugs answer: saved, already there, or not saved. */
function FindingsNote({ info, onOpen }: { info: NonNullable<Turn["findingsAdded"]>; onOpen?: () => void }) {
  const dup = info.duplicates?.length ?? 0;
  const rejected = info.rejected ?? [];
  const parts = [`${info.count} new issue${info.count === 1 ? "" : "s"} saved to Findings`];
  if (info.unconfirmed) parts.push(`${info.unconfirmed} marked unconfirmed`);
  if (dup) parts.push(`${dup} already in Findings`);
  if (rejected.length) parts.push(`${rejected.length} not saved`);
  return (
    <div className="findings-saved mt-3 w-fit max-w-full rounded-lg border border-primary/40 bg-primary/10 px-3 py-2 text-[13px]">
      <div className="flex flex-wrap items-center gap-2">
        <ClipboardList className="h-4 w-4 text-primary" />
        {parts.join(" · ")}
        {onOpen && <Button variant="link" size="xs" className="link-btn h-auto p-0" onClick={onOpen}>Open Findings</Button>}
      </div>
      {rejected.length > 0 && (
        <ul className="not-saved mt-1.5 list-disc space-y-0.5 pl-6 text-xs text-muted-foreground">
          {rejected.map((r) => (
            <li key={r.title}><strong className="text-foreground">{r.title}</strong>: not saved, {r.reason}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** Only Python tests can be run (backend: testrunner.can_run_tests). */
const hasPython = (repo: Repo) => !Object.keys(repo.languages ?? {}).length || "python" in repo.languages;

/** Opt-in for running the repository's code, shown in Tests mode. */
function ExecutionBanner({ repo }: { repo: Repo }) {
  const refresh = useRefresh();
  const [confirming, setConfirming] = useState(false);
  const toggle = useMutation({
    mutationFn: (enabled: boolean) => api.setTestExecution(repo.id, enabled),
    onSuccess: () => {
      setConfirming(false);
      refresh.repos();
    },
  });
  const env = repo.test_env;
  const error = toggle.error ? <Alert variant="destructive" className="mt-2">{(toggle.error as Error).message}</Alert> : null;
  const executionAllowed = useHealth().data?.code_execution !== false;

  if (!hasPython(repo)) {
    return (
      <div className="exec-banner mb-2 flex flex-wrap items-center gap-2 rounded-lg border bg-secondary/60 px-3 py-2 text-[13px]">
        <FlaskConical className="h-4 w-4 text-primary" />
        <span>Tests are written but <strong>not run</strong>. Running them works only for Python projects.</span>
      </div>
    );
  }

  if (!executionAllowed) {
    return (
      <div className="exec-banner mb-2 flex flex-wrap items-center gap-2 rounded-lg border bg-secondary/60 px-3 py-2 text-[13px]">
        <FlaskConical className="h-4 w-4 text-primary" />
        <span>
          Tests are generated but <strong>not run</strong> on this public demo: running uploaded code is turned off
          for safety. Run RepoLens on your own computer to execute them.
        </span>
      </div>
    );
  }

  if (!repo.allow_execution) {
    return (
      <div className="exec-banner mb-2 rounded-lg border bg-secondary/60 px-3 py-2 text-[13px]">
        {!confirming ? (
          <div className="flex flex-wrap items-center gap-2">
            <FlaskConical className="h-4 w-4 text-primary" />
            <span>Tests are written but <strong>not run</strong> for this project.</span>
            <Button variant="outline" size="xs" onClick={() => setConfirming(true)}>Run them too…</Button>
          </div>
        ) : (
          <div className="exec-confirm space-y-2">
            <p>
              <strong>Run the tests on this computer?</strong> They run on a copy of your project. Harmful code could still reach
              other files here, so only say yes for code you trust.
            </p>
            <div className="flex gap-2">
              <Button size="xs" className="primary" disabled={toggle.isPending} onClick={() => toggle.mutate(true)}>
                Yes, run tests
              </Button>
              <Button variant="outline" size="xs" onClick={() => setConfirming(false)}>Cancel</Button>
            </div>
          </div>
        )}
        {error}
      </div>
    );
  }

  return (
    <div className={cn("exec-banner mb-2 flex flex-wrap items-center gap-2 rounded-lg border px-3 py-2 text-[13px]",
      env?.status === "creating" && "border-warning/60", env?.status === "failed" && "border-destructive/60")}>
      {env?.status === "creating" && <><Loader2 className="h-4 w-4 animate-spin" />Setting up test environment: {env.message}…</>}
      {env?.status === "failed" && (
        <>
          <span>Test environment setup failed: {env.message}.</span>
          <Button variant="outline" size="xs" disabled={toggle.isPending} onClick={() => toggle.mutate(true)}>Retry</Button>
        </>
      )}
      {(!env || env.status === "ready") && (
        <>
          <FlaskConical className="h-4 w-4 text-primary" />
          <span>Tests are run after they are written, and fixed if the test (not your code) is wrong.
            {env?.message && env.message !== "Ready" && ` ${env.message}`}</span>
        </>
      )}
      <Button variant="link" size="xs" className="link-btn h-auto p-0" disabled={toggle.isPending} onClick={() => toggle.mutate(false)}>
        Turn off
      </Button>
      {error}
    </div>
  );
}

export default function ChatPanel({
  repo,
  chatId,
  turns,
  setTurns,
  onCite,
  queued,
  onQueuedConsumed,
  openFile = null,
  onShowFindings,
}: {
  repo: Repo;
  chatId: string; // the conversation this panel shows (saved in the chat history)
  turns: Turn[];
  setTurns: (chatId: string, updater: (t: Turn[]) => Turn[]) => void;
  onCite: (t: FileTarget) => void;
  queued?: QueuedPrompt | null;
  onQueuedConsumed?: () => void;
  openFile?: string | null; // file currently shown in the code viewer
  onShowFindings?: () => void;
}) {
  const refresh = useRefresh();
  const update = (fn: (t: Turn[]) => Turn[]) => setTurns(chatId, fn);
  const [mode, setMode] = useState<Mode>("ask");
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const abortRef = useRef<AbortController | null>(null);
  const endRef = useRef<HTMLDivElement>(null);

  // Braces matter: newer browsers make scrollIntoView return a Promise, and React would
  // treat any returned value as a cleanup function.
  // Follow the answer only while the reader is at the end: a long review must not pull them down.
  const follow = useRef(true);
  const lastTop = useRef(0);
  useEffect(() => {
    if (follow.current) endRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [turns]);
  const onScroll = (e: React.UIEvent<HTMLDivElement>) => {
    const { scrollTop, scrollHeight, clientHeight } = e.currentTarget;
    if (scrollHeight - scrollTop - clientHeight < 80) follow.current = true;
    else if (scrollTop < lastTop.current) follow.current = false;
    lastTop.current = scrollTop;
  };
  useEffect(() => {
    return () => abortRef.current?.abort();
  }, []);

  const patchLast = (fn: (t: Turn) => Turn) =>
    update((ts) => (ts.length && ts[ts.length - 1].role === "assistant" ? [...ts.slice(0, -1), fn(ts[ts.length - 1])] : ts));

  // Requests handed over from other views (e.g. "Explain & fix" on a finding).
  const handledRef = useRef<QueuedPrompt | null>(null);
  useEffect(() => {
    if (!queued || busy || handledRef.current === queued) return;
    handledRef.current = queued; // StrictMode runs effects twice; send only once
    setMode(queued.mode);
    send(queued.text, queued.mode);
    onQueuedConsumed?.();
  }, [queued]); // eslint-disable-line react-hooks/exhaustive-deps

  async function send(text: string, useMode: Mode = mode) {
    if (!text.trim() || busy) return;
    const mode = useMode; // explicit: setMode() does not take effect until the next render
    const history: ChatMessage[] = [
      ...turns.filter((t) => !t.error && t.content).map((t) => ({ role: t.role, content: t.content.slice(0, 50_000) })),
      { role: "user", content: text.trim() },
    ];
    update((ts) => [
      ...ts,
      { role: "user", content: text.trim(), mode },
      { role: "assistant", content: "", steps: [], pending: true, mode },
    ]);
    setInput("");
    follow.current = true;
    setBusy(true);
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    // Tokens arrive hundreds per second; buffer them and repaint ~20x/s.
    let buffered = "";
    const flush = () => {
      if (!buffered) return;
      const chunk = buffered;
      buffered = "";
      patchLast((t) => ({ ...t, draft: (t.draft ?? "") + chunk }));
    };
    const timer = setInterval(flush, 50);
    try {
      await streamChat(repo.id, history.slice(-20), mode, (e: AgentEvent) => {
        if (e.type === "token") {
          buffered += e.text;
          return;
        }
        if (e.type === "reset") {
          buffered = "";
          patchLast((t) => ({ ...t, draft: "" }));
          return;
        }
        if (e.type === "answer") buffered = "";
        if (e.type === "tool_call")
          patchLast((t) => ({ ...t, steps: [...(t.steps ?? []), { name: e.name, args: e.args }] }));
        else if (e.type === "tool_result")
          patchLast((t) => {
            const steps = [...(t.steps ?? [])];
            if (steps.length) steps[steps.length - 1] = { ...steps[steps.length - 1], preview: e.preview };
            return { ...t, steps };
          });
        else if (e.type === "answer") patchLast((t) => ({ ...t, content: e.content, draft: "" }));
        else if (e.type === "test_run") patchLast((t) => ({ ...t, testRuns: [...(t.testRuns ?? []), e.run] }));
        else if (e.type === "sql_check") patchLast((t) => ({ ...t, sqlChecks: [...(t.sqlChecks ?? []), e.check] }));
        else if (e.type === "findings_added") {
          patchLast((t) => ({
            ...t,
            findingsAdded: { count: e.count, titles: e.titles, unconfirmed: e.unconfirmed, duplicates: e.duplicates, rejected: e.rejected },
          }));
          refresh.findings(repo.id); // the Findings tab shows them straight away
        } else if (e.type === "error") patchLast((t) => ({ ...t, error: e.message }));
      }, ctrl.signal);
    } catch (err) {
      if ((err as Error).name !== "AbortError") patchLast((t) => ({ ...t, error: (err as Error).message }));
    } finally {
      clearInterval(timer);
      flush();
      // If stopped mid-answer, keep what had streamed so far.
      patchLast((t) => ({ ...t, pending: false, content: t.content || t.draft || (ctrl.signal.aborted ? "*Stopped.*" : ""), draft: "" }));
      setBusy(false);
    }
  }

  const last = turns[turns.length - 1];
  const canContinue = !busy && last?.mode === "bugs" && last.content.includes(CONTINUE_HINT);
  const modes = hasPython(repo) ? MODES : MODES.map((m) => m.id !== "tests" ? m
    : { ...m, hint: "Generate unit tests", examples: ["Write unit tests for the core business logic"] });
  const current = modes.find((m) => m.id === mode)!;
  const modeLabel = (m?: Mode) => MODES.find((x) => x.id === m)?.label;

  return (
    <div className="chat flex min-h-0 flex-1 flex-col">
      <div className="messages flex-1 overflow-y-auto px-6 py-8" onScroll={onScroll}>
        {turns.length === 0 && (
          <div className="empty-chat mx-auto mt-8 max-w-2xl text-center">
            <div className="relative mx-auto mb-5 h-14 w-14">
              <div className="absolute inset-0 rounded-2xl bg-brand-500/40 blur-xl" />
              <div className="brand-gradient relative grid h-14 w-14 place-items-center rounded-2xl ring-1 ring-inset ring-white/20">
                <Sparkles className="h-6 w-6 text-white" />
              </div>
            </div>
            <h2 className="text-2xl font-medium tracking-tight sm:text-[28px]">Ask anything about <span className="text-gradient italic">{repo.name}</span></h2>
            <p className="mx-auto mt-2 max-w-lg text-sm text-muted-foreground">
              Every answer is researched in the source code and cites the exact lines it relies on.
            </p>
            <div className="examples mt-7 grid gap-2.5 text-left sm:grid-cols-2">
              {modes.map((m) => {
                const Icon = MODE_ICON[m.id];
                return (
                  <button
                    key={m.id}
                    className="group flex items-start gap-3 rounded-xl text-left border border-fg/[0.07] bg-fg/[0.02] p-3.5 text-sm transition-all hover:-translate-y-0.5 hover:border-brand-400/30 hover:bg-fg/[0.04]"
                    onClick={() => { setMode(m.id); send(m.examples[0], m.id); }}
                  >
                    <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg bg-brand-500/10 text-brand-600 ring-1 ring-inset ring-brand-400/20">
                      <Icon className="h-4 w-4" />
                    </span>
                    <span className="min-w-0">
                      <span className="tag block text-xs font-semibold text-foreground">{m.label}</span>
                      <span className="mt-0.5 block text-[13px] leading-snug text-muted-foreground group-hover:text-foreground/80">{m.examples[0]}</span>
                    </span>
                  </button>
                );
              })}
            </div>
          </div>
        )}
        <div className="mx-auto max-w-3xl space-y-7">
          {turns.map((t, i) =>
            t.role === "user" ? (
              <div key={i} className="flex justify-end gap-3">
                <div className="msg user max-w-[85%] whitespace-pre-wrap rounded-2xl rounded-tr-md border border-brand-500/20 bg-brand-500/[0.08] px-4 py-2.5 shadow-lg shadow-black/[0.07] [overflow-wrap:anywhere]">
                  {t.mode && t.mode !== "ask" && <Badge className="tag mr-2 align-[1px]">{modeLabel(t.mode)}</Badge>}
                  {t.content}
                </div>
              </div>
            ) : (
              <div key={i} className="flex gap-3.5">
                <span className="brand-gradient mt-0.5 grid h-7 w-7 shrink-0 place-items-center rounded-lg shadow-md shadow-brand-900/40 ring-1 ring-inset ring-white/20">
                  <Bot className="h-4 w-4 text-white" />
                </span>
              <div className="msg assistant min-w-0 flex-1 [overflow-wrap:anywhere]">
                {!!t.steps?.length && (
                  <details className="steps group/steps mb-3 w-fit max-w-full rounded-lg border border-fg/[0.06] bg-fg/[0.02] px-3 py-1.5 text-xs text-muted-foreground" open={t.pending && !t.steps.some((s) => s.name === "review_code")}>
                    <summary className="flex cursor-pointer select-none items-center gap-1.5">
                      {t.pending ? <Loader2 className="h-3.5 w-3.5 animate-spin text-brand-600" /> : <Search className="h-3.5 w-3.5" />}
                      {t.pending ? "Working… " : "Explored "}
                      {t.steps.length} step{t.steps.length > 1 ? "s" : ""}
                    </summary>
                    <ol className="mb-1 mt-2 space-y-1 border-l border-fg/10 pl-3">
                      {t.steps.map((s, j) => <li key={j} title={s.preview} className="truncate font-mono text-[11px]">{toolLabel(s)}</li>)}
                    </ol>
                  </details>
                )}
                {t.pending && !t.steps?.length && !t.draft && (
                  <div className="flex items-center gap-2 text-sm text-muted-foreground">
                    <span className="flex gap-1">
                      <span className="h-1.5 w-1.5 animate-bounce rounded-full bg-brand-500 [animation-delay:-0.3s]" />
                      <span className="h-1.5 w-1.5 animate-bounce rounded-full bg-brand-500 [animation-delay:-0.15s]" />
                      <span className="h-1.5 w-1.5 animate-bounce rounded-full bg-brand-500" />
                    </span>
                    Thinking
                  </div>
                )}
                {!!t.testRuns?.length && <TestRunCard runs={t.testRuns} repoId={repo.id} onOpen={onCite} />}
                {!!t.sqlChecks?.length && <SqlCheckCard checks={t.sqlChecks} repoId={repo.id} />}
                {t.content && (t.mode === "bugs" ? <Report text={t.content} onCite={onCite} /> : <Markdown text={t.content} onCite={onCite} />)}
                {t.pending && !!t.steps?.length && <ReviewProgress steps={t.steps} />}
                {t.findingsAdded && <FindingsNote info={t.findingsAdded} onOpen={onShowFindings} />}
                {t.content && !t.pending && <AnswerActions turn={t} repoName={repo.name} />}
                {canContinue && i === turns.length - 1 && (
                  <Button size="sm" className="review-next mt-3" onClick={() => send("Continue", "bugs")}><Play />Continue</Button>
                )}
                {!t.content && t.draft && (
                  <div className="streaming">
                    <Markdown text={t.draft} onCite={onCite} />
                  </div>
                )}
                {t.error && <Alert variant="destructive" className="mt-2">{t.error}</Alert>}
              </div>
              </div>
            ),
          )}
        </div>
        <div ref={endRef} />
      </div>

      <div className="composer px-4 pb-4 pt-1">
       <div className="mx-auto max-w-3xl">
        {mode === "tests" && <ExecutionBanner repo={repo} />}
        {mode === "bugs" && !busy && !canContinue && (
          <div className="quick-actions mb-2 flex flex-wrap gap-2">
            <Button variant="outline" size="sm" onClick={() => send(FIND_BUGS, "bugs")}><Bug />Find bugs in this project</Button>
          </div>
        )}
        {mode === "docs" && !busy && (
          <div className="quick-actions mb-2 flex flex-wrap gap-2">
            <Button
              variant="outline"
              size="sm"
              onClick={() =>
                send(
                  "Generate a complete README.md for this repository: overview, features, architecture, " +
                    "installation, configuration, usage examples and project structure. Base every statement " +
                    "on the code. Return the README inside one ```markdown code block.",
                  "docs",
                )
              }
            >
              <FileText />Generate README
            </Button>
            {openFile && (
              <Button
                variant="outline"
                size="sm"
                onClick={() =>
                  send(
                    `Write documentation for ${openFile}: add docstrings for every public function and class ` +
                      "in the file's existing style, and a short Markdown overview of the module with a usage example.",
                    "docs",
                  )
                }
              >
                <FileText />Document {openFile.split("/").pop()}
              </Button>
            )}
          </div>
        )}
        <div className="input-row glass rounded-2xl p-2 shadow-2xl shadow-black/[0.07] transition-colors focus-within:border-brand-400/40">
          <Textarea
            rows={2}
            className="min-h-[56px] resize-none border-0 bg-transparent px-2.5 text-[14px] shadow-none focus-visible:ring-0"
            placeholder={`${current.hint}…`}
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                send(input);
              }
            }}
          />
          <div className="flex items-center gap-2 px-1 pt-1">
            <div className="modes flex min-w-0 flex-1 flex-wrap items-center gap-1">
              {modes.map((m) => {
                const Icon = MODE_ICON[m.id];
                return (
                  <button
                    key={m.id}
                    title={m.hint}
                    onClick={() => setMode(m.id)}
                    className={cn(
                      "inline-flex items-center gap-1.5 rounded-lg px-2 py-1 text-xs font-medium transition-all",
                      m.id === mode
                        ? "active bg-brand-500/15 text-brand-700 ring-1 ring-inset ring-brand-400/30"
                        : "text-muted-foreground hover:bg-fg/[0.05] hover:text-foreground",
                    )}
                  >
                    <Icon className="hidden h-3.5 w-3.5 2xl:block" />
                    {m.label}
                  </button>
                );
              })}
            </div>
            {busy ? (
              <Button className="primary h-8 rounded-lg px-3" variant="destructive" onClick={() => abortRef.current?.abort()}>
                <Square className="fill-current" />Stop
              </Button>
            ) : (
              <Button className="primary h-8 rounded-lg px-3" onClick={() => send(input)} disabled={!input.trim()}>
                <ArrowUp />Send
              </Button>
            )}
          </div>
        </div>
        <p className="mt-2 text-center text-[11px] text-muted-foreground/70">
          Enter to send · Shift + Enter for a new line · Answers are grounded in this repository's source
        </p>
       </div>
      </div>
    </div>
  );
}
