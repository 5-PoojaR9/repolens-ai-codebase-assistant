# RepoLens: AI Codebase Assistant

[![CI](https://github.com/5-PoojaR9/repolens-ai-codebase-assistant/actions/workflows/ci.yml/badge.svg)](https://github.com/5-PoojaR9/repolens-ai-codebase-assistant/actions/workflows/ci.yml)

Import a GitHub repository or a ZIP file and ask questions about the code in plain English.
RepoLens finds bugs, explains functions, writes documentation and unit tests, and turns
prompts into SQL. Every answer cites exact `file:line` locations that you can click.

## How it works (and why it's better than basic RAG)

```
GitHub URL / ZIP ──► fetch ──► code-aware chunker ──► local embeddings ──► ChromaDB
                                (ast / tree-sitter)    (HuggingFace MiniLM)  + BM25 index
                                                                                 │
                                       learned ranker (ML, trained on labelled   │
                                       questions) re-orders the hybrid results ◄─┘
                                                                                 │
User question ──► LangGraph agent (tool calling) ◄── tools ──────────────────────┘
                     │   search_code · find_symbol · grep · read_file · list_files · ...
                     ▼
        polish answer ──► mode checks (SQL validation / bug report check)
                     ▼
              Grounded answer with clickable file:line citations (streamed over SSE)
```

**Measured, not guessed.** On 72 hand-labelled questions over three real repositories (Python,
Java), the learned ranker puts the right code first **67%** of the time, against 39% for plain
hybrid search (cross-validated on repositories the model never saw). Answers from the full agent
contain 98% of the expected facts, and every citation points at a real file and real lines. See
[Evaluation](#evaluation).

* **Code-aware chunking.** Python is split with `ast`, and 13 other languages with
  tree-sitter. Each chunk is a whole function, method or class, with exact line numbers.
  Long definitions are split into overlapping windows.
* **Hybrid retrieval.** Vector search (ChromaDB) and BM25 keyword search are merged with
  Reciprocal Rank Fusion. The keyword search splits identifiers, so `getUserName` also
  matches `get`, `user` and `name`. Exact names and descriptive questions both work.
* **Learned ranking (machine learning).** The ~30 hybrid results are re-ordered by a
  logistic-regression model (scikit-learn) trained on hand-labelled questions. It combines 15
  features: BM25 and vector scores and ranks, whether the function name or file name matches
  the question, whether a chunk is a real definition, and whether it is a test or docs file
  (these are pushed down unless the question asks about tests or docs). The weights are stored
  as plain JSON (`backend/app/ml/ranker.json`), so serving needs no scikit-learn and no pickle,
  and ranking adds about 1 ms. `SEARCH_RANKER` in `.env` switches between `ltr` (default),
  `ltr_ce`, `rerank` and `rrf` (details in [Evaluation](#evaluation)).
* **HuggingFace models, on the CPU.** Embeddings use `all-MiniLM-L6-v2`, and an optional
  cross-encoder reranker uses `ms-marco-MiniLM-L-6-v2`. Both are downloaded from the
  HuggingFace Hub once and run through ONNX, so PyTorch is not needed.
* **Agent built with LangGraph.** Instead of guessing from a single retrieval, the LLM searches,
  greps for usages and reads the files it needs, then answers. You can watch each step in the
  UI. Two LangGraph state graphs (`backend/app/services/agent_graph.py`) run it:
  - the *tool loop*: `agent -> tools -> agent ... -> answer`, with a `final_answer` node when
    the tool budget is used up or the model keeps producing broken tool calls;
  - the *chat workflow*: `investigate -> polish -> (SQL mode: check_sql | Find bugs mode:
    check_review) -> deliver`.
  Tokens are sent with LangGraph's stream writer, so answers appear word by word (except in Find
  bugs mode, where nothing is shown until it has been checked).
* **Answer clean-up (found by the evaluation).** Models often put the citation *inside* the code
  block (`shop/api.py:12-16` as the first line of code), where it can't be clicked, and gpt-oss
  sometimes leaks a raw tool call (`<|channel|>...`) into its answer. Both are fixed before the
  answer is shown. This raised answers that cite the right file from 1/6 to 5/6.
* **Find bugs reads the code itself, part by part.** When the AI chose what to open, it read 20 lines of a
  479-line file and said the project was fine. Now a program lists the code files (login, API and database
  code first, tests left out), cuts them between functions, and the AI reviews every part
  (`services/review.py`). Each bug must quote a line that is really there. The answer says how much was read,
  counted by the program. Questions about one bug still go to the agent.
* **One button.** *Find bugs* reads the riskiest files first (a small project completely) and *Continue* reads the
  rest. The answer starts with one line ("Read 3,594 of 12,423 lines. Found 2 bugs."), then the proven bugs; what
  could not be proven is folded up under "3 to check yourself". It saves every few parts, so *Stop* is safe. A large
  project can need more than one day of Groq's free limit.
* **Same code, same report.** An AI answers a little differently each time, so the checked bugs are saved per file:
  asking again reads only new or changed files and is otherwise instant. *Check again* starts from the beginning.
* **A program disproves what it can.** "X is not defined", "x may be None" when the same line checks it, "the id may be null" for a Java `int`, and "this
  generator is never iterated" are decided without an AI (`services/disproof.py`). Only the main model may mark a
  bug as found in the code; when a smaller backup model had to check it, it says "not proven".
* **Bug reports are checked before you see them, the same for every language.** AI reviewers guess,
  so in *Find bugs* mode nothing is shown until every reported issue has been compared with the code
  (`services/review_check.py`). The checker gets the functions the claim is about, plus facts counted by
  a program ("`uuid` appears on 2 lines") and found in the other files: that page, that
  list or that password hashing may exist there (`services/elsewhere.py`). "Found in the code" needs a line that really exists in the
  file; claims the code contradicts are removed and listed under the answer with the reason; the rest
  are marked "Not proven". For SQL injection in Python, a program follows every value in the query back to
  where it was set (`services/sql_check.py`): if all of them are written in the code, the claim is removed,
  whatever the AI thinks. If the check can't run, the answer says so. A `scan_secrets` tool also
  checks every file (and `.env` and `*.pem` files) for hard-coded keys. Issues are saved to the
  **Findings** tab with a severity, a clickable location, that result, **Explain & fix** and
  **Dismiss**; duplicates are skipped when you ask again. An AI still does the judging,
  so it can be wrong: it lowers the number of false reports, it doesn't guarantee zero.
* **Invented names are marked.** In Ask, Explain and SQL answers, every function and file the AI names
  in its text is looked up in the code (`services/name_check.py`). One that isn't there gets a ⚠️ and, if
  there is one, the closest real name. This is a plain search, not another AI, and it stays quiet when it
  can't be sure (library names, inherited methods, code blocks): no false alarms on 1,630 real names from
  four test repositories.
* **Project questions start from facts.** For "what does this project do?", a program first collects what
  the README says, the libraries, the URLs and the real code files (`services/overview.py`), and the AI
  describes the project from those. Invented folders are marked with a ⚠️ too.
* **Light and dark mode** for all four colour themes, remembered in the browser.
* **Tests that are actually run.** In Tests mode the agent writes a pytest file, runs it with
  coverage through a `run_tests` tool, reads the failures, and decides for each one whether
  the *test* is wrong (it fixes it and runs again, up to 3 times) or the *code* is wrong (it
  reports the bug, with the failing test as proof). The chat shows a results card: pass/fail
  per test with tracebacks, coverage % with untested lines highlighted in the code viewer,
  every attempt, and Copy, Download and Run again buttons. On the demo repo it proved a SQL
  injection and a `NameError` with failing tests, in about 19 seconds.
* **Tests are run only for projects with Python code** (pytest). For other languages, tests are written in the
  project's own language (for Java: JUnit) and clearly marked as not run.
* **Opt-in, isolated execution.** Running tests executes the repo's code, so it is **off until
  you confirm, per repo**. Each repo gets its own virtualenv (pytest, coverage, and the
  dependencies declared in `requirements.txt` or `pyproject.toml`, without running `setup.py`).
  Each run uses a fresh copy of the source and a minimal environment with **no API keys**,
  plus a per-test timeout and a hard time limit that kills the whole process tree. This is
  process-level isolation, not a VM: the code can still reach the network and read files
  your user account can read.
* **SQL checked against the real schema.** The **Schema** tab finds the repo's tables from
  `CREATE TABLE` statements (in `.sql` files or embedded in any source file), SQLAlchemy
  models and `Table()` objects, Alembic migrations, Django models and **JPA `@Entity` classes**
  (Java/Kotlin, with Spring Boot's naming: `ServiceRecord` -> `service_record`,
  `@JoinColumn` foreign keys, `@OneToMany` lists skipped). When none of those exist, it infers tables from the SQL queries in the code, and those are clearly labelled.
  Test code is skipped (`tests/`, `src/test/`, `__tests__/`, `test_*.py`, `*Test.java`,
  `*.spec.ts` ...), so sample tables and deliberately wrong SQL in tests don't show up as real tables.
  It also detects the dialect (SQLite, PostgreSQL, MySQL or SQL Server) from drivers,
  connection strings and Spring settings (`jdbc:mysql://...`, `mysql-connector`). Every query, whether typed in the Schema tab or written by the agent
  in SQL mode, is checked in three steps:
  1. syntax in that dialect, rejecting things the lenient parser accepts, such as `SELEC * FRM t`
  2. every table and column must exist, with *did you mean* suggestions, ambiguity checks,
     and CTE and alias awareness; all problems are reported in one pass
  3. a dry run against an **empty in-memory SQLite copy** of the schema; no repo code or
     real database is touched

  **Connect your real database** (MySQL/MariaDB, PostgreSQL or a SQLite file) from the Schema
  tab: the form is prefilled from the project's own settings (e.g. `spring.datasource.url`).
  RepoLens then reads the live tables and runs your queries, showing the rows. It only reads:
  one statement at a time, only SELECT / SHOW / DESCRIBE / EXPLAIN pass the check, and the
  query still runs inside a READ ONLY transaction that is rolled back, so a write that got
  past the check fails anyway. Max 200 rows, 15 s time limit. The password is stored
  encrypted (`data/db_secret.key`) and never sent back to the browser. SQL cards in chat get a
  *Run on my database* button too.

  In SQL mode the agent calls `get_schema`, writes the query, calls `validate_sql` and fixes
  it. If the agent skips validation, the backend validates the final query itself and adds a
  warning to the answer when it fails. The agent also says when a request is impossible with
  the schema (for example, there is no `email` column) instead of inventing columns.
* **Chat history.** Every conversation is saved on the server (`data/app.db`) per user and
  repository. **+ New chat** starts a fresh one in the same repository; **History** lists the
  saved chats to reopen or delete. Chats kept in the browser by older versions are moved
  over automatically.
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
  your other sessions, and deleting your account deletes all your repositories. **Forgot password?** on the login page creates a one-time reset link (valid 30 minutes; only its hash is stored). It is emailed when SMTP is set up in `.env`, otherwise printed in the backend terminal. The reply is the same for unknown emails, so it can't be used to find out who has an account, and using the link logs out every other session.
  **Email verification:** a new account can't sign in until its owner types the 6-digit code
  emailed to them, which proves the inbox is real and theirs. The code works for 90 seconds,
  allows 5 wrong tries and is stored only as a hash; at most 5 codes per account every
  15 minutes. Changing the email asks for a code again at the next sign-in, a reset link also
  counts as proof, and an unverified sign-up can't block the real owner of that address.
  If the address doesn't exist, its mail server bounces the code email a few seconds later; the
  verify screen asks Brevo's API (`BREVO_API_KEY`) and says *"This email address doesn't seem to
  exist"* instead of waiting. Sign-ups never verified are deleted after 24 hours.
  Accounts made before this feature are kept and type a code once, at their next sign-in. Repositories
  imported before accounts existed belong to the first account created.
* **Two-factor authentication (optional).** In Account settings, turn on 2FA with an authenticator
  app (Google Authenticator, Microsoft Authenticator, Authy, ...): scan a QR code, type the first
  code, and save 10 one-time backup codes for a lost phone. Signing in then needs the password
  and the app's 6-digit code (TOTP, RFC 6238, written with Python's standard library in
  `services/twofactor.py`). The secret is stored encrypted, a code works only once, a sign-in
  allows 5 wrong codes and an account 10 every 15 minutes, and a password reset still asks for
  the code. Turning it off needs the password and a code. Turning it on signs out other devices.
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
Python 3.11+, FastAPI, LangGraph, ChromaDB, rank-bm25, tree-sitter, HuggingFace models via
fastembed/ONNX, scikit-learn (training only), Groq / Gemini / OpenAI-compatible LLMs,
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

## Run with Docker (one container)

The `Dockerfile` builds the React app, then runs the Python API, which also serves the website:
the whole app is **one server on one port**.

```powershell
docker build -t repolens .
docker run -p 7860:7860 -e GROQ_API_KEY=your-key -v repolens-data:/data repolens
```
Open http://localhost:7860. Every setting from `backend/.env` can be passed with `-e NAME=value`;
`.env` itself is never copied into the image (`.dockerignore`), so no secret ends up inside it.
`-v repolens-data:/data` keeps accounts and imported repositories when the container restarts.
In the image, running generated tests is **off** (`CODE_EXECUTION_ENABLED=false`): on a public
server anyone could import a repository, and running its code would run a stranger's code on
your server. Tests are still generated; Tests mode says they aren't run there.
Opening **local databases is off** too (`LOCAL_DATABASES_ENABLED=false`): otherwise any visitor could
use the Schema tab to open the server's own `app.db`, or reach its private network. Only MySQL and
PostgreSQL servers on the public internet can be connected there.

## CI/CD and the live demo

Every push runs [GitHub Actions](.github/workflows/ci.yml): the backend tests, a type-check and
build of the frontend, and a build of the Docker image that is started and checked. On `main`,
**only when all of that passes**, GitHub calls Render's deploy hook and **Render** builds the same
`Dockerfile` and publishes it (continuous deployment).

The live demo runs on Render's **free** plan (512 MB RAM, 0.1 CPU, no credit card). To fit it,
code search uses Google's free **Gemini embeddings** (`EMBED_PROVIDER=gemini`) instead of running the
embedding model on the server: measured at about 190 MB while importing a repository and answering.
Gemini's free plan allows 1,000 embedding requests a day. When that is used up, an import still
finishes in seconds with keyword search (BM25) only, and the project card says "keyword search only";
importing it again the next day adds search by meaning.

One-time setup:
1. Sign up at https://render.com with GitHub, then **New > Web Service**, pick this repository.
   Language **Docker**, branch `main`, instance type **Free**.
2. **Environment variables**: `GROQ_API_KEY`, `GEMINI_API_KEY`, `EMBED_PROVIDER=gemini`, the
   `SMTP_...` lines (with `SMTP_PORT=2525`: Render's free plan blocks 25, 465 and 587),
   `BREVO_API_KEY` (optional), and `APP_URL` = the service's
   `https://<name>.onrender.com` address (used in password-reset links).
3. **Settings > Build & Deploy**: Auto-Deploy **Off** (GitHub decides when to deploy), and copy
   the **Deploy Hook** URL.
4. On GitHub: **Settings > Secrets and variables > Actions > New repository secret**:
   `RENDER_DEPLOY_HOOK` = that URL.

Free services sleep after 15 minutes without visitors (the next visit takes about a minute to
wake up) and have no permanent disk: accounts and imported repositories reset on each restart or
deploy. Fine for a demo; a paid instance with a disk keeps them.

## Evaluation

Two evaluations run against repositories you have imported (`click`, `demo-buggy-shop` and
`VSM 1`). Results are written to `backend/eval/results/`.

```powershell
cd backend
pip install -r requirements-dev.txt          # adds scikit-learn
.\.venv\Scripts\python -m eval.retrieval           # code search quality (no API key needed)
.\.venv\Scripts\python -m eval.retrieval --train   # ... and retrain app/ml/ranker.json
.\.venv\Scripts\python -m eval.answers             # full agent answers, graded by an LLM judge
```

### 1. Code search (`eval/datasets/retrieval.json`)
72 questions written by reading the code, each labelled with the function(s) that answer it.
Most are plain English ("ask the user for a password without showing what they type"), some
use code names, and some ask for tests or docs. The learned ranker is scored with
**leave-one-repository-out cross-validation**: it is trained on two repositories and tested on
the third, so these numbers are for code it has never seen.

| `SEARCH_RANKER` | Method | Hit@1 | Hit@3 | Hit@5 | MRR@10 | Extra time per search |
|---|---|---|---|---|---|---|
| `rrf` | Hybrid search (BM25 + vectors, RRF) | 39% | 65% | 78% | 0.555 | 0 |
| `rerank` | + HuggingFace cross-encoder | 42% | 68% | 81% | 0.559 | ~4.4 s |
| **`ltr`** | **Learned ranker (default)** | **67%** | **81%** | **85%** | **0.746** | **~1 ms** |
| `ltr_ce` | Learned ranker + cross-encoder features | 60% | 82% | 83% | 0.712 | ~4.4 s |

Hit@k = share of questions with a correct chunk in the top k. The correct chunk is among the 30
candidates for 93% of questions, so that is the ceiling for any reranker. The cross-encoder was
trained on web search, not code, and on a laptop CPU it is slow. It helped a little on its own,
but adding it to the learned ranker made results worse, so it is off by default.

### 2. Full answers (`eval/datasets/answers.json`)
The real agent (LangGraph workflow, tools, Groq) answers Ask, Explain and Find-bugs questions
on all three repositories. An LLM judge checks each expected fact (written by reading the code),
and a script checks that every `file:line` citation points at a real file and real lines.
Find-bugs answers are graded from the chat text only, so nothing is saved to Findings.

| Metric | Result |
|---|---|
| Expected facts stated | 98% (demo-buggy-shop bug review: 6 of 7 known bugs found) |
| Answers citing the right file | 5 / 6 (1 / 6 before the answer clean-up above) |
| Citations pointing at real files and lines | 100% |

## API
| Method | Endpoint | Description |
|---|---|---|
| POST | `/api/repos/github` | `{url, branch?}`: clone and index a public GitHub repo |
| POST | `/api/repos/upload` | multipart `file`: upload and index a ZIP |
| GET | `/api/repos` / `/api/repos/{id}` | List repos / get status and progress |
| DELETE | `/api/repos/{id}` | Delete a repo and its index |
| GET | `/api/repos/{id}/tree` · `/file?path=` | Browse source files |
| POST | `/api/auth/register` · `/api/auth/login` · `/api/auth/logout` | Sign up, log in, log out (session cookie) |
| POST | `/api/auth/verify-email` · `/api/auth/resend-code` | Type the emailed 6-digit code (signs in) · send a new code |
| GET | `/api/auth/delivery-status?email=` | Did the last code reach the inbox: `bounced` / `delivered` / `pending` / `unknown` |
| POST | `/api/auth/forgot-password` · GET/POST `/api/auth/reset-password` | Send a reset link · check it · set a new password with it |
| GET / PATCH / DELETE | `/api/account` | Read, update (needs current password), delete own account and its repos |
| GET | `/api/repos/{id}/findings` | Bugs saved from Find bugs reviews |
| DELETE | `/api/repos/{id}/findings/{fid}` · `/findings` | Dismiss one finding · clear all |
| GET | `/api/repos/{id}/schema` | Discovered tables, columns, keys and dialect (`?force=true` re-scans) |
| POST | `/api/repos/{id}/sql/validate` | `{sql}`: validate SQL against the schema, including the dry run |
| GET / PUT / DELETE | `/api/repos/{id}/database` | Connected database (no password) · connect (tested first) · disconnect |
| POST | `/api/repos/{id}/sql/run` | `{sql}`: run one read-only query on the connected database (max 200 rows) |
| GET | `/api/repos/{id}/chats` | Saved chats of this repository, newest first |
| GET / PUT / DELETE | `/api/repos/{id}/chats/{chat_id}` | Open · save (`{turns}`) · delete one chat |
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
- [x] Evaluation: labelled code-search set with cross-validation, LLM-judged answer evaluation
- [x] Learned search ranker (scikit-learn), HuggingFace reranker option, LangGraph agent
- [x] JPA `@Entity` schema discovery, live database connection with read-only queries, chat history
- [x] Docker image, CI/CD with GitHub Actions, live demo on Render
- [ ] Later: git diff / PR review, desktop app
