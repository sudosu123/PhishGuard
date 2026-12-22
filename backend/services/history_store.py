"""Tiny SQLite chat history store for PhishGuard (Python standard library only).

Stores chats and messages in `phishguard.db` in the project root so conversations
survive page refreshes and server restarts. This is intentionally simple: one
connection per call, a threading.Lock for safety, and small helper functions.
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.config import PROJECT_ROOT, settings

DB_PATH = PROJECT_ROOT / "phishguard.db"
_lock = threading.Lock()


def _now() -> str:
    """UTC timestamp in ISO format, easy to sort and read."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    """Create the tables if they do not exist yet."""
    with _lock, _connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS chats (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (chat_id) REFERENCES chats(id) ON DELETE CASCADE
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_chat_id ON messages(chat_id, id)")
        conn.commit()


# Create tables on import so every route module can use the store immediately.
init_db()


def create_chat(chat_id: str, title: str = "New conversation") -> dict[str, Any]:
    """Create a chat row if it does not already exist; return the chat."""
    now = _now()
    with _lock, _connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO chats (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (chat_id, title, now, now),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)).fetchone()
    return dict(row) if row else {"id": chat_id, "title": title, "created_at": now, "updated_at": now}


def chat_exists(chat_id: str) -> bool:
    with _lock, _connect() as conn:
        row = conn.execute("SELECT 1 FROM chats WHERE id = ?", (chat_id,)).fetchone()
    return row is not None


def list_chats(limit: int = 50) -> list[dict[str, Any]]:
    """Return chats sorted by most recently updated first."""
    with _lock, _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM chats ORDER BY updated_at DESC, rowid DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def get_chat(chat_id: str) -> dict[str, Any] | None:
    with _lock, _connect() as conn:
        row = conn.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)).fetchone()
    return dict(row) if row else None


def get_messages(chat_id: str, limit: int | None = None) -> list[dict[str, str]]:
    """Return stored messages for a chat in chronological order."""
    cap = limit if limit is not None else settings.max_history_messages
    with _lock, _connect() as conn:
        rows = conn.execute(
            """
            SELECT role, content FROM (
                SELECT id, role, content FROM messages WHERE chat_id = ? ORDER BY id DESC LIMIT ?
            ) ORDER BY id ASC
            """,
            (chat_id, cap),
        ).fetchall()
    return [{"role": r["role"], "content": r["content"]} for r in rows]


def save_conversation(chat_id: str, messages: list[dict[str, str]]) -> None:
    """Replace a chat's stored messages with the given list (avoids duplicates).

    Called after a successful reply with the full current conversation (already
    trimmed to the history limit). Also sets the chat title from the first user
    message if the chat still has its default title.
    """
    now = _now()
    first_user = next((m["content"].strip() for m in messages if m.get("role") == "user"), "")
    title = " ".join(first_user.split())
    if len(title) > 60:
        title = title[:60] + "..."
    title = title or "New conversation"

    with _lock, _connect() as conn:
        conn.execute("DELETE FROM messages WHERE chat_id = ?", (chat_id,))
        for msg in messages:
            conn.execute(
                "INSERT INTO messages (chat_id, role, content, created_at) VALUES (?, ?, ?, ?)",
                (chat_id, msg["role"], msg["content"], now),
            )
        conn.execute(
            "UPDATE chats SET updated_at = ?, title = CASE WHEN title = 'New conversation' THEN ? ELSE title END WHERE id = ?",
            (now, title, chat_id),
        )
        conn.commit()


def clear_messages(chat_id: str) -> None:
    """Delete all messages in a chat, keeping the chat itself in the sidebar."""
    with _lock, _connect() as conn:
        conn.execute("DELETE FROM messages WHERE chat_id = ?", (chat_id,))
        conn.execute(
            "UPDATE chats SET title = 'New conversation', updated_at = ? WHERE id = ?",
            (_now(), chat_id),
        )
        conn.commit()


def delete_chat(chat_id: str) -> bool:
    """Delete a chat and all its messages. Returns True if a row was removed."""
    with _lock, _connect() as conn:
        cur = conn.execute("DELETE FROM chats WHERE id = ?", (chat_id,))
        conn.execute("DELETE FROM messages WHERE chat_id = ?", (chat_id,))
        conn.commit()
    return cur.rowcount > 0
