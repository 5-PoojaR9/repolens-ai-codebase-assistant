"""FastAPI entry point for RepoLens."""
from __future__ import annotations

import json
import logging
import os
import queue
import tempfile
import sys
import threading
import time
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.config import settings
from app.services.agent import run_chat
from app.services.analysis import AnalysisManager
from app.services.auth import (CHALLENGE_SECONDS, CODE_SECONDS, SESSION_SECONDS, SHORT_SESSION_SECONDS,
                               AuthError, UserStore)
from app.services.chats import ChatError, ChatStore
from app.services.livedb import DbConfig, DbError, LiveDbManager, suggest_config
from app.services.bounces import delivery_status
from app.services.mailer import send_password_reset, send_verification_code
from app.services.sqlschema import SchemaManager, validate_sql
from app.services.sync import sync_repo
from app.services.testrunner import ExecutionDisabled, TestRunner, can_run_tests
from app.services.indexer import IndexManager
from app.services.llm import (
    LLMConfigError, Message, active_models, chat_configured, describe_error, get_provider,
)
from app.services.repo_store import RepoError, now_iso, store

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("repolens")

app = FastAPI(title="RepoLens", version="0.1.0")
app.add_middleware(
    CORSMiddleware, allow_origins=settings.cors_origins,
    allow_methods=["*"], allow_headers=["*"],
)
indexes = IndexManager(store)
analysis = AnalysisManager(store)
runner = TestRunner(store)
live_db = LiveDbManager(store, settings.data_dir)
schemas = SchemaManager(store, live_db)
users = UserStore(settings.data_dir / "app.db")
chats = ChatStore(settings.data_dir / "app.db")


# ------------------------------------------------------------------ schemas
class GithubRequest(BaseModel):
    url: str
    branch: str | None = None


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=50_000)


class ChatRequest(BaseModel):
    messages: list[ChatMessage] = Field(min_length=1, max_length=40)
    mode: Literal["ask", "explain", "bugs", "docs", "tests", "sql"] = "ask"


# ------------------------------------------------------------------ helpers
def _provider():
    try:
        return get_provider()
    except LLMConfigError as e:
        raise HTTPException(503, str(e)) from e


SESSION_COOKIE = "repolens_session"


def current_user(request: Request) -> dict:
    """The logged-in user (from the session cookie), or 401 so the frontend shows the login page."""
    user = users.user_for_token(request.cookies.get(SESSION_COOKIE))
    if user is None:
        raise HTTPException(401, "Please log in.")
    return user


def _meta_or_404(repo_id: str, user: dict) -> dict:
    """The repository, if it exists AND belongs to this user. Someone else's repository gets the
    same 404 as a missing one, so its existence is not revealed."""
    try:
        meta = store.get(repo_id)
    except RepoError:
        meta = None
    if meta is None or meta.get("owner_id") != user["id"]:
        raise HTTPException(404, "Repository not found")
    return meta


def _delete_repo_data(repo_id: str) -> None:
    indexes.delete(repo_id)
    chats.delete_repo(repo_id)
    store.delete(repo_id)


def _ingest(repo_id: str, fetch) -> None:
    """Background pipeline: fetch source -> chunk -> embed -> ready."""
    def progress(pct: int, msg: str) -> None:
        store.update(repo_id, progress=pct, message=msg)

    try:
        provider = get_provider()
        store.update(repo_id, status="fetching", progress=1, message="Fetching source", error=None)
        commit = fetch()
        # `fetched` lets an interrupted run resume from indexing instead of re-downloading.
        store.update(repo_id, status="indexing", progress=5, message="Parsing files",
                     commit=commit, fetched=True)
        stats = indexes.build(repo_id, provider, progress)
        store.update(repo_id, status="ready", progress=100, message="Ready", **stats)
        log.info("Indexed %s: %s", repo_id, stats)
    except Exception as e:
        log.exception("Ingestion failed for %s", repo_id)
        store.update(repo_id, status="error", message="Failed", error=str(e)[:1000])


