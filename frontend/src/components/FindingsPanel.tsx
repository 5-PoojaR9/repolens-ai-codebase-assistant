import { useMemo, useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { AlertTriangle, BadgeCheck, Bug, Loader2, Sparkles, Trash2, Wrench, X } from "lucide-react";
import { api, Finding, Severity } from "../api";
import { useFindings, useRefresh } from "../queries";
import { cn } from "../lib/utils";
import type { FileTarget } from "./FileViewer";
import { Alert } from "./ui/alert";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Input } from "./ui/input";

const SEVERITIES: Severity[] = ["critical", "high", "medium", "low"];
const CATEGORY_LABEL: Record<string, string> = {
  security: "Security", bug: "Bug", secret: "Secret", quality: "Code quality",
};
const MAX_ROWS = 300;
const FIND_BUGS_PROMPT = "Find the bugs in this project.";

const SEV_CHIP: Record<Severity, string> = {
  critical: "data-[on=true]:border-fuchsia-500/40 data-[on=true]:bg-gradient-to-br data-[on=true]:from-fuchsia-500/20 data-[on=true]:to-transparent data-[on=true]:text-fuchsia-300",
  high: "data-[on=true]:border-rose-500/30 data-[on=true]:bg-gradient-to-br data-[on=true]:from-rose-500/15 data-[on=true]:to-transparent data-[on=true]:text-rose-300",
  medium: "data-[on=true]:border-amber-500/30 data-[on=true]:bg-gradient-to-br data-[on=true]:from-amber-500/15 data-[on=true]:to-transparent data-[on=true]:text-amber-300",
  low: "data-[on=true]:border-sky-500/30 data-[on=true]:bg-gradient-to-br data-[on=true]:from-sky-500/15 data-[on=true]:to-transparent data-[on=true]:text-sky-300",
};
const SEV_DOT: Record<Severity, string> = {
  critical: "bg-fuchsia-400 shadow-[0_0_10px] shadow-fuchsia-400/70",
  high: "bg-rose-400 shadow-[0_0_10px] shadow-rose-400/70",
  medium: "bg-amber-400 shadow-[0_0_10px] shadow-amber-400/70",
  low: "bg-sky-400 shadow-[0_0_10px] shadow-sky-400/70",
};
const SEV_EDGE: Record<Severity, string> = {
  critical: "before:bg-fuchsia-500", high: "before:bg-rose-500", medium: "before:bg-amber-500", low: "before:bg-sky-500",
};

function explainPrompt(f: Finding): string {
  const loc = `${f.path}:${f.line}${f.end_line > f.line ? `-${f.end_line}` : ""}`;
  return (
    `An earlier code review (${f.severity} severity) reported: "${f.message}" at \`${loc}\`. ` +
    `Read the code there and tell me: (1) is this a real problem or a false positive in this ` +
    `context, and why; (2) a concrete scenario where it causes harm; (3) the fixed code.`
  );
}

