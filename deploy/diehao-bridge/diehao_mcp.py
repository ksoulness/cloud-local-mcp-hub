#!/usr/bin/env python3
"""Diehao (Multi-Agent Account Manager) Browser Bridge -> MCP Stdio Server.

Connects to Diehao's local WebSocket Browser Bridge (default 127.0.0.1:17865)
and exposes read-only account discovery, single-target chat, and concurrent
multi-target broadcast as standard MCP (JSON-RPC 2.0) tools over stdio.

Credentials (bridge token) are read directly in-memory from Diehao's SQLite DB
in read-only mode and are NEVER printed, logged, or returned.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sqlite3
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

try:
    import websockets
except ImportError:  # pragma: no cover - handled cleanly at connect time
    websockets = None  # type: ignore[assignment]

PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "diehao-orca-bridge"
SERVER_VERSION = "0.1.0"
BRIDGE_ORIGIN = "chrome-extension://diehao-orca-bridge"
DEFAULT_BRIDGE_PORT = 17865
MAX_WS_SIZE = 16 * 1024 * 1024
MUSE_SIDE_CHAT_ENV_KEY = "DIEHAO_MUSE_SIDE_CHAT"
CONFIG_PATH_ENV_KEY = "DIEHAO_CONFIG_PATH"
MAIN_CHAT_SENTINELS = frozenset({"main", "__main__", "主聊天"})

PROVIDER_ALIASES: dict[str, str] = {
    "muse": "muse",
    "meta": "muse",
    "muse网页": "muse",
    "hark": "hark",
    "cue": "cue",
    "manus": "cue",
    "dot": "dot",
    "chatgpt": "dot",
    "chatgpt dot": "dot",
    "xiaodou": "xiaodou",
    "小豆": "xiaodou",
    "豆包": "xiaodou",
    "doubao": "xiaodou",
    "gemini": "gemini",
    "gemini网页": "gemini",
}


@dataclass(frozen=True)
class BridgeSettings:
    enabled: bool
    port: int
    token: str
    db_path: Path | None


def default_db_path() -> Path:
    env_path = os.environ.get("DIEHAO_DB_PATH", "").strip()
    if env_path:
        return Path(env_path).expanduser()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "com.ldjx.accountmanager" / "accounts.db"
    if os.name == "nt":
        appdata = os.environ.get("APPDATA", "").strip()
        if appdata:
            return Path(appdata) / "com.ldjx.accountmanager" / "accounts.db"
        return Path.home() / "AppData" / "Roaming" / "com.ldjx.accountmanager" / "accounts.db"
    xdg_data = os.environ.get("XDG_DATA_HOME", "").strip()
    if xdg_data:
        return Path(xdg_data).expanduser() / "com.ldjx.accountmanager" / "accounts.db"
    return Path.home() / ".local" / "share" / "com.ldjx.accountmanager" / "accounts.db"


def load_bridge_settings() -> BridgeSettings:
    env_token = os.environ.get("DIEHAO_BRIDGE_TOKEN", "").strip()
    env_port_raw = os.environ.get("DIEHAO_BRIDGE_PORT", "").strip()
    if env_token:
        port = int(env_port_raw) if env_port_raw.isdigit() else DEFAULT_BRIDGE_PORT
        return BridgeSettings(enabled=True, port=port, token=env_token, db_path=None)

    db_path = default_db_path()
    if not db_path.exists():
        raise RuntimeError(f"未找到叠号数据库：{db_path}")

    uri = f"file:{quote(str(db_path.resolve()), safe=':/\\')}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=2.0)
    try:
        row = conn.execute("SELECT payload FROM state WHERE id = 'settings'").fetchone()
    finally:
        conn.close()

    if not row or not row[0]:
        raise RuntimeError("叠号数据库中缺少 settings 配置")

    settings = json.loads(row[0])
    bb = settings.get("browserBridge") or settings.get("browser_bridge") or {}
    enabled = bool(bb.get("enabled", False))
    port = int(bb.get("port") or DEFAULT_BRIDGE_PORT)
    if port < 1024 or port > 65535:
        port = DEFAULT_BRIDGE_PORT
    token = str(bb.get("token") or "").strip()
    return BridgeSettings(enabled=enabled, port=port, token=token, db_path=db_path)


def _ensure_ready_settings() -> BridgeSettings:
    cfg = load_bridge_settings()
    if not cfg.enabled:
        raise RuntimeError(
            "叠号「浏览器伴侣扩展（Browser Bridge）」尚未开启。"
            "请在叠号桌面端打开「设置 → 扩展与通道 → 浏览器伴侣扩展」，点击「应用并启用」后再试。"
        )
    if not cfg.token:
        raise RuntimeError(
            "叠号 Browser Bridge 配对密钥为空。"
            "请在叠号「设置 → 扩展与通道 → 浏览器伴侣扩展」点击「应用并启用」生成密钥。"
        )
    return cfg


def _normalize_target_key(raw: str) -> str:
    return raw.strip().lower()


STREAM_IDLE_FINISH_SEC = 12.0   # 收到流式文本后，空闲这么久仍无 task_done 就按已收到的文本返回
MCP_WAIT_CAP_SEC = 55.0          # Orca(等 MCP 宿主) 约 60s 就超时；MCP 路径的等待上限留 5s 余量


def _stream_idle_finish_sec() -> float:
    raw = os.environ.get("DIEHAO_STREAM_IDLE_SEC", "").strip()
    try:
        val = float(raw) if raw else STREAM_IDLE_FINISH_SEC
    except ValueError:
        val = STREAM_IDLE_FINISH_SEC
    return max(1.0, min(val, 60.0))


def _mcp_wait_cap_sec() -> float:
    raw = os.environ.get("DIEHAO_MCP_WAIT_CAP_SEC", "").strip()
    try:
        val = float(raw) if raw else MCP_WAIT_CAP_SEC
    except ValueError:
        val = MCP_WAIT_CAP_SEC
    return max(10.0, min(val, 300.0))


def _parse_env_value(raw: str) -> str:
    val = raw.strip()
    if not val:
        return ""
    if val[0] in ("'", '"'):
        quote_ch = val[0]
        end_idx = val.find(quote_ch, 1)
        if end_idx != -1:
            return val[1:end_idx].strip()
        return val[1:].strip()
    # Unquoted value: strip trailing inline comment starting with '#'
    if "#" in val:
        val = val.split("#", 1)[0]
    return val.strip()


def _read_env_key_from_file(path: Path, key: str) -> str | None:
    try:
        if not path.is_file():
            return None
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return None

    found: str | None = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        if k.strip() == key:
            found = _parse_env_value(v)
    return found


def _interpret_side_chat_value(raw: str | None) -> tuple[bool, str | None]:
    if raw is None:
        return False, None
    s = str(raw).strip()
    if not s:
        return False, None
    if s.lower() in MAIN_CHAT_SENTINELS:
        return True, None
    return True, s


def _candidate_config_paths() -> list[Path]:
    override = os.environ.get(CONFIG_PATH_ENV_KEY, "").strip()
    if override:
        return [Path(override)]
    return [
        Path.home() / ".cloud-local-hub" / "diehao.env",
        Path(__file__).resolve().parent / "diehao.env",
    ]


def resolve_muse_side_chat(explicit_side_chat: str | None = None) -> str | None:
    """Resolve Muse sideChatTitle with hot-reloadable DIY config (no hardcoded title).

    Priority:
      1. Explicit call parameter (main/__main__/主聊天 forces None -> main chat)
      2. Environment variable DIEHAO_MUSE_SIDE_CHAT
      3. Dynamic file read on every call: DIEHAO_CONFIG_PATH or ~/.cloud-local-hub/diehao.env
         then <script_dir>/diehao.env
      4. Default None (main chat)
    """
    configured, val = _interpret_side_chat_value(explicit_side_chat)
    if configured:
        return val

    configured, val = _interpret_side_chat_value(os.environ.get(MUSE_SIDE_CHAT_ENV_KEY))
    if configured:
        return val

    for cfg_path in _candidate_config_paths():
        file_val = _read_env_key_from_file(cfg_path, MUSE_SIDE_CHAT_ENV_KEY)
        configured, val = _interpret_side_chat_value(file_val)
        if configured:
            return val

    return None


def _apply_muse_side_chat(
    payload: dict[str, Any],
    account: dict[str, Any],
    explicit_side_chat: str | None = None,
) -> None:
    if str(account.get("providerId") or "").strip().lower() != "muse":
        return
    resolved = resolve_muse_side_chat(explicit_side_chat)
    if resolved:
        payload["sideChatTitle"] = resolved


def resolve_account(accounts: list[dict[str, Any]], target: str) -> dict[str, Any]:
    raw = target.strip()
    if not raw:
        raise ValueError("目标 target 不能为空")

    # 1) provider:uuid exact match
    if ":" in raw:
        prov_part, uuid_part = raw.split(":", 1)
        prov_norm = PROVIDER_ALIASES.get(_normalize_target_key(prov_part), _normalize_target_key(prov_part))
        uuid_norm = uuid_part.strip().lower()
        exact = [
            a for a in accounts
            if str(a.get("providerId", "")).lower() == prov_norm
            and str(a.get("uuid", "")).lower() == uuid_norm
        ]
        if len(exact) == 1:
            return exact[0]

    norm = _normalize_target_key(raw)
    mapped_prov = PROVIDER_ALIASES.get(norm, norm)

    # 2) Match by providerId
    by_provider = [a for a in accounts if str(a.get("providerId", "")).lower() == mapped_prov]
    if len(by_provider) == 1:
        return by_provider[0]
    if len(by_provider) > 1:
        choices = ", ".join(f"{a.get('providerId')}:{a.get('uuid')} ({a.get('alias')})" for a in by_provider)
        raise ValueError(f"平台「{raw}」存在多个已登录账号，请改用 alias 或 provider:uuid 指定：{choices}")

    # 3) Exact alias or uuid match
    by_exact = [
        a for a in accounts
        if str(a.get("alias", "")).strip().lower() == norm
        or str(a.get("uuid", "")).strip().lower() == norm
        or str(a.get("providerName", "")).strip().lower() == norm
    ]
    if len(by_exact) == 1:
        return by_exact[0]

    # 4) Substring alias match
    by_sub = [a for a in accounts if norm in str(a.get("alias", "")).strip().lower()]
    if len(by_sub) == 1:
        return by_sub[0]
    if len(by_sub) > 1:
        choices = ", ".join(f"{a.get('providerId')}:{a.get('uuid')} ({a.get('alias')})" for a in by_sub)
        raise ValueError(f"目标「{raw}」匹配到多个账号：{choices}")

    available = ", ".join(
        f"{a.get('providerId')}({a.get('providerName')}/{a.get('alias')})" for a in accounts
    ) or "无"
    raise ValueError(f"未在叠号中找到目标「{raw}」。当前可用账号：{available}")


async def _connect_and_auth(cfg: BridgeSettings) -> tuple[Any, list[dict[str, Any]]]:
    if websockets is None:
        raise RuntimeError(
            "缺少依赖 websockets。请安装可选依赖：pip install -e '.[diehao]'（或 pip install websockets）。"
        )
    uri = f"ws://127.0.0.1:{cfg.port}"
    try:
        ws = await websockets.connect(
            uri,
            origin=BRIDGE_ORIGIN,
            proxy=None,
            open_timeout=10,
            ping_interval=20,
            ping_timeout=20,
            max_size=MAX_WS_SIZE,
        )
    except Exception as exc:
        raise RuntimeError(
            f"无法连接叠号 Browser Bridge ({uri})：{exc}。"
            "请确认叠号桌面端正在运行且「设置 → 扩展与通道 → 浏览器伴侣扩展」已启用。"
        ) from exc

    try:
        await ws.send(json.dumps({"type": "auth", "token": cfg.token}))
        raw_reply = await asyncio.wait_for(ws.recv(), timeout=10)
        msg = json.loads(raw_reply)
        if msg.get("type") != "auth_ok":
            err = msg.get("error") or "认证失败"
            raise RuntimeError(f"叠号 Browser Bridge 认证被拒：{err}")
        accounts = msg.get("accounts") or []
        return ws, accounts
    except Exception:
        await ws.close()
        raise


async def bridge_list_accounts() -> dict[str, Any]:
    cfg = _ensure_ready_settings()
    ws, accounts = await _connect_and_auth(cfg)
    try:
        return {
            "ok": True,
            "port": cfg.port,
            "count": len(accounts),
            "museDefaultSideChat": resolve_muse_side_chat(None),
            "accounts": accounts,
        }
    finally:
        await ws.close()


async def _run_single_chat_on_ws(
    ws: Any,
    account: dict[str, Any],
    prompt: str,
    history: list[dict[str, str]] | None,
    timeout_sec: float,
    side_chat_title: str | None = None,
) -> dict[str, Any]:
    task_id = str(uuid.uuid4())
    clean_history = [
        {"role": str(item.get("role", "user")), "content": str(item.get("content", ""))}
        for item in (history or [])
        if isinstance(item, dict) and str(item.get("content", "")).strip()
    ]
    payload: dict[str, Any] = {
        "type": "start_chat",
        "taskId": task_id,
        "providerId": account["providerId"],
        "accountUuid": account["uuid"],
        "prompt": prompt,
        "history": clean_history,
        "pageSnapshot": None,
    }
    _apply_muse_side_chat(payload, account, side_chat_title)
    await ws.send(json.dumps(payload, ensure_ascii=False))

    last_partial = ""
    last_stream_at = 0.0
    idle_finish = _stream_idle_finish_sec()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_sec

    while True:
        now = loop.time()
        remaining = deadline - now
        if remaining <= 0:
            try:
                await ws.send(json.dumps({"type": "cancel_task", "taskId": task_id}))
            except Exception:
                pass
            return {
                "ok": False,
                "providerId": account["providerId"],
                "providerName": account.get("providerName", account["providerId"]),
                "alias": account.get("alias", ""),
                "uuid": account["uuid"],
                "error": f"等待回复超时（>{int(timeout_sec)}s）",
                "hint": (
                    "MCP 宿主（如 Orca）通常 ~60 秒就超时；若对方已回但 task_done 迟迟不来，"
                    "查叠号窗口是否挂着未结束的云浏览器任务（Browser — Waiting for … [停止任务]）"
                ),
                "partialText": last_partial,
            }

        wait_for = min(remaining, 30.0)
        if last_partial and last_stream_at:
            idle_left = last_stream_at + idle_finish - now
            if idle_left <= 0:
                return {
                    "ok": True,
                    "providerId": account["providerId"],
                    "providerName": account.get("providerName", account["providerId"]),
                    "alias": account.get("alias", ""),
                    "uuid": account["uuid"],
                    "text": last_partial,
                    "finalizedBy": "stream_idle",
                }
            wait_for = max(0.05, min(wait_for, idle_left))

        try:
            raw_msg = await asyncio.wait_for(ws.recv(), timeout=wait_for)
        except asyncio.TimeoutError:
            try:
                await ws.send(json.dumps({"type": "ping"}))
            except Exception:
                pass
            continue

        msg = json.loads(raw_msg)
        msg_type = msg.get("type")
        if msg.get("taskId") != task_id:
            continue

        if msg_type == "task_stream":
            text = msg.get("text")
            if isinstance(text, str) and text:
                last_partial = text
                last_stream_at = loop.time()
        elif msg_type == "task_done":
            return {
                "ok": True,
                "providerId": account["providerId"],
                "providerName": account.get("providerName", account["providerId"]),
                "alias": account.get("alias", ""),
                "uuid": account["uuid"],
                "text": str(msg.get("text") or last_partial),
            }
        elif msg_type == "task_error":
            return {
                "ok": False,
                "providerId": account["providerId"],
                "providerName": account.get("providerName", account["providerId"]),
                "alias": account.get("alias", ""),
                "uuid": account["uuid"],
                "error": str(msg.get("error") or "未知错误"),
                "cancelled": bool(msg.get("cancelled", False)),
                "partialText": last_partial,
            }


async def bridge_chat(
    target: str,
    prompt: str,
    history: list[dict[str, str]] | None = None,
    timeout_sec: float = 180.0,
    side_chat_title: str | None = None,
) -> dict[str, Any]:
    timeout_sec = max(10.0, min(float(timeout_sec), 600.0))
    cfg = _ensure_ready_settings()
    ws, accounts = await _connect_and_auth(cfg)
    try:
        account = resolve_account(accounts, target)
        return await _run_single_chat_on_ws(
            ws,
            account,
            prompt,
            history,
            timeout_sec,
            side_chat_title=side_chat_title,
        )
    finally:
        await ws.close()


async def bridge_broadcast(
    targets: list[str],
    prompt: str,
    timeout_sec: float = 180.0,
    side_chat_title: str | None = None,
) -> dict[str, Any]:
    timeout_sec = max(10.0, min(float(timeout_sec), 600.0))
    cfg = _ensure_ready_settings()
    ws, accounts = await _connect_and_auth(cfg)
    try:
        if not targets:
            raise ValueError("targets 不能为空；若要并发群发全部原生账号，请显式传入 ['all'] 或 ['全体']")
        if any(_normalize_target_key(t) in ("all", "全体", "*") for t in targets):
            selected = [a for a in accounts if not a.get("isExternal", False)]
            if not selected:
                selected = list(accounts)
        else:
            selected = []
            seen: set[tuple[str, str]] = set()
            for t in targets:
                acc = resolve_account(accounts, t)
                key = (str(acc["providerId"]), str(acc["uuid"]))
                if key not in seen:
                    seen.add(key)
                    selected.append(acc)

        if not selected:
            raise ValueError("没有可发送的目标账号")

        # Launch all tasks over the same authenticated WS connection concurrently
        task_map: dict[str, dict[str, Any]] = {}
        partials: dict[str, str] = {}
        results: dict[str, dict[str, Any]] = {}
        order: list[str] = []

        for acc in selected:
            tid = str(uuid.uuid4())
            task_map[tid] = acc
            partials[tid] = ""
            order.append(tid)
            payload: dict[str, Any] = {
                "type": "start_chat",
                "taskId": tid,
                "providerId": acc["providerId"],
                "accountUuid": acc["uuid"],
                "prompt": prompt,
                "history": [],
                "pageSnapshot": None,
            }
            _apply_muse_side_chat(payload, acc, side_chat_title)
            await ws.send(json.dumps(payload, ensure_ascii=False))

        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_sec
        idle_finish = _stream_idle_finish_sec()
        stream_at: dict[str, float] = {}

        while len(results) < len(task_map):
            now = loop.time()
            for tid in order:
                if tid in results:
                    continue
                if partials.get(tid) and stream_at.get(tid) and now - stream_at[tid] >= idle_finish:
                    acc = task_map[tid]
                    results[tid] = {
                        "ok": True,
                        "providerId": acc["providerId"],
                        "providerName": acc.get("providerName", acc["providerId"]),
                        "alias": acc.get("alias", ""),
                        "uuid": acc["uuid"],
                        "text": partials[tid],
                        "finalizedBy": "stream_idle",
                    }
            if len(results) >= len(task_map):
                break

            remaining = deadline - now
            if remaining <= 0:
                for tid, acc in task_map.items():
                    if tid not in results:
                        try:
                            await ws.send(json.dumps({"type": "cancel_task", "taskId": tid}))
                        except Exception:
                            pass
                        results[tid] = {
                            "ok": False,
                            "providerId": acc["providerId"],
                            "providerName": acc.get("providerName", acc["providerId"]),
                            "alias": acc.get("alias", ""),
                            "uuid": acc["uuid"],
                            "error": f"等待回复超时（>{int(timeout_sec)}s）",
                            "partialText": partials.get(tid, ""),
                        }
                break

            wait_for = min(remaining, 30.0)
            for tid in order:
                if tid not in results and partials.get(tid) and stream_at.get(tid):
                    wait_for = min(wait_for, max(0.05, stream_at[tid] + idle_finish - now))
            try:
                raw_msg = await asyncio.wait_for(ws.recv(), timeout=wait_for)
            except asyncio.TimeoutError:
                try:
                    await ws.send(json.dumps({"type": "ping"}))
                except Exception:
                    pass
                continue

            msg = json.loads(raw_msg)
            tid = msg.get("taskId")
            if tid not in task_map or tid in results:
                continue
            acc = task_map[tid]
            msg_type = msg.get("type")
            if msg_type == "task_stream":
                txt = msg.get("text")
                if isinstance(txt, str) and txt:
                    partials[tid] = txt
                    stream_at[tid] = loop.time()
            elif msg_type == "task_done":
                results[tid] = {
                    "ok": True,
                    "providerId": acc["providerId"],
                    "providerName": acc.get("providerName", acc["providerId"]),
                    "alias": acc.get("alias", ""),
                    "uuid": acc["uuid"],
                    "text": str(msg.get("text") or partials.get(tid, "")),
                }
            elif msg_type == "task_error":
                results[tid] = {
                    "ok": False,
                    "providerId": acc["providerId"],
                    "providerName": acc.get("providerName", acc["providerId"]),
                    "alias": acc.get("alias", ""),
                    "uuid": acc["uuid"],
                    "error": str(msg.get("error") or "未知错误"),
                    "cancelled": bool(msg.get("cancelled", False)),
                    "partialText": partials.get(tid, ""),
                }

        ordered_results = [results[tid] for tid in order]
        ok_count = sum(1 for r in ordered_results if r.get("ok"))
        failed_targets = [
            f"{r.get('providerName') or r.get('providerId')}: {r.get('error', '未知错误')}"
            for r in ordered_results
            if not r.get("ok")
        ]
        return {
            "ok": ok_count > 0,
            "allSucceeded": ok_count == len(ordered_results),
            "partialFailure": 0 < ok_count < len(ordered_results),
            "total": len(ordered_results),
            "succeeded": ok_count,
            "failedCount": len(failed_targets),
            "failedTargets": failed_targets,
            "results": ordered_results,
        }
    finally:
        await ws.close()


MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "diehao_list_accounts",
        "description": (
            "列出本机叠号（Diehao）当前可调用的全部原生协议 AI 账号与外部成员"
            "（如 muse / hark / cue / dot / xiaodou 豆包），用于核对目标标识与在线状态。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "diehao_chat",
        "description": (
            "通过本机叠号 Browser Bridge 向单个 AI 账号发送消息并原样返回回复。"
            "target 支持平台名（muse / hark / cue / dot / xiaodou / 豆包）、账号别名或 provider:uuid。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": "目标平台或账号标识，例如 muse、hark、cue、dot、豆包、xiaodou 或 provider:uuid",
                },
                "prompt": {
                    "type": "string",
                    "description": "要原样发送给目标 AI 的消息正文",
                },
                "history": {
                    "type": "array",
                    "description": "可选的多轮对话上下文 [{role, content}]",
                    "items": {
                        "type": "object",
                        "properties": {
                            "role": {"type": "string"},
                            "content": {"type": "string"},
                        },
                        "required": ["role", "content"],
                    },
                },
                "sideChatTitle": {
                    "type": "string",
                    "description": (
                        "可选：仅对 Muse 生效，指定旁聊标题；留空时按环境变量 DIEHAO_MUSE_SIDE_CHAT "
                        "或 diehao.env 热配置路由；传 main/__main__/主聊天 可强制走主聊"
                    ),
                },
                "timeout_sec": {
                    "type": "number",
                    "description": (
                        "超时时间（秒）。MCP 路径默认/上限 55（宿主如 Orca 约 60s 会先超时），CLI 可到 600；"
                        "可用 DIEHAO_MCP_WAIT_CAP_SEC 调"
                    ),
                },
            },
            "required": ["target", "prompt"],
            "additionalProperties": False,
        },
    },
    {
        "name": "diehao_broadcast",
        "description": (
            "通过本机叠号 Browser Bridge 并发向多个原生协议 AI 账号发送同一条消息，"
            "分别返回各家的完整回复原文。targets 传 [\"all\"] 或 [\"全体\"] 可发给全部已登录原生账号。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "targets": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "目标列表，例如 [\"muse\", \"hark\", \"cue\", \"dot\", \"豆包\"] 或 [\"all\"]",
                },
                "prompt": {
                    "type": "string",
                    "description": "要原样发送的消息正文",
                },
                "sideChatTitle": {
                    "type": "string",
                    "description": (
                        "可选：仅对 Muse 生效，指定旁聊标题；留空时按环境变量 DIEHAO_MUSE_SIDE_CHAT "
                        "或 diehao.env 热配置路由；传 main/__main__/主聊天 可强制走主聊"
                    ),
                },
                "timeout_sec": {
                    "type": "number",
                    "description": (
                        "超时时间（秒）。MCP 路径默认/上限 55（宿主如 Orca 约 60s 会先超时），CLI 可到 600；"
                        "可用 DIEHAO_MCP_WAIT_CAP_SEC 调"
                    ),
                },
            },
            "required": ["targets", "prompt"],
            "additionalProperties": False,
        },
    },
]


def _write_jsonrpc(payload: dict[str, Any]) -> None:
    line = json.dumps(payload, ensure_ascii=False)
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


async def _handle_mcp_request(req: dict[str, Any]) -> dict[str, Any] | None:
    req_id = req.get("id")
    method = req.get("method", "")
    params = req.get("params") or {}

    if method == "notifications/initialized" or req_id is None:
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"tools": MCP_TOOLS},
        }

    if method == "tools/call":
        tool_name = str(params.get("name") or "")
        args = params.get("arguments") or {}
        try:
            if tool_name == "diehao_list_accounts":
                data = await bridge_list_accounts()
            elif tool_name == "diehao_chat":
                raw_timeout = args.get("timeout_sec")
                try:
                    requested = float(raw_timeout) if raw_timeout else _mcp_wait_cap_sec()
                except (TypeError, ValueError):
                    requested = _mcp_wait_cap_sec()
                timeout_sec = min(max(10.0, requested), _mcp_wait_cap_sec())
                data = await bridge_chat(
                    target=str(args.get("target") or ""),
                    prompt=str(args.get("prompt") or ""),
                    history=args.get("history"),
                    timeout_sec=timeout_sec,
                    side_chat_title=args.get("sideChatTitle") or args.get("side_chat_title"),
                )
            elif tool_name == "diehao_broadcast":
                raw_targets = args.get("targets")
                if isinstance(raw_targets, str):
                    targets = [raw_targets]
                elif isinstance(raw_targets, list):
                    targets = [str(x) for x in raw_targets]
                else:
                    targets = []
                raw_timeout = args.get("timeout_sec")
                try:
                    requested = float(raw_timeout) if raw_timeout else _mcp_wait_cap_sec()
                except (TypeError, ValueError):
                    requested = _mcp_wait_cap_sec()
                timeout_sec = min(max(10.0, requested), _mcp_wait_cap_sec())
                data = await bridge_broadcast(
                    targets=targets,
                    prompt=str(args.get("prompt") or ""),
                    timeout_sec=timeout_sec,
                    side_chat_title=args.get("sideChatTitle") or args.get("side_chat_title"),
                )
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Unknown tool: {tool_name}"},
                }

            is_err = not bool(data.get("ok", True))
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}],
                    "isError": is_err,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"ERROR: {exc}"}],
                    "isError": True,
                },
            }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


async def run_mcp_stdio() -> None:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    loop = asyncio.get_running_loop()
    while True:
        raw_line = await loop.run_in_executor(None, sys.stdin.readline)
        if not raw_line:
            break
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError as exc:
            _write_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
            )
            continue

        resp = await _handle_mcp_request(req)
        if resp is not None:
            _write_jsonrpc(resp)


async def cli_status() -> int:
    try:
        cfg = load_bridge_settings()
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        return 1

    info: dict[str, Any] = {
        "dbPath": str(cfg.db_path) if cfg.db_path else "<env>",
        "bridgeEnabled": cfg.enabled,
        "port": cfg.port,
        "tokenConfigured": bool(cfg.token),
        "museDefaultSideChat": resolve_muse_side_chat(None),
        "connected": False,
        "accountsCount": 0,
    }
    if cfg.enabled and cfg.token:
        try:
            res = await bridge_list_accounts()
            info["connected"] = True
            info["accountsCount"] = res["count"]
            info["accounts"] = [
                {
                    "providerId": a.get("providerId"),
                    "providerName": a.get("providerName"),
                    "alias": a.get("alias"),
                    "uuid": a.get("uuid"),
                }
                for a in res["accounts"]
            ]
        except Exception as exc:
            info["error"] = str(exc)
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0 if info["connected"] else 2


def main() -> int:
    parser = argparse.ArgumentParser(description="Diehao Browser Bridge MCP server & CLI")
    parser.add_argument("--status", action="store_true", help="Check Diehao Browser Bridge status")
    parser.add_argument("--list", action="store_true", help="List available Diehao accounts via bridge")
    parser.add_argument("--chat", nargs=2, metavar=("TARGET", "PROMPT"), help="Send one chat message")
    parser.add_argument("--side-chat-title", default="", help="Optional sideChatTitle for Muse (--chat / --broadcast; main/主聊天 forces main chat)")
    parser.add_argument("--broadcast", nargs=2, metavar=("TARGETS_CSV", "PROMPT"), help="Broadcast to comma-separated targets or all")
    parser.add_argument("--timeout", type=float, default=180.0, help="Timeout seconds")
    args = parser.parse_args()

    if args.status:
        return asyncio.run(cli_status())
    if args.list:
        res = asyncio.run(bridge_list_accounts())
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.chat:
        res = asyncio.run(
            bridge_chat(
                args.chat[0],
                args.chat[1],
                timeout_sec=args.timeout,
                side_chat_title=args.side_chat_title or None,
            )
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1
    if args.broadcast:
        targets = [t.strip() for t in args.broadcast[0].split(",") if t.strip()]
        res = asyncio.run(
            bridge_broadcast(
                targets,
                args.broadcast[1],
                timeout_sec=args.timeout,
                side_chat_title=args.side_chat_title or None,
            )
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1

    asyncio.run(run_mcp_stdio())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