def _start(repo_id: str, fetch) -> None:
    threading.Thread(target=_ingest, args=(repo_id, fetch), daemon=True).start()


def _restart_ingestion(meta: dict) -> bool:
    """Re-run ingestion for an interrupted or failed repo. Returns False if impossible."""
    repo_id = meta["id"]
    src = store.source_dir(repo_id)
    if meta.get("fetched") and src.is_dir() and any(src.iterdir()):
        _start(repo_id, lambda: meta.get("commit"))  # source is complete: index only
        return True
    if meta["source_type"] == "github":
        def fetch():
            store.clear_source(repo_id)  # remove any half-finished clone
            return store.clone_github(repo_id, meta["source"], meta.get("branch"))

        _start(repo_id, fetch)
        return True
    return False  # an interrupted ZIP upload no longer has its archive


# Ingestion runs in background threads, so a server restart (e.g. --reload) interrupts it.
# Resume anything unfinished instead of leaving it broken.
for _meta in store.list():
    if _meta["status"] not in ("ready", "error"):
        if _restart_ingestion(_meta):
            log.info("Resuming interrupted ingestion of %s (%s)", _meta["name"], _meta["id"])
        else:
            store.update(_meta["id"], status="error", message="Failed",
                         error="Upload was interrupted by a server restart. Please upload the ZIP again.")
    if _meta.get("allow_execution") and (_meta.get("test_env") or {}).get("status") == "creating":
        threading.Thread(target=runner.setup, args=(_meta["id"],), daemon=True).start()


def _delete_unverified_accounts() -> None:
    """Every hour: delete sign-ups whose email was never verified within
    UNVERIFIED_ACCOUNT_HOURS (fake or mistyped addresses), so they don't pile up."""
    while True:
        try:
            n = users.delete_unverified(settings.unverified_account_hours * 3600)
            if n:
                log.info("Deleted %d sign-up(s) whose email was never verified", n)
        except Exception:  # never let the cleanup kill the thread
            log.exception("Cleaning up unverified sign-ups failed")
        time.sleep(3600)


if "pytest" not in sys.modules:  # tests call users.delete_unverified() themselves
    threading.Thread(target=_delete_unverified_accounts, daemon=True, name="unverified-cleanup").start()


# ------------------------------------------------------------------ routes
@app.get("/api/health")
def health():
    return {"status": "ok", "llm_configured": chat_configured(), **active_models(),
            "email_domains": settings.allowed_email_domains,  # for the sign-up form's hint
            "code_execution": settings.code_execution_enabled,
            "local_databases": settings.local_databases_enabled}


# ---------------------------------------------------------------- accounts (CRUD)
class RegisterRequest(BaseModel):
    name: str = Field(max_length=200)
    email: str = Field(max_length=200)
    password: str = Field(max_length=200)


class LoginRequest(BaseModel):
    email: str = Field(max_length=200)
    password: str = Field(max_length=200)
    remember: bool = False  # "Keep me signed in"


class UpdateAccountRequest(BaseModel):
    current_password: str = Field(max_length=200)
    name: str | None = Field(default=None, max_length=200)
    email: str | None = Field(default=None, max_length=200)
    new_password: str | None = Field(default=None, max_length=200)


class DeleteAccountRequest(BaseModel):
    password: str = Field(max_length=200)


def _auth_error(e: AuthError) -> HTTPException:
    return HTTPException(e.status, str(e))


def _start_session(response: Response, user: dict, remember: bool = False) -> dict:
    """Log in. With "Keep me signed in" the cookie lasts 14 days; without it, it is a browser-
    session cookie (gone when the browser closes, so the next visit shows the login page) and
    the server also ends the session after 12 hours."""
    if remember:
        token = users.create_session(user["id"], SESSION_SECONDS)
        response.set_cookie(SESSION_COOKIE, token, max_age=SESSION_SECONDS, httponly=True,
                            samesite="lax", path="/")
    else:
        token = users.create_session(user["id"], SHORT_SESSION_SECONDS)
        response.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="lax", path="/")
    return user


