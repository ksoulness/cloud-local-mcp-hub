"""Unit tests for the optional local-only Diehao Browser Bridge (`deploy/diehao-bridge/diehao_mcp.py`)."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

BRIDGE_PATH = Path(__file__).resolve().parents[1] / "deploy" / "diehao-bridge" / "diehao_mcp.py"


def _load_bridge_module() -> Any:
    spec = importlib.util.spec_from_file_location("diehao_mcp_under_test", BRIDGE_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


dm = _load_bridge_module()


class _FakeWebSocket:
    def __init__(self, accounts: list[dict[str, Any]]) -> None:
        self.accounts = accounts
        self.sent: list[dict[str, Any]] = []
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self.closed = False

    async def send(self, raw: str) -> None:
        msg = json.loads(raw)
        self.sent.append(msg)
        if msg.get("type") == "start_chat":
            await self._queue.put(
                json.dumps(
                    {
                        "type": "task_done",
                        "taskId": msg["taskId"],
                        "text": f"echo:{msg['providerId']}:{msg.get('sideChatTitle', '')}",
                    }
                )
            )

    async def recv(self) -> str:
        return await self._queue.get()

    async def close(self) -> None:
        self.closed = True


class _StreamOnlyWebSocket:
    """Replies with one task_stream chunk and NEVER sends task_done."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self.closed = False

    async def send(self, raw: str) -> None:
        msg = json.loads(raw)
        self.sent.append(msg)
        if msg.get("type") == "start_chat":
            await self._queue.put(
                json.dumps(
                    {
                        "type": "task_stream",
                        "taskId": msg["taskId"],
                        "text": "已回",
                    },
                    ensure_ascii=False,
                )
            )

    async def recv(self) -> str:
        return await self._queue.get()

    async def close(self) -> None:
        self.closed = True