/** Bugs found in "Find bugs" chats, checked against the code before they were saved. */
export default function FindingsPanel({
  repoId,
  onOpen,
  onAsk,
}: {
  repoId: string;
  onOpen: (t: FileTarget) => void;
  onAsk: (text: string) => void;
}) {
  const findings = useFindings(repoId);
  const refresh = useRefresh();
  const report = findings.data;
  const [severities, setSeverities] = useState<Set<Severity>>(new Set(SEVERITIES));
  const [category, setCategory] = useState("all");
  const [hideTests, setHideTests] = useState(true);
  const [query, setQuery] = useState("");
  const [confirmClear, setConfirmClear] = useState(false);

  const dismiss = useMutation({
    mutationFn: (id: string) => api.dismissFinding(repoId, id),
    onSuccess: () => refresh.findings(repoId),
  });
  const clear = useMutation({
    mutationFn: () => api.clearFindings(repoId),
    onSuccess: () => {
      setConfirmClear(false);
      refresh.findings(repoId);
    },
  });
  const error = (findings.error ?? dismiss.error ?? clear.error) as Error | null;

  const rows = useMemo(() => {
    if (!report) return [];
    const q = query.trim().toLowerCase();
    return report.findings.filter(
      (f) =>
        severities.has(f.severity) &&
        (category === "all" || f.category === category) &&
        !(hideTests && f.in_tests) &&
        (!q || `${f.title} ${f.message} ${f.path}`.toLowerCase().includes(q)),
    );
  }, [report, severities, category, hideTests, query]);

  const toggle = (s: Severity) =>
    setSeverities((cur) => {
      const next = new Set(cur);
      next.has(s) ? next.delete(s) : next.add(s);
      return next;
    });

  if (findings.isPending) {
    return (
      <div className="findings flex items-center gap-2 p-5 text-muted-foreground">
        <Loader2 className="h-4 w-4 animate-spin" />Loading…
      </div>
    );
  }

  if (!report || report.summary.total === 0) {
    return (
      <div className="findings flex-1 overflow-y-auto">
        <div className="findings-empty mx-auto mt-14 max-w-lg space-y-4 px-6 text-center">
          <Bug className="mx-auto h-10 w-10 text-primary" />
          <h2 className="text-xl font-semibold">No findings yet</h2>
          <p className="text-sm text-muted-foreground">
            Ask RepoLens to review this repository in <strong className="text-foreground">Find bugs</strong> mode. It reads the
            code (any language: Python, Java, JavaScript…), and every bug it reports is checked against the actual code and saved here.
          </p>
          <Button className="primary" onClick={() => onAsk(FIND_BUGS_PROMPT)}>
            <Sparkles />Find bugs in this repository
          </Button>
          {error && <Alert variant="destructive">{error.message}</Alert>}
        </div>
      </div>
    );
  }

  const s = report.summary;
  const testCount = report.findings.filter((f) => f.in_tests).length;

  return (
    <div className="findings flex min-h-0 flex-1 flex-col">
      <div className="findings-head flex flex-wrap items-center gap-2 border-b border-white/[0.06] px-5 pb-4 pt-5">
        <div className="min-w-0">
          <h2 className="text-lg font-semibold tracking-tight">Findings</h2>
          <div className="findings-meta text-xs text-muted-foreground">
            {s.total} finding{s.total > 1 ? "s" : ""} · each checked against the code
          </div>
        </div>
        <div className="flex-1" />
        <Button size="sm" className="primary" onClick={() => onAsk(FIND_BUGS_PROMPT)}><Sparkles />Find more bugs</Button>
        {!confirmClear ? (
          <Button variant="ghost" size="sm" className="text-muted-foreground" onClick={() => setConfirmClear(true)}><Trash2 />Clear all</Button>
        ) : (
          <span className="confirm-inline flex items-center gap-1.5 text-sm">
            Remove all {s.total}?
            <Button variant="destructive" size="xs" className="danger" disabled={clear.isPending} onClick={() => clear.mutate()}>
              Remove
            </Button>
            <Button variant="outline" size="xs" onClick={() => setConfirmClear(false)}>Cancel</Button>
          </span>
        )}
      </div>
      {error && <Alert variant="destructive" className="m-3 w-auto">{error.message}</Alert>}

      <div className="sev-chips grid grid-cols-2 gap-3 sm:grid-cols-4 px-5 pt-4">
        {SEVERITIES.map((sev) => (
          <button
            key={sev}
            data-on={severities.has(sev)}
            className={cn(
              "sev-chip group relative overflow-hidden rounded-xl border border-white/[0.06] bg-white/[0.02] px-4 py-3 text-left capitalize text-muted-foreground opacity-50 transition-all hover:opacity-80 data-[on=true]:opacity-100",
              sev, severities.has(sev) && "on", SEV_CHIP[sev],
            )}
            onClick={() => toggle(sev)}
            title={`Show/hide ${sev} severity`}
          >
            <span className="count block text-2xl font-bold tabular-nums text-foreground">{s[sev] ?? 0}</span>
            <span className="text-xs font-medium">{sev} severity</span>
            <span className={cn("absolute right-3 top-3 h-2 w-2 rounded-full", SEV_DOT[sev])} />
          </button>
        ))}
      </div>

      <div className="findings-filters flex flex-wrap items-center gap-3 border-b border-white/[0.06] px-5 py-3">
        <select
          className="h-8 rounded-md border border-input bg-background px-2 text-sm focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
          value={category}
          onChange={(e) => setCategory(e.target.value)}
        >
          <option value="all">All categories</option>
          {Object.entries(s.by_category).map(([c, n]) => (
            <option key={c} value={c}>{CATEGORY_LABEL[c] ?? c} ({n})</option>
          ))}
        </select>
        <label className="check flex cursor-pointer items-center gap-1.5 text-sm text-muted-foreground">
          <input type="checkbox" className="accent-primary" checked={hideTests} onChange={(e) => setHideTests(e.target.checked)} />
          Hide test code ({testCount})
        </label>
        <Input className="h-8 max-w-60 flex-1" placeholder="Filter by text or file…" value={query} onChange={(e) => setQuery(e.target.value)} />
      </div>

      <div className="findings-list flex-1 space-y-2.5 overflow-y-auto px-5 py-4">
        {rows.length === 0 && <div className="text-sm text-muted-foreground">No findings match the filters.</div>}
        {rows.slice(0, MAX_ROWS).map((f) => (
          <div
            key={f.id}
            className={cn(
              "finding relative flex gap-3 overflow-hidden rounded-xl border border-white/[0.07] bg-white/[0.025] p-4 pl-5 transition-colors hover:border-white/[0.12] hover:bg-white/[0.04]",
              "before:absolute before:inset-y-0 before:left-0 before:w-[3px]", SEV_EDGE[f.severity],
            )}
          >
            <Badge variant={f.severity} className={cn("sev-badge h-fit", f.severity)}>{f.severity}</Badge>
            <div className="finding-body min-w-0 flex-1 space-y-1.5">
              <div className="finding-title flex flex-wrap items-center gap-1.5">
                <Badge variant="secondary" className="cat">{CATEGORY_LABEL[f.category] ?? f.category}</Badge>
                {f.in_tests && <Badge variant="outline" className="cat">test code</Badge>}
                {f.confidence === "verified" && (
                  <Badge variant="success" className="verified" title={f.verification || "Checked against the code"}>
                    <BadgeCheck className="h-3 w-3" />verified
                  </Badge>
                )}
                {f.confidence === "unconfirmed" && (
                  <Badge variant="warning" className="unconfirmed" title={f.verification || "Could not be proven from the code"}>
                    <AlertTriangle className="h-3 w-3" />unconfirmed
                  </Badge>
                )}
              </div>
              <div className="finding-msg text-sm [overflow-wrap:anywhere]">{f.message}</div>
              {f.confidence === "unconfirmed" && f.verification && (
                <div className="finding-note text-xs text-muted-foreground">Check: {f.verification}</div>
              )}
              <div className="finding-actions flex flex-wrap items-center gap-2 pt-0.5">
                <button className="citation" onClick={() => onOpen({ path: f.path, start: f.line, end: f.end_line })}>
                  {f.path}:{f.line}
                </button>
                <Button variant="outline" size="xs" className="explain-btn" onClick={() => onAsk(explainPrompt(f))}>
                  <Wrench />Explain &amp; fix
                </Button>
                <Button
                  variant="ghost"
                  size="xs"
                  className="link-btn"
                  title="Remove this finding (a false alarm, or a bug you have fixed)"
                  disabled={dismiss.isPending && dismiss.variables === f.id}
                  onClick={() => dismiss.mutate(f.id)}
                >
                  <X />Dismiss
                </Button>
              </div>
            </div>
          </div>
        ))}
        {rows.length > MAX_ROWS && (
          <div className="text-sm text-muted-foreground">Showing {MAX_ROWS} of {rows.length}. Narrow the filters to see more.</div>
        )}
      </div>
    </div>
  );
}