def _sign_in(response: Response, user: dict, remember: bool = False) -> dict:
    """The last step of every sign-in: a session, or (2FA on) the authenticator-code step first."""
    if users.two_factor_enabled(user["id"]):
        token = users.create_challenge(user["id"], remember)
        return {"two_factor_required": True, "token": token, "expires_in": CHALLENGE_SECONDS}
    return _start_session(response, user, remember=remember)


def _background(fn, *args) -> None:
    """Send an email without making the request wait for (or reveal) the mail server."""
    threading.Thread(target=fn, args=args, daemon=True).start()


def _send_code(user: dict) -> None:
    """Email a new verification code, unless one is still valid or too many were sent."""
    code = users.create_code(user["id"])
    if code:
        _background(send_verification_code, user["email"], user["name"], code, CODE_SECONDS)


def _verification_needed(user: dict) -> dict:
    """The reply to sign-up / sign-in of an unverified account: no session, ask for the code."""
    return {"verification_required": True, "email": user["email"], "expires_in": CODE_SECONDS}


@app.post("/api/auth/register", status_code=201)
def register(req: RegisterRequest):
    """Create an account (the C in CRUD). It starts unverified: a 6-digit code is emailed, and
    the account can sign in only after that code is typed (/api/auth/verify-email)."""
    try:
        user = users.register(req.name, req.email, req.password)
    except AuthError as e:
        raise _auth_error(e) from e
    _send_code(user)
    return _verification_needed(user)


@app.post("/api/auth/login")
def login(req: LoginRequest, response: Response):
    try:
        user = users.authenticate(req.email, req.password)
    except AuthError as e:
        raise _auth_error(e) from e
    if not user["verified"]:  # right password, but the email was never confirmed
        _send_code(user)
        return _verification_needed(user)
    return _sign_in(response, user, remember=req.remember)


class VerifyEmailRequest(BaseModel):
    email: str = Field(max_length=200)
    code: str = Field(max_length=20)
    remember: bool = False


class ResendCodeRequest(BaseModel):
    email: str = Field(max_length=200)


@app.post("/api/auth/verify-email")
def verify_email(req: VerifyEmailRequest, response: Response):
    """Check the emailed code. Right: the account is verified and signed in."""
    try:
        user = users.verify_email(req.email, req.code)
    except AuthError as e:
        raise _auth_error(e) from e
    if users.count_verified() == 1:
        # Repositories imported before accounts existed belong to the first verified account
        # (not to the first sign-up: that one might be a fake address that is never verified).
        for meta in store.list():
            if not meta.get("owner_id"):
                store.update(meta["id"], owner_id=user["id"])
    return _sign_in(response, user, remember=req.remember)


class TwoFactorLoginRequest(BaseModel):
    token: str = Field(max_length=200)
    code: str = Field(max_length=40)


@app.post("/api/auth/two-factor")
def two_factor_login(req: TwoFactorLoginRequest, response: Response):
    """Second step of signing in with 2FA on: the code from the authenticator app (or a backup code)."""
    try:
        user, remember, used = users.finish_challenge(req.token, req.code)
    except AuthError as e:
        raise _auth_error(e) from e
    _start_session(response, user, remember=remember)
    return {**user, "backup_codes_left": users.backup_codes_left(user["id"]) if used == "backup" else None}


@app.get("/api/auth/delivery-status")
def code_delivery_status(email: str = ""):
    """Did the last code reach the inbox? 'bounced' means the address doesn't exist.
    Answered only for an unverified account that was sent a code in the last 15 minutes
    (by then a bounce has long arrived); otherwise 'unknown'."""
    sent_at = users.last_code_sent_at(email, 15 * 60)
    if sent_at is None:
        return {"status": "unknown"}
    return {"status": delivery_status(email.strip().lower(), sent_at)}


@app.post("/api/auth/resend-code")
def resend_code(req: ResendCodeRequest):
    """Send a new code. The reply is the same whether or not the email has an account."""
    user = users.user_by_email(req.email)
    if user and not user["verified"]:
        _send_code(user)
    return {"message": "If that account still needs verifying, a new code has been sent.",
            "expires_in": CODE_SECONDS}


