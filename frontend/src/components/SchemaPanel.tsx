import { useMemo, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Database, KeyRound, Loader2, Play, RefreshCw, ShieldCheck, Sparkles } from "lucide-react";
import { api } from "../api";
import { keys, useSchema } from "../queries";
import DatabaseCard from "./DatabaseCard";
import { QueryResultTable } from "./QueryResultTable";
import type { FileTarget } from "./FileViewer";
import SqlCheckCard from "./SqlCheckCard";
import { Alert } from "./ui/alert";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Input } from "./ui/input";
import { Textarea } from "./ui/textarea";

const ORIGIN_LABEL: Record<string, string> = {
  sql: "CREATE TABLE",
  sqlalchemy: "SQLAlchemy model",
  alembic: "Alembic migration",
  django: "Django model",
  jpa: "JPA entity",
  database: "live database",
  inferred: "inferred from queries",
};

export default function SchemaPanel({
  repoId,
  onOpen,
  onAsk,
}: {
  repoId: string;
  onOpen: (t: FileTarget) => void;
  onAsk: (text: string) => void;
}) {
  const qc = useQueryClient();
  const schemaQuery = useSchema(repoId);
  const schema = schemaQuery.data;
  const [filter, setFilter] = useState("");
  const [sql, setSql] = useState("");

  const rescan = useMutation({
    mutationFn: () => api.getSchema(repoId, true),
    onSuccess: (s) => qc.setQueryData(keys.schema(repoId), s),
  });
  const validate = useMutation({ mutationFn: (text: string) => api.validateSql(repoId, text) });
  const run = useMutation({ mutationFn: (text: string) => api.runSql(repoId, text) });
  const error = (schemaQuery.error ?? rescan.error ?? validate.error) as Error | null;
  const runValidate = () => sql.trim() && validate.mutate(sql);
  const connected = !!schema?.database?.connected && !schema.database.error;

  const tables = useMemo(() => {
    if (!schema) return [];
    const f = filter.trim().toLowerCase();
    return schema.tables.filter(
      (t) => !f || t.name.toLowerCase().includes(f) || t.columns.some((c) => c.name.toLowerCase().includes(f)),
    );
  }, [schema, filter]);

  if (schemaQuery.isPending) {
    return (
      <div className="findings flex items-center gap-2 p-5 text-muted-foreground">
        <Loader2 className="h-4 w-4 animate-spin" />Discovering schema…
      </div>
    );
  }

  return (
    <div className="findings flex min-h-0 flex-1 flex-col overflow-y-auto">
      <div className="findings-head flex flex-wrap items-center gap-2 border-b border-fg/[0.06] px-5 pb-4 pt-5">
        <div className="findings-meta min-w-0 flex-1">
          <h2 className="text-lg font-semibold tracking-tight">Database schema</h2>
          {schema && (
            <div className="mt-0.5 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
              <span><strong className="text-foreground">{schema.tables.length}</strong> tables</span>
              <span>·</span>
              <span className="rounded-md bg-brand-500/10 px-1.5 py-0.5 font-mono text-brand-600 ring-1 ring-inset ring-brand-400/20">
                {schema.dialect ?? "generic SQL"}
              </span>
              <span className="truncate">{schema.dialect_reason}</span>
            </div>
          )}
        </div>
        <Button variant="outline" size="sm" onClick={() => rescan.mutate()} disabled={rescan.isPending}>
          <RefreshCw className={rescan.isPending ? "animate-spin" : ""} />Re-scan
        </Button>
      </div>
      {error && <Alert variant="destructive" className="m-3 w-auto">{error.message}</Alert>}
      <DatabaseCard repoId={repoId} schema={schema} onRefresh={() => rescan.mutate()} refreshing={rescan.isPending} />

      <div className="sql-box space-y-2.5 border-b border-fg/[0.06] px-5 py-4">
        <Textarea
          rows={3}
          className="font-mono text-[13px]"
          placeholder={connected
            ? "Type a SQL query and click “Run on my database” to see the rows (Ctrl+Enter checks it first), or describe a query in plain English and click “Ask RepoLens to write it”"
            : "Paste SQL to check it against this schema (Ctrl+Enter), or describe a query in plain English and click “Ask RepoLens to write it”"}
          value={sql}
          onChange={(e) => setSql(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) runValidate();
          }}
        />
        <div className="sql-box-actions flex flex-wrap gap-2">
          <Button size="sm" className="primary" onClick={runValidate} disabled={validate.isPending || !sql.trim()}>
            <ShieldCheck />{validate.isPending ? "Checking…" : "Validate SQL"}
          </Button>
          <Button
            size="sm"
            variant={connected ? "default" : "outline"}
            onClick={() => sql.trim() && run.mutate(sql)}
            disabled={!connected || run.isPending || !sql.trim()}
            title={connected ? "Run read-only on the connected database (max 200 rows)" : "Connect your database above to run queries"}
          >
            {run.isPending ? <Loader2 className="animate-spin" /> : <Play />}
            {run.isPending ? "Running…" : "Run on my database"}
          </Button>
          <Button
            variant="outline"
            size="sm"
            onClick={() => onAsk(`Write a SQL query for: ${sql.trim()}`)}
            title="Type what you need in plain English above, and RepoLens writes and validates the SQL"
            disabled={!sql.trim()}
          >
            <Sparkles />Ask RepoLens to write it
          </Button>
        </div>
        {validate.data && <SqlCheckCard checks={[validate.data]} />}
        {run.error && <Alert variant="destructive" className="text-xs">{(run.error as Error).message}</Alert>}
        {run.data && <QueryResultTable result={run.data} />}
      </div>

      <div className="findings-filters border-b border-fg/[0.06] px-5 py-3">
        <Input className="h-8 max-w-72" placeholder="Filter tables or columns…" value={filter} onChange={(e) => setFilter(e.target.value)} />
      </div>

      <div className="findings-list grid gap-3 px-5 py-4 2xl:grid-cols-2">
        {schema && schema.tables.length === 0 && (
          <div className="findings-empty mx-auto mt-6 max-w-lg space-y-3 text-center">
            <Database className="mx-auto h-9 w-9 text-primary" />
            <h3 className="text-lg font-semibold">No database schema found</h3>
            <p className="text-sm text-muted-foreground">
              No CREATE TABLE statements, JPA entities, SQLAlchemy/Django models, Alembic migrations or SQL queries were found.
              Connect your database above to read its tables, or describe your tables to RepoLens in SQL mode.
            </p>
          </div>
        )}
        {tables.map((t) => (
          <div key={t.name} className="schema-table h-fit overflow-hidden rounded-xl border border-fg/[0.07] bg-fg/[0.02] shadow-lg shadow-black/[0.07]">
            <div className="schema-table-head flex flex-wrap items-center gap-2 border-b border-fg/[0.06] bg-fg/[0.03] px-3.5 py-2.5">
              <span className="schema-name font-mono font-semibold">{t.name}</span>
              <Badge variant={t.origin === "inferred" ? "warning" : "default"} className={`origin ${t.origin}`}>
                {ORIGIN_LABEL[t.origin] ?? t.origin}
              </Badge>
              {t.path && (
                <button className="citation ml-auto" onClick={() => onOpen({ path: t.path, start: t.line, end: t.line })}>
                  {t.path}:{t.line}
                </button>
              )}
            </div>
            <div className="overflow-x-auto">
              <table className="schema-cols w-full text-[13px]">
                <tbody>
                  {t.columns.map((c) => (
                    <tr key={c.name} className="border-b border-fg/[0.04] transition-colors last:border-0 hover:bg-fg/[0.02]">
                      <td className="col-name whitespace-nowrap px-3 py-1.5 font-mono">
                        {c.pk && <KeyRound className="key mr-1 inline h-3.5 w-3.5 text-warning" aria-label="Primary key" />}
                        {c.name}
                      </td>
                      <td className="px-3 py-1.5 font-mono text-muted-foreground">{c.type === "?" ? "unknown type" : c.type}</td>
                      <td className="px-3 py-1.5 text-muted-foreground">
                        {c.pk || t.origin === "inferred" ? "" : c.nullable ? "nullable" : "not null"}
                      </td>
                      <td className="px-3 py-1.5">{c.fk && <span className="fk font-mono text-accent-foreground">→ {c.fk}</span>}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
