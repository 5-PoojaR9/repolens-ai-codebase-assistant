# RepoLens: AI Codebase Assistant

Import a GitHub repository or a ZIP file and ask questions about the code in plain English.
RepoLens finds bugs, explains functions, writes documentation and unit tests, and turns
prompts into SQL. Every answer cites exact `file:line` locations that you can click.

## How it works (and why it's better than basic RAG)

```
GitHub URL / ZIP ──► fetch ──► code-aware chunker ──► Gemini embeddings ──► ChromaDB
                                (ast / tree-sitter)                         + BM25 index
                                                                                 │
User question ──► Agent (Gemini function calling) ◄── tools ─────────────────────┘
                     │   search_code · find_symbol · grep · read_file · list_files
                     ▼
              Grounded answer with clickable file:line citations (streamed over SSE)
```

* **Code-aware chunking.** Python is split with `ast`, and 14 other languages with
  tree-sitter. Each chunk is a whole function, method or class, with exact line numbers.
  Long definitions are split into overlapping windows.
* **Hybrid retrieval.** Vector search (ChromaDB) and BM25 keyword search are merged with
  Reciprocal Rank Fusion. The keyword search splits identifiers, so `getUserName` also
  matches `get`, `user` and `name`. Exact names and descriptive questions both work.
* **Agentic tool use.** Instead of guessing from a single retrieval, the LLM searches,
  greps for usages and reads the files it needs, then answers. You can watch each step in
  the UI.
* **Findings from code reviews, the same for every language.** In *Find bugs* mode the agent
  picks the most important files, reads them, and calls a `scan_secrets` tool that checks
  every file (and `.env` and `*.pem` files) for hard-coded keys and passwords. When the answer
  finishes, every reported bug is **extracted, checked against the actual code** (claims the
  code contradicts are rejected) and saved to the **Findings** tab, which works for Python,
  Java, JavaScript and any other language. Findings have a severity, a clickable location,
  **Explain & fix** and **Dismiss**; duplicates are skipped when you ask again.
* **Tests that are actually run.** In Tests mode the agent writes a pytest file, runs it with
  coverage through a `run_tests` tool, reads the failures, and decides for each one whether
  the *test* is wrong (it fixes it and runs again, up to 3 times) or the *code* is wrong (it
  reports the bug, with the failing test as proof). The chat shows a results card: pass/fail
  per test with tracebacks, coverage % with untested lines highlighted in the code viewer,
  every attempt, and Copy, Download and Run again buttons. On the demo repo it proved a SQL
  injection and a `NameError` with failing tests, in about 19 seconds.
* **Opt-in, isolated execution.** Running tests executes the repo's code, so it is **off until
  you confirm, per repo**. Each repo gets its own virtualenv (pytest, coverage, and the
  dependencies declared in `requirements.txt` or `pyproject.toml`, without running `setup.py`).
  Each run uses a fresh copy of the source and a minimal environment with **no API keys**,
  plus a per-test timeout and a hard time limit that kills the whole process tree. This is
  process-level isolation, not a VM: the code can still reach the network and read files
  your user account can read.
* **SQL checked against the real schema.** The **Schema** tab finds the repo's tables from
  `CREATE TABLE` statements (in `.sql` files or embedded in any source file), SQLAlchemy
  models and `Table()` objects, Alembic migrations and Django models. When none of those
  exist, it infers tables from the SQL queries in the code, and those are clearly labelled.
  It also detects the dialect (SQLite, PostgreSQL, MySQL or SQL Server) from drivers and
  connection strings. Every query, whether typed in the Schema tab or written by the agent
  in SQL mode, is checked in three steps:
  1. syntax in that dialect, rejecting things the lenient parser accepts, such as `SELEC * FRM t`
  2. every table and column must exist, with *did you mean* suggestions, ambiguity checks,
     and CTE and alias awareness; all problems are reported in one pass
  3. a dry run against an **empty in-memory SQLite copy** of the schema; no repo code or
     real database is touched

  In SQL mode the agent calls `get_schema`, writes the query, calls `validate_sql` and fixes
  it. If the agent skips validation, the backend validates the final query itself and adds a
  warning to the answer when it fails. The agent also says when a request is impossible with
  the schema (for example, there is no `email` column) instead of inventing columns.
* **Streaming answers.** Tokens stream from the model over SSE and appear word by word.
  Text the model writes before deciding to call a tool is discarded, and so is text from a
  step that is retried. The frontend batches tokens and repaints about 20 times per second.
* **Incremental re-sync.** The ⟳ Sync button pulls the latest GitHub commit, fingerprints
  every file before and after, and re-embeds only added and changed files, deleting the
  vectors of removed ones. After a 3-file change only those chunks are re-embedded, not the
  whole repo. A failed pull leaves the existing index usable.
* **Downloadable docs.** Every answer has *Copy* and *Download .md*. Docs mode adds
  one-click **Generate README** and **Document &lt;open file&gt;**. When the answer wraps a
  whole document in a markdown fence, only the document is downloaded, even when it
  contains its own code blocks.
* **User accounts and private repositories.** Sign up, log in, log out, and manage your
  account (change name, email or password, or delete it). Every repository belongs to the user
  who imported it: other users don't see it in their list and get the same "not found" for it
  as for a repository that doesn't exist. Accounts live in SQLite (`data/app.db`). Passwords
  are stored only as salted `scrypt` hashes. Sessions use a random token in an httpOnly,
  SameSite=Lax cookie, and only its SHA-256 hash is stored. Changing your password logs out
  your other sessions, and deleting your account deletes all your repositories. Repositories
  imported before accounts existed belong to the first account created.