class ForgotPasswordRequest(BaseModel):
    email: str = Field(max_length=200)


class ResetPasswordRequest(BaseModel):
    token: str = Field(max_length=200)
    password: str = Field(max_length=200)


FORGOT_MESSAGE = ("If an account exists for that email, a password reset link has been sent. "
                  "It works once and expires in 30 minutes.")


@app.post("/api/auth/forgot-password")
def forgot_password(req: ForgotPasswordRequest):
    """Send a one-time reset link. The reply is the same whether or not the email has an
    account (so this can't be used to find out who has one), and the email is sent in the
    background (so the response time doesn't give it away either)."""
    created = users.create_reset(req.email)
    if created:
        user, token = created
        _background(send_password_reset, user["email"], user["name"], token)
    return {"message": FORGOT_MESSAGE}


@app.get("/api/auth/reset-password")
def check_reset_link(token: str = ""):
    """Lets the reset page say "this link has expired" before the user types a new password."""
    return {"valid": users.reset_is_valid(token)}


@app.post("/api/auth/reset-password")
def reset_password(req: ResetPasswordRequest, response: Response):
    """Set a new password with a reset link, log out every old session, and log in. With 2FA on
    the authenticator code is still needed: an email inbox alone must not get around it."""
    try:
        user = users.reset_password(req.token, req.password)
    except AuthError as e:
        raise _auth_error(e) from e
    return _sign_in(response, user)


@app.post("/api/auth/logout", status_code=204)
def logout(request: Request, response: Response):
    users.end_session(request.cookies.get(SESSION_COOKIE))
    response.delete_cookie(SESSION_COOKIE, path="/")


@app.get("/api/account")
def read_account(user: dict = Depends(current_user)):
    """Read: the logged-in user's own account."""
    return user


@app.patch("/api/account")
def update_account(req: UpdateAccountRequest, request: Request, user: dict = Depends(current_user)):
    """Update: name, email and/or password (always needs the current password)."""
    try:
        return users.update(user["id"], req.current_password, name=req.name, email=req.email,
                            new_password=req.new_password,
                            keep_token=request.cookies.get(SESSION_COOKIE))
    except AuthError as e:
        raise _auth_error(e) from e


class TwoFactorSetupRequest(BaseModel):
    password: str = Field(max_length=200)


class TwoFactorEnableRequest(BaseModel):
    code: str = Field(max_length=40)


class TwoFactorDisableRequest(BaseModel):
    password: str = Field(max_length=200)
    code: str = Field(max_length=40)


@app.post("/api/account/two-factor/setup")
def two_factor_setup(req: TwoFactorSetupRequest, user: dict = Depends(current_user)):
    """Turning 2FA on, step 1 (needs the password): the QR code and the secret to type by hand."""
    try:
        return users.start_two_factor(user["id"], req.password)
    except AuthError as e:
        raise _auth_error(e) from e


@app.post("/api/account/two-factor/enable")
def two_factor_enable(req: TwoFactorEnableRequest, request: Request, user: dict = Depends(current_user)):
    """Step 2: the first code from the app. Returns the backup codes, shown only this once."""
    try:
        codes = users.enable_two_factor(user["id"], req.code, keep_token=request.cookies.get(SESSION_COOKIE))
    except AuthError as e:
        raise _auth_error(e) from e
    return {"backup_codes": codes, "user": users.get(user["id"])}


@app.post("/api/account/two-factor/disable")
def two_factor_disable(req: TwoFactorDisableRequest, user: dict = Depends(current_user)):
    """Turn 2FA off: the password and a current code (or a backup code)."""
    try:
        return users.disable_two_factor(user["id"], req.password, req.code)
    except AuthError as e:
        raise _auth_error(e) from e