class DiehaoSideChatAndBroadcastTests(unittest.TestCase):
    def setUp(self) -> None:
        self._orig_env = {
            k: os.environ.get(k)
            for k in (
                dm.MUSE_SIDE_CHAT_ENV_KEY,
                dm.CONFIG_PATH_ENV_KEY,
                "DIEHAO_DB_PATH",
                "APPDATA",
                "XDG_DATA_HOME",
            )
        }
        for k in (dm.MUSE_SIDE_CHAT_ENV_KEY, dm.CONFIG_PATH_ENV_KEY, "DIEHAO_DB_PATH"):
            os.environ.pop(k, None)

    def tearDown(self) -> None:
        for k, v in self._orig_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_four_tier_priority_and_hot_reload_without_restart(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_file = Path(td) / "diehao.env"
            os.environ[dm.CONFIG_PATH_ENV_KEY] = str(cfg_file)

            # Tier 4: Nothing configured -> None (main chat)
            self.assertIsNone(dm.resolve_muse_side_chat(None))

            # Tier 3: Hot-read config file (and dynamic updates without restart)
            cfg_file.write_text('DIEHAO_MUSE_SIDE_CHAT="Project Alpha" # inline comment\n', encoding="utf-8")
            self.assertEqual(dm.resolve_muse_side_chat(None), "Project Alpha")

            cfg_file.write_text("export DIEHAO_MUSE_SIDE_CHAT=Topic Beta\n", encoding="utf-8")
            self.assertEqual(dm.resolve_muse_side_chat(None), "Topic Beta")

            # Tier 2: Environment variable overrides file
            os.environ[dm.MUSE_SIDE_CHAT_ENV_KEY] = "Env Topic"
            self.assertEqual(dm.resolve_muse_side_chat(None), "Env Topic")

            # Tier 1: Explicit parameter overrides env & file
            self.assertEqual(dm.resolve_muse_side_chat("Explicit Topic"), "Explicit Topic")

            # Tier 1 sentinels force None (main chat) even when env & file are set
            for sentinel in ("main", "MAIN", "__main__", "主聊天"):
                self.assertIsNone(dm.resolve_muse_side_chat(sentinel))

    def test_apply_muse_side_chat_strictly_scoped_to_muse_only(self) -> None:
        os.environ[dm.MUSE_SIDE_CHAT_ENV_KEY] = "Work Desk"
        muse_payload: dict[str, Any] = {}
        dot_payload: dict[str, Any] = {}
        cue_payload: dict[str, Any] = {}

        dm._apply_muse_side_chat(muse_payload, {"providerId": "muse"}, None)
        dm._apply_muse_side_chat(dot_payload, {"providerId": "dot"}, None)
        dm._apply_muse_side_chat(cue_payload, {"providerId": "cue"}, "Explicit Side")

        self.assertEqual(muse_payload.get("sideChatTitle"), "Work Desk")
        self.assertNotIn("sideChatTitle", dot_payload)
        self.assertNotIn("sideChatTitle", cue_payload)

    def test_bridge_chat_and_broadcast_pass_side_chat_only_to_muse(self) -> None:
        accounts = [
            {"providerId": "muse", "providerName": "Muse", "alias": "Muse", "uuid": "u-muse"},
            {"providerId": "dot", "providerName": "Dot", "alias": "Dot", "uuid": "u-dot"},
            {"providerId": "cue", "providerName": "Cue", "alias": "Cue", "uuid": "u-cue"},
        ]
        dummy_cfg = dm.BridgeSettings(enabled=True, port=17865, token="t", db_path=None)

        async def _run() -> None:
            # 1) Broadcast with hot-configured file binding
            with tempfile.TemporaryDirectory() as td:
                cfg_file = Path(td) / "diehao.env"
                cfg_file.write_text("DIEHAO_MUSE_SIDE_CHAT=Daily Room\n", encoding="utf-8")
                os.environ[dm.CONFIG_PATH_ENV_KEY] = str(cfg_file)

                ws_bcast = _FakeWebSocket(accounts)
                with mock.patch.object(dm, "_ensure_ready_settings", return_value=dummy_cfg), mock.patch.object(
                    dm, "_connect_and_auth", return_value=(ws_bcast, accounts)
                ):
                    res = await dm.bridge_broadcast(["all"], "hello")
                self.assertTrue(res["allSucceeded"])
                self.assertEqual(len(ws_bcast.sent), 3)
                by_prov = {m["providerId"]: m for m in ws_bcast.sent}
                self.assertEqual(by_prov["muse"].get("sideChatTitle"), "Daily Room")
                self.assertNotIn("sideChatTitle", by_prov["dot"])
                self.assertNotIn("sideChatTitle", by_prov["cue"])

                # 2) Broadcast with explicit sentinel "主聊天" forces Muse back to main chat
                ws_main = _FakeWebSocket(accounts)
                with mock.patch.object(dm, "_ensure_ready_settings", return_value=dummy_cfg), mock.patch.object(
                    dm, "_connect_and_auth", return_value=(ws_main, accounts)
                ):
                    res_main = await dm.bridge_broadcast(["muse", "dot"], "hello", side_chat_title="主聊天")
                self.assertTrue(res_main["allSucceeded"])
                by_prov_main = {m["providerId"]: m for m in ws_main.sent}
                self.assertNotIn("sideChatTitle", by_prov_main["muse"])
                self.assertNotIn("sideChatTitle", by_prov_main["dot"])

                # 3) Single chat via MCP tools/call passes explicit sideChatTitle
                ws_single = _FakeWebSocket(accounts)
                with mock.patch.object(dm, "_ensure_ready_settings", return_value=dummy_cfg), mock.patch.object(
                    dm, "_connect_and_auth", return_value=(ws_single, accounts)
                ):
                    mcp_resp = await dm._handle_mcp_request(
                        {
                            "jsonrpc": "2.0",
                            "id": 7,
                            "method": "tools/call",
                            "params": {
                                "name": "diehao_broadcast",
                                "arguments": {
                                    "targets": ["muse", "dot"],
                                    "prompt": "hi",
                                    "sideChatTitle": "MCP Override Room",
                                },
                            },
                        }
                    )
                self.assertIsNotNone(mcp_resp)
                self.assertFalse(mcp_resp["result"]["isError"])
                by_prov_mcp = {m["providerId"]: m for m in ws_single.sent}
                self.assertEqual(by_prov_mcp["muse"].get("sideChatTitle"), "MCP Override Room")
                self.assertNotIn("sideChatTitle", by_prov_mcp["dot"])

                # 4) list_accounts reports non-sensitive museDefaultSideChat
                ws_list = _FakeWebSocket(accounts)
                with mock.patch.object(dm, "_ensure_ready_settings", return_value=dummy_cfg), mock.patch.object(
                    dm, "_connect_and_auth", return_value=(ws_list, accounts)
                ):
                    listed = await dm.bridge_list_accounts()
                self.assertEqual(listed["museDefaultSideChat"], "Daily Room")

        asyncio.run(_run())

    def test_cross_platform_default_db_path(self) -> None:
        # Explicit override wins on any OS
        os.environ["DIEHAO_DB_PATH"] = "/custom/accounts.db"
        self.assertEqual(dm.default_db_path(), Path("/custom/accounts.db"))
        os.environ.pop("DIEHAO_DB_PATH")

        # macOS path
        with mock.patch.object(dm.sys, "platform", "darwin"):
            p = dm.default_db_path()
            self.assertEqual(p.parts[-3:], ("Application Support", "com.ldjx.accountmanager", "accounts.db"))

    def test_stream_idle_finalizes_when_task_done_never_arrives(self) -> None:
        accounts = [
            {"providerId": "muse", "providerName": "Muse", "alias": "Muse", "uuid": "u-muse"},
            {"providerId": "dot", "providerName": "Dot", "alias": "Dot", "uuid": "u-dot"},
        ]
        dummy_cfg = dm.BridgeSettings(enabled=True, port=17865, token="t", db_path=None)

        with mock.patch.dict(os.environ, {"DIEHAO_STREAM_IDLE_SEC": "1"}):
            ws_single = _StreamOnlyWebSocket()

            async def _run_single() -> dict[str, Any]:
                with mock.patch.object(dm, "_ensure_ready_settings", return_value=dummy_cfg), mock.patch.object(
                    dm, "_connect_and_auth", return_value=(ws_single, accounts)
                ):
                    return await dm.bridge_chat("muse", "hi", timeout_sec=20)

            t0 = time.monotonic()
            res = asyncio.run(_run_single())
            elapsed = time.monotonic() - t0
            self.assertTrue(res["ok"])
            self.assertEqual(res["text"], "已回")
            self.assertEqual(res.get("finalizedBy"), "stream_idle")
            self.assertLess(elapsed, 8.0)

            async def _run_broadcast() -> dict[str, Any]:
                ws_bcast = _StreamOnlyWebSocket()
                with mock.patch.object(dm, "_ensure_ready_settings", return_value=dummy_cfg), mock.patch.object(
                    dm, "_connect_and_auth", return_value=(ws_bcast, accounts)
                ):
                    return await dm.bridge_broadcast(["all"], "hi", timeout_sec=20)

            res_b = asyncio.run(_run_broadcast())
            self.assertTrue(res_b["allSucceeded"])
            self.assertEqual([r.get("finalizedBy") for r in res_b["results"]], ["stream_idle", "stream_idle"])
            self.assertEqual([r["text"] for r in res_b["results"]], ["已回", "已回"])

    def test_mcp_wait_is_capped_below_host_timeout(self) -> None:
        captured: list[float] = []

        async def _fake_chat(**kwargs: Any) -> dict[str, Any]:
            captured.append(float(kwargs["timeout_sec"]))
            return {"ok": True}

        async def _fake_broadcast(**kwargs: Any) -> dict[str, Any]:
            captured.append(float(kwargs["timeout_sec"]))
            return {"ok": True, "allSucceeded": True}

        async def _run() -> None:
            with mock.patch.object(dm, "bridge_chat", _fake_chat), mock.patch.object(
                dm, "bridge_broadcast", _fake_broadcast
            ):
                await dm._handle_mcp_request(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {
                            "name": "diehao_chat",
                            "arguments": {"target": "muse", "prompt": "hi", "timeout_sec": 600},
                        },
                    }
                )
                await dm._handle_mcp_request(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {
                            "name": "diehao_chat",
                            "arguments": {"target": "muse", "prompt": "hi"},
                        },
                    }
                )
                await dm._handle_mcp_request(
                    {
                        "jsonrpc": "2.0",
                        "id": 3,
                        "method": "tools/call",
                        "params": {
                            "name": "diehao_broadcast",
                            "arguments": {"targets": ["muse"], "prompt": "hi", "timeout_sec": 600},
                        },
                    }
                )

        asyncio.run(_run())
        self.assertEqual(len(captured), 3)
        for value in captured:
            self.assertLessEqual(value, 55.0)
            self.assertGreaterEqual(value, 10.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
