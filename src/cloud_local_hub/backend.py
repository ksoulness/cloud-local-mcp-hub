#!/usr/bin/env python3
"""Built-in lightweight loopback collab backend (zero extra dependencies beyond starlette/uvicorn).

Provides a drop-in SQLite-backed backend on 127.0.0.1:8788 for users who want
cloud-local-mcp-hub to work immediately out of the box without installing a
separate upstream GemBridge server:
  - GET/POST /v1/collab/posts  (seq pagination, X-GemBridge-Client identity)
  - POST /mcp                  (Streamable HTTP JSON-RPC for collab_board)
  - GET /.well-known/oauth-protected-resource (health discovery)

Note: For full OAuth 2.1 Dynamic Client Registration (DCR + PKCE S256) required
by web-only connectors such as Gemini Web / ChatGPT / Muse, run external
GemBridge on 127.0.0.1:8788 instead — guard.py and puller.py work identically
with both backends.
"""

from __future__ import annotations

import contextlib
import hmac
import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

COLLAB_TOOL_DEF: dict[str, Any] = {
    "name": "collab_board",
    "description": "Read and post messages on the self-hosted bidirectional board (actions: read, post, threads, blockers).",
    "inputSchema": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["read", "post", "threads", "blockers"]},
            "body": {"type": "string"},
            "thread_id": {"type": "string"},
            "kind": {"type": "string"},
            "to_author": {"type": "string"},
            "scope": {"type": "string"},
            "since_seq": {"type": "integer", "minimum": 0},
            "limit": {"type": "integer", "minimum": 1, "maximum": 200},
        },
        "required": ["action"],
    },
}


class BoardStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextlib.contextmanager
    def _session(self) -> Any:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._session() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS posts (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    thread_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    scope TEXT NOT NULL,
                    author TEXT NOT NULL,
                    principal_id TEXT NOT NULL,
                    to_author TEXT NOT NULL,
                    body TEXT NOT NULL,
                    created_at REAL NOT NULL
                )
                """
            )

    def max_seq(self) -> int:
        with self._session() as conn:
            row = conn.execute("SELECT COALESCE(MAX(seq), 0) AS m FROM posts").fetchone()
            return int(row["m"]) if row else 0

    def add_post(
        self,
        *,
        body: str,
        thread_id: str = "general",
        kind: str = "finding",
        scope: str = "hub",
        author: str = "local-bearer",
        principal_id: str = "bearer:local-bearer",
        to_author: str = "local",
    ) -> dict[str, Any]:
        now = time.time()
        with self._session() as conn:
            cur = conn.execute(
                """
                INSERT INTO posts(thread_id, kind, scope, author, principal_id, to_author, body, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    thread_id.strip() or "general",
                    kind.strip() or "finding",
                    scope.strip() or "hub",
                    author.strip() or "local-bearer",
                    principal_id.strip() or "bearer:local-bearer",
                    to_author.strip(),
                    body,
                    now,
                ),
            )
            seq = int(cur.lastrowid)
        return {
            "seq": seq,
            "thread_id": thread_id.strip() or "general",
            "kind": kind.strip() or "finding",
            "scope": scope.strip() or "hub",
            "author": author.strip() or "local-bearer",
            "principal_id": principal_id.strip() or "bearer:local-bearer",
            "to_author": to_author.strip(),
            "body": body,
            "created_at": now,
        }

    def list_posts(
        self,
        *,
        since_seq: int = 0,
        limit: int = 100,
        thread_id: str = "",
        kind: str = "",
    ) -> dict[str, Any]:
        lim = max(1, min(200, int(limit)))
        clauses = ["seq > ?"]
        params: list[Any] = [int(since_seq)]
        if thread_id.strip():
            clauses.append("thread_id = ?")
            params.append(thread_id.strip())
        if kind.strip():
            clauses.append("kind = ?")
            params.append(kind.strip())
        where_sql = " AND ".join(clauses)
        with self._session() as conn:
            rows = conn.execute(
                f"SELECT seq, thread_id, kind, scope, author, principal_id, to_author, body, created_at "
                f"FROM posts WHERE {where_sql} ORDER BY seq ASC LIMIT ?",
                (*params, lim + 1),
            ).fetchall()
            mseq = int(conn.execute("SELECT COALESCE(MAX(seq), 0) FROM posts").fetchone()[0])
        has_more = len(rows) > lim
        items = [dict(r) for r in rows[:lim]]
        next_since = int(items[-1]["seq"]) if items else int(since_seq)
        return {
            "ok": True,
            "items": items,
            "posts": items,
            "max_seq": mseq,
            "next_since_seq": next_since,
            "has_more": has_more,
        }

    def list_threads(self) -> list[dict[str, Any]]:
        with self._session() as conn:
            rows = conn.execute(
                """
                SELECT thread_id, COUNT(*) AS count, MAX(seq) AS latest_seq
                FROM posts
                GROUP BY thread_id
                ORDER BY latest_seq DESC
                LIMIT 100
                """
            ).fetchall()
        return [dict(r) for r in rows]