@app.delete("/api/account", status_code=204)
def delete_account(req: DeleteAccountRequest, response: Response, user: dict = Depends(current_user)):
    """Delete: the account AND every repository it owns (code, index, findings)."""
    try:
        users.delete(user["id"], req.password)
    except AuthError as e:
        raise _auth_error(e) from e
    for meta in store.list():
        if meta.get("owner_id") == user["id"]:
            try:
                _delete_repo_data(meta["id"])
            except Exception:  # the account is already gone: still delete the other repositories
                log.exception("Deleting repository %s of a deleted account failed", meta["id"])
    chats.delete_user(user["id"])
    response.delete_cookie(SESSION_COOKIE, path="/")


# ---------------------------------------------------------------- repositories
@app.get("/api/repos")
def list_repos(user: dict = Depends(current_user)):
    """Only the logged-in user's repositories."""
    return [m for m in store.list() if m.get("owner_id") == user["id"]]


@app.post("/api/repos/github", status_code=202)
def add_github(req: GithubRequest, user: dict = Depends(current_user)):
    _provider()
    name = req.url.rstrip("/").removesuffix(".git").split("/")[-1]
    meta = store.create(name, "github", req.url, owner_id=user["id"])
    store.update(meta["id"], branch=req.branch)

    def fetch():
        return store.clone_github(meta["id"], req.url, req.branch)

    _start(meta["id"], fetch)
    return meta


@app.post("/api/repos/upload", status_code=202)
def upload_zip(file: UploadFile = File(...), user: dict = Depends(current_user)):
    _provider()
    if not (file.filename or "").lower().endswith(".zip"):
        raise HTTPException(400, "Please upload a .zip file")
    limit = settings.max_upload_mb * 1024 * 1024
    fd, tmp_name = tempfile.mkstemp(suffix=".zip")
    os.close(fd)  # Windows locks files with open handles
    tmp = Path(tmp_name)
    size = 0
    with tmp.open("wb") as out:
        while chunk := file.file.read(1024 * 1024):
            size += len(chunk)
            if size > limit:
                out.close()
                tmp.unlink(missing_ok=True)
                raise HTTPException(413, f"ZIP larger than {settings.max_upload_mb} MB")
            out.write(chunk)
    meta = store.create(Path(file.filename).stem, "zip", file.filename, owner_id=user["id"])

    def fetch():
        try:
            store.extract_zip(meta["id"], tmp)
        finally:
            tmp.unlink(missing_ok=True)
        return None

    _start(meta["id"], fetch)
    return meta


@app.get("/api/repos/{repo_id}")
def get_repo(repo_id: str, user: dict = Depends(current_user)):
    return _meta_or_404(repo_id, user)


@app.get("/api/repos/{repo_id}/findings")
def get_findings(repo_id: str, user: dict = Depends(current_user)):
    """Findings tab: the bugs saved from Find-bugs chats (checked against the code)."""
    _meta_or_404(repo_id, user)
    return analysis.combined(repo_id)


@app.delete("/api/repos/{repo_id}/findings/{finding_id}", status_code=204)
def dismiss_finding(repo_id: str, finding_id: str, user: dict = Depends(current_user)):
    """Dismiss one finding (a false alarm, or a bug that has been fixed)."""
    _meta_or_404(repo_id, user)
    if not analysis.dismiss_ai_finding(repo_id, finding_id):
        raise HTTPException(404, "No finding with that id")


@app.delete("/api/repos/{repo_id}/findings", status_code=204)
def clear_findings(repo_id: str, user: dict = Depends(current_user)):
    """Remove all findings of this repository."""
    _meta_or_404(repo_id, user)
    analysis.clear(repo_id)


class SqlRequest(BaseModel):
    sql: str = Field(min_length=1, max_length=50_000)


@app.get("/api/repos/{repo_id}/schema")
def get_schema(repo_id: str, force: bool = False, user: dict = Depends(current_user)):
    """Database schema discovered in the repository (cached per commit)."""
    meta = _meta_or_404(repo_id, user)
    if meta["status"] != "ready":
        raise HTTPException(409, "Repository is not ready")
    return schemas.get(repo_id, force=force)


@app.post("/api/repos/{repo_id}/sql/validate")
def validate_sql_endpoint(repo_id: str, req: SqlRequest, user: dict = Depends(current_user)):
    """Validate SQL against the repository schema (syntax, tables/columns, empty-database dry run)."""
    _meta_or_404(repo_id, user)
    return validate_sql(req.sql, schemas.get(repo_id))


