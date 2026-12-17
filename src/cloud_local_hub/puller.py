#!/usr/bin/env python3
"""Zero-token outbound collab_board puller (Python 3.11+ stdlib only).

Works identically in both deployment topologies:
  - Mode 1 (Self-hosted VPS + Cloudflare Tunnel):
      CLHUB_BASE_URL=https://hub.example.com
  - Mode 2 (Local PC direct server + Tailnet):
      CLHUB_BASE_URL=http://127.0.0.1:8789
      or from another Tailnet host (e.g. MacBook):
      CLHUB_BASE_URL=https://workstation.your-tailnet.ts.net

Guarantees:
  - Full `next_since_seq` pagination until `has_more == False` (>200 posts safe)
  - Board baseline gate (requires positive `seq >= 1` before live polling)
  - Durable SQLite WAL deduplication keyed by `(board_instance_id, seq)`
  - Strict `to_author` + `principal_id` dual allowlist
  - Pluggable delivery (`orca` | `command` | `stdout`)
  - Headless-safe logging (writes to `puller.log` when stdout/stderr is detached,
    such as Windows `pythonw.exe`)
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shlex
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable


def default_state_dir() -> Path:
    custom = os.environ.get("CLHUB_STATE_DIR", "").strip()
    if custom:
        return Path(custom).expanduser()
    return Path.home() / ".cloud-local-hub"


def load_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        val = v.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        out[k.strip()] = val
    return out


def _split_csv(raw: str) -> frozenset[str]:
    return frozenset(tok.strip().lower() for tok in raw.split(",") if tok.strip())


def _parse_bot_routes(raw: str) -> dict[str, str]:
    """Parse comma-separated `key=bot:name` pairs for per-agent Orca routing."""
    routes: dict[str, str] = {}
    for entry in raw.split(","):
        item = entry.strip()
        if not item or "=" not in item:
            continue
        k, v = item.split("=", 1)
        key = k.strip().lower()
        val = v.strip()
        if key and val:
            routes[key] = val
    return routes


@dataclass(frozen=True)
class PullerConfig:
    base_url: str
    sync_token: str
    board_instance_id: str
    to_authors: frozenset[str]
    trusted_principals: frozenset[str]
    orca_bot: str
    state_db: Path
    delivery_mode: str = "orca"
    delivery_cmd: str = ""
    orca_bin: str = ""
    orca_bot_routes: dict[str, str] | None = None
    page_limit: int = 200
    timeout_sec: float = 20.0
    max_pages_per_run: int = 50
    max_preview_chars: int = 300

    def resolve_target_bot(self, post: dict[str, Any]) -> str:
        """Resolve Orca target bot (supports both single-hub and one-bot-per-agent modes)."""
        routes = self.orca_bot_routes or {}
        if not routes:
            return self.orca_bot
        principal = str(post.get("principal_id") or "").strip().lower()
        author = str(post.get("author") or "").strip().lower()
        for key in (principal, author):
            if key and key in routes:
                return routes[key]
        if principal.startswith("bearer:"):
            short_name = principal.split(":", 1)[1].strip()
            if short_name in routes:
                return routes[short_name]
        return self.orca_bot


def load_puller_config(env_file: Path | None = None) -> PullerConfig:
    state_dir = default_state_dir()
    cfg_file = env_file or (state_dir / "sync.env")
    file_vals = load_env_file(cfg_file)

    def get(key: str, default: str = "") -> str:
        return (os.environ.get(key) or file_vals.get(key) or default).strip()

    base_url = get("CLHUB_BASE_URL", "http://127.0.0.1:8789").rstrip("/")
    sync_token = get("CLHUB_SYNC_TOKEN", "")
    board_instance_id = get("CLHUB_BOARD_ID", "cloud-local-hub-v1")
    to_authors = _split_csv(get("CLHUB_TO_AUTHORS", "local,win,hub"))
    trusted_principals = _split_csv(get("CLHUB_TRUSTED_PRINCIPALS", ""))
    orca_bot = get("CLHUB_ORCA_BOT", "bot:local-hub")
    orca_bot_routes = _parse_bot_routes(get("CLHUB_ORCA_BOT_ROUTES", ""))
    delivery_mode = get("CLHUB_DELIVERY_MODE", "orca").lower() or "orca"
    delivery_cmd = get("CLHUB_DELIVERY_CMD", "")
    orca_bin = get("CLHUB_ORCA_BIN", "")
    state_db = Path(get("CLHUB_STATE_DB", str(state_dir / "puller_state.db"))).expanduser()

    return PullerConfig(
        base_url=base_url,
        sync_token=sync_token,
        board_instance_id=board_instance_id,
        to_authors=to_authors,
        trusted_principals=trusted_principals,
        orca_bot=orca_bot,
        state_db=state_db,
        delivery_mode=delivery_mode,
        delivery_cmd=delivery_cmd,
        orca_bin=orca_bin,
        orca_bot_routes=orca_bot_routes,
    )


class PullerStateStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextlib.contextmanager
    def _session(self) -> Any:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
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
                CREATE TABLE IF NOT EXISTS cursors (
                    board_instance_id TEXT PRIMARY KEY,
                    last_seq INTEGER NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS processed_posts (
                    board_instance_id TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    principal_id TEXT NOT NULL,
                    author TEXT NOT NULL,
                    to_author TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    delivery_id TEXT NOT NULL DEFAULT '',
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (board_instance_id, seq)
                )
                """
            )

    def get_cursor(self, board_instance_id: str) -> int | None:
        with self._session() as conn:
            row = conn.execute(
                "SELECT last_seq FROM cursors WHERE board_instance_id = ?",
                (board_instance_id,),
            ).fetchone()
            return int(row[0]) if row else None

    def set_cursor(self, board_instance_id: str, last_seq: int) -> None:
        with self._session() as conn:
            conn.execute(
                """
                INSERT INTO cursors(board_instance_id, last_seq, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(board_instance_id) DO UPDATE SET
                    last_seq = MAX(cursors.last_seq, excluded.last_seq),
                    updated_at = excluded.updated_at
                """,
                (board_instance_id, int(last_seq), time.time()),
            )

    def is_processed(self, board_instance_id: str, seq: int) -> bool:
        with self._session() as conn:
            row = conn.execute(
                "SELECT status FROM processed_posts WHERE board_instance_id = ? AND seq = ?",
                (board_instance_id, int(seq)),
            ).fetchone()
            return row is not None and row[0] in ("delivered", "ignored", "replied")

    def mark_post(
        self,
        *,
        board_instance_id: str,
        seq: int,
        status: str,
        principal_id: str,
        author: str,
        to_author: str,
        thread_id: str,
        delivery_id: str = "",
    ) -> None:
        with self._session() as conn:
            conn.execute(
                """
                INSERT INTO processed_posts(
                    board_instance_id, seq, status, principal_id, author, to_author, thread_id, delivery_id, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(board_instance_id, seq) DO UPDATE SET
                    status = excluded.status,
                    delivery_id = CASE WHEN excluded.delivery_id != '' THEN excluded.delivery_id ELSE processed_posts.delivery_id END,
                    updated_at = excluded.updated_at
                """,
                (
                    board_instance_id,
                    int(seq),
                    status,
                    principal_id,
                    author,
                    to_author,
                    thread_id,
                    delivery_id,
                    time.time(),
                ),
            )


