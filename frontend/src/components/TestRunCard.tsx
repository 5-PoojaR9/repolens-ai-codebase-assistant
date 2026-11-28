import { useState } from "react";
import hljs from "highlight.js/lib/common";
import { useMutation } from "@tanstack/react-query";
import { CheckCircle2, ChevronDown, ChevronRight, Code, Copy, Download, MinusCircle, Play, TriangleAlert, XCircle } from "lucide-react";
import { api, TestRun } from "../api";
import { cn } from "../lib/utils";
import type { FileTarget } from "./FileViewer";
import { Alert } from "./ui/alert";
import { Button } from "./ui/button";

const ICON: Record<string, React.ReactNode> = {
  passed: <CheckCircle2 className="h-4 w-4 text-success" />,
  failed: <XCircle className="h-4 w-4 text-destructive" />,
  error: <TriangleAlert className="h-4 w-4 text-warning" />,
  skipped: <MinusCircle className="h-4 w-4 text-muted-foreground" />,
};
const STATUS_LABEL: Record<TestRun["status"], string> = {
  passed: "All tests passed",
  failed: "Some tests failed",
  error: "Tests could not run",
  timeout: "Timed out",
};

function summary(r: TestRun) {
  const c = r.counts;
  const parts = [`${c.passed} passed`];
  if (c.failed) parts.push(`${c.failed} failed`);
  if (c.errors) parts.push(`${c.errors} errors`);
  if (c.skipped) parts.push(`${c.skipped} skipped`);
  return parts.join(", ");
}

export default function TestRunCard({
  runs,
  repoId,
  onOpen,
}: {
  runs: TestRun[];
  repoId: string;
  onOpen: (t: FileTarget) => void;
}) {
  const [extra, setExtra] = useState<TestRun[]>([]); // manual re-runs from this card
  const all = [...runs, ...extra];
  const run = all[all.length - 1];
  const [showCode, setShowCode] = useState(false);
  const [open, setOpen] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const rerun = useMutation({
    mutationFn: () => api.runTests(repoId, { test_path: run.test_path, test_code: run.test_code, target: run.target }),
    onSuccess: (r) => setExtra((x) => [...x, r]),
  });

  const cov = run.coverage;
  const fileName = run.test_path.split("/").pop() ?? "test_generated.py";

  function download() {
    const url = URL.createObjectURL(new Blob([run.test_code], { type: "text/x-python" }));
    const a = Object.assign(document.createElement("a"), { href: url, download: fileName });
    a.click();
    URL.revokeObjectURL(url);
  }

  return (
    <div
      className={cn(
        "test-card my-3 space-y-2.5 rounded-lg border bg-card p-3 text-sm",
        run.status,
        run.status === "passed" ? "border-success/50" : run.status === "failed" ? "border-destructive/50" : "border-warning/50",
      )}
    >
      <div className="test-card-head flex flex-wrap items-center gap-x-3 gap-y-1">
        <span className="test-status flex items-center gap-1.5 font-semibold">
          {ICON[run.status === "timeout" ? "error" : run.status]} {STATUS_LABEL[run.status]}
        </span>
        <span className="text-xs text-muted-foreground">
          {summary(run)} · {run.duration_s}s · <code>{run.test_path}</code>
        </span>
      </div>

      {all.length > 1 && (
        <div className="attempts text-xs text-muted-foreground">
          Attempts:{" "}
          {all.map((r, i) => (
            <span key={r.id} className={cn("attempt", r.status, r.status === "passed" ? "text-success" : "text-destructive")}>
              #{i + 1} {r.counts.passed}/{r.counts.total}
              {i < all.length - 1 ? " → " : ""}
            </span>
          ))}
        </div>
      )}

      {cov && (
        <div className="coverage space-y-1">
          <div className="coverage-label flex flex-wrap items-center gap-2 text-xs">
            Coverage{cov.path ? <> of <code>{cov.path}</code></> : ""}: <strong>{cov.percent}%</strong>
            {cov.path && cov.missing_lines.length > 0 && (
              <Button
                variant="link"
                size="xs"
                className="link-btn h-auto p-0"
                onClick={() => onOpen({ path: cov.path!, missing: cov.missing_lines, start: cov.missing_lines[0] })}
              >
                show {cov.missing_lines.length} untested lines
              </Button>
            )}
          </div>
          <div className="coverage-bar h-1.5 overflow-hidden rounded-full bg-secondary">
            <div className="h-full bg-success" style={{ width: `${cov.percent}%` }} />
          </div>
        </div>
      )}

      <ul className="test-list divide-y rounded-md border">
        {run.tests.map((t) => {
          const key = `${t.classname}::${t.name}`;
          const bad = t.outcome === "failed" || t.outcome === "error";
          return (
            <li key={key} className={t.outcome}>
              <div
                className={cn("test-row flex items-center gap-2 px-2.5 py-1.5", bad && "cursor-pointer hover:bg-secondary")}
                onClick={() => bad && setOpen(open === key ? null : key)}
              >
                {ICON[t.outcome]}
                <span className="test-name min-w-0 flex-1 truncate font-mono text-xs">{t.name}</span>
                <span className="text-xs text-muted-foreground">{t.time.toFixed(2)}s</span>
                {bad && (open === key ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />)}
              </div>
              {bad && open === key && (
                <pre className="test-details max-h-72 overflow-auto bg-code p-2.5 text-xs">{t.message}{"\n\n"}{t.details}</pre>
              )}
            </li>
          );
        })}
        {run.tests.length === 0 && (
          <pre className="test-details max-h-72 overflow-auto bg-code p-2.5 text-xs">{run.output_tail.slice(-1500)}</pre>
        )}
      </ul>

      <div className="test-actions flex flex-wrap gap-1.5">
        <Button variant="outline" size="xs" onClick={() => setShowCode((s) => !s)}><Code />{showCode ? "Hide" : "View"} test file</Button>
        <Button
          variant="outline"
          size="xs"
          onClick={() => {
            navigator.clipboard.writeText(run.test_code).catch(() => {});
            setCopied(true);
            setTimeout(() => setCopied(false), 1200);
          }}
        >
          <Copy />{copied ? "Copied" : "Copy"}
        </Button>
        <Button variant="outline" size="xs" onClick={download}><Download />Download {fileName}</Button>
        <Button variant="outline" size="xs" onClick={() => rerun.mutate()} disabled={rerun.isPending}>
          <Play />{rerun.isPending ? "Running…" : "Run again"}
        </Button>
      </div>
      {rerun.error && <Alert variant="destructive">{(rerun.error as Error).message}</Alert>}
      {showCode && (
        <pre className="test-code max-h-96 overflow-auto rounded-md border bg-code p-3 text-xs">
          <code className="hljs" dangerouslySetInnerHTML={{ __html: hljs.highlight(run.test_code, { language: "python" }).value }} />
        </pre>
      )}
    </div>
  );
}
