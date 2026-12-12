from __future__ import annotations
import sqlite3
from pathlib import Path
from typing import Any, Dict, List


class Storage:
    """SQLite persistence layer for IKRLS documents and chunks."""

    def __init__(self, db_path: str | Path | None = None):
        base = Path(__file__).resolve().parent.parent / "data"
        base.mkdir(parents=True, exist_ok=True)
        self.db_path = Path(db_path) if db_path else base / "ikrls.db"
        self.init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn

    def init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS documents (
                    name TEXT PRIMARY KEY,
                    doc_id TEXT NOT NULL DEFAULT '',
                    doc_type TEXT NOT NULL,
                    pages INTEGER NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    word_count INTEGER NOT NULL,
                    text TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT (datetime('now'))
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS chunks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT NOT NULL,
                    chunk_id INTEGER NOT NULL,
                    page INTEGER NOT NULL DEFAULT 1,
                    section TEXT NOT NULL DEFAULT 'Document',
                    content_type TEXT NOT NULL DEFAULT 'text',
                    text TEXT NOT NULL,
                    FOREIGN KEY (source) REFERENCES documents(name) ON DELETE CASCADE
                )
                """
            )
            # Safe migrations for existing DBs
            doc_cols = {r["name"] for r in conn.execute("PRAGMA table_info(documents)").fetchall()}
            if "doc_id" not in doc_cols:
                conn.execute("ALTER TABLE documents ADD COLUMN doc_id TEXT NOT NULL DEFAULT ''")
            chunk_cols = {r["name"] for r in conn.execute("PRAGMA table_info(chunks)").fetchall()}
            if "section" not in chunk_cols:
                conn.execute("ALTER TABLE chunks ADD COLUMN section TEXT NOT NULL DEFAULT 'Document'")
            if "content_type" not in chunk_cols:
                conn.execute("ALTER TABLE chunks ADD COLUMN content_type TEXT NOT NULL DEFAULT 'text'")

    def has_doc_id(self, doc_id: str) -> str | None:
        if not doc_id:
            return None
        with self._connect() as conn:
            row = conn.execute("SELECT name FROM documents WHERE doc_id = ? LIMIT 1", (doc_id,)).fetchone()
            return row["name"] if row else None

    def save_document(
        self,
        name: str,
        doc_id: str,
        doc_type: str,
        pages: int,
        size_bytes: int,
        text: str,
        chunks: List[Dict[str, Any]],
    ) -> None:
        word_count = len(text.split())
        with self._connect() as conn:
            conn.execute("DELETE FROM chunks WHERE source = ?", (name,))
            conn.execute("DELETE FROM documents WHERE name = ?", (name,))
            conn.execute(
                """
                INSERT INTO documents (name, doc_id, doc_type, pages, size_bytes, word_count, text)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (name, doc_id, doc_type, pages, size_bytes, word_count, text),
            )
            conn.executemany(
                "INSERT INTO chunks (source, chunk_id, page, section, content_type, text) VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (
                        name,
                        c["chunk_id"],
                        c.get("page", 1),
                        c.get("section", "Document"),
                        c.get("content_type", "text"),
                        c["text"],
                    )
                    for c in chunks
                ],
            )

    def delete_document(self, name: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM documents WHERE name = ?", (name,))
            return cur.rowcount > 0

    def clear_all(self) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM chunks")
            conn.execute("DELETE FROM documents")

    def load_all_documents(self) -> Dict[str, Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT name, doc_id, doc_type, pages, size_bytes, word_count, text, created_at FROM documents ORDER BY created_at DESC"
            ).fetchall()
        return {
            r["name"]: {
                "doc_id": r["doc_id"],
                "type": r["doc_type"],
                "pages": r["pages"],
                "size_bytes": r["size_bytes"],
                "words": r["word_count"],
                "text": r["text"],
                "created_at": r["created_at"],
            }
            for r in rows
        }

    def load_all_chunks(self) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT source, chunk_id, page, section, content_type, text FROM chunks ORDER BY id ASC"
            ).fetchall()
        return [
            {
                "source": r["source"],
                "chunk_id": r["chunk_id"],
                "page": r["page"],
                "section": r["section"],
                "content_type": r["content_type"],
                "text": r["text"],
            }
            for r in rows
        ]

    # --- Phase 3: Multi-Chat Persistence ---
    def init_chat_tables(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS conversations (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    mode TEXT NOT NULL DEFAULT 'Detailed Learning',
                    attached_docs TEXT NOT NULL DEFAULT '[]',
                    pinned INTEGER NOT NULL DEFAULT 0,
                    archived INTEGER NOT NULL DEFAULT 0,
                    group_name TEXT NOT NULL DEFAULT 'General',
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    conversation_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    text TEXT NOT NULL,
                    sources TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
                )
                """
            )

    def list_conversations(self) -> List[Dict[str, Any]]:
        import json
        self.init_chat_tables()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM conversations ORDER BY pinned DESC, updated_at DESC"
            ).fetchall()
        return [
            {
                "id": r["id"],
                "title": r["title"],
                "mode": r["mode"],
                "attached_docs": json.loads(r["attached_docs"] or "[]"),
                "pinned": bool(r["pinned"]),
                "archived": bool(r["archived"]),
                "group_name": r["group_name"],
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
            }
            for r in rows
        ]

    def create_conversation(self, cid: str, title: str = "New Study Chat", mode: str = "Detailed Learning", attached_docs: List[str] | None = None) -> Dict[str, Any]:
        import json
        self.init_chat_tables()
        docs_json = json.dumps(attached_docs or [])
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO conversations (id, title, mode, attached_docs) VALUES (?, ?, ?, ?)",
                (cid, title, mode, docs_json),
            )
        return self.get_conversation(cid)

    def get_conversation(self, cid: str) -> Dict[str, Any] | None:
        import json
        self.init_chat_tables()
        with self._connect() as conn:
            r = conn.execute("SELECT * FROM conversations WHERE id = ?", (cid,)).fetchone()
            if not r:
                return None
            msgs = conn.execute(
                "SELECT id, role, text, sources, created_at FROM messages WHERE conversation_id = ? ORDER BY id ASC",
                (cid,),
            ).fetchall()
        return {
            "id": r["id"],
            "title": r["title"],
            "mode": r["mode"],
            "attached_docs": json.loads(r["attached_docs"] or "[]"),
            "pinned": bool(r["pinned"]),
            "archived": bool(r["archived"]),
            "group_name": r["group_name"],
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
            "messages": [
                {
                    "id": m["id"],
                    "role": m["role"],
                    "text": m["text"],
                    "sources": json.loads(m["sources"] or "[]"),
                    "created_at": m["created_at"],
                }
                for m in msgs
            ],
        }

    def update_conversation(self, cid: str, **fields) -> Dict[str, Any] | None:
        import json
        self.init_chat_tables()
        allowed = {"title", "mode", "attached_docs", "pinned", "archived", "group_name"}
        updates = []
        values = []
        for k, v in fields.items():
            if k not in allowed or v is None:
                continue
            if k == "attached_docs":
                v = json.dumps(v)
            elif k in {"pinned", "archived"}:
                v = 1 if v else 0
            updates.append(f"{k} = ?")
            values.append(v)
        if updates:
            updates.append("updated_at = datetime('now')")
            values.append(cid)
            with self._connect() as conn:
                conn.execute(f"UPDATE conversations SET {', '.join(updates)} WHERE id = ?", values)
        return self.get_conversation(cid)

    def delete_conversation(self, cid: str) -> bool:
        self.init_chat_tables()
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM conversations WHERE id = ?", (cid,))
            return cur.rowcount > 0

    def add_message(self, cid: str, role: str, text: str, sources: List[Dict] | None = None) -> None:
        import json
        self.init_chat_tables()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO messages (conversation_id, role, text, sources) VALUES (?, ?, ?, ?)",
                (cid, role, text, json.dumps(sources or [])),
            )
            conn.execute("UPDATE conversations SET updated_at = datetime('now') WHERE id = ?", (cid,))
