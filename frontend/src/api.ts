export type RepoStatus = "pending" | "fetching" | "indexing" | "syncing" | "ready" | "error";

export interface SyncSummary {
  at: string;
  error?: string;
  up_to_date?: boolean;
  old_commit?: string | null;
  new_commit?: string | null;
  counts?: { added: number; modified: number; removed: number };
  chunks_embedded?: number;
  full_rebuild?: boolean;
}

export interface Repo {
  id: string;
  name: string;
  source_type: "github" | "zip";
  source: string;
  status: RepoStatus;
  progress: number;
  message: string;
  error: string | null;
  file_count: number;
  chunk_count: number;
  languages: Record<string, number>;
  commit: string | null;
  allow_execution?: boolean;
  /** Imported while the embedding service's daily limit was used up: searched by keywords only. */
  keyword_only?: boolean;
  last_sync?: SyncSummary;
  test_env?: { status: "creating" | "ready" | "failed"; message: string; log?: string };
}

export interface TestCase {
  name: string;
  classname: string;
  outcome: "passed" | "failed" | "error" | "skipped";
  time: number;
  message: string;
  details: string;
}

export interface TestRun {
  id: string;
  created_at: string;
  test_path: string;
  target: string | null;
  test_code: string;
  status: "passed" | "failed" | "error" | "timeout";
  exit_code: number | null;
  duration_s: number;
  counts: { passed: number; failed: number; errors: number; skipped: number; total: number };
  tests: TestCase[];
  coverage: { path: string | null; percent: number; statements: number; missing_lines: number[] } | null;
  output_tail: string;
}

export type Mode = "ask" | "explain" | "bugs" | "docs" | "tests" | "sql";

export interface ChatMessage {
  role: "user" | "assistant";
  content: string;
}

export type AgentEvent =
  | { type: "tool_call"; name: string; args: Record<string, unknown> }
  | { type: "tool_result"; name: string; preview: string }
  | { type: "answer"; content: string }
  | { type: "token"; text: string }
  | { type: "reset" }
  | { type: "test_run"; run: TestRun }
  | { type: "sql_check"; check: SqlCheck }
  | { type: "findings_added"; count: number; titles: string[]; unconfirmed?: number;
      duplicates?: string[]; rejected?: { title: string; reason: string }[] }
  | { type: "error"; message: string }
  | { type: "done" };

/** Called when the server says the session is gone (401), so the app can show the login page. */
let onSignedOut: () => void = () => {};
export function setSignedOutHandler(fn: () => void) {
  onSignedOut = fn;
}

export interface User {
  id: string;
  name: string;
  email: string;
  created_at: number;
  verified: boolean;
  /** Two-factor authentication with an authenticator app is on. */
  two_factor?: boolean;
}

/** The password was right and 2FA is on: type the code from the authenticator app. */
export interface TwoFactorNeeded {
  two_factor_required: true;
  token: string; // opens only /api/auth/two-factor, for a few minutes
  expires_in: number;
}

export const needsTwoFactor = (r: object): r is TwoFactorNeeded => "two_factor_required" in r;

export interface TwoFactorSetup {
  secret: string;
  uri: string;
  qr_svg: string;
}

/** Sign-up, or sign-in of an account whose email is not confirmed yet: type the emailed code. */
export interface VerificationNeeded {
  verification_required: true;
  email: string;
  expires_in: number; // seconds the code works
}

export const needsVerification = (r: object): r is VerificationNeeded =>
  "verification_required" in r;

async function check<T>(res: Response): Promise<T> {
  if (res.status === 401 && !res.url.includes("/api/auth/")) onSignedOut();
  if (!res.ok) {
    let detail = res.statusText;
    try {
      detail = (await res.json()).detail ?? detail;
    } catch {
      /* not JSON */
    }
    const error = new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
    (error as Error & { status: number }).status = res.status;
    throw error;
  }
  return res.status === 204 ? (undefined as T) : res.json();
}

export type Severity = "critical" | "high" | "medium" | "low";

export interface Finding {
  id: string;
  tool: string; // "ai": saved from a Find bugs review
  rule: string;
  title: string;
  message: string;
  severity: Severity;
  category: "bug" | "security" | "quality" | "secret";
  path: string;
  line: number;
  end_line: number;
  confidence: string; // "verified" once checked against the code
  verification?: string; // the checker's reason
  url: string | null;
  in_tests: boolean;
}

export interface AnalysisReport {
  summary: { critical?: number; high: number; medium: number; low: number; total: number; by_category: Record<string, number> };
  findings: Finding[];
}