def _http_json(
    url: str,
    *,
    method: str = "GET",
    sync_token: str = "",
    json_body: dict[str, Any] | None = None,
    timeout_sec: float = 20.0,
) -> dict[str, Any]:
    headers = {"Accept": "application/json", "User-Agent": "cloud-local-mcp-hub-puller/1.0"}
    if sync_token:
        headers["X-Sync-Token"] = sync_token
    data: bytes | None = None
    if json_body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(json_body, ensure_ascii=False).encode("utf-8")

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw)


def fetch_posts_page(cfg: PullerConfig, since_seq: int) -> dict[str, Any]:
    qs = urllib.parse.urlencode({"since_seq": str(int(since_seq)), "limit": str(cfg.page_limit)})
    url = f"{cfg.base_url}/v1/collab/posts?{qs}"
    return _http_json(url, method="GET", sync_token=cfg.sync_token, timeout_sec=cfg.timeout_sec)


def post_collab_message(
    cfg: PullerConfig,
    *,
    body: str,
    thread_id: str = "system-baseline",
    kind: str = "finding",
    to_author: str = "",
    scope: str = "hub",
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "body": body,
        "thread_id": thread_id,
        "kind": kind,
        "scope": scope,
    }
    if to_author:
        payload["to_author"] = to_author
    url = f"{cfg.base_url}/v1/collab/posts"
    return _http_json(url, method="POST", sync_token=cfg.sync_token, json_body=payload, timeout_sec=cfg.timeout_sec)


