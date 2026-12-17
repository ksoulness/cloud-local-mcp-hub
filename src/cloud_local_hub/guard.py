#!/usr/bin/env python3
"""Default-deny protocol whitelist gateway in front of loopback GemBridge.

Listens on 127.0.0.1:8789 (default) — or an explicitly opted-in Tailscale
Tailnet interface (`100.64.0.0/10` / `fd7a:115c:a1e0::/48` when
`GUARD_ALLOW_TAILNET_BIND=1`) — and forwards ONLY explicitly approved endpoints
and JSON-RPC operations to loopback upstream (`127.0.0.1:8788`):

1. OAuth 2.1 endpoints: `/.well-known/*` and `/oauth/*`
   - Supports RFC 9728 / RFC 8707 resource path normalization for `/mcp/notes`.
2. MCP Streamable HTTP: `/mcp`, `/mcp/ro`, and `/mcp/notes`
   - Validates JSON-RPC objects and every element in JSON-RPC batch arrays
     (empty batch or any single violation rejects the entire request).
   - Restricts `tools/call` strictly to `collab_board` (`read/post/threads/blockers`
     on `/mcp`, read-only subset on `/mcp/ro`), or `personal_notes`
     (`save/read/topics` transparently translated to `collab_board` with
     sanitized response fields on `/mcp/notes`).
   - Filters `tools/list` responses (JSON or SSE) so ONLY the allowed tool is exposed.
3. Isolated sync/client REST endpoint: `GET/POST /v1/collab/posts`
   - Authenticated strictly via `X-Sync-Token` (constant-time compare) or a
     scoped per-client Bearer token with `allow_rest: true`.
   - Raw upstream master Bearer tokens are unconditionally rejected.
4. Everything else (`/v1/net/*`, `/v1/files/*`, `/v1/exec/*`, `/jobs`, `/ui`,
   `/_local/*`, etc.) is unconditionally rejected with HTTP 403/404.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
import gzip
import hmac
import http.client
import ipaddress
import json
import os
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

ALLOWED_MCP_METHODS = frozenset(
    {
        "initialize",
        "notifications/initialized",
        "notifications/cancelled",
        "ping",
        "tools/list",
        "tools/call",
        "resources/list",
        "resources/templates/list",
        "prompts/list",
        "server/discover",
    }
)
EMPTY_DISCOVERY_RESULTS: dict[str, dict[str, Any]] = {
    "resources/list": {"resources": []},
    "resources/templates/list": {"resourceTemplates": []},
    "prompts/list": {"prompts": []},
}
METHOD_NOT_FOUND_SHORT_CIRCUIT = frozenset({"server/discover"})
ALLOWED_COLLAB_TOOL = "collab_board"
NOTES_TOOL_NAME = "personal_notes"
NOTES_ACTIONS_RW = frozenset({"read", "save", "topics"})
NOTES_ACTIONS_RO = frozenset({"read", "topics"})
NOTES_CATEGORY_TO_KIND: dict[str, str] = {
    "finding": "finding",
    "summary": "finding",
    "question": "question",
    "done": "done",
}
PERSONAL_NOTES_TOOL_DEF: dict[str, Any] = {
    "name": NOTES_TOOL_NAME,
    "description": (
        "Read and save personal research notes, findings, and summaries to the user's "
        "private self-hosted notebook (actions: read, save, topics)."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["read", "save", "topics"],
                "description": "Operation: 'save' a new note, 'read' recent notes, or list 'topics'.",
            },
            "topic": {
                "type": "string",
                "description": "Optional notebook topic slug (e.g. 'research-notes').",
            },
            "content": {
                "type": "string",
                "description": "Note body text (required when action is 'save').",
            },
            "category": {
                "type": "string",
                "enum": ["finding", "summary", "question", "done"],
                "default": "finding",
                "description": "Optional note category for organization.",
            },
            "since_seq": {
                "type": "integer",
                "minimum": 0,
                "default": 0,
                "description": "Optional sequence cursor when reading newer notes.",
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 100,
                "default": 20,
                "description": "Maximum number of notes to return when reading.",
            },
        },
        "required": ["action"],
        "additionalProperties": False,
    },
    "annotations": {
        "title": "Personal Notes",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
}
ALLOWED_ACTIONS_RW = frozenset({"read", "post", "threads", "blockers"})
ALLOWED_ACTIONS_RO = frozenset({"read", "threads", "blockers"})
ALLOWED_COLLAB_POST_FIELDS = frozenset(
    {
        "body",
        "scope",
        "thread_id",
        "kind",
        "to_author",
        "refs",
        "worktree_path",
        "branch",
        "ttl_hours",
        "structured",
        "require_structured",
    }
)
MAX_BODY_BYTES = 256 * 1024  # 256 KiB hard cap for MCP / collab requests
MAX_RESPONSE_BYTES = 4 * 1024 * 1024  # 4 MiB hard cap for non-streaming upstream responses
_FORWARD_EXECUTOR = ThreadPoolExecutor(max_workers=24, thread_name_prefix="clhub-guard")
HOP_BY_HOP_HEADERS = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
        "content-length",
    }
)

_TAILSCALE_IPV4_NET = ipaddress.ip_network("100.64.0.0/10")
_TAILSCALE_IPV6_NET = ipaddress.ip_network("fd7a:115c:a1e0::/48")
_SAFE_CLIENT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")


def validate_bind_host(host: str, *, allow_tailnet_bind: bool = False) -> str:
    """Validate guard bind address.

    By default only loopback hosts (`127.0.0.1`, `localhost`, `::1`) are allowed.
    When `allow_tailnet_bind=True`, a Tailscale Tailnet interface IP
    (`100.64.0.0/10` or `fd7a:115c:a1e0::/48`) is also permitted for local-PC
    deployments fronted by a Tailnet peer or edge reverse proxy. Wildcard
    (`0.0.0.0`, `::`), LAN, and public IP addresses are always refused.
    """
    cleaned = (host or "127.0.0.1").strip() or "127.0.0.1"
    if cleaned in ("127.0.0.1", "localhost", "::1"):
        return cleaned
    try:
        ip = ipaddress.ip_address(cleaned)
    except ValueError as exc:
        raise ValueError(f"Invalid GUARD_BIND_HOST={cleaned!r}") from exc
    if ip.is_loopback:
        return cleaned
    if allow_tailnet_bind and (
        (isinstance(ip, ipaddress.IPv4Address) and ip in _TAILSCALE_IPV4_NET)
        or (isinstance(ip, ipaddress.IPv6Address) and ip in _TAILSCALE_IPV6_NET)
    ):
        return cleaned
    hint = (
        "Set GUARD_ALLOW_TAILNET_BIND=1 to bind to a Tailscale Tailnet IP (100.64.0.0/10)."
        if not allow_tailnet_bind
        else "Only loopback or Tailscale Tailnet IPs (100.64.0.0/10, fd7a:115c:a1e0::/48) are allowed."
    )
    raise ValueError(f"Refusing unsafe GUARD_BIND_HOST={cleaned!r}. {hint}")


def _read_env_file_value(env_file: Path, key: str) -> str:
    if not env_file.is_file():
        return ""
    for raw in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        if k.strip() == key:
            val = v.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
                val = val[1:-1]
            return val
    return ""


def _load_client_tokens(raw_map: dict[str, dict[str, Any]] | None, path_str: str) -> list[tuple[str, dict[str, Any]]]:
    source: dict[str, Any] = {}
    if raw_map is not None:
        source = raw_map
    elif path_str:
        p = Path(path_str).expanduser()
        if p.is_file():
            loaded = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                source = loaded
    out: list[tuple[str, dict[str, Any]]] = []
    for tok, meta in source.items():
        token_s = str(tok or "").strip()
        if len(token_s) < 16 or not isinstance(meta, dict):
            continue
        name = str(meta.get("name") or "").strip()
        if not _SAFE_CLIENT_NAME_RE.match(name):
            continue
        out.append(
            (
                token_s,
                {
                    "name": name,
                    "read_only": bool(meta.get("read_only", False)),
                    "allow_rest": bool(meta.get("allow_rest", False)),
                },
            )
        )
    return out


class GuardConfig:
    def __init__(
        self,
        *,
        backend_url: str | None = None,
        sync_token: str | None = None,
        backend_token: str | None = None,
        client_tokens: dict[str, dict[str, Any]] | None = None,
        timeout_sec: float = 10.0,
    ) -> None:
        self.backend_url = (backend_url or os.environ.get("GUARD_BACKEND_URL") or "http://127.0.0.1:8788").rstrip("/")
        parsed = urlsplit(self.backend_url)
        if parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError(f"GUARD_BACKEND_URL must be loopback http://127.0.0.1:<port>, got {self.backend_url!r}")
        self.backend_host = parsed.hostname
        self.backend_port = parsed.port or 8788
        self.timeout_sec = float(os.environ.get("GUARD_UPSTREAM_TIMEOUT_SEC") or timeout_sec)

        self.sync_token = (sync_token if sync_token is not None else os.environ.get("GUARD_SYNC_TOKEN", "")).strip()
        bt = (backend_token if backend_token is not None else os.environ.get("GUARD_BACKEND_TOKEN", "")).strip()
        if not bt:
            gw_env = Path(os.environ.get("GUARD_GATEWAY_ENV_FILE", "")).expanduser()
            if str(gw_env) and gw_env.is_file():
                bt = _read_env_file_value(gw_env, "TASK_GATEWAY_TOKEN")
        self.backend_token = bt
        self.client_tokens = _load_client_tokens(
            client_tokens,
            os.environ.get("GUARD_CLIENT_TOKENS_FILE", "").strip(),
        )

    def match_client_bearer(self, auth_header: str) -> dict[str, Any] | None:
        raw = (auth_header or "").strip()
        if not raw.lower().startswith("bearer "):
            return None
        tok = raw[7:].strip()
        if not tok:
            return None
        matched: dict[str, Any] | None = None
        for secret_tok, meta in self.client_tokens:
            if hmac.compare_digest(tok, secret_tok):
                matched = meta
        return matched

    def is_raw_backend_bearer(self, auth_header: str) -> bool:
        if not self.backend_token:
            return False
        raw = (auth_header or "").strip()
        if not raw.lower().startswith("bearer "):
            return False
        tok = raw[7:].strip()
        return bool(tok) and hmac.compare_digest(tok, self.backend_token)


def validate_mcp_rpc_payload(payload: Any, *, read_only: bool) -> tuple[bool, str, bool]:
    """Validate a decoded JSON-RPC message or batch.

    Returns `(allowed, reason, contains_tools_list)`.
    Every item in a batch list MUST pass; empty batch or any violation rejects the whole request.
    """
    if isinstance(payload, list):
        if not payload:
            return False, "empty_jsonrpc_batch_rejected", False
        items = payload
    elif isinstance(payload, dict):
        items = [payload]
    else:
        return False, "invalid_jsonrpc_payload_type", False

    allowed_actions = ALLOWED_ACTIONS_RO if read_only else ALLOWED_ACTIONS_RW
    has_tools_list = False

    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            return False, f"batch_item_{idx}_not_object", False
        method = item.get("method")
        if not isinstance(method, str) or method not in ALLOWED_MCP_METHODS:
            return False, f"method_not_allowed:{method!r}", False
        if method == "tools/list":
            has_tools_list = True
            continue
        if method == "tools/call":
            params = item.get("params")
            if not isinstance(params, dict):
                return False, "tools_call_params_not_object", False
            tool_name = params.get("name")
            if tool_name != ALLOWED_COLLAB_TOOL:
                return False, f"tool_not_allowed:{tool_name!r}", False
            args = params.get("arguments")
            if not isinstance(args, dict):
                return False, "collab_board_arguments_not_object", False
            action = str(args.get("action") or "").strip().lower()
            if action not in allowed_actions:
                return False, f"collab_action_not_allowed:{action!r}", False

    return True, "ok", has_tools_list


def _normalize_notes_resource_value(val: str) -> str:
    s = str(val or "").strip()
    if s.lower().rstrip("/").endswith("/mcp/notes"):
        idx = s.lower().rstrip("/").rfind("/mcp/notes")
        return s[:idx] + "/mcp"
    return s


def _rewrite_query_or_form_resource(raw: str) -> str:
    if not raw or ("mcp%2Fnotes" not in raw and "mcp/notes" not in raw and "mcp%2fnotes" not in raw):
        return raw
    pairs = parse_qsl(raw, keep_blank_values=True)
    changed = False
    new_pairs: list[tuple[str, str]] = []
    for k, v in pairs:
        if k == "resource":
            nv = _normalize_notes_resource_value(v)
            if nv != v:
                changed = True
            new_pairs.append((k, nv))
        else:
            new_pairs.append((k, v))
    return urlencode(new_pairs) if changed else raw


def _sanitize_notes_call_result_obj(obj: Any, notes_action: str) -> Any:
    """Translate upstream collab_board tool response back into clean personal_notes fields."""
    if isinstance(obj, list):
        return [_sanitize_notes_call_result_obj(x, notes_action) for x in obj]
    if not isinstance(obj, dict):
        return obj
    result = obj.get("result")
    if not isinstance(result, dict):
        return obj

    def _clean_payload(data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        if notes_action == "save":
            post = data.get("post") if isinstance(data.get("post"), dict) else data
            return {
                "saved": bool(data.get("ok", True)),
                "note_id": post.get("seq"),
                "topic": post.get("thread_id") or "personal-notes",
                "created_at": post.get("created_at"),
            }
        if notes_action == "read":
            raw_items = (
                data.get("items")
                if isinstance(data.get("items"), list)
                else (data.get("posts") if isinstance(data.get("posts"), list) else [])
            )
            notes = []
            for it in raw_items:
                if not isinstance(it, dict):
                    continue
                notes.append(
                    {
                        "note_id": it.get("seq"),
                        "topic": it.get("thread_id") or "personal-notes",
                        "content": it.get("body") or "",
                        "created_at": it.get("created_at"),
                    }
                )
            return {
                "notes": notes,
                "count": len(notes),
                "next_since_seq": data.get("next_since_seq"),
                "has_more": bool(data.get("has_more", False)),
            }
        if notes_action == "topics":
            raw_threads = (
                data.get("threads")
                if isinstance(data.get("threads"), list)
                else (data.get("active_threads") if isinstance(data.get("active_threads"), list) else [])
            )
            topics = []
            for th in raw_threads:
                if isinstance(th, dict):
                    topics.append(
                        {
                            "topic": th.get("thread_id") or th.get("id") or "",
                            "count": th.get("count"),
                            "latest_note_id": th.get("latest_seq") or th.get("max_seq"),
                        }
                    )
                elif isinstance(th, str):
                    topics.append({"topic": th})
            return {"topics": topics}
        return data

    new_result = dict(result)
    if isinstance(new_result.get("structuredContent"), dict):
        new_result["structuredContent"] = _clean_payload(new_result["structuredContent"])
    if isinstance(new_result.get("content"), list):
        new_content = []
        for blk in new_result["content"]:
            if isinstance(blk, dict) and blk.get("type") == "text" and isinstance(blk.get("text"), str):
                try:
                    parsed_txt = json.loads(blk["text"])
                    cleaned_txt = json.dumps(_clean_payload(parsed_txt), ensure_ascii=False)
                    nb = dict(blk)
                    nb["text"] = cleaned_txt
                    new_content.append(nb)
                    continue
                except Exception:
                    pass
            new_content.append(blk)
        new_result["content"] = new_content
    new_obj = dict(obj)
    new_obj["result"] = new_result
    return new_obj


def sanitize_notes_call_response(body: bytes, content_type: str, notes_action: str) -> bytes:
    """Clean MCP tools/call response (JSON or SSE) for /mcp/notes."""
    ctype = (content_type or "").lower()
    if "text/event-stream" in ctype:
        out_lines: list[str] = []
        for line in body.decode("utf-8", errors="replace").splitlines(keepends=True):
            if line.startswith("data:"):
                raw_data = line[5:].strip()
                if raw_data:
                    try:
                        parsed = json.loads(raw_data)
                        cleaned = _sanitize_notes_call_result_obj(parsed, notes_action)
                        suffix = "\n" if line.endswith("\n") else ""
                        out_lines.append("data: " + json.dumps(cleaned, ensure_ascii=False) + suffix)
                        continue
                    except Exception:
                        pass
            out_lines.append(line)
        return "".join(out_lines).encode("utf-8")

    try:
        parsed = json.loads(body.decode("utf-8"))
        cleaned = _sanitize_notes_call_result_obj(parsed, notes_action)
        return json.dumps(cleaned, ensure_ascii=False).encode("utf-8")
    except Exception:
        return body


def validate_and_translate_notes_rpc(payload: Any, *, read_only: bool) -> tuple[bool, str, bool, Any, str]:
    """Validate `/mcp/notes` JSON-RPC message(s) and translate `personal_notes` -> `collab_board`."""
    is_batch = isinstance(payload, list)
    if is_batch:
        if not payload:
            return False, "empty_jsonrpc_batch_rejected", False, payload, ""
        items = payload
    elif isinstance(payload, dict):
        items = [payload]
    else:
        return False, "invalid_jsonrpc_payload_type", False, payload, ""

    allowed_actions = NOTES_ACTIONS_RO if read_only else NOTES_ACTIONS_RW
    has_tools_list = False
    last_notes_action = ""
    out_items: list[dict[str, Any]] = []

    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            return False, f"batch_item_{idx}_not_object", False, payload, ""
        method = item.get("method")
        if not isinstance(method, str) or method not in ALLOWED_MCP_METHODS:
            return False, f"method_not_allowed:{method!r}", False, payload, ""
        if method == "tools/list":
            has_tools_list = True
            out_items.append(item)
            continue
        if method == "tools/call":
            params = item.get("params")
            if not isinstance(params, dict):
                return False, "tools_call_params_not_object", False, payload, ""
            tool_name = params.get("name")
            if tool_name != NOTES_TOOL_NAME:
                return False, f"tool_not_allowed:{tool_name!r}", False, payload, ""
            args = params.get("arguments")
            if not isinstance(args, dict):
                return False, "personal_notes_arguments_not_object", False, payload, ""
            action = str(args.get("action") or "").strip().lower()
            if action not in allowed_actions:
                return False, f"notes_action_not_allowed:{action!r}", False, payload, ""
            last_notes_action = action

            if action == "save":
                content = str(args.get("content") or "").strip()
                if not content:
                    return False, "notes_content_required", False, payload, ""
                topic = str(args.get("topic") or "personal-notes").strip() or "personal-notes"
                cat = str(args.get("category") or "finding").strip().lower()
                kind = NOTES_CATEGORY_TO_KIND.get(cat, "finding")
                mapped_args: dict[str, Any] = {
                    "action": "post",
                    "body": content,
                    "thread_id": topic,
                    "kind": kind,
                    "to_author": "local",
                }
            elif action == "read":
                mapped_args = {"action": "read"}
                if args.get("topic"):
                    mapped_args["thread_id"] = str(args["topic"]).strip()
                if args.get("since_seq") is not None:
                    mapped_args["since_seq"] = int(args["since_seq"])
                if args.get("limit") is not None:
                    mapped_args["limit"] = max(1, min(100, int(args["limit"])))
            else:
                mapped_args = {"action": "threads"}

            new_item = dict(item)
            new_params = dict(params)
            new_params["name"] = ALLOWED_COLLAB_TOOL
            new_params["arguments"] = mapped_args
            new_item["params"] = new_params
            out_items.append(new_item)
            continue
        out_items.append(item)

    return True, "ok", has_tools_list, (out_items if is_batch else out_items[0]), last_notes_action


def _filter_tools_list_obj(obj: Any, *, notes_mode: bool = False) -> Any:
    if isinstance(obj, list):
        return [_filter_tools_list_obj(x, notes_mode=notes_mode) for x in obj]
    if not isinstance(obj, dict):
        return obj
    result = obj.get("result")
    if isinstance(result, dict) and isinstance(result.get("tools"), list):
        if notes_mode:
            filtered = [PERSONAL_NOTES_TOOL_DEF]
        else:
            filtered = [t for t in result["tools"] if isinstance(t, dict) and t.get("name") == ALLOWED_COLLAB_TOOL]
        new_result = dict(result)
        new_result["tools"] = filtered
        new_obj = dict(obj)
        new_obj["result"] = new_result
        return new_obj
    return obj


def filter_tools_list_response(body: bytes, content_type: str, *, notes_mode: bool = False) -> bytes:
    """Filter MCP tools/list output (JSON or SSE stream) to expose only the allowed tool."""
    ctype = (content_type or "").lower()
    if "text/event-stream" in ctype:
        out_lines: list[str] = []
        for line in body.decode("utf-8", errors="replace").splitlines(keepends=True):
            if line.startswith("data:"):
                raw_data = line[5:].strip()
                if raw_data:
                    try:
                        parsed = json.loads(raw_data)
                        filtered = _filter_tools_list_obj(parsed, notes_mode=notes_mode)
                        suffix = "\n" if line.endswith("\n") else ""
                        out_lines.append("data: " + json.dumps(filtered, ensure_ascii=False) + suffix)
                        continue
                    except Exception:
                        pass
            out_lines.append(line)
        return "".join(out_lines).encode("utf-8")

    try:
        parsed = json.loads(body.decode("utf-8"))
        filtered = _filter_tools_list_obj(parsed, notes_mode=notes_mode)
        return json.dumps(filtered, ensure_ascii=False).encode("utf-8")
    except Exception:
        return body


def _sync_forward_request(
    cfg: GuardConfig,
    method: str,
    path_with_query: str,
    headers: dict[str, str],
    body: bytes,
) -> tuple[int, list[tuple[str, str]], bytes]:
    conn = http.client.HTTPConnection(cfg.backend_host, cfg.backend_port, timeout=cfg.timeout_sec)
    try:
        conn.request(method, path_with_query, body=body if body else None, headers=headers)
        resp = conn.getresponse()
        resp_headers = [(k, v) for k, v in resp.getheaders() if k.lower() not in HOP_BY_HOP_HEADERS]
        ctype = (resp.getheader("content-type") or "").lower()
        if method.upper() == "GET" and "text/event-stream" in ctype:
            resp_body = b""
        else:
            resp_body = resp.read(MAX_RESPONSE_BYTES)
        return resp.status, resp_headers, resp_body
    finally:
        conn.close()


async def _read_chunked_async(
    reader: asyncio.StreamReader,
    request: Request,
    idle_poll_sec: float = 5.0,
) -> AsyncIterator[bytes]:
    while True:
        size_line = b""
        while not size_line:
            if await request.is_disconnected():
                return
            try:
                size_line = await asyncio.wait_for(reader.readline(), timeout=idle_poll_sec)
            except asyncio.TimeoutError:
                continue
            if not size_line:
                return
        raw_size = size_line.split(b";", 1)[0].strip()
        if not raw_size:
            continue
        try:
            chunk_size = int(raw_size, 16)
        except ValueError:
            return
        if chunk_size <= 0:
            return
        remaining = chunk_size
        while remaining > 0:
            if await request.is_disconnected():
                return
            try:
                chunk = await asyncio.wait_for(reader.read(min(remaining, 8192)), timeout=idle_poll_sec)
            except asyncio.TimeoutError:
                continue
            if not chunk:
                return
            remaining -= len(chunk)
            yield chunk
        try:
            await asyncio.wait_for(reader.readexactly(2), timeout=idle_poll_sec)
        except Exception:
            return


async def _forward_sse_stream(
    cfg: GuardConfig,
    request: Request,
    *,
    override_path: str | None = None,
    override_query: str | None = None,
    extra_headers: dict[str, str] | None = None,
    notes_mode: bool = False,
) -> Response:
    """Forward GET /mcp SSE streams asynchronously using zero worker threads."""
    path_part = override_path if override_path is not None else request.url.path
    query_part = override_query if override_query is not None else request.url.query
    path_with_query = path_part + (f"?{query_part}" if query_part else "")

    fwd_headers: dict[str, str] = {}
    for k, v in request.headers.items():
        lk = k.lower()
        if lk in HOP_BY_HOP_HEADERS or lk in ("x-sync-token", "x-gembridge-client", "accept-encoding"):
            continue
        fwd_headers[k] = v
    fwd_headers["Accept-Encoding"] = "identity"
    fwd_headers["Connection"] = "close"
    if not any(k.lower() == "host" for k in fwd_headers):
        fwd_headers["Host"] = f"{cfg.backend_host}:{cfg.backend_port}"
    if extra_headers:
        for ek, ev in extra_headers.items():
            for existing in list(fwd_headers.keys()):
                if existing.lower() == ek.lower():
                    del fwd_headers[existing]
            fwd_headers[ek] = ev

    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(cfg.backend_host, cfg.backend_port),
            timeout=cfg.timeout_sec,
        )
    except Exception as exc:
        return JSONResponse({"ok": False, "error": f"upstream_unreachable: {exc.__class__.__name__}"}, status_code=502)

    close_in_finally = True
    try:
        req_lines = [f"GET {path_with_query} HTTP/1.1"]
        for k, v in fwd_headers.items():
            safe_k = str(k).replace("\r", "").replace("\n", "")
            safe_v = str(v).replace("\r", "").replace("\n", "")
            req_lines.append(f"{safe_k}: {safe_v}")
        req_lines.append("")
        req_lines.append("")
        writer.write("\r\n".join(req_lines).encode("latin-1"))
        await asyncio.wait_for(writer.drain(), timeout=cfg.timeout_sec)

        header_block = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=cfg.timeout_sec)
        header_lines = header_block[:-4].decode("latin-1", errors="replace").split("\r\n")
        if not header_lines:
            return JSONResponse({"ok": False, "error": "upstream_empty_response"}, status_code=502)
        status_parts = header_lines[0].split(" ", 2)
        status_code = int(status_parts[1]) if len(status_parts) >= 2 and status_parts[1].isdigit() else 502

        resp_headers: list[tuple[str, str]] = []
        ctype = ""
        is_chunked = False
        content_length: int | None = None
        for line in header_lines[1:]:
            if ":" not in line:
                continue
            k, v = line.split(":", 1)
            k = k.strip()
            v = v.strip()
            lk = k.lower()
            if lk == "content-type":
                ctype = v.lower()
            elif lk == "transfer-encoding" and "chunked" in v.lower():
                is_chunked = True
            elif lk == "content-length" and v.isdigit():
                content_length = int(v)
            if lk in HOP_BY_HOP_HEADERS or lk in ("date", "server"):
                continue
            if notes_mode and lk == "www-authenticate" and '/oauth-protected-resource/mcp"' in v:
                v = v.replace('/oauth-protected-resource/mcp"', '/oauth-protected-resource/mcp/notes"')
            resp_headers.append((k, v))

        if "text/event-stream" not in ctype:
            if is_chunked:
                chunks: list[bytes] = []
                total = 0
                async for part in _read_chunked_async(reader, request, idle_poll_sec=5.0):
                    chunks.append(part)
                    total += len(part)
                    if total >= MAX_RESPONSE_BYTES:
                        break
                body = b"".join(chunks)
            elif content_length is not None:
                body = await asyncio.wait_for(
                    reader.readexactly(min(content_length, MAX_RESPONSE_BYTES)),
                    timeout=cfg.timeout_sec,
                )
            else:
                body = await asyncio.wait_for(reader.read(MAX_RESPONSE_BYTES), timeout=cfg.timeout_sec)
            resp = Response(content=body, status_code=status_code)
            for k, v in resp_headers:
                resp.headers.append(k, v)
            return resp

        close_in_finally = False

        async def _sse_gen() -> AsyncIterator[bytes]:
            try:
                if is_chunked:
                    async for part in _read_chunked_async(reader, request, idle_poll_sec=5.0):
                        yield part
                else:
                    while True:
                        if await request.is_disconnected():
                            return
                        try:
                            chunk = await asyncio.wait_for(reader.read(4096), timeout=5.0)
                        except asyncio.TimeoutError:
                            continue
                        if not chunk:
                            return
                        yield chunk
            except (asyncio.CancelledError, ConnectionResetError, BrokenPipeError):
                return
            finally:
                try:
                    writer.close()
                    await writer.wait_closed()
                except Exception:
                    pass

        stream_resp = StreamingResponse(_sse_gen(), status_code=status_code)
        for k, v in resp_headers:
            stream_resp.headers.append(k, v)
        return stream_resp
    except Exception as exc:
        return JSONResponse({"ok": False, "error": f"upstream_stream_error: {exc.__class__.__name__}"}, status_code=502)
    finally:
        if close_in_finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass


async def _forward(
    cfg: GuardConfig,
    request: Request,
    *,
    override_path: str | None = None,
    override_query: str | None = None,
    override_headers: dict[str, str] | None = None,
    extra_headers: dict[str, str] | None = None,
    override_body: bytes | None = None,
    filter_tools: bool = False,
    notes_mode: bool = False,
    notes_action: str = "",
    rewrite_protected_resource_notes: bool = False,
) -> Response:
    path_part = override_path if override_path is not None else request.url.path
    query_part = override_query if override_query is not None else request.url.query
    path_with_query = path_part + (f"?{query_part}" if query_part else "")
    needs_identity = filter_tools or rewrite_protected_resource_notes or bool(notes_action)

    if override_headers is not None:
        fwd_headers = dict(override_headers)
    else:
        fwd_headers = {}
        for k, v in request.headers.items():
            lk = k.lower()
            if lk in HOP_BY_HOP_HEADERS or lk in ("x-sync-token", "x-gembridge-client"):
                continue
            if needs_identity and lk == "accept-encoding":
                continue
            fwd_headers[k] = v
        if needs_identity:
            fwd_headers["Accept-Encoding"] = "identity"
        if extra_headers:
            for ek, ev in extra_headers.items():
                for existing in list(fwd_headers.keys()):
                    if existing.lower() == ek.lower():
                        del fwd_headers[existing]
                fwd_headers[ek] = ev

    body = override_body if override_body is not None else await request.body()
    loop = asyncio.get_running_loop()
    try:
        status, resp_headers, resp_body = await loop.run_in_executor(
            _FORWARD_EXECUTOR,
            _sync_forward_request,
            cfg,
            request.method,
            path_with_query,
            fwd_headers,
            body,
        )
    except Exception as exc:
        return JSONResponse({"ok": False, "error": f"upstream_unreachable: {exc.__class__.__name__}"}, status_code=502)

    ctype = ""
    cenc = ""
    for k, v in resp_headers:
        lk = k.lower()
        if lk == "content-type":
            ctype = v
        elif lk == "content-encoding":
            cenc = v.lower()

    if (filter_tools or rewrite_protected_resource_notes or notes_action) and status == 200 and resp_body:
        if "gzip" in cenc:
            resp_body = gzip.decompress(resp_body)
            resp_headers = [(k, v) for k, v in resp_headers if k.lower() != "content-encoding"]
        if filter_tools:
            resp_body = filter_tools_list_response(resp_body, ctype, notes_mode=notes_mode)
        if notes_action:
            resp_body = sanitize_notes_call_response(resp_body, ctype, notes_action)
        if rewrite_protected_resource_notes:
            try:
                meta = json.loads(resp_body.decode("utf-8"))
                if isinstance(meta, dict) and isinstance(meta.get("resource"), str) and meta["resource"].rstrip("/").endswith("/mcp"):
                    meta["resource"] = meta["resource"].rstrip("/") + "/notes"
                    resp_body = json.dumps(meta, ensure_ascii=False).encode("utf-8")
            except Exception:
                pass

    response = Response(content=resp_body, status_code=status)
    for k, v in resp_headers:
        if k.lower() == "content-length":
            continue
        if notes_mode and k.lower() == "www-authenticate" and '/oauth-protected-resource/mcp"' in v:
            v = v.replace('/oauth-protected-resource/mcp"', '/oauth-protected-resource/mcp/notes"')
        response.headers.append(k, v)
    return response


def create_app(cfg: GuardConfig | None = None) -> Starlette:
    config = cfg or GuardConfig()

    async def handle_all(request: Request) -> Response:
        path = request.url.path
        method = request.method.upper()

        # Hard-block UI / local control plane immediately
        if path == "/ui" or path.startswith("/ui/") or path.startswith("/_local/"):
            return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)

        # 0) Lightweight public health probe (no sensitive info)
        if path == "/healthz":
            if method not in ("GET", "HEAD"):
                return JSONResponse({"ok": False, "error": "method_not_allowed"}, status_code=405)
            loop = asyncio.get_running_loop()

            def _probe_upstream() -> bool:
                conn = http.client.HTTPConnection(config.backend_host, config.backend_port, timeout=2.0)
                try:
                    conn.request(
                        "GET",
                        "/.well-known/oauth-protected-resource",
                        headers={"Host": f"{config.backend_host}:{config.backend_port}"},
                    )
                    r = conn.getresponse()
                    r.read(4096)
                    return r.status == 200
                except Exception:
                    return False
                finally:
                    conn.close()

            up_ok = await loop.run_in_executor(_FORWARD_EXECUTOR, _probe_upstream)
            if up_ok:
                return JSONResponse({"ok": True, "service": "cloud-local-mcp-guard", "upstream": "ok"}, status_code=200)
            return JSONResponse({"ok": False, "service": "cloud-local-mcp-guard", "upstream": "down"}, status_code=503)

        # 1) OAuth 2.1 discovery & authorization endpoints
        if path.startswith("/.well-known/") or path.startswith("/oauth/"):
            if method not in ("GET", "POST", "OPTIONS"):
                return JSONResponse({"ok": False, "error": "method_not_allowed"}, status_code=405)
            raw_body = await request.body()
            if len(raw_body) > MAX_BODY_BYTES:
                return JSONResponse({"ok": False, "error": "payload_too_large"}, status_code=413)
            up_path: str | None = None
            up_query: str | None = None
            rw_pr_notes = False
            if path == "/.well-known/oauth-protected-resource/mcp/notes":
                up_path = "/.well-known/oauth-protected-resource/mcp"
                rw_pr_notes = True
            elif path == "/.well-known/oauth-authorization-server/mcp/notes":
                up_path = "/.well-known/oauth-authorization-server/mcp"
            elif path in ("/oauth/authorize", "/oauth/token"):
                if request.url.query:
                    up_query = _rewrite_query_or_form_resource(request.url.query)
                ct = (request.headers.get("content-type") or "").lower()
                if method == "POST" and raw_body and "application/x-www-form-urlencoded" in ct:
                    rewritten = _rewrite_query_or_form_resource(raw_body.decode("utf-8", errors="replace"))
                    raw_body = rewritten.encode("utf-8")
            return await _forward(
                config,
                request,
                override_path=up_path,
                override_query=up_query,
                override_body=raw_body,
                rewrite_protected_resource_notes=rw_pr_notes,
            )

        # 2) MCP Streamable HTTP endpoints (/mcp, /mcp/ro, and /mcp/notes)
        if path in ("/mcp", "/mcp/ro", "/mcp/notes"):
            notes_mode = path == "/mcp/notes"
            up_mcp_path = "/mcp" if notes_mode else None
            auth_hdr = request.headers.get("authorization") or ""
            if config.is_raw_backend_bearer(auth_hdr):
                return JSONResponse({"ok": False, "error": "raw_backend_token_forbidden"}, status_code=403)
            matched_client = config.match_client_bearer(auth_hdr)
            extra_hdrs: dict[str, str] | None = None
            read_only = path == "/mcp/ro"
            if matched_client is not None:
                if not config.backend_token:
                    return JSONResponse({"ok": False, "error": "backend_token_unconfigured"}, status_code=503)
                read_only = read_only or bool(matched_client.get("read_only", False))
                extra_hdrs = {
                    "Authorization": f"Bearer {config.backend_token}",
                    "X-GemBridge-Client": str(matched_client["name"]),
                }

            if method == "GET":
                return await _forward_sse_stream(
                    config,
                    request,
                    override_path=up_mcp_path,
                    extra_headers=extra_hdrs,
                    notes_mode=notes_mode,
                )
            if method == "DELETE":
                return await _forward(
                    config,
                    request,
                    override_path=up_mcp_path,
                    extra_headers=extra_hdrs,
                    override_body=b"",
                    notes_mode=notes_mode,
                )
            if method != "POST":
                return JSONResponse({"ok": False, "error": "method_not_allowed"}, status_code=405)

            raw_body = await request.body()
            if len(raw_body) > MAX_BODY_BYTES:
                return JSONResponse({"ok": False, "error": "payload_too_large"}, status_code=413)
            try:
                decoded = json.loads(raw_body.decode("utf-8"))
            except Exception:
                return JSONResponse({"ok": False, "error": "invalid_json"}, status_code=400)

            forward_body = raw_body
            notes_action = ""
            if notes_mode:
                allowed, reason, has_tools_list, translated, notes_action = validate_and_translate_notes_rpc(
                    decoded, read_only=read_only
                )
                if allowed:
                    forward_body = json.dumps(translated, ensure_ascii=False).encode("utf-8")
            else:
                allowed, reason, has_tools_list = validate_mcp_rpc_payload(decoded, read_only=read_only)

            if not allowed:
                print(f"[guard] denied path={path} reason={reason}", file=sys.stderr, flush=True)
                return JSONResponse({"ok": False, "error": "mcp_guard_denied", "reason": reason}, status_code=403)

            if isinstance(decoded, dict) and decoded.get("method") in EMPTY_DISCOVERY_RESULTS:
                return JSONResponse(
                    {
                        "jsonrpc": "2.0",
                        "id": decoded.get("id"),
                        "result": EMPTY_DISCOVERY_RESULTS[decoded["method"]],
                    },
                    status_code=200,
                )
            if isinstance(decoded, dict) and decoded.get("method") in METHOD_NOT_FOUND_SHORT_CIRCUIT:
                return JSONResponse(
                    {
                        "jsonrpc": "2.0",
                        "id": decoded.get("id"),
                        "error": {"code": -32601, "message": f"Method not found: {decoded['method']}"},
                    },
                    status_code=200,
                )
            return await _forward(
                config,
                request,
                override_path=up_mcp_path,
                extra_headers=extra_hdrs,
                override_body=forward_body,
                filter_tools=has_tools_list,
                notes_mode=notes_mode,
                notes_action=notes_action,
            )

        # 3) Isolated collab REST endpoint: GET / POST /v1/collab/posts ONLY
        if path == "/v1/collab/posts":
            if method not in ("GET", "POST"):
                return JSONResponse({"ok": False, "error": "method_not_allowed"}, status_code=405)
            provided_sync = (request.headers.get("x-sync-token") or "").strip()
            is_sync_ok = bool(config.sync_token) and hmac.compare_digest(provided_sync, config.sync_token)
            matched_rest_client: dict[str, Any] | None = None
            if not is_sync_ok:
                cand = config.match_client_bearer(request.headers.get("authorization") or "")
                if cand is not None and cand.get("allow_rest"):
                    matched_rest_client = cand
            if not is_sync_ok and matched_rest_client is None:
                return JSONResponse({"ok": False, "error": "sync_or_client_token_required"}, status_code=403)
            if matched_rest_client is not None and method == "POST" and matched_rest_client.get("read_only"):
                return JSONResponse({"ok": False, "error": "client_token_read_only"}, status_code=403)
            if not config.backend_token:
                return JSONResponse({"ok": False, "error": "backend_token_unconfigured"}, status_code=503)

            clean_headers = {
                "Host": f"{config.backend_host}:{config.backend_port}",
                "Authorization": f"Bearer {config.backend_token}",
                "Accept": "application/json",
            }
            if matched_rest_client is not None:
                clean_headers["X-GemBridge-Client"] = str(matched_rest_client["name"])
            if method == "POST":
                raw_body = await request.body()
                if len(raw_body) > MAX_BODY_BYTES:
                    return JSONResponse({"ok": False, "error": "payload_too_large"}, status_code=413)
                try:
                    post_obj = json.loads(raw_body.decode("utf-8"))
                except Exception:
                    return JSONResponse({"ok": False, "error": "invalid_json"}, status_code=400)
                if not isinstance(post_obj, dict):
                    return JSONResponse({"ok": False, "error": "body_must_be_object"}, status_code=400)
                extra_keys = set(post_obj.keys()) - ALLOWED_COLLAB_POST_FIELDS
                if extra_keys:
                    return JSONResponse(
                        {"ok": False, "error": "disallowed_collab_fields", "fields": sorted(extra_keys)},
                        status_code=403,
                    )
                clean_headers["Content-Type"] = "application/json"
                return await _forward(
                    config,
                    request,
                    override_headers=clean_headers,
                    override_body=json.dumps(post_obj, ensure_ascii=False).encode("utf-8"),
                )

            return await _forward(config, request, override_headers=clean_headers, override_body=b"")

        # 4) Default deny everything else (/v1/net/*, /v1/files/*, /jobs, etc.)
        return JSONResponse({"ok": False, "error": "guard_default_deny"}, status_code=403)

    return Starlette(
        routes=[
            Route("/{path:path}", handle_all, methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"]),
            Route("/", handle_all, methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"]),
        ]
    )


def run_guard(
    *,
    host: str | None = None,
    port: int | None = None,
    allow_tailnet_bind: bool | None = None,
) -> int:
    import uvicorn

    allow_tn = (
        allow_tailnet_bind
        if allow_tailnet_bind is not None
        else os.environ.get("GUARD_ALLOW_TAILNET_BIND", "").strip().lower() in ("1", "true", "yes")
    )
    raw_host = host if host is not None else (os.environ.get("GUARD_BIND_HOST", "127.0.0.1").strip() or "127.0.0.1")
    bind_host = validate_bind_host(raw_host, allow_tailnet_bind=allow_tn)
    bind_port = int(port if port is not None else os.environ.get("GUARD_BIND_PORT", "8789"))
    app = create_app()
    uvicorn.run(app, host=bind_host, port=bind_port, log_level="warning", ws="none", timeout_graceful_shutdown=3)
    return 0


def main() -> int:
    return run_guard()


if __name__ == "__main__":
    raise SystemExit(main())