* **Task modes.** Ask, Explain, Find bugs, Docs, Tests and SQL. Each mode adds its own
  instructions to the prompt. For example, SQL mode first finds the repo's real schema.
* **Swappable LLMs, $0 to run.** Chat uses **Groq** by default (`gpt-oss-120b`, falling back
  to `gpt-oss-20b` and `qwen3.8-27b`). Gemini, Cerebras, OpenRouter, OpenAI and Ollama are
  supported too: set `LLM_PROVIDER` in `.env`. Embeddings run **locally on the CPU**
  (`all-MiniLM-L6-v2` via fastembed), so indexing has no API quota and code never leaves
  your machine.
* **Free-tier aware.** Groq's free tier allows 8k tokens per minute *per model*. When one
  model is rate-limited, the agent switches to the next one, shortens old tool outputs, and
  waits only as long as the server's `retry-after` says. Measured on `pallets/click`:
  158 files indexed in about 3 minutes on a 2-core laptop CPU; a multi-step question
  answered in about 30 seconds.

## Tech stack
Python 3.11+, FastAPI, Google Gemini (`google-genai`), ChromaDB, rank-bm25, tree-sitter,
React 18 + TypeScript + Vite, Git.

Frontend libraries:
- **React Router**: every screen has its own address (`/login`, `/repos/<id>/chat`,
  `/repos/<id>/findings`, `/repos/<id>/schema`), so Back/Forward, reload and shared links work.
- **TanStack Query**: loads and caches server data (repos, findings, schema, files), refreshes
  the repo list automatically only while something is importing/syncing, and reloads Findings
  as soon as a chat saves new ones (`src/queries.ts`).
- **Tailwind CSS + shadcn/ui**: styling (`tailwind.config.js`, `src/index.css`) and the
  button/input/dialog/tabs/card/badge components in `src/components/ui/`.

## Setup

### 1. Backend
```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env      # then put your GROQ_API_KEY in .env
uvicorn app.main:app --reload --reload-dir app --timeout-graceful-shutdown 3 --port 8000
```
`--reload-dir app` makes the server restart only when the app's own code changes, and
`--timeout-graceful-shutdown 3` stops a restart from waiting on a long chat that is still running.
Get a free Groq key at https://console.groq.com/keys. The first import downloads the local
embedding model (about 90 MB), once.
API docs: http://127.0.0.1:8000/docs

### 2. Frontend
```powershell
cd frontend
npm install
npm run dev
```
Open http://localhost:5173

### Tests (offline, no API key needed)
```powershell
cd backend
.\.venv\Scripts\python -m pytest -q
```

## API
| Method | Endpoint | Description |
|---|---|---|
| POST | `/api/repos/github` | `{url, branch?}`: clone and index a public GitHub repo |
| POST | `/api/repos/upload` | multipart `file`: upload and index a ZIP |
| GET | `/api/repos` / `/api/repos/{id}` | List repos / get status and progress |
| DELETE | `/api/repos/{id}` | Delete a repo and its index |
| GET | `/api/repos/{id}/tree` · `/file?path=` | Browse source files |
| POST | `/api/auth/register` · `/api/auth/login` · `/api/auth/logout` | Sign up, log in, log out (session cookie) |
| GET / PATCH / DELETE | `/api/account` | Read, update (needs current password), delete own account and its repos |
| GET | `/api/repos/{id}/findings` | Bugs saved from Find bugs reviews |
| DELETE | `/api/repos/{id}/findings/{fid}` · `/findings` | Dismiss one finding · clear all |
| GET | `/api/repos/{id}/schema` | Discovered tables, columns, keys and dialect (`?force=true` re-scans) |
| POST | `/api/repos/{id}/sql/validate` | `{sql}`: validate SQL against the schema, including the dry run |
| POST | `/api/repos/{id}/tests/execution` | `{enabled}`: opt in or out of running this repo's code; enabling sets up its virtualenv |
| POST | `/api/repos/{id}/tests/run` | `{test_path, test_code, target?}`: run a test file in the sandbox with coverage |
| POST | `/api/repos/{id}/sync` | Pull the latest GitHub commit and re-index only the changed files |
| POST | `/api/repos/{id}/retry` | Re-run a failed or interrupted import |
| POST | `/api/repos/{id}/chat` | `{messages, mode}`: Server-Sent Events stream of agent steps and the answer |

## Roadmap
- [x] Phase 1: import, code-aware indexing, hybrid search, agentic Q&A with citations, task modes
- [x] Phase 2: Findings tab fed by Find bugs reviews (any language), verified against the code; secrets scanner
- [x] Phase 3: generated tests are run in an opt-in sandbox with coverage, and fixed or reported as real bugs
- [x] Phase 4: schema discovery and SQL validation (syntax, tables/columns, empty-database dry run)
- [ ] Phase 4b: Prisma, TypeORM and Sequelize models; validated sample data for dry runs
- [x] Phase 5: streaming answers, incremental GitHub re-sync, downloadable docs (README / per-file)
- [x] Multiple LLM providers (Groq, Gemini, Cerebras, OpenRouter, OpenAI, Ollama) and local embeddings
- [ ] Later: git diff / PR review, evaluation harness, desktop app