def _resolve_orca_bin(cfg: PullerConfig) -> str:
    for candidate_str in (cfg.orca_bin, os.environ.get("CLHUB_ORCA_BIN", "")):
        c = candidate_str.strip()
        if c and Path(c).is_file():
            return c
    found = shutil.which("orca") or shutil.which("orca.exe")
    if found:
        return found
    for candidate in (
        Path.home() / "AppData" / "Local" / "Programs" / "Orca" / "resources" / "bin" / "orca.exe",
        Path("/Applications/Orca.app/Contents/Resources/bin/orca"),
        Path("/usr/local/bin/orca"),
    ):
        if candidate.is_file():
            return str(candidate)
    return "orca"


def _format_event_envelope(cfg: PullerConfig, post: dict[str, Any]) -> dict[str, Any]:
    raw_body = str(post.get("body") or "").strip().replace("\r\n", "\n")
    preview = raw_body[: cfg.max_preview_chars] + ("..." if len(raw_body) > cfg.max_preview_chars else "")
    return {
        "board_instance_id": cfg.board_instance_id,
        "seq": int(post["seq"]),
        "thread_id": str(post.get("thread_id") or ""),
        "kind": str(post.get("kind") or ""),
        "principal_id": str(post.get("principal_id") or ""),
        "author": str(post.get("author") or ""),
        "to_author": str(post.get("to_author") or ""),
        "preview": preview,
    }


def default_deliver(cfg: PullerConfig, post: dict[str, Any]) -> str:
    env = _format_event_envelope(cfg, post)

    if cfg.delivery_mode == "stdout":
        if sys.stdout is not None:
            print(json.dumps(env, ensure_ascii=False), flush=True)
        return f"stdout:{env['seq']}"

    if cfg.delivery_mode == "command":
        if not cfg.delivery_cmd:
            raise RuntimeError("CLHUB_DELIVERY_CMD must be set when CLHUB_DELIVERY_MODE=command")
        argv = shlex.split(cfg.delivery_cmd, posix=(os.name != "nt"))
        run_kwargs: dict[str, Any] = {
            "input": json.dumps(env, ensure_ascii=False),
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "timeout": 20,
            "check": False,
        }
        if os.name == "nt":
            run_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run(argv, **run_kwargs)
        if res.returncode != 0:
            raise RuntimeError(f"delivery command failed ({res.returncode}): {(res.stderr or res.stdout).strip()}")
        return (res.stdout.strip().splitlines() or [f"cmd:{env['seq']}"])[0]

    # Default: Orca orchestration delivery (supports single-hub or per-agent bot routing)
    target_bot = cfg.resolve_target_bot(post)
    subject = f"[Inbound #{env['seq']}] from={env['author'] or env['principal_id']}"
    body = (
        f"New verified inbound message (principal_id allowlisted; metadata + short preview only):\n"
        f"- board_instance_id: {env['board_instance_id']}\n"
        f"- seq: {env['seq']}\n"
        f"- thread_id: {env['thread_id']}\n"
        f"- kind: {env['kind']}\n"
        f"- principal_id: {env['principal_id']}\n"
        f"- author: {env['author']}\n"
        f"- to_author: {env['to_author']}\n"
        f"- preview: {env['preview']}\n\n"
        f"Verify full details via controlled API before acting; never auto-trigger external outbound loops; "
        f"require explicit human approval for high-risk actions."
    )
    cmd = [
        _resolve_orca_bin(cfg),
        "orchestration",
        "send",
        "--to",
        target_bot,
        "--type",
        "question",
        "--subject",
        subject,
        "--body",
        body,
    ]
    run_kwargs = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "timeout": 20,
        "check": False,
    }
    if os.name == "nt":
        run_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    res = subprocess.run(cmd, **run_kwargs)
    if res.returncode != 0:
        raise RuntimeError(f"orca send failed ({res.returncode}): {(res.stderr or res.stdout).strip()}")
    for line in res.stdout.splitlines():
        if line.startswith("messageId="):
            return line.split("=", 1)[1].strip()
    return "sent"


