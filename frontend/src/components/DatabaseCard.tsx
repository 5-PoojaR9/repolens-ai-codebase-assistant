import { FormEvent, useEffect, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, Database, Loader2, Plug, RefreshCw, Unplug } from "lucide-react";
import { api, DbDialect, Schema } from "../api";
import { keys, useDatabase, useHealth } from "../queries";
import { Alert } from "./ui/alert";
import { Button } from "./ui/button";
import { Input } from "./ui/input";
import { PasswordInput } from "./ui/password-input";
import { checkPort, checkRequired, useValidation } from "../lib/validation";
import { Label } from "./ui/label";

const DEFAULT_PORT: Record<DbDialect, number | null> = { mysql: 3306, postgres: 5432, sqlite: null };

/** Connect the repository to its real database (MySQL, PostgreSQL or a SQLite file). */
export default function DatabaseCard({ repoId, schema, onRefresh, refreshing }: {
  repoId: string;
  schema?: Schema;
  onRefresh: () => void;
  refreshing: boolean;
}) {
  const qc = useQueryClient();
  const info = useDatabase(repoId);
  const localAllowed = useHealth().data?.local_databases !== false;
  const [editing, setEditing] = useState(false);
  const [form, setForm] = useState({ dialect: "mysql" as DbDialect, host: "localhost", port: "3306", database: "", username: "", password: "" });

  // Prefill from the saved connection, or from what the project's own settings use.
  useEffect(() => {
    const c = info.data?.config ?? info.data?.suggestion;
    if (c && (localAllowed || c.dialect !== "sqlite")) setForm((f) => ({ ...f, dialect: c.dialect, host: c.host || "localhost", port: c.port ? String(c.port) : "", database: c.database, username: c.username }));
  }, [info.data, localAllowed]);

  const onSchema = (s: Schema) => {
    qc.setQueryData(keys.schema(repoId), s);
    qc.invalidateQueries({ queryKey: keys.database(repoId) });
  };
  const connect = useMutation({
    mutationFn: () => api.connectDatabase(repoId, {
      dialect: form.dialect, host: form.host, port: form.port ? Number(form.port) : null,
      database: form.database, username: form.username,
      // editing an existing connection with the password left empty keeps the saved one
      password: form.password || (info.data?.connected ? null : ""),
    }),
    onSuccess: (s) => { onSchema(s); setEditing(false); setForm((f) => ({ ...f, password: "" })); },
  });
  const disconnect = useMutation({
    mutationFn: () => api.disconnectDatabase(repoId),
    onSuccess: () => { qc.invalidateQueries({ queryKey: keys.database(repoId) }); qc.invalidateQueries({ queryKey: keys.schema(repoId) }); },
  });

  const connected = info.data?.connected;
  const cfg = info.data?.config;
  const db = schema?.database;
  const set = (k: keyof typeof form) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) =>
    setForm((f) => ({ ...f, [k]: e.target.value, ...(k === "dialect" ? { port: String(DEFAULT_PORT[e.target.value as DbDialect] ?? "") } : {}) }));
  const sqlite = form.dialect === "sqlite";
  const v = useValidation({
    database: checkRequired(form.database, sqlite ? "path to the SQLite file" : "database name"),
    host: sqlite ? null : checkRequired(form.host, "host (for example localhost)"),
    port: sqlite ? null : checkPort(form.port),
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (v.validateAll()) connect.mutate(); // problems show in a pop-up; the wrong fields turn red
  };

  if (info.isPending) return null;

  return (
    <div className="db-card mx-5 mt-4 rounded-xl border border-fg/[0.07] bg-fg/[0.02] p-3.5">
      {!editing && connected && cfg && (
        <div className="flex flex-wrap items-center gap-2 text-[13px]">
          <CheckCircle2 className="h-4 w-4 text-success" />
          <span>
            Connected to <strong className="font-mono">{cfg.database}</strong>
            {cfg.dialect !== "sqlite" && <span className="text-muted-foreground"> on {cfg.host}:{cfg.port ?? DEFAULT_PORT[cfg.dialect]} as {cfg.username || "(no user)"}</span>}
            {db?.tables !== undefined && <span className="text-muted-foreground"> · {db.tables} tables read from the database</span>}
          </span>
          <span className="ml-auto flex gap-1.5">
            <Button size="xs" variant="outline" onClick={onRefresh} disabled={refreshing}><RefreshCw className={refreshing ? "animate-spin" : ""} />Refresh</Button>
            <Button size="xs" variant="outline" onClick={() => setEditing(true)}>Edit</Button>
            <Button size="xs" variant="outline" onClick={() => disconnect.mutate()} disabled={disconnect.isPending}><Unplug />Disconnect</Button>
          </span>
          {db?.error && <Alert variant="destructive" className="w-full text-xs">The database could not be reached, so the schema below comes from the code: {db.error}</Alert>}
        </div>
      )}

      {!editing && !connected && (
        <div className="flex flex-wrap items-center gap-2 text-[13px]">
          <Database className="h-4 w-4 text-brand-600" />
          <span className="min-w-0 flex-1 text-muted-foreground">
            <strong className="text-foreground">Not connected to your database.</strong> The tables below are read from the code.
            Connect it to see the real tables and run queries on your data (read-only).
          </span>
          <Button size="xs" className="primary" onClick={() => setEditing(true)}><Plug />Connect database</Button>
        </div>
      )}

      {editing && (
        <form className="space-y-3" onSubmit={submit} noValidate>
          <div className="flex items-center gap-2 text-[13px] font-semibold"><Plug className="h-4 w-4 text-brand-600" />Connect your database</div>
          {info.data?.suggestion && !connected && (
            <p className="text-xs text-muted-foreground">Filled in from <code>{info.data.suggestion.source}</code>. Enter the password and connect.</p>
          )}
          <div className="grid gap-2.5 sm:grid-cols-2">
            <div className="grid gap-1">
              <Label htmlFor="db-type" className="text-xs">Type</Label>
              <select id="db-type" value={form.dialect} onChange={set("dialect")}
                className="h-8 rounded-md border border-input bg-background px-2 text-[13px]">
                <option value="mysql">MySQL / MariaDB</option>
                <option value="postgres">PostgreSQL</option>
                {localAllowed && <option value="sqlite">SQLite file</option>}
              </select>
            </div>
            <div className="grid gap-1">
              <Label htmlFor="db-name" className="text-xs">{form.dialect === "sqlite" ? "File path" : "Database name"}</Label>
              <Input id="db-name" className="h-8 text-[13px]" value={form.database} onChange={set("database")}
                onBlur={() => v.touch("database")} aria-invalid={!!v.error("database")}
                placeholder={form.dialect === "sqlite" ? "C:\\path\\to\\app.db" : "customer_db"} />
            </div>
            {form.dialect !== "sqlite" && (
              <>
                <div className="grid gap-1">
                  <Label htmlFor="db-host" className="text-xs">Host</Label>
                  <Input id="db-host" className="h-8 text-[13px]" value={form.host} onChange={set("host")}
                    onBlur={() => v.touch("host")} aria-invalid={!!v.error("host")} />
                </div>
                <div className="grid gap-1">
                  <Label htmlFor="db-port" className="text-xs">Port</Label>
                  <Input id="db-port" className="h-8 text-[13px]" inputMode="numeric" value={form.port} onChange={set("port")}
                    onBlur={() => v.touch("port")} aria-invalid={!!v.error("port")} />
                </div>
                <div className="grid gap-1">
                  <Label htmlFor="db-user" className="text-xs">Username</Label>
                  <Input id="db-user" className="h-8 text-[13px]" value={form.username} onChange={set("username")} autoComplete="off" />
                </div>
                <div className="grid gap-1">
                  <Label htmlFor="db-pass" className="text-xs">Password</Label>
                  <PasswordInput id="db-pass" className="h-8 text-[13px]" value={form.password} onChange={set("password")}
                    autoComplete="new-password" placeholder={connected && cfg?.has_password ? "(unchanged)" : ""} />
                </div>
              </>
            )}
          </div>
          {!localAllowed && (
            <p className="text-[11px] text-muted-foreground">
              This public demo connects only to databases on the public internet. Run RepoLens on your own
              computer to use a local database or a SQLite file.
            </p>
          )}
          <p className="text-[11px] text-muted-foreground">
            Saved for this repository with the password encrypted. RepoLens only reads: queries that would change data are refused.
          </p>
          {connect.error && <Alert variant="destructive" className="text-xs">{(connect.error as Error).message}</Alert>}
          <div className="flex gap-2">
            <Button size="sm" className="primary" disabled={connect.isPending}>
              {connect.isPending ? <><Loader2 className="animate-spin" />Connecting…</> : <><Plug />Connect</>}
            </Button>
            <Button size="sm" type="button" variant="outline" onClick={() => { setEditing(false); connect.reset(); }}>Cancel</Button>
          </div>
        </form>
      )}
    </div>
  );
}
