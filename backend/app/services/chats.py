"""Chat history: every conversation is saved on the server (SQLite, data/app.db), per user and
repository, so chats survive a browser change and can be reopened from the history list.

A conversation is stored as the UI's list of turns (JSON): questions, answers, tool steps,
test runs and SQL checks, so reopening it shows exactly what was on screen.
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from pathlib import Path

MAX_CHAT_BYTES = 3_000_000   # one conversation's saved JSON
MAX_TURNS = 400
CHAT_ID_RE = re.compile(r"^[a-f0-9]{8,32}$")


class ChatError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _title(turns: list[dict]) -> str:
    first = next((t.get("content", "") for t in turns if t.get("role") == "user" and t.get("content")), "")
    first = " ".join(str(first).split())
    return (first[:70] + "…") if len(first) > 70 else (first or "New chat")


class ChatStore:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock, self._db:
            self._db.execute("""
                CREATE TABLE IF NOT EXISTS chats (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    repo_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    turns TEXT NOT NULL,
                    turn_count INTEGER NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )""")
            self._db.execute("CREATE INDEX IF NOT EXISTS chats_owner ON chats (user_id, repo_id, updated_at)")

    @staticmethod
    def _summary(row: sqlite3.Row) -> dict:
        return {"id": row["id"], "title": row["title"], "turn_count": row["turn_count"],
                "created_at": row["created_at"], "updated_at": row["updated_at"]}

    def list(self, user_id: str, repo_id: str) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT id, title, turn_count, created_at, updated_at FROM chats "
                "WHERE user_id = ? AND repo_id = ? ORDER BY updated_at DESC", (user_id, repo_id)).fetchall()
        return [self._summary(r) for r in rows]

    def get(self, user_id: str, repo_id: str, chat_id: str) -> dict:
        with self._lock:
            row = self._db.execute("SELECT * FROM chats WHERE id = ? AND user_id = ? AND repo_id = ?",
                                   (chat_id, user_id, repo_id)).fetchone()
        if not row:
            raise ChatError("Chat not found.", 404)
        return {**self._summary(row), "turns": json.loads(row["turns"])}

    def save(self, user_id: str, repo_id: str, chat_id: str, turns: list[dict]) -> dict:
        """Create or replace a conversation. The id comes from the browser (a random hex)."""
        if not CHAT_ID_RE.match(chat_id or ""):
            raise ChatError("Invalid chat id.")
        turns = [t for t in turns if isinstance(t, dict) and not t.get("pending")][-MAX_TURNS:]
        data = json.dumps(turns)
        if len(data) > MAX_CHAT_BYTES:
            raise ChatError("This chat is too long to save. Start a new chat.", 413)
        now = time.time()
        with self._lock, self._db:
            owner = self._db.execute("SELECT user_id, repo_id FROM chats WHERE id = ?", (chat_id,)).fetchone()
            if owner and (owner["user_id"], owner["repo_id"]) != (user_id, repo_id):
                raise ChatError("Chat not found.", 404)
            if owner:
                self._db.execute("UPDATE chats SET title = ?, turns = ?, turn_count = ?, updated_at = ? WHERE id = ?",
                                 (_title(turns), data, len(turns), now, chat_id))
            else:
                self._db.execute("INSERT INTO chats VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                                 (chat_id, user_id, repo_id, _title(turns), data, len(turns), now, now))
        return self.get(user_id, repo_id, chat_id)

    def delete(self, user_id: str, repo_id: str, chat_id: str) -> None:
        with self._lock, self._db:
            cur = self._db.execute("DELETE FROM chats WHERE id = ? AND user_id = ? AND repo_id = ?",
                                   (chat_id, user_id, repo_id))
        if cur.rowcount == 0:
            raise ChatError("Chat not found.", 404)

    def delete_repo(self, repo_id: str) -> None:
        with self._lock, self._db:
            self._db.execute("DELETE FROM chats WHERE repo_id = ?", (repo_id,))

    def delete_user(self, user_id: str) -> None:
        with self._lock, self._db:
            self._db.execute("DELETE FROM chats WHERE user_id = ?", (user_id,))