export interface SchemaColumn {
  name: string;
  type: string;
  pk: boolean;
  nullable: boolean;
  fk: string | null;
}

export interface SchemaTable {
  name: string;
  origin: "sql" | "sqlalchemy" | "alembic" | "django" | "jpa" | "database" | "inferred";
  path: string;
  line: number;
  columns: SchemaColumn[];
}

export interface Schema {
  dialect: string | null;
  dialect_reason: string;
  duration_s: number;
  tables: SchemaTable[];
  database?: { connected: boolean; name?: string; read_at?: string; tables?: number; error?: string };
}

export type DbDialect = "mysql" | "postgres" | "sqlite";

export interface DbConfig {
  dialect: DbDialect;
  host: string;
  port: number | null;
  database: string;
  username: string;
}

export interface DatabaseInfo {
  connected: boolean;
  config: (DbConfig & { has_password: boolean }) | null;
  suggestion: (DbConfig & { source: string }) | null;
}

export interface QueryResult {
  sql: string;
  columns: string[];
  rows: unknown[][];
  row_count: number;
  truncated: boolean;
  duration_ms: number;
}

export interface ChatSummary {
  id: string;
  title: string;
  turn_count: number;
  created_at: number;
  updated_at: number;
}

export interface SqlCheck {
  sql: string;
  formatted: string;
  dialect: string;
  valid: boolean;
  errors: { kind: string; message: string; line?: number; col?: number }[];
  warnings: string[];
  tables_used: string[];
  columns_used: string[];
  statement_types: string[];
  dry_run: { ok: boolean; message: string } | null;
  schema_tables: number;
}

export interface Health {
  llm_configured: boolean;
  provider: string;
  model: string;
  embeddings: string;
  email_domains?: string[]; // providers allowed at sign-up ([] = any)
  code_execution?: boolean; // false on a public demo server: tests are generated, never run
  local_databases?: boolean; // false on a public demo server: no SQLite files or private hosts
}

const json = (method: string, body: unknown): RequestInit => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