# ---------------------------------------------------------------- live database
class DatabaseRequest(BaseModel):
    dialect: Literal["mysql", "postgres", "sqlite"]
    host: str = Field(default="localhost", max_length=255)
    port: int | None = Field(default=None, ge=1, le=65535)
    database: str = Field(min_length=1, max_length=500)
    username: str = Field(default="", max_length=200)
    password: str | None = Field(default=None, max_length=500)  # None = keep the saved one


@app.get("/api/repos/{repo_id}/database")
def get_database(repo_id: str, user: dict = Depends(current_user)):
    """The connected database (never the password), or connection details found in the code."""
    _meta_or_404(repo_id, user)
    cfg = live_db.config(repo_id)
    return {"connected": cfg is not None, "config": cfg.public() if cfg else None,
            "suggestion": None if cfg else suggest_config(store, repo_id)}


@app.put("/api/repos/{repo_id}/database")
def connect_database(repo_id: str, req: DatabaseRequest, user: dict = Depends(current_user)):
    """Test the connection, save it (password encrypted) and read the live schema."""
    _meta_or_404(repo_id, user)
    password = req.password
    if password is None:  # editing other fields: keep the stored password
        old = live_db.config(repo_id)
        password = old.password if old else ""
    cfg = DbConfig(req.dialect, req.host.strip() or "localhost", req.port, req.database.strip(),
                   req.username.strip(), password)
    try:
        live_db.save(repo_id, cfg)
    except DbError as e:
        raise HTTPException(400, str(e)) from e
    return schemas.get(repo_id)


@app.delete("/api/repos/{repo_id}/database", status_code=204)
def disconnect_database(repo_id: str, user: dict = Depends(current_user)):
    _meta_or_404(repo_id, user)
    live_db.delete(repo_id)


@app.post("/api/repos/{repo_id}/sql/run")
def run_sql(repo_id: str, req: SqlRequest, user: dict = Depends(current_user)):
    """Run ONE read-only query on the connected database (max 200 rows, rolled back)."""
    _meta_or_404(repo_id, user)
    try:
        return live_db.run(repo_id, req.sql)
    except DbError as e:
        raise HTTPException(400, str(e)) from e


# ---------------------------------------------------------------- chat history
class ChatSaveRequest(BaseModel):
    turns: list[dict] = Field(max_length=1000)


def _chat_error(e: ChatError) -> HTTPException:
    return HTTPException(e.status, str(e))


@app.get("/api/repos/{repo_id}/chats")
def list_chats(repo_id: str, user: dict = Depends(current_user)):
    _meta_or_404(repo_id, user)
    return chats.list(user["id"], repo_id)


@app.get("/api/repos/{repo_id}/chats/{chat_id}")
def get_chat(repo_id: str, chat_id: str, user: dict = Depends(current_user)):
    _meta_or_404(repo_id, user)
    try:
        return chats.get(user["id"], repo_id, chat_id)
    except ChatError as e:
        raise _chat_error(e) from e


@app.put("/api/repos/{repo_id}/chats/{chat_id}")
def save_chat(repo_id: str, chat_id: str, req: ChatSaveRequest, user: dict = Depends(current_user)):
    _meta_or_404(repo_id, user)
    try:
        saved = chats.save(user["id"], repo_id, chat_id, req.turns)
    except ChatError as e:
        raise _chat_error(e) from e
    saved.pop("turns")  # the browser already has them
    return saved


@app.delete("/api/repos/{repo_id}/chats/{chat_id}", status_code=204)
def delete_chat(repo_id: str, chat_id: str, user: dict = Depends(current_user)):
    _meta_or_404(repo_id, user)
    try:
        chats.delete(user["id"], repo_id, chat_id)
    except ChatError as e:
        raise _chat_error(e) from e


class TestExecutionRequest(BaseModel):
    enabled: bool


