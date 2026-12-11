import { useMutation } from "@tanstack/react-query";
import { Loader2, Play } from "lucide-react";
import { api, QueryResult } from "../api";
import { Alert } from "./ui/alert";
import { Button } from "./ui/button";

/** Rows returned by a read-only query on the connected database. */
export function QueryResultTable({ result }: { result: QueryResult }) {
  if (result.columns.length === 0) {
    return <p className="text-xs text-muted-foreground">The query ran ({result.duration_ms} ms) and returned no result set.</p>;
  }
  return (
    <div className="query-result space-y-1.5">
      <div className="text-xs text-muted-foreground">
        <strong className="text-foreground">{result.row_count}</strong> row{result.row_count === 1 ? "" : "s"}
        {result.truncated && " (first 200 shown)"} · {result.duration_ms} ms · read-only
      </div>
      <div className="max-h-[360px] overflow-auto rounded-lg border border-fg/[0.07]">
        <table className="w-full text-[12.5px]">
          <thead className="sticky top-0 bg-card">
            <tr>
              {result.columns.map((c, i) => (
                <th key={i} className="whitespace-nowrap border-b border-fg/[0.08] px-3 py-1.5 text-left font-mono font-semibold">{c}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {result.rows.map((row, i) => (
              <tr key={i} className="border-b border-fg/[0.04] last:border-0 hover:bg-fg/[0.02]">
                {row.map((v, j) => (
                  <td key={j} className="max-w-[320px] truncate whitespace-nowrap px-3 py-1 font-mono" title={v == null ? "NULL" : String(v)}>
                    {v == null ? <span className="text-muted-foreground/60">NULL</span> : String(v)}
                  </td>
                ))}
              </tr>
            ))}
            {result.rows.length === 0 && (
              <tr><td colSpan={result.columns.length} className="px-3 py-2 text-muted-foreground">No rows.</td></tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}

/** "Run on my database" button + results, for a query shown in chat or the Schema tab. */
export function RunQuery({ repoId, sql, label = "Run on my database" }: { repoId: string; sql: string; label?: string }) {
  const run = useMutation({ mutationFn: () => api.runSql(repoId, sql) });
  return (
    <div className="run-query space-y-2">
      <Button size="xs" variant="outline" onClick={() => run.mutate()} disabled={run.isPending || !sql.trim()}
        title="Runs the query read-only on the database connected in the Schema tab (max 200 rows)">
        {run.isPending ? <Loader2 className="animate-spin" /> : <Play />}
        {run.isPending ? "Running…" : label}
      </Button>
      {run.error && <Alert variant="destructive" className="text-xs">{(run.error as Error).message}</Alert>}
      {run.data && <QueryResultTable result={run.data} />}
    </div>
  );
}
