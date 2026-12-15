"""Repository storage: GitHub cloning, ZIP extraction, metadata and safe file access."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from app.config import settings

IGNORED_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv", "env",
    ".env", "dist", "build", "out", "target", ".next", ".nuxt", ".idea", ".vscode",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", ".tox", "coverage", ".gradle",
    "bin", "obj", "vendor", ".terraform", "site-packages", ".cache",
}
IGNORED_FILES = {
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "Pipfile.lock",
    "Cargo.lock", "composer.lock", "go.sum", ".DS_Store",
}
EXT_LANGUAGE = {
    ".py": "python", ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript",
    ".cjs": "javascript", ".ts": "typescript", ".tsx": "tsx", ".java": "java",
    ".go": "go", ".rs": "rust", ".rb": "ruby", ".php": "php", ".c": "c", ".h": "c",
    ".cpp": "cpp", ".cc": "cpp", ".hpp": "cpp", ".cxx": "cpp", ".cs": "csharp",
    ".kt": "kotlin", ".kts": "kotlin", ".swift": "swift", ".scala": "scala",
    ".sql": "sql", ".md": "markdown", ".rst": "text", ".txt": "text",
    ".json": "json", ".yaml": "yaml", ".yml": "yaml", ".toml": "toml", ".ini": "ini",
    ".cfg": "ini", ".html": "html", ".css": "css", ".scss": "css", ".sh": "shell",
    ".ps1": "powershell", ".vue": "vue", ".svelte": "svelte", ".xml": "xml", ".properties": "ini",
    ".gradle": "groovy", ".dart": "dart", ".r": "r", ".lua": "lua",
}
SPECIAL_FILES = {"Dockerfile": "docker", "Makefile": "make", "Procfile": "text"}

GITHUB_URL_RE = re.compile(r"^https://github\.com/[\w.-]+/[\w.-]+?(\.git)?/?$")
BRANCH_RE = re.compile(r"^[\w./-]{1,100}$")


class RepoError(Exception):
    pass


def detect_language(path: str) -> str | None:
    name = Path(path).name
    if name in SPECIAL_FILES:
        return SPECIAL_FILES[name]
    return EXT_LANGUAGE.get(Path(path).suffix.lower())


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class RepoStore:
    def __init__(self, base: Path):
        self.base = base / "repos"
        self.base.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    # ---------- metadata ----------
    def repo_dir(self, repo_id: str) -> Path:
        if not re.fullmatch(r"[a-f0-9]{12}", repo_id):
            raise RepoError("Invalid repository id")
        return self.base / repo_id

    def source_dir(self, repo_id: str) -> Path:
        return self.repo_dir(repo_id) / "source"

    def create(self, name: str, source_type: str, source: str, owner_id: str | None = None) -> dict:
        repo_id = uuid.uuid4().hex[:12]
        self.repo_dir(repo_id).mkdir(parents=True)
        meta = {
            "id": repo_id, "name": name, "source_type": source_type, "source": source,
            "owner_id": owner_id,
            "status": "pending", "progress": 0, "message": "Queued", "error": None,
            "file_count": 0, "chunk_count": 0, "languages": {}, "commit": None,
            "created_at": now_iso(),
        }
        self._write(repo_id, meta)
        return meta

    def get(self, repo_id: str) -> dict | None:
        path = self.repo_dir(repo_id) / "meta.json"
        if not path.exists():
            return None
        return _read_json(path)

    def update(self, repo_id: str, **fields) -> dict:
        with self._lock:
            meta = self.get(repo_id) or {}
            meta.update(fields)
            self._write(repo_id, meta)
            return meta

    def list(self) -> list[dict]:
        repos = []
        for d in self.base.iterdir():
            if (d / "meta.json").exists():
                repos.append(_read_json(d / "meta.json"))
        return sorted(repos, key=lambda m: m["created_at"], reverse=True)

    def delete(self, repo_id: str) -> None:
        path = self.repo_dir(repo_id)
        if path.exists():
            shutil.rmtree(path, onexc=_force_remove)

    def clear_source(self, repo_id: str) -> None:
        src = self.source_dir(repo_id)
        if src.exists():
            shutil.rmtree(src, onexc=_force_remove)

    def _write(self, repo_id: str, meta: dict) -> None:
        path = self.repo_dir(repo_id) / "meta.json"
        tmp = path.with_name(f"meta.{uuid.uuid4().hex[:8]}.tmp")
        tmp.write_text(json.dumps(meta, indent=2), encoding="utf-8")
        try:
            _retry_locked(lambda: os.replace(tmp, path))
        finally:
            tmp.unlink(missing_ok=True)

    # ---------- ingestion ----------
    def clone_github(self, repo_id: str, url: str, branch: str | None) -> str | None:
        url = url.strip()
        if not GITHUB_URL_RE.match(url):
            raise RepoError("Only public https://github.com/<owner>/<repo> URLs are supported")
        if branch and not BRANCH_RE.match(branch):
            raise RepoError("Invalid branch name")
        dest = self.source_dir(repo_id)
        cmd = ["git", "clone", "--depth", "1", "--single-branch"]
        if branch:
            cmd += ["--branch", branch]
        cmd += [url, str(dest)]
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600, env=env)
        if proc.returncode != 0:
            raise RepoError(f"git clone failed: {proc.stderr.strip()[-500:]}")
        head = subprocess.run(
            ["git", "-C", str(dest), "rev-parse", "HEAD"], capture_output=True, text=True
        )
        return head.stdout.strip() or None

    def pull_github(self, repo_id: str, branch: str | None) -> str | None:
        """Fetch the latest commit of the cloned branch and check it out. Returns the new HEAD."""
        if branch and not BRANCH_RE.match(branch):
            raise RepoError("Invalid branch name")
        src = str(self.source_dir(repo_id))
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}

        def git(*args: str, timeout: int = 600) -> str:
            proc = subprocess.run(["git", "-C", src, *args], capture_output=True, text=True,
                                  timeout=timeout, env=env)
            if proc.returncode != 0:
                raise RepoError(f"git {args[0]} failed: {proc.stderr.strip()[-500:]}")
            return proc.stdout.strip()

        git("fetch", "--depth", "1", "origin", *([branch] if branch else []))
        git("reset", "--hard", "FETCH_HEAD")
        return git("rev-parse", "HEAD") or None

    def file_hashes(self, repo_id: str) -> dict[str, str]:
        """Content fingerprint of every indexable file, used to find what changed."""
        hashes = {}
        for rel, full in self.iter_source_files(repo_id):
            try:
                hashes[rel] = hashlib.sha1(full.read_bytes()).hexdigest()
            except OSError:
                continue
        return hashes

    def extract_zip(self, repo_id: str, zip_path: Path) -> None:
        dest = self.source_dir(repo_id)
        tmp = self.repo_dir(repo_id) / "_extract"
        tmp.mkdir()
        limit = settings.max_extracted_mb * 1024 * 1024
        try:
            with zipfile.ZipFile(zip_path) as zf:
                total = sum(i.file_size for i in zf.infolist())
                if total > limit:
                    raise RepoError(f"ZIP expands to more than {settings.max_extracted_mb} MB")
                tmp_root = tmp.resolve()
                for info in zf.infolist():
                    target = (tmp / info.filename).resolve()
                    if not target.is_relative_to(tmp_root):
                        raise RepoError(f"Unsafe path in ZIP: {info.filename}")
                zf.extractall(tmp)
        except zipfile.BadZipFile as e:
            raise RepoError("Uploaded file is not a valid ZIP archive") from e
        # If the archive wraps everything in one top-level folder, use that as the root.
        entries = [e for e in tmp.iterdir() if e.name != "__MACOSX"]
        root = entries[0] if len(entries) == 1 and entries[0].is_dir() else tmp
        # Same volume, so a rename; retried because antivirus may still be scanning new files.
        _retry_locked(lambda: os.rename(root, dest))
        shutil.rmtree(tmp, ignore_errors=True)

    # ---------- file access ----------
    def iter_source_files(self, repo_id: str) -> Iterator[tuple[str, Path]]:
        """Yield (relative posix path, absolute path) for indexable text files."""
        root = self.source_dir(repo_id)
        real_root = root.resolve()
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(
                d for d in dirnames if d not in IGNORED_DIRS and not d.endswith(".egg-info")
            )
            for fname in sorted(filenames):
                if fname in IGNORED_FILES or fname.endswith((".min.js", ".min.css", ".map")):
                    continue
                full = Path(dirpath) / fname
                rel = full.relative_to(root).as_posix()
                if detect_language(rel) is None:
                    continue
                try:
                    if links_outside(full, real_root):
                        continue
                    if full.stat().st_size > settings.max_file_bytes:
                        continue
                    with open(full, "rb") as fh:
                        if b"\x00" in fh.read(8192):
                            continue
                except (OSError, RuntimeError):  # unreadable, or a symlink loop
                    continue
                yield rel, full

    def resolve(self, repo_id: str, rel_path: str) -> Path:
        root = self.source_dir(repo_id).resolve()
        target = (root / rel_path.lstrip("/\\")).resolve()
        if not target.is_relative_to(root):
            raise RepoError("Path escapes repository root")
        return target

    def read_text(self, repo_id: str, rel_path: str) -> str:
        target = self.resolve(repo_id, rel_path)
        if not target.is_file():
            raise RepoError(f"File not found: {rel_path}")
        return target.read_text(encoding="utf-8", errors="replace")

    def file_tree(self, repo_id: str) -> list[str]:
        return [rel for rel, _ in self.iter_source_files(repo_id)]


def links_outside(path: Path, real_root: Path) -> bool:
    """A cloned repository can contain a symlink to any file on this computer: never read those."""
    return path.is_symlink() and not path.resolve().is_relative_to(real_root)


def _retry_locked(fn, attempts: int = 50):
    """Run fn, retrying while Windows reports the file as locked.

    On Windows, replacing or opening meta.json fails with "Access is denied" if another
    thread has it open at that instant (the UI polls it while ingestion writes progress).
    The lock lasts microseconds, so a short retry always gets through.
    """
    for i in range(attempts):
        try:
            return fn()
        except PermissionError:
            if i == attempts - 1:
                raise
            time.sleep(0.01 * (i + 1) if i < 10 else 0.1)


def _read_json(path: Path) -> dict:
    return _retry_locked(lambda: json.loads(path.read_text(encoding="utf-8")))


def _force_remove(func, path, _exc):
    """Handle read-only files (e.g. .git objects on Windows) during rmtree."""
    os.chmod(path, 0o700)
    func(path)


store = RepoStore(settings.data_dir)