class TestRunRequest(BaseModel):
    test_path: str = Field(max_length=300)
    test_code: str = Field(max_length=200_000)
    target: str | None = None


@app.post("/api/repos/{repo_id}/tests/execution")
def set_test_execution(repo_id: str, req: TestExecutionRequest, user: dict = Depends(current_user)):
    """Opt in/out of running this repository's code for test generation."""
    meta = _meta_or_404(repo_id, user)
    if meta["status"] != "ready":
        raise HTTPException(409, "Repository is not ready")
    if req.enabled and not settings.code_execution_enabled:
        raise HTTPException(403, "Running tests is turned off on this server (public demo).")
    if req.enabled and not can_run_tests(meta):
        raise HTTPException(400, "Only Python tests can be run, and this project has no Python code.")
    meta = store.update(repo_id, allow_execution=req.enabled)
    env_status = (meta.get("test_env") or {}).get("status")
    if req.enabled and env_status not in ("ready", "creating"):
        meta = store.update(repo_id, test_env={"status": "creating", "message": "Queued"})
        threading.Thread(target=runner.setup, args=(repo_id,), daemon=True).start()
    return meta


@app.post("/api/repos/{repo_id}/tests/run")
def run_tests(repo_id: str, req: TestRunRequest, user: dict = Depends(current_user)):
    """Re-run a (possibly edited) test file, e.g. from the results card."""
    _meta_or_404(repo_id, user)
    try:
        return runner.run(repo_id, req.test_path, req.test_code, req.target)
    except ExecutionDisabled as e:
        raise HTTPException(403, str(e)) from e
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except RuntimeError as e:
        raise HTTPException(500, str(e)) from e


def _sync(repo_id: str) -> None:
    def progress(pct: int, msg: str) -> None:
        store.update(repo_id, progress=pct, message=msg)

    try:
        stats = sync_repo(store, indexes, get_provider(), repo_id, progress)
        store.update(repo_id, status="ready", progress=100, message="Ready", error=None, **stats)
        log.info("Synced %s: %s", repo_id, stats["last_sync"]["counts"])
    except RepoError as e:
        # git failed before anything changed: the existing index is still valid.
        store.update(repo_id, status="ready", progress=100, message="Ready",
                     last_sync={"at": now_iso(), "error": str(e)[:500]})
    except Exception as e:
        log.exception("Sync failed for %s", repo_id)
        store.update(repo_id, status="error", message="Failed",
                     error=f"Sync failed while re-indexing: {str(e)[:500]}. Use Retry to rebuild the index.")


@app.post("/api/repos/{repo_id}/sync", status_code=202)
def sync(repo_id: str, user: dict = Depends(current_user)):
    """Pull the latest commit from GitHub and re-index only the files that changed."""
    meta = _meta_or_404(repo_id, user)
    if meta["status"] != "ready":
        raise HTTPException(409, f"Repository is busy (status: {meta['status']})")
    if meta["source_type"] != "github":
        raise HTTPException(400, "Only GitHub repositories can be synced. Upload the new ZIP as a new repository.")
    _provider()
    queued = store.update(repo_id, status="syncing", progress=1, message="Queued for sync")
    threading.Thread(target=_sync, args=(repo_id,), daemon=True).start()
    return queued


@app.post("/api/repos/{repo_id}/retry", status_code=202)
def retry_repo(repo_id: str, user: dict = Depends(current_user)):
    meta = _meta_or_404(repo_id, user)
    if meta["status"] not in ("ready", "error"):
        raise HTTPException(409, "Repository is already being processed")
    _provider()
    if meta["source_type"] != "github" and not meta.get("fetched"):
        raise HTTPException(400, "The ZIP is no longer available. Please upload it again.")
    queued = store.update(repo_id, status="pending", progress=0, message="Queued", error=None)
    _restart_ingestion(meta)
    return queued


@app.delete("/api/repos/{repo_id}", status_code=204)
def delete_repo(repo_id: str, user: dict = Depends(current_user)):
    _meta_or_404(repo_id, user)
    try:
        _delete_repo_data(repo_id)
    except Exception as e:
        log.exception("Deleting repository %s failed", repo_id)
        raise HTTPException(500, "The repository could not be fully deleted. Please try again.") from e