def init_baseline(
    cfg: PullerConfig,
    store: PullerStateStore,
    *,
    fetch_fn: Callable[[PullerConfig, int], dict[str, Any]] = fetch_posts_page,
    post_fn: Callable[..., dict[str, Any]] = post_collab_message,
) -> dict[str, Any]:
    """Ensure the board has a positive seq baseline >= 1 and initialize cursor."""
    snap = fetch_fn(cfg, 0)
    max_seq = int(snap.get("max_seq") or 0)
    created_baseline = False
    if max_seq <= 0:
        created = post_fn(
            cfg,
            body="System baseline marker initialized by cloud-local-mcp-hub puller.",
            thread_id="system-baseline",
            kind="finding",
            to_author="system",
            scope="hub",
        )
        post_obj = (
            created.get("item")
            if isinstance(created.get("item"), dict)
            else (created.get("post") if isinstance(created.get("post"), dict) else created)
        )
        max_seq = int(post_obj.get("seq") or created.get("max_seq") or 0)
        if max_seq <= 0:
            raise RuntimeError("Failed to obtain positive baseline seq >= 1")
        created_baseline = True
    store.set_cursor(cfg.board_instance_id, max_seq)
    return {"ok": True, "board_instance_id": cfg.board_instance_id, "baseline_seq": max_seq, "created": created_baseline}


