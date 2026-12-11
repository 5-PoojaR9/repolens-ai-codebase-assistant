import { useEffect, useMemo, useRef, useState } from "react";
import hljs from "highlight.js/lib/common";
import { ArrowLeft, FileCode2, Loader2, Search } from "lucide-react";
import { langColor } from "./brand";
import { useFile } from "../queries";
import { cn } from "../lib/utils";
import { Alert } from "./ui/alert";
import { Input } from "./ui/input";

export interface FileTarget {
  path: string;
  start?: number;
  end?: number;
  missing?: number[]; // lines not executed by tests (coverage)
}

const EXT_LANG: Record<string, string> = {
  py: "python", js: "javascript", jsx: "javascript", ts: "typescript", tsx: "typescript",
  java: "java", go: "go", rs: "rust", rb: "ruby", php: "php", c: "c", h: "c", cpp: "cpp",
  cs: "csharp", kt: "kotlin", swift: "swift", scala: "scala", sql: "sql", md: "markdown",
  json: "json", yml: "yaml", yaml: "yaml", toml: "ini", html: "xml", css: "css",
  scss: "scss", sh: "bash", ps1: "powershell", xml: "xml",
};

function escapeHtml(s: string) {
  return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

export default function FileViewer({
  repoId,
  files,
  target,
  onOpen,
  onBack,
}: {
  repoId: string;
  files: string[];
  target: FileTarget | null;
  onOpen: (t: FileTarget) => void;
  onBack: () => void; // back to the file explorer
}) {
  const file = useFile(repoId, target?.path);
  const content = file.data?.content ?? null;
  const [filter, setFilter] = useState("");
  const scrollRef = useRef<HTMLDivElement>(null);

  const lines = useMemo(() => {
    if (content === null || !target) return [];
    const lang = EXT_LANG[target.path.split(".").pop()?.toLowerCase() ?? ""];
    const raw = content.split("\n");
    const highlight = lang && hljs.getLanguage(lang) && raw.length < 5000;
    return raw.map((line) => {
      if (!highlight) return escapeHtml(line);
      try {
        return hljs.highlight(line, { language: lang, ignoreIllegals: true }).value;
      } catch {
        return escapeHtml(line);
      }
    });
  }, [content, target?.path]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!target?.start || !scrollRef.current) return;
    const el = scrollRef.current.querySelector(`[data-line="${target.start}"]`);
    el?.scrollIntoView({ block: "center" });
  }, [lines, target?.start]); // eslint-disable-line react-hooks/exhaustive-deps

  // Esc goes back to the explorer (unless the user is typing somewhere).
  useEffect(() => {
    if (!target) return;
    const onKey = (e: KeyboardEvent) => {
      const el = e.target as HTMLElement;
      if (e.key === "Escape" && !["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName) && !document.querySelector("[role=dialog]")) onBack();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [target, onBack]);

  const missingSet = useMemo(() => (target?.missing ? new Set(target.missing) : null), [target]);

  const shown = filter
    ? files.filter((f) => f.toLowerCase().includes(filter.toLowerCase())).slice(0, 300)
    : files.slice(0, 300);

  if (!target) {
    return (
      <div className="file-panel flex min-h-0 min-w-0 flex-col">
        <div className="space-y-2.5 border-b border-fg/[0.06] px-4 pb-3 pt-4">
          <div className="flex items-center justify-between">
            <span className="text-[11px] font-semibold uppercase tracking-[0.12em] text-muted-foreground">Explorer</span>
            <span className="rounded-full bg-fg/[0.06] px-2 py-0.5 text-[10px] font-semibold text-muted-foreground">{files.length} files</span>
          </div>
          <div className="relative">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
            <Input className="file-filter h-8 pl-8 text-[13px]" placeholder="Search files…" value={filter} onChange={(e) => setFilter(e.target.value)} />
          </div>
        </div>
        <ul className="file-list flex-1 overflow-y-auto px-2 py-2 font-mono text-[12.5px]">
          {shown.map((f) => {
            const slash = f.lastIndexOf("/");
            return (
              <li
                key={f}
                title={f}
                className="flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-muted-foreground transition-colors hover:bg-fg/[0.05] hover:text-foreground"
                onClick={() => onOpen({ path: f })}
              >
                <FileCode2 className="h-3.5 w-3.5 shrink-0" style={{ color: langColor(EXT_LANG[f.split(".").pop()?.toLowerCase() ?? ""] ?? null) }} />
                <span className="truncate">
                  {slash >= 0 && <span className="text-muted-foreground/60">{f.slice(0, slash + 1)}</span>}
                  <span className="text-foreground/90">{f.slice(slash + 1)}</span>
                </span>
              </li>
            );
          })}
        </ul>
      </div>
    );
  }

  return (
    <div className="file-panel flex min-h-0 min-w-0 flex-col">
      <div className="file-header flex items-center gap-3 border-b border-fg/[0.06] px-4 py-2.5">
        <button
          className="back-to-files inline-flex shrink-0 items-center gap-1 rounded-md border border-fg/[0.08] bg-fg/[0.04] px-2 py-1 text-xs font-medium text-muted-foreground transition-colors hover:bg-fg/[0.08] hover:text-foreground"
          onClick={onBack}
          title="Back to all files (Esc)"
        >
          <ArrowLeft className="h-3.5 w-3.5" />Explorer
        </button>
        <span className="file-path flex min-w-0 items-center gap-1.5 rounded-md border border-fg/[0.06] bg-fg/[0.04] px-2.5 py-1 font-mono text-xs [overflow-wrap:anywhere]">
          <FileCode2 className="h-3.5 w-3.5 shrink-0 text-brand-600" />
          <span className="truncate">
            {target.path}
            <span className="text-muted-foreground">
              {target.missing
                ? ` · ${target.missing.length} lines not covered by tests`
                : target.start ? `:${target.start}${target.end ? `-${target.end}` : ""}` : ""}
            </span>
          </span>
        </span>
      </div>
      {file.error && <Alert variant="destructive" className="m-3 w-auto">{(file.error as Error).message}</Alert>}
      {file.isPending && (
        <div className="flex items-center gap-2 p-4 text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" />Loading…</div>
      )}
      <div className="code-view flex-1 overflow-auto py-2 font-mono text-[12.5px] leading-[1.55]" ref={scrollRef}>
        {lines.map((html, i) => {
          const n = i + 1;
          const miss = missingSet?.has(n);
          const hit = !missingSet && target.start && n >= target.start && n <= (target.end ?? target.start);
          return (
            <div key={n} data-line={n} className={cn("code-line flex min-w-fit", hit && "hit", miss && "miss")}>
              <span className="ln w-12 shrink-0 select-none pr-3 text-right text-muted-foreground/60">{n}</span>
              <span className="lc whitespace-pre pr-4" dangerouslySetInnerHTML={{ __html: html || " " }} />
            </div>
          );
        })}
      </div>
    </div>
  );
}