@app.get("/api/repos/{repo_id}/tree")
def repo_tree(repo_id: str, user: dict = Depends(current_user)):
    _meta_or_404(repo_id, user)
    return store.file_tree(repo_id)


@app.get("/api/repos/{repo_id}/file")
def repo_file(repo_id: str, path: str, user: dict = Depends(current_user)):
    _meta_or_404(repo_id, user)
    try:
        return {"path": path, "content": store.read_text(repo_id, path)}
    except RepoError as e:
        raise HTTPException(404, str(e)) from e


@app.post("/api/repos/{repo_id}/chat")
def chat(repo_id: str, req: ChatRequest, user: dict = Depends(current_user)):
    meta = _meta_or_404(repo_id, user)
    if meta["status"] != "ready":
        raise HTTPException(409, f"Repository is not ready (status: {meta['status']})")
    provider = _provider()
    history = [Message(m.role, m.content) for m in req.messages]

    # The agent runs in its own thread and hands events over a queue. If the browser goes away
    # (tab closed, Stop, New chat), this response generator is abandoned and later finalized by
    # the garbage collector on an arbitrary thread, possibly one in the middle of an import.
    # Closing the agent's LangGraph stream there would wait for its worker threads, which may be
    # waiting for that import: a deadlock that froze indexing for everyone. So the response side
    # only ever sets a flag; the agent thread notices it and shuts its own stream down.
    events_q: queue.Queue = queue.Queue()
    cancelled = threading.Event()
    DONE = object()

    def work():
        stream = None
        try:
            stream = run_chat(meta, history, req.mode, store, indexes, provider, analysis, runner, schemas)
            for ev in stream:
                if cancelled.is_set():
                    log.info("Chat cancelled by the client")
                    break
                events_q.put(ev)
        except Exception as e:
            log.exception("Chat failed")
            events_q.put({"type": "error", "message": describe_error(e)})
        finally:
            try:
                close = getattr(stream, "close", None)
                if close:
                    close()  # in this thread: stops the agent's own worker threads
            except Exception:
                log.exception("Closing the chat stream failed")
            finally:
                events_q.put(DONE)  # always: the response must never wait forever

    threading.Thread(target=work, daemon=True, name=f"chat-{repo_id}").start()

    def events():
        try:
            while True:
                try:
                    ev = events_q.get(timeout=15)
                except queue.Empty:   # nothing new (the AI is slow): keep the connection open
                    yield ": still working\n\n"
                    continue
                if ev is DONE:
                    break
                yield f"data: {json.dumps(ev)}\n\n"
            yield f"data: {json.dumps({'type': 'done'})}\n\n"
        finally:
            cancelled.set()  # never blocks, wherever this runs

    return StreamingResponse(
        events(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ------------------------------------------------------------------ the website (production)
def serve_website(target: FastAPI, dist: Path) -> None:
    """`npm run build` puts the frontend in frontend/dist. Serving it from this server makes the
    app ONE server on ONE port (as in the Docker image): the browser loads the page and calls
    /api/... on the same address. In development Vite serves the page instead."""
    from fastapi.responses import FileResponse
    from fastapi.staticfiles import StaticFiles

    dist = dist.resolve()
    if (dist / "assets").is_dir():
        target.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @target.get("/{path:path}", include_in_schema=False)
    def website(path: str):
        """A real file (favicon, logo...) or, for any page such as /repos/abc, index.html:
        the React app reads the address and shows the right page."""
        if path == "api" or path.startswith("api/"):
            raise HTTPException(404, "Not found")
        file = (dist / path).resolve()
        if path and file.is_file() and file.is_relative_to(dist):
            return FileResponse(file)
        return FileResponse(dist / "index.html", headers={"Cache-Control": "no-cache"})


# Added last, so every /api route above is matched first.
if (settings.frontend_dist / "index.html").exists() and "pytest" not in sys.modules:
    serve_website(app, settings.frontend_dist)