export const api = {
  // ---- accounts (the session lives in an httpOnly cookie the browser sends automatically)
  me: async (): Promise<User | null> => {
    const res = await fetch("/api/account");
    return res.status === 401 ? null : check<User>(res);
  },
  register: (name: string, email: string, password: string) =>
    fetch("/api/auth/register", json("POST", { name, email, password })).then(check<VerificationNeeded>),
  login: (email: string, password: string, remember = false) =>
    fetch("/api/auth/login", json("POST", { email, password, remember })).then(check<User | VerificationNeeded | TwoFactorNeeded>),
  verifyEmail: (email: string, code: string, remember = false) =>
    fetch("/api/auth/verify-email", json("POST", { email, code, remember })).then(check<User | TwoFactorNeeded>),
  /** Second sign-in step with 2FA on: an app code or a backup code. */
  twoFactor: (token: string, code: string) =>
    fetch("/api/auth/two-factor", json("POST", { token, code })).then(check<User & { backup_codes_left: number | null }>),
  /** Did the last code reach the inbox? "bounced" = the address doesn't exist. */
  deliveryStatus: (email: string) =>
    fetch(`/api/auth/delivery-status?email=${encodeURIComponent(email)}`)
      .then(check<{ status: "bounced" | "delivered" | "pending" | "unknown" }>),
  resendCode: (email: string) =>
    fetch("/api/auth/resend-code", json("POST", { email })).then(check<{ message: string; expires_in: number }>),
  logout: () => fetch("/api/auth/logout", { method: "POST" }).then(check<void>),
  forgotPassword: (email: string) =>
    fetch("/api/auth/forgot-password", json("POST", { email })).then(check<{ message: string }>),
  checkResetLink: (token: string) =>
    fetch(`/api/auth/reset-password?token=${encodeURIComponent(token)}`).then(check<{ valid: boolean }>),
  resetPassword: (token: string, password: string) =>
    fetch("/api/auth/reset-password", json("POST", { token, password })).then(check<User | TwoFactorNeeded>),
  updateAccount: (changes: { current_password: string; name?: string; email?: string; new_password?: string }) =>
    fetch("/api/account", json("PATCH", changes)).then(check<User>),
  deleteAccount: (password: string) =>
    fetch("/api/account", json("DELETE", { password })).then(check<void>),
  startTwoFactor: (password: string) =>
    fetch("/api/account/two-factor/setup", json("POST", { password })).then(check<TwoFactorSetup>),
  enableTwoFactor: (code: string) =>
    fetch("/api/account/two-factor/enable", json("POST", { code })).then(check<{ backup_codes: string[]; user: User }>),
  disableTwoFactor: (password: string, code: string) =>
    fetch("/api/account/two-factor/disable", json("POST", { password, code })).then(check<User>),

  health: () => fetch("/api/health").then(check<Health>),
  listRepos: () => fetch("/api/repos").then(check<Repo[]>),
  getRepo: (id: string) => fetch(`/api/repos/${id}`).then(check<Repo>),
  syncRepo: (id: string) => fetch(`/api/repos/${id}/sync`, { method: "POST" }).then(check<Repo>),
  retryRepo: (id: string) => fetch(`/api/repos/${id}/retry`, { method: "POST" }).then(check<Repo>),
  deleteRepo: (id: string) => fetch(`/api/repos/${id}`, { method: "DELETE" }).then(check<void>),
  addGithub: (url: string, branch?: string) =>
    fetch("/api/repos/github", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url, branch: branch || null }),
    }).then(check<Repo>),
  uploadZip: (file: File) => {
    const form = new FormData();
    form.append("file", file);
    return fetch("/api/repos/upload", { method: "POST", body: form }).then(check<Repo>);
  },
  getFindings: (id: string) => fetch(`/api/repos/${id}/findings`).then(check<AnalysisReport>),
  dismissFinding: (id: string, findingId: string) =>
    fetch(`/api/repos/${id}/findings/${findingId}`, { method: "DELETE" }).then(check<void>),
  clearFindings: (id: string) =>
    fetch(`/api/repos/${id}/findings`, { method: "DELETE" }).then(check<void>),
  setTestExecution: (id: string, enabled: boolean) =>
    fetch(`/api/repos/${id}/tests/execution`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled }),
    }).then(check<Repo>),
  runTests: (id: string, run: Pick<TestRun, "test_path" | "test_code" | "target">) =>
    fetch(`/api/repos/${id}/tests/run`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(run),
    }).then(check<TestRun>),
  getSchema: (id: string, force = false) =>
    fetch(`/api/repos/${id}/schema?force=${force}`).then(check<Schema>),
  validateSql: (id: string, sql: string) =>
    fetch(`/api/repos/${id}/sql/validate`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ sql }),
    }).then(check<SqlCheck>),
  getDatabase: (id: string) => fetch(`/api/repos/${id}/database`).then(check<DatabaseInfo>),
  connectDatabase: (id: string, cfg: DbConfig & { password?: string | null }) =>
    fetch(`/api/repos/${id}/database`, json("PUT", cfg)).then(check<Schema>),
  disconnectDatabase: (id: string) =>
    fetch(`/api/repos/${id}/database`, { method: "DELETE" }).then(check<void>),
  runSql: (id: string, sql: string) =>
    fetch(`/api/repos/${id}/sql/run`, json("POST", { sql })).then(check<QueryResult>),
  listChats: (id: string) => fetch(`/api/repos/${id}/chats`).then(check<ChatSummary[]>),
  getChat: (id: string, chatId: string) =>
    fetch(`/api/repos/${id}/chats/${chatId}`).then(check<ChatSummary & { turns: unknown[] }>),
  saveChat: (id: string, chatId: string, turns: unknown[]) =>
    fetch(`/api/repos/${id}/chats/${chatId}`, json("PUT", { turns })).then(check<ChatSummary>),
  deleteChat: (id: string, chatId: string) =>
    fetch(`/api/repos/${id}/chats/${chatId}`, { method: "DELETE" }).then(check<void>),
  tree: (id: string) => fetch(`/api/repos/${id}/tree`).then(check<string[]>),
  file: (id: string, path: string) =>
    fetch(`/api/repos/${id}/file?path=${encodeURIComponent(path)}`).then(
      check<{ path: string; content: string }>,
    ),
};

/** POST a chat request and invoke onEvent for each server-sent event. */
export async function streamChat(
  repoId: string,
  messages: ChatMessage[],
  mode: Mode,
  onEvent: (e: AgentEvent) => void,
  signal: AbortSignal,
): Promise<void> {
  const res = await fetch(`/api/repos/${repoId}/chat`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ messages, mode }),
    signal,
  });
  if (!res.ok || !res.body) await check(res);
  const reader = res.body!.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let idx;
    while ((idx = buffer.indexOf("\n\n")) >= 0) {
      const raw = buffer.slice(0, idx);
      buffer = buffer.slice(idx + 2);
      const data = raw
        .split("\n")
        .filter((l) => l.startsWith("data: "))
        .map((l) => l.slice(6))
        .join("\n");
      if (data) onEvent(JSON.parse(data));
    }
  }
}
