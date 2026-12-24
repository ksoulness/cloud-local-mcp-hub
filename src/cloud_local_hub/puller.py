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
    orca_from: str = ""
    orca_bot_routes: dict[str, str] | None = None
    allow_empty_to_principals: frozenset[str] = frozenset()
    alert_bot: str = ""
    alert_threshold: int = 3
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
    to_authors = _split_csv(get("CLHUB_TO_AUTHORS", "local,local-bearer,win,mac,hub"))
    trusted_principals = _split_csv(get("CLHUB_TRUSTED_PRINCIPALS", ""))
    orca_bot = get("CLHUB_ORCA_BOT", "bot:hub")
    orca_bot_routes = _parse_bot_routes(get("CLHUB_ORCA_BOT_ROUTES", ""))
    allow_empty_to_principals = _split_csv(get("CLHUB_ALLOW_EMPTY_TO_PRINCIPALS", ""))
    alert_bot = get("CLHUB_ALERT_BOT", "")
    try:
        alert_threshold = max(1, int(get("CLHUB_ALERT_THRESHOLD", "3") or "3"))
    except ValueError:
        alert_threshold = 3
    delivery_mode = get("CLHUB_DELIVERY_MODE", "orca").lower() or "orca"
    delivery_cmd = get("CLHUB_DELIVERY_CMD", "")
    orca_bin = get("CLHUB_ORCA_BIN", "")
    orca_from = get("CLHUB_ORCA_FROM", "")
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
        orca_from=orca_from,
        orca_bot_routes=orca_bot_routes,
        allow_empty_to_principals=allow_empty_to_principals,
        alert_bot=alert_bot,
        alert_threshold=alert_threshold,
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
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS health_state (
                    board_instance_id TEXT PRIMARY KEY,
                    consecutive_failures INTEGER NOT NULL DEFAULT 0,
                    alert_active INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT NOT NULL DEFAULT '',
                    updated_at REAL NOT NULL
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

    def record_poll_success(self, board_instance_id: str) -> bool:
        """Reset failure counter on success; return True if recovering from an active alert."""
        with self._session() as conn:
            row = conn.execute(
                "SELECT alert_active FROM health_state WHERE board_instance_id = ?",
                (board_instance_id,),
            ).fetchone()
            was_alert = bool(row and int(row[0]) > 0)
            conn.execute(
                """
                INSERT INTO health_state(board_instance_id, consecutive_failures, alert_active, last_error, updated_at)
                VALUES (?, 0, 0, '', ?)
                ON CONFLICT(board_instance_id) DO UPDATE SET
                    consecutive_failures = 0,
                    alert_active = 0,
                    last_error = '',
                    updated_at = excluded.updated_at
                """,
                (board_instance_id, time.time()),
            )
            return was_alert

    def record_poll_failure(
        self,
        board_instance_id: str,
        error_msg: str,
        *,
        threshold: int = 3,
    ) -> tuple[bool, int]:
        """Increment failure counter; return `(should_send_alert, consecutive_failures)`."""
        with self._session() as conn:
            row = conn.execute(
                "SELECT consecutive_failures, alert_active FROM health_state WHERE board_instance_id = ?",
                (board_instance_id,),
            ).fetchone()
            prev_fails = int(row[0]) if row else 0
            alert_active = int(row[1]) if row else 0
            new_fails = prev_fails + 1
            should_alert = new_fails >= max(1, int(threshold)) and alert_active == 0
            new_alert_active = 1 if (alert_active or should_alert) else 0
            conn.execute(
                """
                INSERT INTO health_state(board_instance_id, consecutive_failures, alert_active, last_error, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(board_instance_id) DO UPDATE SET
                    consecutive_failures = excluded.consecutive_failures,
                    alert_active = excluded.alert_active,
                    last_error = excluded.last_error,
                    updated_at = excluded.updated_at
                """,
                (board_instance_id, new_fails, new_alert_active, str(error_msg)[:300], time.time()),
            )
            return should_alert, new_fails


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
        headers["X-Sync-Token"] = sync_token  # builtin backend / legacy gateway
        headers["Authorization"] = f"Bearer {sync_token}"  # hosted gateway instances only accept this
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
        Path.home() / "Applications" / "Orca.app" / "Contents" / "Resources" / "bin" / "orca",
        Path("/opt/homebrew/bin/orca"),
        Path("/usr/local/bin/orca"),
        Path.home() / ".local" / "bin" / "orca",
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


def _sender_from_args(cfg: PullerConfig) -> list[str]:
    """Explicit `--from` sender for headless runs (cron / Windows task) with no Orca handle.

    Inside a live Orca agent session/terminal Orca derives the sender itself and rejects
    an explicit `--from`, so only pass it when no session handle is present.
    """
    if os.environ.get("ORCA_AGENT_SESSION_ID") or os.environ.get("ORCA_TERMINAL_HANDLE"):
        return []
    return ["--from", cfg.orca_from] if cfg.orca_from else []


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
    cmd += _sender_from_args(cfg)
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

            # Strict identity check first: principal_id MUST be in explicit trusted list.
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

            # Destination check: deliver when to_author targets local, OR when to_author is empty
            # and this trusted principal is explicitly listed in allow_empty_to_principals.
            allow_empty_to = (not to_author) and (principal_id in cfg.allow_empty_to_principals)
            if not allow_empty_to and (not to_author or to_author not in cfg.to_authors):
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


def default_send_alert(cfg: PullerConfig, consecutive_failures: int, error_msg: str) -> str:
    if not cfg.alert_bot:
        return "alert_disabled"
    subject = f"[Alert] {cfg.board_instance_id} pull failed {consecutive_failures}x"
    body = (
        f"cloud-local-mcp-hub puller failed {consecutive_failures} consecutive polls to {cfg.base_url}.\n"
        f"- board_instance_id: {cfg.board_instance_id}\n"
        f"- last_error: {str(error_msg)[:240]}\n"
        f"(Deduplicated until next successful poll.)"
    )
    cmd = [
        _resolve_orca_bin(cfg),
        "orchestration",
        "send",
        "--to",
        cfg.alert_bot,
        "--type",
        "question",
        "--subject",
        subject,
        "--body",
        body,
    ]
    cmd += _sender_from_args(cfg)
    run_kwargs: dict[str, Any] = {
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
        raise RuntimeError(f"orca alert send failed ({res.returncode}): {(res.stderr or res.stdout).strip()}")
    return "alert_sent"


def run_poll_cycle(
    cfg: PullerConfig,
    store: PullerStateStore,
    *,
    poll_fn: Callable[[PullerConfig, PullerStateStore], dict[str, Any]] = poll_once,
    alert_fn: Callable[[PullerConfig, int, str], str] = default_send_alert,
    alert_threshold: int | None = None,
) -> dict[str, Any]:
    """Run one poll cycle with consecutive-failure deduplicated alerting and auto-reset."""
    threshold = alert_threshold if alert_threshold is not None else cfg.alert_threshold
    try:
        res = poll_fn(cfg, store)
        recovered = store.record_poll_success(cfg.board_instance_id)
        out = dict(res)
        out["recovered_from_alert"] = recovered
        return out
    except Exception as exc:
        err_text = f"{exc.__class__.__name__}: {exc}"
        should_alert, fails = store.record_poll_failure(
            cfg.board_instance_id,
            err_text,
            threshold=threshold,
        )
        alerted = False
        alert_err = ""
        if should_alert:
            try:
                status = alert_fn(cfg, fails, err_text)
                alerted = status != "alert_disabled"
            except Exception as aexc:
                alert_err = f"{aexc.__class__.__name__}: {aexc}"
        return {
            "ok": False,
            "error": err_text,
            "consecutive_failures": fails,
            "alerted": alerted,
            "alert_error": alert_err,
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
            res = run_poll_cycle(cfg, store)
            if not res.get("ok"):
                _log_daemon(f"[puller] error (fails={res.get('consecutive_failures')}): {res.get('error')}", is_err=True)
            elif res.get("delivered", 0) > 0 or res.get("recovered_from_alert"):
                _log_daemon(json.dumps(res, ensure_ascii=False))
            time.sleep(max(5.0, float(args.interval)))

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