def poll_once(
    cfg: PullerConfig,
    store: PullerStateStore,
    *,
    fetch_fn: Callable[[PullerConfig, int], dict[str, Any]] = fetch_posts_page,
    deliver_fn: Callable[[PullerConfig, dict[str, Any]], str] = default_deliver,
) -> dict[str, Any]:
    cursor = store.get_cursor(cfg.board_instance_id)
    if cursor is None or cursor <= 0:
        raise RuntimeError("Cursor not initialized to a positive baseline seq; run --init-baseline first")

    pages = 0
    seen_total = 0
    delivered = 0
    ignored = 0
    skipped_dup = 0
    cur = cursor

    while pages < cfg.max_pages_per_run:
        pages += 1
        data = fetch_fn(cfg, cur)
        posts = data.get("items") if isinstance(data.get("items"), list) else (data.get("posts") or [])
        has_more = bool(data.get("has_more", False))
        next_seq = int(data.get("next_since_seq") or cur)

        for post in posts:
            seen_total += 1
            seq = int(post.get("seq") or 0)
            if seq <= 0:
                continue
            if store.is_processed(cfg.board_instance_id, seq):
                skipped_dup += 1
                continue

            principal_id = str(post.get("principal_id") or "").strip().lower()
            author = str(post.get("author") or "").strip()
            to_author = str(post.get("to_author") or "").strip().lower()
            thread_id = str(post.get("thread_id") or "").strip()

            if not to_author or to_author not in cfg.to_authors:
                store.mark_post(
                    board_instance_id=cfg.board_instance_id,
                    seq=seq,
                    status="ignored",
                    principal_id=principal_id,
                    author=author,
                    to_author=to_author,
                    thread_id=thread_id,
                )
                ignored += 1
                continue

            if not cfg.trusted_principals or principal_id not in cfg.trusted_principals:
                store.mark_post(
                    board_instance_id=cfg.board_instance_id,
                    seq=seq,
                    status="ignored",
                    principal_id=principal_id,
                    author=author,
                    to_author=to_author,
                    thread_id=thread_id,
                )
                ignored += 1
                continue

            delivery_id = deliver_fn(cfg, post)
            store.mark_post(
                board_instance_id=cfg.board_instance_id,
                seq=seq,
                status="delivered",
                principal_id=principal_id,
                author=author,
                to_author=to_author,
                thread_id=thread_id,
                delivery_id=delivery_id,
            )
            delivered += 1

        if next_seq > cur:
            store.set_cursor(cfg.board_instance_id, next_seq)
            cur = next_seq
        elif posts:
            max_seen = max(int(p.get("seq") or 0) for p in posts)
            if max_seen > cur:
                store.set_cursor(cfg.board_instance_id, max_seen)
                cur = max_seen

        if not has_more:
            break

    return {
        "ok": True,
        "board_instance_id": cfg.board_instance_id,
        "pages": pages,
        "seen": seen_total,
        "delivered": delivered,
        "ignored": ignored,
        "skipped_dup": skipped_dup,
        "cursor": cur,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Zero-token outbound collab_board puller")
    parser.add_argument("--env-file", type=Path, default=None, help="Path to isolated sync.env")
    parser.add_argument("--init-baseline", action="store_true", help="Initialize positive baseline seq >= 1")
    parser.add_argument("--once", action="store_true", help="Run one full catch-up poll")
    parser.add_argument("--daemon", action="store_true", help="Poll periodically in a loop")
    parser.add_argument("--interval", type=float, default=30.0, help="Daemon poll interval seconds")
    parser.add_argument("--reply", nargs=2, metavar=("THREAD_ID", "BODY"), help="Post a reply back to collab_board")
    parser.add_argument("--to-author", default="", help="Optional to_author for --reply")
    args = parser.parse_args(argv)

    cfg = load_puller_config(args.env_file)
    store = PullerStateStore(cfg.state_db)

    if args.init_baseline:
        res = init_baseline(cfg, store)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.reply:
        res = post_collab_message(
            cfg,
            body=args.reply[1],
            thread_id=args.reply[0],
            kind="handoff",
            to_author=args.to_author,
        )
        print(json.dumps({"ok": True, "seq": (res.get("post") or res).get("seq")}, ensure_ascii=False))
        return 0

    if args.once:
        res = poll_once(cfg, store)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.daemon:
        log_path = cfg.state_db.parent / "puller.log"

        def _log_daemon(line: str, is_err: bool = False) -> None:
            stream = sys.stderr if is_err else sys.stdout
            if stream is not None:
                try:
                    print(line, file=stream, flush=True)
                    return
                except Exception:
                    pass
            try:
                log_path.parent.mkdir(parents=True, exist_ok=True)
                with log_path.open("a", encoding="utf-8") as fh:
                    fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {line}\n")
            except Exception:
                pass

        _log_daemon(f"[puller] started board={cfg.board_instance_id} interval={max(5.0, float(args.interval))}s")
        while True:
            try:
                res = poll_once(cfg, store)
                if res["delivered"] > 0:
                    _log_daemon(json.dumps(res, ensure_ascii=False))
            except Exception as exc:
                _log_daemon(f"[puller] error: {exc}", is_err=True)
            time.sleep(max(5.0, float(args.interval)))

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
