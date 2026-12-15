import { useState } from "react";
import hljs from "highlight.js/lib/common";
import { Check, CheckCircle2, Copy, XCircle } from "lucide-react";
import { SqlCheck } from "../api";
import { cn } from "../lib/utils";
import { Button } from "./ui/button";
import { RunQuery } from "./QueryResultTable";

const READ_ONLY = ["SELECT", "UNION", "INTERSECT", "EXCEPT"];

/** Result of validating a SQL query against the repository schema. */
export default function SqlCheckCard({ checks, repoId }: { checks: SqlCheck[]; repoId?: string }) {
  const c = checks[checks.length - 1];
  const [copied, setCopied] = useState(false);
  const html = hljs.highlight(c.formatted || c.sql, { language: "sql", ignoreIllegals: true }).value;

  return (
    <div className={cn("sql-card my-3 space-y-2 rounded-lg border bg-card p-3 text-sm", c.valid ? "valid border-success/50" : "invalid border-destructive/50")}>
      <div className="sql-card-head flex flex-wrap items-center gap-x-3 gap-y-1">
        <span className="sql-status flex items-center gap-1.5 font-semibold">
          {c.valid ? <CheckCircle2 className="h-4 w-4 text-success" /> : <XCircle className="h-4 w-4 text-destructive" />}
          {c.valid ? "Valid against the schema" : `${c.errors.length} problem${c.errors.length > 1 ? "s" : ""} found`}
        </span>
        <span className="text-xs text-muted-foreground">
          {c.dialect} · {c.statement_types.join(", ") || "SQL"}
          {c.tables_used.length > 0 && <> · tables: {c.tables_used.join(", ")}</>}
        </span>
      </div>

      {checks.length > 1 && (
        <div className="attempts text-xs text-muted-foreground">
          Checks:{" "}
          {checks.map((k, i) => (
            <span key={i} className={cn("attempt", k.valid ? "passed text-success" : "failed text-destructive")}>
              #{i + 1} {k.valid ? "valid" : `${k.errors.length} errors`}
              {i < checks.length - 1 ? " → " : ""}
            </span>
          ))}
        </div>
      )}

      {c.errors.length > 0 && (
        <ul className="sql-issues space-y-1">
          {c.errors.map((e, i) => (
            <li key={i} className="err text-red-600 dark:text-red-400">
              <span className="kind mr-1 rounded bg-destructive/20 px-1.5 py-px text-[11px] font-semibold uppercase">{e.kind}</span>
              {e.message}
              {e.line ? <span className="text-muted-foreground"> (line {e.line}, col {e.col})</span> : null}
            </li>
          ))}
        </ul>
      )}
      {(c.dry_run || c.warnings.length > 0) && (
        <ul className="sql-issues space-y-1 text-xs">
          {c.dry_run && (
            <li className={c.dry_run.ok ? "ok text-success" : "warn text-warning"}>
              {c.dry_run.ok ? "▶ Dry run passed: " : "▶ "}
              {c.dry_run.message}
            </li>
          )}
          {c.warnings.map((w, i) => (
            <li key={i} className="warn text-warning">⚠ {w}</li>
          ))}
        </ul>
      )}

      <div className="sql-code group relative">
        <Button
          variant="secondary"
          size="xs"
          className="copy-btn absolute right-2 top-2 opacity-60 group-hover:opacity-100"
          onClick={() => {
            navigator.clipboard.writeText(c.formatted || c.sql).catch(() => {});
            setCopied(true);
            setTimeout(() => setCopied(false), 1200);
          }}
        >
          {copied ? <Check /> : <Copy />}
          {copied ? "Copied" : "Copy"}
        </Button>
        <pre className="overflow-x-auto rounded-md border bg-code p-3 text-[13px]">
          <code className="hljs" dangerouslySetInnerHTML={{ __html: html }} />
        </pre>
      </div>
      {repoId && c.valid && c.statement_types.length === 1 && READ_ONLY.includes(c.statement_types[0]) && (
        <RunQuery repoId={repoId} sql={c.sql} />
      )}
    </div>
  );
}
