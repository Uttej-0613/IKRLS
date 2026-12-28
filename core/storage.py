from __future__ import annotations
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List


class Storage:
    """SQLite persistence layer for IKRLS documents and chunks."""

    def __init__(self, db_path: str | Path | None = None):
        base = Path(__file__).resolve().parent.parent / "data"
        self.db_path = Path(db_path) if db_path else base / "ikrls.db"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_db()

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=5)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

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
            doc_migrations = [
                ("doc_id", "TEXT NOT NULL DEFAULT ''"),
                ("content_hash", "TEXT NOT NULL DEFAULT ''"),
                ("status", "TEXT NOT NULL DEFAULT 'ok'"),
                ("indexed_pages", "INTEGER NOT NULL DEFAULT 0"),
                ("failed_pages", "TEXT NOT NULL DEFAULT '[]'"),
                ("warnings", "TEXT NOT NULL DEFAULT '[]'"),
                ("extraction_method", "TEXT NOT NULL DEFAULT 'native'"),
            ]
            for col, ddl in doc_migrations:
                if col not in doc_cols:
                    conn.execute(f"ALTER TABLE documents ADD COLUMN {col} {ddl}")

            chunk_cols = {r["name"] for r in conn.execute("PRAGMA table_info(chunks)").fetchall()}
            chunk_migrations = [
                ("section", "TEXT NOT NULL DEFAULT 'Document'"),
                ("content_type", "TEXT NOT NULL DEFAULT 'text'"),
                ("heading", "TEXT NOT NULL DEFAULT ''"),
                ("extraction_method", "TEXT NOT NULL DEFAULT 'native'"),
                ("confidence", "REAL NOT NULL DEFAULT 100.0"),
            ]
            for col, ddl in chunk_migrations:
                if col not in chunk_cols:
                    conn.execute(f"ALTER TABLE chunks ADD COLUMN {col} {ddl}")

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS extraction_cache (
                    content_hash TEXT NOT NULL,
                    page INTEGER NOT NULL,
                    payload TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    PRIMARY KEY (content_hash, page)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS embedding_cache (
                    text_hash TEXT NOT NULL,
                    model TEXT NOT NULL,
                    vector BLOB NOT NULL,
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    PRIMARY KEY (text_hash, model)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS workspace_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
                )
                """
            )

            conn.execute("CREATE INDEX IF NOT EXISTS ix_chunks_source ON chunks(source)")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_documents_doc_id ON documents(doc_id)")

            from core.migrations import run_migrations
            run_migrations(conn)

    def get_setting(self, key: str, default: str = "") -> str:
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM workspace_settings WHERE key = ?", (key,)).fetchone()
            return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO workspace_settings (key, value, updated_at) VALUES (?, ?, datetime('now')) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = datetime('now')",
                (key, value),
            )

    def get_cached_page(self, content_hash: str, page: int) -> Dict[str, Any] | None:
        import json
        if not content_hash:
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload FROM extraction_cache WHERE content_hash = ? AND page = ?",
                (content_hash, page),
            ).fetchone()
            if not row:
                return None
            try:
                return json.loads(row["payload"])
            except Exception:
                return None

    def set_cached_page(self, content_hash: str, page: int, segment: Dict[str, Any]) -> None:
        import json
        if not content_hash:
            return
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO extraction_cache (content_hash, page, payload) VALUES (?, ?, ?)",
                (content_hash, page, json.dumps(segment, ensure_ascii=False)),
            )

    def get_cached_embeddings(self, text_hashes: List[str], model: str) -> Dict[str, bytes]:
        if not text_hashes or not model:
            return {}
        out: Dict[str, bytes] = {}
        with self._connect() as conn:
            for start in range(0, len(text_hashes), 200):
                batch = text_hashes[start:start + 200]
                placeholders = ",".join("?" for _ in batch)
                rows = conn.execute(
                    f"SELECT text_hash, vector FROM embedding_cache WHERE model = ? AND text_hash IN ({placeholders})",
                    [model, *batch],
                ).fetchall()
                for r in rows:
                    out[r["text_hash"]] = bytes(r["vector"])
        return out

    def set_cached_embeddings(self, entries: List[tuple[str, str, bytes]]) -> None:
        if not entries:
            return
        with self._connect() as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO embedding_cache (text_hash, model, vector) VALUES (?, ?, ?)",
                entries,
            )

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
        *,
        content_hash: str = "",
        status: str = "ok",
        indexed_pages: int | None = None,
        failed_pages: List[Dict[str, Any]] | None = None,
        warnings: List[str] | None = None,
        extraction_method: str = "native",
    ) -> None:
        import json
        word_count = len(text.split())
        idx_pages = indexed_pages if indexed_pages is not None else pages
        with self._connect() as conn:
            conn.execute("DELETE FROM chunks WHERE source = ?", (name,))
            conn.execute("DELETE FROM documents WHERE name = ?", (name,))
            conn.execute(
                """
                INSERT INTO documents (
                    name, doc_id, doc_type, pages, size_bytes, word_count, text,
                    content_hash, status, indexed_pages, failed_pages, warnings, extraction_method
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    name, doc_id, doc_type, pages, size_bytes, word_count, text,
                    content_hash, status, idx_pages,
                    json.dumps(failed_pages or [], ensure_ascii=False),
                    json.dumps(warnings or [], ensure_ascii=False),
                    extraction_method,
                ),
            )
            conn.executemany(
                """INSERT INTO chunks (source, chunk_id, page, section, content_type, heading, extraction_method, confidence, text)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    (
                        name,
                        c["chunk_id"],
                        c.get("page", 1),
                        c.get("section", "Document"),
                        c.get("content_type", "text"),
                        c.get("heading", c.get("section", "")),
                        c.get("extraction_method", "native"),
                        float(c.get("confidence", 100.0)),
                        c["text"],
                    )
                    for c in chunks
                ],
            )

    def delete_document(self, name: str) -> bool:
        import json
        self.init_chat_tables()
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM documents WHERE name = ?", (name,))
            if cur.rowcount:
                for chat in conn.execute("SELECT id, attached_docs FROM conversations").fetchall():
                    docs = json.loads(chat["attached_docs"])
                    if name in docs:
                        conn.execute("""UPDATE conversations SET attached_docs = ?,
                            context_start = COALESCE((SELECT MAX(id) FROM messages WHERE conversation_id = conversations.id),0)
                            WHERE id = ?""", (json.dumps([d for d in docs if d != name]), chat["id"]))
            return cur.rowcount > 0

    def clear_all(self) -> None:
        self.init_chat_tables()
        with self._connect() as conn:
            conn.execute("DELETE FROM chunks")
            conn.execute("DELETE FROM documents")
            conn.execute("""UPDATE conversations SET attached_docs = '[]',
                context_start = COALESCE((SELECT MAX(id) FROM messages WHERE conversation_id = conversations.id),0)""")

    def load_all_documents(self) -> Dict[str, Dict[str, Any]]:
        import json
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT name, doc_id, doc_type, pages, size_bytes, word_count, text, created_at,
                          content_hash, status, indexed_pages, failed_pages, warnings, extraction_method
                   FROM documents ORDER BY created_at DESC"""
            ).fetchall()
        out = {}
        for r in rows:
            try:
                failed = json.loads(r["failed_pages"] or "[]")
            except Exception:
                failed = []
            try:
                warns = json.loads(r["warnings"] or "[]")
            except Exception:
                warns = []
            out[r["name"]] = {
                "doc_id": r["doc_id"],
                "content_hash": r["content_hash"],
                "type": r["doc_type"],
                "pages": r["pages"],
                "indexed_pages": r["indexed_pages"] or r["pages"],
                "failed_pages": failed,
                "warnings": warns,
                "status": r["status"] or "ok",
                "extraction_method": r["extraction_method"] or "native",
                "size_bytes": r["size_bytes"],
                "words": r["word_count"],
                "text": r["text"],
                "created_at": r["created_at"],
            }
        return out

    def load_all_chunks(self) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT source, chunk_id, page, section, content_type, heading, extraction_method, confidence, text
                   FROM chunks ORDER BY id ASC"""
            ).fetchall()
        return [
            {
                "source": r["source"],
                "chunk_id": r["chunk_id"],
                "page": r["page"],
                "section": r["section"],
                "content_type": r["content_type"],
                "heading": r["heading"],
                "extraction_method": r["extraction_method"],
                "confidence": r["confidence"],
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
                    context_start INTEGER NOT NULL DEFAULT 0,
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

            cols = {r["name"] for r in conn.execute("PRAGMA table_info(conversations)")}
            if "context_start" not in cols:
                conn.execute("ALTER TABLE conversations ADD COLUMN context_start INTEGER NOT NULL DEFAULT 0")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_messages_conversation ON messages(conversation_id, id)")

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
            "context_start": r["context_start"],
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
                if fields.get("attached_docs") is not None:
                    old = conn.execute("SELECT attached_docs FROM conversations WHERE id = ?", (cid,)).fetchone()
                    if old and set(json.loads(old["attached_docs"])) != set(fields["attached_docs"]):
                        updates.append("context_start = COALESCE((SELECT MAX(id) FROM messages WHERE conversation_id = conversations.id), 0)")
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


    def add_exchange(self, cid, question, answer, sources, auto_title=None):
        """Persist both turns and optional title in one transaction."""
        import json
        self.init_chat_tables()
        with self._connect() as conn:
            conn.executemany(
                "INSERT INTO messages (conversation_id, role, text, sources) VALUES (?, ?, ?, ?)",
                [(cid, "user", question, "[]"), (cid, "ai", answer, json.dumps(sources))],
            )
            if auto_title:
                conn.execute("UPDATE conversations SET title = ?, updated_at = datetime('now') WHERE id = ?", (auto_title, cid))
            else:
                conn.execute("UPDATE conversations SET updated_at = datetime('now') WHERE id = ?", (cid,))

    def regenerate_exchange(self, cid, message_id, answer, sources):
        import json
        with self._connect() as conn:
            last = conn.execute("SELECT id, role FROM messages WHERE conversation_id = ? ORDER BY id DESC LIMIT 1", (cid,)).fetchone()
            if not last or last["id"] != message_id or last["role"] != "ai":
                return False
            conn.execute("UPDATE messages SET text = ?, sources = ? WHERE conversation_id = ? AND id = ?", (answer, json.dumps(sources), cid, message_id))
            conn.execute("UPDATE conversations SET updated_at = datetime('now') WHERE id = ?", (cid,))
            return True

    def reset_workspace(self):
        self.init_chat_tables()
        with self._connect() as conn:
            conn.execute("DELETE FROM conversations")
            conn.execute("DELETE FROM documents")