def _read_token_from_env(env_file: Path, key: str) -> str:
    if not env_file.is_file():
        return ""
    for raw in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        if k.strip() == key:
            return v.strip().strip("'").strip('"')
    return ""


def create_backend_app(
    *,
    db_path: Path | None = None,
    gateway_token: str | None = None,
    public_base_url: str | None = None,
) -> Starlette:
    state_dir = Path(os.environ.get("CLHUB_STATE_DIR", "")).expanduser() if os.environ.get("CLHUB_STATE_DIR") else (Path.home() / ".cloud-local-hub")
    resolved_db = db_path or Path(os.environ.get("CLHUB_BACKEND_DB", str(state_dir / "backend_board.db"))).expanduser()
    tok = (gateway_token if gateway_token is not None else os.environ.get("TASK_GATEWAY_TOKEN", "")).strip()
    if not tok:
        env_path = Path(os.environ.get("CLHUB_BACKEND_ENV_FILE", str(state_dir / "backend.env"))).expanduser()
        tok = _read_token_from_env(env_path, "TASK_GATEWAY_TOKEN")
    pub_base = (public_base_url or os.environ.get("CLHUB_PUBLIC_BASE_URL") or "http://127.0.0.1:8789").rstrip("/")
    store = BoardStore(resolved_db)

    def _check_auth(request: Request) -> tuple[bool, str, str]:
        if not tok:
            return False, "", ""
        raw = (request.headers.get("authorization") or "").strip()
        if not raw.lower().startswith("bearer "):
            return False, "", ""
        provided = raw[7:].strip()
        if not provided or not hmac.compare_digest(provided, tok):
            return False, "", ""
        client = (request.headers.get("x-gembridge-client") or "").strip() or "local-bearer"
        return True, client, f"bearer:{client}"

    async def well_known(request: Request) -> Response:
        return JSONResponse(
            {
                "resource": f"{pub_base}/mcp",
                "authorization_servers": [pub_base],
                "backend": "cloud-local-mcp-hub-builtin",
            }
        )

    async def collab_posts(request: Request) -> Response:
        ok, author, principal_id = _check_auth(request)
        if not ok:
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        if request.method == "GET":
            since_seq = int(request.query_params.get("since_seq", "0") or "0")
            limit = int(request.query_params.get("limit", "100") or "100")
            thread_id = request.query_params.get("thread_id", "")
            return JSONResponse(store.list_posts(since_seq=since_seq, limit=limit, thread_id=thread_id))
        if request.method == "POST":
            data = await request.json()
            body = str(data.get("body") or "").strip()
            if not body:
                return JSONResponse({"ok": False, "error": "body_required"}, status_code=400)
            post = store.add_post(
                body=body,
                thread_id=str(data.get("thread_id") or "general"),
                kind=str(data.get("kind") or "finding"),
                scope=str(data.get("scope") or "hub"),
                author=author,
                principal_id=principal_id,
                to_author=str(data.get("to_author") or ""),
            )
            return JSONResponse({"ok": True, "post": post, "item": post, "max_seq": post["seq"]})
        return JSONResponse({"ok": False, "error": "method_not_allowed"}, status_code=405)

    async def mcp_endpoint(request: Request) -> Response:
        ok, author, principal_id = _check_auth(request)
        if not ok:
            return JSONResponse(
                {"ok": False, "error": "unauthorized"},
                status_code=401,
                headers={"WWW-Authenticate": f'Bearer resource_metadata="{pub_base}/.well-known/oauth-protected-resource/mcp"'},
            )
        if request.method != "POST":
            return JSONResponse({"ok": True})
        payload = await request.json()
        is_batch = isinstance(payload, list)
        items = payload if is_batch else [payload]
        out: list[dict[str, Any]] = []
        for req_obj in items:
            req_id = req_obj.get("id")
            method = req_obj.get("method", "")
            if method == "notifications/initialized" or req_id is None:
                continue
            if method == "initialize":
                out.append(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "protocolVersion": "2024-11-05",
                            "capabilities": {"tools": {}},
                            "serverInfo": {"name": "cloud-local-mcp-hub-builtin", "version": "1.1.0"},
                        },
                    }
                )
            elif method == "ping":
                out.append({"jsonrpc": "2.0", "id": req_id, "result": {}})
            elif method == "tools/list":
                out.append({"jsonrpc": "2.0", "id": req_id, "result": {"tools": [COLLAB_TOOL_DEF]}})
            elif method == "tools/call":
                params = req_obj.get("params") or {}
                args = params.get("arguments") or {}
                action = str(args.get("action") or "").strip().lower()
                if action == "post":
                    post = store.add_post(
                        body=str(args.get("body") or ""),
                        thread_id=str(args.get("thread_id") or "general"),
                        kind=str(args.get("kind") or "finding"),
                        scope=str(args.get("scope") or "hub"),
                        author=author,
                        principal_id=principal_id,
                        to_author=str(args.get("to_author") or "local"),
                    )
                    res_data: dict[str, Any] = {"ok": True, "post": post}
                elif action == "read":
                    res_data = store.list_posts(
                        since_seq=int(args.get("since_seq") or 0),
                        limit=int(args.get("limit") or 20),
                        thread_id=str(args.get("thread_id") or ""),
                    )
                elif action == "threads":
                    res_data = {"ok": True, "threads": store.list_threads()}
                elif action == "blockers":
                    res_data = store.list_posts(since_seq=0, limit=50, kind="blocker")
                else:
                    res_data = {"ok": False, "error": f"unsupported_action:{action}"}
                out.append(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "content": [{"type": "text", "text": json.dumps(res_data, ensure_ascii=False)}],
                            "structuredContent": res_data,
                        },
                    }
                )
            else:
                out.append({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}})

        if not out:
            return Response(status_code=202)
        return JSONResponse(out if is_batch else out[0])

    return Starlette(
        routes=[
            Route("/.well-known/oauth-protected-resource", well_known, methods=["GET"]),
            Route("/.well-known/oauth-protected-resource/mcp", well_known, methods=["GET"]),
            Route("/v1/collab/posts", collab_posts, methods=["GET", "POST"]),
            Route("/mcp", mcp_endpoint, methods=["GET", "POST", "DELETE"]),
            Route("/mcp/ro", mcp_endpoint, methods=["GET", "POST", "DELETE"]),
        ]
    )


def run_backend(*, host: str = "127.0.0.1", port: int = 8788, db_path: Path | None = None) -> int:
    import uvicorn

    if host not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit(f"Built-in backend must bind strictly to loopback, got {host!r}")
    app = create_backend_app(db_path=db_path)
    uvicorn.run(app, host=host, port=port, log_level="warning", ws="none", timeout_graceful_shutdown=3)
    return 0
