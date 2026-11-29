"""Native Work Board MCP server: SQLite-backed job queue with states, leases, attempt caps and dead-lettering."""

from contextlib import closing
import json
import os
from pathlib import Path
import secrets
import sqlite3
import sys
import time

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from native_plugins.mcp_stdio import McpServer

STATES = ("queued", "leased", "done", "failed", "dead-letter")
DEFAULT_TTL = 300
DEFAULT_MAX_ATTEMPTS = 3


class WorkBoard:
    """SQLite job board with atomic leases, automatic expiry reclamation and attempt caps."""

    def __init__(self, db_path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init()

    def _connect(self):
        conn = sqlite3.connect(str(self.db_path), timeout=10, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _init(self):
        with closing(self._connect()) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS work_items (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    queue TEXT NOT NULL DEFAULT 'default',
                    priority INTEGER NOT NULL DEFAULT 0,
                    state TEXT NOT NULL DEFAULT 'queued',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL DEFAULT 3,
                    lease_owner TEXT DEFAULT '',
                    lease_token TEXT DEFAULT '',
                    lease_until REAL DEFAULT 0,
                    last_error TEXT DEFAULT '',
                    result TEXT DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_work_queue_state ON work_items(queue, state, priority DESC, created_at ASC)")

    def _reclaim_expired(self, conn, now):
        rows = conn.execute(
            "SELECT id, attempts, max_attempts FROM work_items WHERE state = 'leased' AND lease_until > 0 AND lease_until <= ?",
            (now,),
        ).fetchall()
        for row in rows:
            next_state = "dead-letter" if row["attempts"] >= row["max_attempts"] else "queued"
            conn.execute(
                "UPDATE work_items SET state = ?, lease_owner = '', lease_token = '', lease_until = 0, last_error = ?, updated_at = ? WHERE id = ?",
                (next_state, "Lease expired before completion.", now, row["id"]),
            )

    def _row_dict(self, row):
        if row is None:
            return None
        item = dict(row)
        try:
            item["payload"] = json.loads(item["payload"])
        except ValueError:
            pass
        return item

    def create(self, title, payload=None, *, queue="default", priority=0, max_attempts=DEFAULT_MAX_ATTEMPTS):
        title = str(title or "").strip()[:200]
        if not title:
            raise ValueError("Enter a title for the work item.")
        queue = str(queue or "default").strip()[:64] or "default"
        max_attempts = max(1, min(int(max_attempts), 20))
        priority = max(-100, min(int(priority), 100))
        now = time.time()
        ident = f"wb-{secrets.token_hex(6)}"
        body = json.dumps(payload if payload is not None else {}, ensure_ascii=False)
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                INSERT INTO work_items (id, title, payload, queue, priority, state, attempts, max_attempts, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, 'queued', 0, ?, ?, ?)
                """,
                (ident, title, body, queue, priority, max_attempts, now, now),
            )
            row = conn.execute("SELECT * FROM work_items WHERE id = ?", (ident,)).fetchone()
            conn.execute("COMMIT")
        return self._row_dict(row)

    def list_items(self, *, queue=None, state=None, limit=50):
        limit = max(1, min(int(limit), 200))
        now = time.time()
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._reclaim_expired(conn, now)
            clauses, params = [], []
            if queue:
                clauses.append("queue = ?")
                params.append(str(queue))
            if state:
                if state not in STATES:
                    conn.execute("ROLLBACK")
                    raise ValueError(f"Unknown state {state!r}.")
                clauses.append("state = ?")
                params.append(state)
            where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
            rows = conn.execute(
                f"SELECT * FROM work_items {where} ORDER BY priority DESC, created_at ASC LIMIT ?",
                (*params, limit),
            ).fetchall()
            conn.execute("COMMIT")
        return [self._row_dict(row) for row in rows]

    def claim_next(self, worker, *, queue="default", lease_seconds=DEFAULT_TTL):
        worker = str(worker or "").strip()[:80]
        if not worker:
            raise ValueError("Provide a worker name to claim a work item.")
        ttl = max(5, min(int(lease_seconds), 86400))
        now = time.time()
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._reclaim_expired(conn, now)
            row = conn.execute(
                "SELECT * FROM work_items WHERE queue = ? AND state = 'queued' ORDER BY priority DESC, created_at ASC LIMIT 1",
                (queue,),
            ).fetchone()
            if row is None:
                conn.execute("COMMIT")
                return None
            token = secrets.token_hex(8)
            conn.execute(
                """
                UPDATE work_items
                SET state = 'leased', attempts = attempts + 1, lease_owner = ?, lease_token = ?, lease_until = ?, updated_at = ?
                WHERE id = ?
                """,
                (worker, token, now + ttl, now, row["id"]),
            )
            updated = conn.execute("SELECT * FROM work_items WHERE id = ?", (row["id"],)).fetchone()
            conn.execute("COMMIT")
        return self._row_dict(updated)

    def renew_lease(self, item_id, lease_token, *, lease_seconds=DEFAULT_TTL):
        ttl = max(5, min(int(lease_seconds), 86400))
        now = time.time()
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM work_items WHERE id = ?", (item_id,)).fetchone()
            if row is None or row["state"] != "leased" or row["lease_token"] != lease_token:
                conn.execute("ROLLBACK")
                raise ValueError("Active lease not found for this item and token.")
            conn.execute(
                "UPDATE work_items SET lease_until = ?, updated_at = ? WHERE id = ?",
                (now + ttl, now, item_id),
            )
            updated = conn.execute("SELECT * FROM work_items WHERE id = ?", (item_id,)).fetchone()
            conn.execute("COMMIT")
        return self._row_dict(updated)

    def complete(self, item_id, lease_token, result=""):
        now = time.time()
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM work_items WHERE id = ?", (item_id,)).fetchone()
            if row is None or row["state"] != "leased" or row["lease_token"] != lease_token:
                conn.execute("ROLLBACK")
                raise ValueError("Active lease not found for this item and token.")
            conn.execute(
                "UPDATE work_items SET state = 'done', lease_owner = '', lease_token = '', lease_until = 0, result = ?, updated_at = ? WHERE id = ?",
                (str(result or "")[:4000], now, item_id),
            )
            updated = conn.execute("SELECT * FROM work_items WHERE id = ?", (item_id,)).fetchone()
            conn.execute("COMMIT")
        return self._row_dict(updated)

    def fail(self, item_id, lease_token, error=""):
        now = time.time()
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM work_items WHERE id = ?", (item_id,)).fetchone()
            if row is None or row["state"] != "leased" or row["lease_token"] != lease_token:
                conn.execute("ROLLBACK")
                raise ValueError("Active lease not found for this item and token.")
            next_state = "dead-letter" if row["attempts"] >= row["max_attempts"] else "queued"
            conn.execute(
                "UPDATE work_items SET state = ?, lease_owner = '', lease_token = '', lease_until = 0, last_error = ?, updated_at = ? WHERE id = ?",
                (next_state, str(error or "")[:2000], now, item_id),
            )
            updated = conn.execute("SELECT * FROM work_items WHERE id = ?", (item_id,)).fetchone()
            conn.execute("COMMIT")
        return self._row_dict(updated)


def _board(env=None):
    src = env if env is not None else os.environ
    path = str(src.get("AW_WORKBOARD_DB", "")).strip()
    if not path:
        import runtime

        path = str(Path(runtime.DATA) / "workboard.sqlite3")
    return WorkBoard(path)


def _read_only(env=None):
    src = env if env is not None else os.environ
    return str(src.get("AW_WORKBOARD_READ_ONLY", "")).strip().lower() in ("1", "true", "yes")


def build_server(env=None):
    server = McpServer("workbench-workboard", "1.0.0")

    def require_write():
        if _read_only(env):
            raise ValueError("Work board is in read-only mode; turn off read-only in Settings, Plugins to modify items.")

    server.tool(
        "list_items",
        "List work board items filtered by optional queue and state.",
        {
            "type": "object",
            "properties": {
                "queue": {"type": "string"},
                "state": {"type": "string", "enum": list(STATES)},
                "limit": {"type": "integer"},
            },
        },
        lambda args: {"items": _board(env).list_items(queue=args.get("queue"), state=args.get("state"), limit=args.get("limit", 50))},
    )
    server.tool(
        "create_item",
        "Add a new queued work item with attempt cap and priority.",
        {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "payload": {"type": "object"},
                "queue": {"type": "string"},
                "priority": {"type": "integer"},
                "max_attempts": {"type": "integer"},
            },
            "required": ["title"],
        },
        lambda args: (
            require_write(),
            _board(env).create(
                args.get("title"),
                args.get("payload"),
                queue=args.get("queue", "default"),
                priority=args.get("priority", 0),
                max_attempts=args.get("max_attempts", DEFAULT_MAX_ATTEMPTS),
            ),
        )[1],
    )
    server.tool(
        "claim_next",
        "Atomically claim the highest-priority queued item with a timed lease.",
        {
            "type": "object",
            "properties": {
                "worker": {"type": "string"},
                "queue": {"type": "string"},
                "lease_seconds": {"type": "integer"},
            },
            "required": ["worker"],
        },
        lambda args: (
            require_write(),
            {"item": _board(env).claim_next(args.get("worker"), queue=args.get("queue", "default"), lease_seconds=args.get("lease_seconds", DEFAULT_TTL))},
        )[1],
    )
    server.tool(
        "renew_lease",
        "Extend the lease on an active item.",
        {
            "type": "object",
            "properties": {
                "item_id": {"type": "string"},
                "lease_token": {"type": "string"},
                "lease_seconds": {"type": "integer"},
            },
            "required": ["item_id", "lease_token"],
        },
        lambda args: (
            require_write(),
            _board(env).renew_lease(args.get("item_id"), args.get("lease_token"), lease_seconds=args.get("lease_seconds", DEFAULT_TTL)),
        )[1],
    )
    server.tool(
        "complete_item",
        "Mark a leased item as done.",
        {
            "type": "object",
            "properties": {
                "item_id": {"type": "string"},
                "lease_token": {"type": "string"},
                "result": {"type": "string"},
            },
            "required": ["item_id", "lease_token"],
        },
        lambda args: (require_write(), _board(env).complete(args.get("item_id"), args.get("lease_token"), args.get("result", "")))[1],
    )
    server.tool(
        "fail_item",
        "Record a failed attempt; requeues or moves to dead-letter when max_attempts is reached.",
        {
            "type": "object",
            "properties": {
                "item_id": {"type": "string"},
                "lease_token": {"type": "string"},
                "error": {"type": "string"},
            },
            "required": ["item_id", "lease_token"],
        },
        lambda args: (require_write(), _board(env).fail(args.get("item_id"), args.get("lease_token"), args.get("error", "")))[1],
    )
    return server


if __name__ == "__main__":
    build_server().serve()
