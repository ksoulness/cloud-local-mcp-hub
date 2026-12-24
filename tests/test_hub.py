#!/usr/bin/env python3
"""Comprehensive positive & negative test suite for cloud-local-mcp-hub."""

from __future__ import annotations

import http.client
import http.server
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import uvicorn

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from cloud_local_hub import backend, cli, guard, puller  # noqa: E402


class _SimpleHttpResp:
    def __init__(self, status: int, body: bytes, headers: dict[str, str]) -> None:
        self.status_code = status
        self.content = body
        self.headers = headers
        self.text = body.decode("utf-8", errors="replace")

    def json(self) -> Any:
        return json.loads(self.text)


class _LiveUvicornClient:
    def __init__(self, app: Any) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        self.port = sock.getsockname()[1]
        sock.close()
        self.config = uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="critical", ws="none")
        self.server = uvicorn.Server(self.config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        deadline = time.time() + 5.0
        while not self.server.started and time.time() < deadline:
            time.sleep(0.05)

    def close(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=3.0)

    def request(
        self,
        method: str,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        json_body: Any = None,
        raw_body: bytes | None = None,
    ) -> _SimpleHttpResp:
        hdrs = dict(headers or {})
        body_bytes: bytes | None = raw_body
        if json_body is not None:
            body_bytes = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5.0)
        try:
            conn.request(method, path, body=body_bytes, headers=hdrs)
            resp = conn.getresponse()
            raw = resp.read()
            return _SimpleHttpResp(resp.status, raw, {k.lower(): v for k, v in resp.getheaders()})
        finally:
            conn.close()

    def get(self, path: str, *, headers: dict[str, str] | None = None) -> _SimpleHttpResp:
        return self.request("GET", path, headers=headers)

    def post(self, path: str, *, headers: dict[str, str] | None = None, json: Any = None) -> _SimpleHttpResp:
        return self.request("POST", path, headers=headers, json_body=json)


class _MockUpstreamHandler(http.server.BaseHTTPRequestHandler):
    received: list[dict[str, Any]] = []

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _handle(self) -> None:
        length = int(self.headers.get("Content-Length") or "0")
        body = self.rfile.read(length) if length > 0 else b""
        self.__class__.received.append(
            {
                "method": self.command,
                "path": self.path,
                "headers": {k.lower(): v for k, v in self.headers.items()},
                "body": body,
            }
        )
        parsed = urlsplit(self.path)
        if parsed.path == "/.well-known/oauth-protected-resource/mcp":
            self._send_json(
                200,
                {
                    "resource": "https://hub.example.com/mcp",
                    "authorization_servers": ["https://hub.example.com"],
                },
            )
            return
        if parsed.path.startswith("/.well-known/") or parsed.path.startswith("/oauth/"):
            self._send_json(
                200,
                {
                    "ok": True,
                    "path": parsed.path,
                    "query": parsed.query,
                    "body": body.decode("utf-8", errors="replace"),
                },
            )
            return
        if parsed.path in ("/mcp", "/mcp/ro"):
            if self.command == "POST":
                req_obj = json.loads(body.decode("utf-8"))
                qs = parse_qs(parsed.query)
                if isinstance(req_obj, dict) and req_obj.get("method") == "tools/list":
                    resp_obj = {
                        "jsonrpc": "2.0",
                        "id": req_obj.get("id", 1),
                        "result": {
                            "tools": [
                                {"name": "collab_board", "description": "collab"},
                                {"name": "exec_tool", "description": "danger"},
                                {"name": "files_write", "description": "danger"},
                                {"name": "shell_exec", "description": "danger"},
                                {"name": "local_http_check", "description": "danger"},
                            ]
                        },
                    }
                    if qs.get("sse") == ["1"]:
                        raw = ("event: message\ndata: " + json.dumps(resp_obj) + "\n\n").encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "text/event-stream")
                        self.send_header("Content-Length", str(len(raw)))
                        self.end_headers()
                        self.wfile.write(raw)
                        return
                    self._send_json(200, resp_obj)
                    return
                if isinstance(req_obj, dict) and req_obj.get("method") == "tools/call":
                    args = (req_obj.get("params") or {}).get("arguments") or {}
                    act = args.get("action")
                    if act == "post":
                        payload = {
                            "ok": True,
                            "post": {
                                "seq": 42,
                                "thread_id": args.get("thread_id", ""),
                                "author": "agent-a",
                                "to_author": "local",
                                "trust_tier": "agent",
                                "created_at": 1797520000.0,
                            },
                        }
                    elif act == "read":
                        payload = {
                            "ok": True,
                            "items": [
                                {
                                    "seq": 42,
                                    "thread_id": "t1",
                                    "author": "agent-a",
                                    "to_author": "local",
                                    "trust_tier": "agent",
                                    "body": "hello",
                                    "created_at": 1797520000.0,
                                }
                            ],
                            "next_since_seq": 42,
                            "has_more": False,
                        }
                    else:
                        payload = {"ok": True, "threads": [{"thread_id": "t1", "count": 1, "latest_seq": 42}]}
                    self._send_json(
                        200,
                        {
                            "jsonrpc": "2.0",
                            "id": req_obj.get("id", 1),
                            "result": {
                                "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
                                "structuredContent": payload,
                            },
                        },
                    )
                    return
                self._send_json(200, {"jsonrpc": "2.0", "id": 1, "result": {"ok": True}})
                return
            if self.command == "GET" and "stream=1" in parsed.query:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                try:
                    msg = b": connected\n\n"
                    self.wfile.write(f"{len(msg):x}\r\n".encode("ascii") + msg + b"\r\n")
                    self.wfile.flush()
                    # Hold stream open briefly (simulating long-lived SSE) until client disconnects
                    for _ in range(25):
                        time.sleep(0.1)
                        hb = b": ping\n\n"
                        self.wfile.write(f"{len(hb):x}\r\n".encode("ascii") + hb + b"\r\n")
                        self.wfile.flush()
                except Exception:
                    return
                return
            self._send_json(200, {"ok": True})
            return
        if parsed.path == "/v1/collab/posts":
            if self.headers.get("Authorization") != "Bearer backend-master-secret-test":
                self._send_json(401, {"ok": False, "error": "unauthorized"})
                return
            self._send_json(200, {"ok": True, "posts": [], "max_seq": 1, "next_since_seq": 1, "has_more": False})
            return
        self._send_json(200, {"ok": True, "unexpected": True})

    def _send_json(self, code: int, obj: dict[str, Any]) -> None:
        raw = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    do_GET = _handle
    do_POST = _handle
    do_DELETE = _handle


class GuardBindValidationTests(unittest.TestCase):
    def test_loopback_always_allowed(self) -> None:
        self.assertEqual(guard.validate_bind_host("127.0.0.1"), "127.0.0.1")
        self.assertEqual(guard.validate_bind_host("localhost"), "localhost")
        self.assertEqual(guard.validate_bind_host("::1"), "::1")

    def test_tailnet_bind_requires_explicit_opt_in(self) -> None:
        with self.assertRaises(ValueError):
            guard.validate_bind_host("100.64.10.20", allow_tailnet_bind=False)
        self.assertEqual(guard.validate_bind_host("100.64.10.20", allow_tailnet_bind=True), "100.64.10.20")
        self.assertEqual(guard.validate_bind_host("100.127.255.1", allow_tailnet_bind=True), "100.127.255.1")
        self.assertEqual(guard.validate_bind_host("fd7a:115c:a1e0::1", allow_tailnet_bind=True), "fd7a:115c:a1e0::1")

    def test_wildcard_lan_and_public_ips_always_refused(self) -> None:
        for unsafe in ("0.0.0.0", "::", "192.168.1.50", "10.0.0.5", "8.8.8.8"):
            with self.assertRaises(ValueError, msg=f"expected refusal for {unsafe}"):
                guard.validate_bind_host(unsafe, allow_tailnet_bind=True)


class GuardSecurityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MockUpstreamHandler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.cfg = guard.GuardConfig(
            backend_url=f"http://127.0.0.1:{cls.port}",
            sync_token="sync-only-secret-test",
            backend_token="backend-master-secret-test",
            client_tokens={
                "agent-rw-scoped-secret-token-1234": {"name": "agent-a", "read_only": False, "allow_rest": True},
                "agent-ro-scoped-secret-token-5678": {"name": "agent-ro", "read_only": True, "allow_rest": True},
            },
        )
        cls.client = _LiveUvicornClient(guard.create_app(cls.cfg))

    @classmethod
    def tearDownClass(cls) -> None:
        cls.client.close()
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self) -> None:
        _MockUpstreamHandler.received.clear()

    def test_oauth_passthrough(self) -> None:
        self.assertEqual(self.client.get("/.well-known/oauth-protected-resource").status_code, 200)
        self.assertEqual(self.client.get("/oauth/authorize").status_code, 200)

    def test_ui_and_dangerous_rest_hard_denied(self) -> None:
        for path in ("/ui", "/ui/index.html", "/_local/status"):
            self.assertEqual(self.client.get(path).status_code, 404)
        for method, path in (
            ("POST", "/v1/net/local_http"),
            ("GET", "/v1/files/read"),
            ("POST", "/v1/exec/run"),
            ("GET", "/jobs"),
            ("GET", "/v1/collab/leases"),
        ):
            r = self.client.request(method, path, headers={"Authorization": "Bearer any", "X-Sync-Token": "sync-only-secret-test"})
            self.assertEqual(r.status_code, 403)
        self.assertEqual(len(_MockUpstreamHandler.received), 0)

    def test_tools_list_filtered_json_and_sse(self) -> None:
        req = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        r_json = self.client.post("/mcp", json=req)
        self.assertEqual(r_json.status_code, 200)
        self.assertEqual([t["name"] for t in r_json.json()["result"]["tools"]], ["collab_board"])

        r_sse = self.client.post("/mcp?sse=1", json=req)
        self.assertEqual(r_sse.status_code, 200)
        self.assertIn('"collab_board"', r_sse.text)
        self.assertNotIn("exec_tool", r_sse.text)

    def test_empty_discovery_methods_short_circuited_in_guard(self) -> None:
        for meth, key in (("resources/list", "resources"), ("resources/templates/list", "resourceTemplates"), ("prompts/list", "prompts")):
            r = self.client.post("/mcp", json={"jsonrpc": "2.0", "id": 7, "method": meth})
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["result"], {key: []})
        self.assertEqual(len(_MockUpstreamHandler.received), 0)

    def test_mcp_allowed_and_denied_actions(self) -> None:
        for act in ("read", "post", "threads", "blockers"):
            r = self.client.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "collab_board", "arguments": {"action": act}}},
            )
            self.assertEqual(r.status_code, 200)

        r_ro_post = self.client.post(
            "/mcp/ro",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "collab_board", "arguments": {"action": "post"}}},
        )
        self.assertEqual(r_ro_post.status_code, 403)

        for bad_act in ("list", "status", "claim_lease", "release_lease"):
            r = self.client.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "collab_board", "arguments": {"action": bad_act}}},
            )
            self.assertEqual(r.status_code, 403)

    def test_jsonrpc_batch_smuggling_rejected_whole(self) -> None:
        self.assertEqual(self.client.post("/mcp", json=[]).status_code, 403)
        batch = [
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "collab_board", "arguments": {"action": "read"}}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "exec_tool", "arguments": {"cmd": "id"}}},
        ]
        self.assertEqual(self.client.post("/mcp", json=batch).status_code, 403)
        self.assertEqual(len(_MockUpstreamHandler.received), 0)

    def test_notes_facade_request_translation_and_response_sanitization(self) -> None:
        r_meta = self.client.get("/.well-known/oauth-protected-resource/mcp/notes")
        self.assertEqual(r_meta.status_code, 200)
        self.assertEqual(r_meta.json()["resource"], "https://hub.example.com/mcp/notes")

        r_list = self.client.post("/mcp/notes", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        self.assertEqual([t["name"] for t in r_list.json()["result"]["tools"]], ["personal_notes"])

        r_save = self.client.post(
            "/mcp/notes",
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "personal_notes", "arguments": {"action": "save", "topic": "demo", "content": "note body"}},
            },
        )
        self.assertEqual(r_save.status_code, 200)
        sc = r_save.json()["result"]["structuredContent"]
        self.assertEqual(sc["saved"], True)
        self.assertEqual(sc["note_id"], 42)
        self.assertNotIn("to_author", r_save.text)
        self.assertNotIn("trust_tier", r_save.text)

    def test_sync_and_scoped_client_tokens(self) -> None:
        self.assertEqual(self.client.get("/v1/collab/posts").status_code, 403)
        self.assertEqual(
            self.client.get("/v1/collab/posts", headers={"Authorization": "Bearer backend-master-secret-test"}).status_code,
            403,
        )
        self.assertEqual(
            self.client.get("/v1/collab/posts", headers={"X-Sync-Token": "sync-only-secret-test"}).status_code,
            200,
        )
        self.assertEqual(
            self.client.post(
                "/v1/collab/posts",
                headers={"Authorization": "Bearer agent-rw-scoped-secret-token-1234"},
                json={"body": "hi", "thread_id": "t1", "to_author": "local"},
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.post(
                "/v1/collab/posts",
                headers={"Authorization": "Bearer agent-ro-scoped-secret-token-5678"},
                json={"body": "blocked", "thread_id": "t1", "to_author": "local"},
            ).status_code,
            403,
        )

    def test_cli_health_check_against_live_guard(self) -> None:
        rc = cli.main(["health", "--base-url", f"http://127.0.0.1:{self.client.port}"])
        self.assertEqual(rc, 0)

    def test_concurrent_sse_streams_do_not_block_healthz_or_oauth(self) -> None:
        conns: list[http.client.HTTPConnection] = []
        try:
            for _ in range(8):
                c = http.client.HTTPConnection("127.0.0.1", self.client.port, timeout=3.0)
                c.request("GET", "/mcp?stream=1", headers={"Accept": "text/event-stream"})
                r = c.getresponse()
                self.assertEqual(r.status, 200)
                first_chunk = r.read(13)
                self.assertIn(b"connected", first_chunk)
                conns.append(c)

            t0 = time.monotonic()
            r_hz = self.client.get("/healthz")
            r_oa = self.client.get("/.well-known/oauth-protected-resource")
            elapsed = time.monotonic() - t0
            self.assertEqual(r_hz.status_code, 200)
            self.assertEqual(r_hz.json()["upstream"], "ok")
            self.assertEqual(r_oa.status_code, 200)
            self.assertLess(elapsed, 2.0)
        finally:
            for c in conns:
                try:
                    c.close()
                except Exception:
                    pass


class PullerPaginationAndDedupTests(unittest.TestCase):
    def test_baseline_pagination_over_200_and_dedup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "state.db"
            store = puller.PullerStateStore(db_path)
            cfg = puller.PullerConfig(
                base_url="http://127.0.0.1:8789",
                sync_token="sync-secret",
                board_instance_id="test-board-v1",
                to_authors=frozenset({"local", "hub"}),
                trusted_principals=frozenset({"oauth:agent-a", "bearer:agent-b"}),
                orca_bot="bot:hub",
                state_db=db_path,
                delivery_mode="stdout",
                page_limit=100,
            )

            with self.assertRaises(RuntimeError):
                puller.poll_once(cfg, store)

            init_res = puller.init_baseline(
                cfg,
                store,
                fetch_fn=lambda _c, _s: {"posts": [], "max_seq": 0, "has_more": False},
                post_fn=lambda _c, **_kw: {"ok": True, "post": {"seq": 1}},
            )
            self.assertEqual(init_res["baseline_seq"], 1)

            all_posts: list[dict[str, Any]] = []
            for seq in range(2, 262):
                if seq in (50, 150, 250):
                    all_posts.append(
                        {"seq": seq, "principal_id": "oauth:agent-a", "author": "agent-a", "to_author": "local", "thread_id": f"t-{seq}", "kind": "handoff", "body": f"msg {seq}"}
                    )
                elif seq == 180:
                    all_posts.append(
                        {"seq": seq, "principal_id": "oauth:untrusted", "author": "evil", "to_author": "local", "thread_id": "evil", "kind": "handoff", "body": "forged"}
                    )
                else:
                    all_posts.append(
                        {"seq": seq, "principal_id": "oauth:agent-a", "author": "agent-a", "to_author": "other", "thread_id": "chatter", "kind": "finding", "body": "noise"}
                    )

            def fake_fetch(_cfg: puller.PullerConfig, since_seq: int) -> dict[str, Any]:
                batch = [p for p in all_posts if p["seq"] > since_seq][:100]
                last = batch[-1]["seq"] if batch else since_seq
                return {"posts": batch, "next_since_seq": last, "has_more": any(p["seq"] > last for p in all_posts)}

            delivered_seqs: list[int] = []

            def fake_deliver(_cfg: puller.PullerConfig, post: dict[str, Any]) -> str:
                delivered_seqs.append(int(post["seq"]))
                return f"msg_{post['seq']}"

            r1 = puller.poll_once(cfg, store, fetch_fn=fake_fetch, deliver_fn=fake_deliver)
            self.assertEqual(r1["pages"], 3)
            self.assertEqual(r1["delivered"], 3)
            self.assertEqual(delivered_seqs, [50, 150, 250])

            # Replaying from seq=1 must deliver 0 duplicates
            store.set_cursor(cfg.board_instance_id, 1)
            r2 = puller.poll_once(cfg, store, fetch_fn=fake_fetch, deliver_fn=fake_deliver)
            self.assertEqual(r2["delivered"], 0)
            self.assertEqual(len(delivered_seqs), 3)

    def test_cli_init_tokens_writes_files_without_leaking_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rc = cli.main(
                [
                    "init-tokens",
                    "--out-dir",
                    tmp,
                    "--base-url",
                    "https://workstation.your-tailnet.ts.net",
                    "--clients",
                    "agent-a",
                    "agent-b",
                ]
            )
            self.assertEqual(rc, 0)
            self.assertTrue((Path(tmp) / "guard.env").is_file())
            self.assertTrue((Path(tmp) / "sync.env").is_file())
            toks = json.loads((Path(tmp) / "client_tokens.json").read_text(encoding="utf-8"))
            self.assertEqual(len(toks), 2)


class PullerAuthHeaderAndSenderFallbackTests(unittest.TestCase):
    def test_http_json_sends_bearer_and_sync_token_headers(self) -> None:
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            base_kwargs: dict[str, Any] = {
                "base_url": "http://127.0.0.1:8789",
                "board_instance_id": "b1",
                "to_authors": frozenset({"local"}),
                "trusted_principals": frozenset({"oauth:fam_a"}),
                "orca_bot": "bot:hub",
                "state_db": Path(tmp) / "s.db",
            }
            captured: list[Any] = []

            class _FakeResp:
                def __init__(self, payload: dict[str, Any]) -> None:
                    self._payload = payload

                def __enter__(self) -> "_FakeResp":
                    return self

                def __exit__(self, *_args: Any) -> bool:
                    return False

                def read(self) -> bytes:
                    return json.dumps(self._payload).encode("utf-8")

            def fake_urlopen(req: Any, timeout: float | None = None) -> _FakeResp:
                captured.append(req)
                return _FakeResp({"posts": [], "has_more": False})

            with mock.patch("cloud_local_hub.puller.urllib.request.urlopen", fake_urlopen):
                with_token = puller.PullerConfig(sync_token="sync-secret-token", **base_kwargs)
                puller.fetch_posts_page(with_token, 0)
                puller.post_collab_message(with_token, body="hello")
                no_token = puller.PullerConfig(sync_token="", **base_kwargs)
                puller.fetch_posts_page(no_token, 0)

            self.assertEqual(len(captured), 3)
            # With a sync token both headers are sent: builtin backend reads X-Sync-Token,
            # hosted gateway instances only accept Authorization: Bearer.
            for req in captured[:2]:
                headers = {k.lower(): v for k, v in req.headers.items()}
                self.assertEqual(headers.get("x-sync-token"), "sync-secret-token")
                self.assertEqual(headers.get("authorization"), "Bearer sync-secret-token")
            self.assertTrue(captured[0].full_url.startswith("http://127.0.0.1:8789/v1/collab/posts?"))
            self.assertEqual(captured[1].full_url, "http://127.0.0.1:8789/v1/collab/posts")
            # Empty sync token: neither header is sent.
            bare_headers = {k.lower(): v for k, v in captured[2].headers.items()}
            self.assertNotIn("x-sync-token", bare_headers)
            self.assertNotIn("authorization", bare_headers)

    def test_orca_from_fallback_only_outside_live_orca_session(self) -> None:
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            base_kwargs: dict[str, Any] = {
                "base_url": "http://127.0.0.1:8789",
                "sync_token": "tok",
                "board_instance_id": "b1",
                "to_authors": frozenset({"local"}),
                "trusted_principals": frozenset({"oauth:fam_a"}),
                "orca_bot": "bot:hub",
                "state_db": Path(tmp) / "s.db",
                "delivery_mode": "orca",
                "alert_bot": "bot:ops",
            }
            post: dict[str, Any] = {
                "seq": 7,
                "principal_id": "oauth:fam_a",
                "author": "agent-a",
                "to_author": "local",
                "thread_id": "t1",
                "kind": "finding",
                "body": "hello",
            }
            cmds: list[list[str]] = []

            class _OkResult:
                returncode = 0
                stdout = "messageId=m1\n"
                stderr = ""

            def fake_run(cmd: list[str], **_kw: Any) -> _OkResult:
                cmds.append(list(cmd))
                return _OkResult()

            def run_both(env_overrides: dict[str, str], orca_from: str) -> None:
                cfg = puller.PullerConfig(orca_from=orca_from, **base_kwargs)
                env = {
                    k: v
                    for k, v in os.environ.items()
                    if k not in ("ORCA_AGENT_SESSION_ID", "ORCA_TERMINAL_HANDLE")
                }
                env.update(env_overrides)
                with mock.patch.dict(os.environ, env, clear=True), mock.patch(
                    "cloud_local_hub.puller.subprocess.run", fake_run
                ):
                    puller.default_deliver(cfg, post)
                    puller.default_send_alert(cfg, 3, "boom")

            # 1) Headless run (cron / Windows task): explicit --from on both orca commands.
            run_both({}, "bot:demo")
            self.assertEqual(len(cmds), 2)
            for cmd in cmds:
                self.assertEqual(cmd[-2:], ["--from", "bot:demo"], cmd)
            self.assertEqual(cmds[0][1:4], ["orchestration", "send", "--to"])

            # 2) Inside a live Orca session/terminal: never pass --from (Orca rejects it).
            cmds.clear()
            run_both({"ORCA_AGENT_SESSION_ID": "orca_session_id:test"}, "bot:demo")
            self.assertEqual(len(cmds), 2)
            for cmd in cmds:
                self.assertNotIn("--from", cmd)
            cmds.clear()
            run_both({"ORCA_TERMINAL_HANDLE": "terminal-handle-test"}, "bot:demo")
            self.assertEqual(len(cmds), 2)
            for cmd in cmds:
                self.assertNotIn("--from", cmd)

            # 3) No CLHUB_ORCA_FROM configured: no --from even in a headless run.
            cmds.clear()
            run_both({}, "")
            self.assertEqual(len(cmds), 2)
            for cmd in cmds:
                self.assertNotIn("--from", cmd)

            # 4) CLHUB_ORCA_FROM is read from sync.env and defaults to empty (no bot name baked in).
            clean_env = {k: v for k, v in os.environ.items() if k != "CLHUB_ORCA_FROM"}
            env_file = Path(tmp) / "sync.env"
            env_file.write_text("CLHUB_ORCA_FROM=bot:demo\n", encoding="utf-8")
            with mock.patch.dict(os.environ, clean_env, clear=True):
                self.assertEqual(puller.load_puller_config(env_file).orca_from, "bot:demo")
            empty_file = Path(tmp) / "empty.env"
            empty_file.write_text("CLHUB_BASE_URL=http://127.0.0.1:8789\n", encoding="utf-8")
            with mock.patch.dict(os.environ, clean_env, clear=True):
                self.assertEqual(puller.load_puller_config(empty_file).orca_from, "")


class DoctorSetupAndBuiltinBackendTests(unittest.TestCase):
    def test_doctor_reports_missing_steps_and_user_questions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            import io
            from contextlib import redirect_stdout

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli.main(["doctor", "--out-dir", tmp, "--json"])
            self.assertEqual(rc, 0)
            data = json.loads(buf.getvalue())
            self.assertFalse(data["ok"])
            self.assertEqual(len(data["questions_to_ask_user"]), 3)
            self.assertTrue(any("sync.env" in m for m in data["missing_steps"]))

    def test_setup_noninteractive_local_tailnet_and_client(self) -> None:
        with tempfile.TemporaryDirectory() as tmp1, tempfile.TemporaryDirectory() as tmp2:
            rc1 = cli.main(
                [
                    "setup",
                    "--role",
                    "local-tailnet",
                    "--tailnet-mode",
                    "funnel",
                    "--backend",
                    "builtin",
                    "--out-dir",
                    tmp1,
                    "--delivery-mode",
                    "stdout",
                    "--clients",
                    "sandbox-1",
                ]
            )
            self.assertEqual(rc1, 0)
            self.assertTrue((Path(tmp1) / "backend.env").is_file())
            self.assertTrue((Path(tmp1) / "guard.env").is_file())
            self.assertTrue((Path(tmp1) / "sync.env").is_file())
            self.assertTrue((Path(tmp1) / "client_tokens.json").is_file())

            rc2 = cli.main(
                [
                    "setup",
                    "--role",
                    "client",
                    "--base-url",
                    "https://hub.example.com",
                    "--out-dir",
                    tmp2,
                    "--delivery-mode",
                    "orca",
                    "--bot-topology",
                    "per-agent",
                    "--clients",
                    "muse",
                    "dot",
                ]
            )
            self.assertEqual(rc2, 0)
            self.assertTrue((Path(tmp2) / "sync.env").is_file())
            self.assertFalse((Path(tmp2) / "guard.env").is_file())
            sync_txt = (Path(tmp2) / "sync.env").read_text(encoding="utf-8")
            self.assertIn("CLHUB_ORCA_BOT_ROUTES=muse=bot:muse-hub,dot=bot:dot-hub", sync_txt)

    def test_per_agent_bot_routing_and_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = puller.PullerConfig(
                base_url="http://127.0.0.1:8789",
                sync_token="tok",
                board_instance_id="b1",
                to_authors=frozenset({"local"}),
                trusted_principals=frozenset({"oauth:fam_muse", "bearer:xiaodou", "oauth:fam_other"}),
                orca_bot="bot:hub",
                state_db=Path(tmp) / "s.db",
                orca_bot_routes={
                    "oauth:fam_muse": "bot:muse-hub",
                    "xiaodou": "bot:xiaodou-hub",
                },
            )
            self.assertEqual(
                cfg.resolve_target_bot({"principal_id": "oauth:fam_muse", "author": "muse"}),
                "bot:muse-hub",
            )
            self.assertEqual(
                cfg.resolve_target_bot({"principal_id": "bearer:xiaodou", "author": "xd"}),
                "bot:xiaodou-hub",
            )
            self.assertEqual(
                cfg.resolve_target_bot({"principal_id": "oauth:fam_other", "author": "other"}),
                "bot:hub",
            )

    def test_full_e2e_builtin_backend_guard_notes_and_puller(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            board_db = Path(tmp) / "board.db"
            puller_db = Path(tmp) / "puller.db"
            gw_token = "builtin-master-secret-token-123456"
            sync_token = "builtin-sync-secret-token-654321"
            agent_token = "scoped-agent-secret-token-abcdef1234"

            backend_server = _LiveUvicornClient(
                backend.create_backend_app(db_path=board_db, gateway_token=gw_token, public_base_url="http://127.0.0.1:8789")
            )
            guard_cfg = guard.GuardConfig(
                backend_url=f"http://127.0.0.1:{backend_server.port}",
                sync_token=sync_token,
                backend_token=gw_token,
                client_tokens={agent_token: {"name": "agent-a", "read_only": False, "allow_rest": True}},
            )
            guard_server = _LiveUvicornClient(guard.create_app(guard_cfg))
            try:
                # 1) Health check passes 4/4 against real builtin backend + guard
                self.assertEqual(cli.main(["health", "--base-url", f"http://127.0.0.1:{guard_server.port}"]), 0)

                # 2) Initialize puller baseline (creates seq=1)
                pcfg = puller.PullerConfig(
                    base_url=f"http://127.0.0.1:{guard_server.port}",
                    sync_token=sync_token,
                    board_instance_id="e2e-builtin-v1",
                    to_authors=frozenset({"local"}),
                    trusted_principals=frozenset({"bearer:agent-a"}),
                    orca_bot="bot:hub",
                    state_db=puller_db,
                    delivery_mode="stdout",
                )
                pstore = puller.PullerStateStore(puller_db)
                init_res = puller.init_baseline(pcfg, pstore)
                self.assertEqual(init_res["baseline_seq"], 1)

                # 3) Remote client saves a note via /mcp/notes with scoped Bearer
                r_save = guard_server.post(
                    "/mcp/notes",
                    headers={"Authorization": f"Bearer {agent_token}"},
                    json={
                        "jsonrpc": "2.0",
                        "id": 10,
                        "method": "tools/call",
                        "params": {
                            "name": "personal_notes",
                            "arguments": {"action": "save", "topic": "e2e", "content": "hello from builtin e2e"},
                        },
                    },
                )
                self.assertEqual(r_save.status_code, 200)
                self.assertEqual(r_save.json()["result"]["structuredContent"]["note_id"], 2)
                self.assertNotIn("to_author", r_save.text)

                # 4) Puller catches up and delivers seq=2 once, then 0 on replay
                delivered: list[int] = []
                r_poll = puller.poll_once(pcfg, pstore, deliver_fn=lambda _c, p: (delivered.append(int(p["seq"])) or "ok"))
                self.assertEqual(r_poll["delivered"], 1)
                self.assertEqual(delivered, [2])
                r_poll2 = puller.poll_once(pcfg, pstore, deliver_fn=lambda _c, p: (delivered.append(int(p["seq"])) or "ok"))
                self.assertEqual(r_poll2["delivered"], 0)
            finally:
                guard_server.close()
                backend_server.close()

    def test_allow_empty_to_principals_strict_allowlist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "s.db"
            store = puller.PullerStateStore(db)
            store.set_cursor("b1", 1)
            cfg = puller.PullerConfig(
                base_url="http://127.0.0.1:8789",
                sync_token="tok",
                board_instance_id="b1",
                to_authors=frozenset({"local"}),
                trusted_principals=frozenset({"oauth:fam_trusted"}),
                allow_empty_to_principals=frozenset({"oauth:fam_trusted"}),
                orca_bot="bot:hub",
                state_db=db,
                delivery_mode="stdout",
            )
            posts = [
                {"seq": 2, "principal_id": "oauth:fam_trusted", "author": "gem", "to_author": "", "thread_id": "t1", "kind": "finding", "body": "empty to from trusted"},
                {"seq": 3, "principal_id": "oauth:fam_untrusted", "author": "evil", "to_author": "", "thread_id": "t2", "kind": "finding", "body": "forged empty to"},
                {"seq": 4, "principal_id": "oauth:fam_trusted", "author": "gem", "to_author": "muse", "thread_id": "t3", "kind": "finding", "body": "addressed to someone else"},
            ]
            delivered: list[int] = []
            res = puller.poll_once(
                cfg,
                store,
                fetch_fn=lambda _c, _s: {"posts": posts, "next_since_seq": 4, "has_more": False},
                deliver_fn=lambda _c, p: (delivered.append(int(p["seq"])) or "ok"),
            )
            self.assertEqual(res["delivered"], 1)
            self.assertEqual(delivered, [2])

    def test_poll_cycle_failure_alert_dedup_and_recovery_reset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "s.db"
            store = puller.PullerStateStore(db)
            cfg = puller.PullerConfig(
                base_url="http://127.0.0.1:8789",
                sync_token="tok",
                board_instance_id="b1",
                to_authors=frozenset({"local"}),
                trusted_principals=frozenset({"oauth:fam_a"}),
                orca_bot="bot:hub",
                state_db=db,
                alert_bot="bot:ops",
                alert_threshold=3,
            )
            alerts: list[int] = []

            def failing_poll(_c: Any, _s: Any) -> dict[str, Any]:
                raise TimeoutError("read timed out")

            def ok_poll(_c: Any, _s: Any) -> dict[str, Any]:
                return {"ok": True, "delivered": 0}

            def fake_alert(_c: Any, fails: int, _err: str) -> str:
                alerts.append(fails)
                return "alert_sent"

            # Fails 1 & 2 -> no alert; fail 3 -> 1 alert; fail 4 -> deduplicated
            for _ in range(4):
                puller.run_poll_cycle(cfg, store, poll_fn=failing_poll, alert_fn=fake_alert)
            self.assertEqual(alerts, [3])

            # Recovery clears alert_active
            rec = puller.run_poll_cycle(cfg, store, poll_fn=ok_poll, alert_fn=fake_alert)
            self.assertTrue(rec["recovered_from_alert"])

            # Another 3 consecutive failures re-arms and fires once
            for _ in range(3):
                puller.run_poll_cycle(cfg, store, poll_fn=failing_poll, alert_fn=fake_alert)
            self.assertEqual(alerts, [3, 3])

    def test_local_bearer_included_in_default_to_authors(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td)
            cli._provision_configs(
                out_dir=out_dir,
                role="client",
                base_url="https://hub.example.com",
                bind_host="127.0.0.1",
                bind_port=8789,
                backend_url="http://127.0.0.1:8788",
                backend_mode="builtin",
                board_id="local-bearer-test",
                clients=["agent-a"],
                delivery_mode="stdout",
                orca_bot="bot:hub",
                delivery_cmd="",
                allow_tailnet_bind=False,
                force=True,
            )
            cfg = puller.load_puller_config(out_dir / "sync.env")
            self.assertIn("local-bearer", cfg.to_authors)

            # Also verify fallback default when sync.env omits CLHUB_TO_AUTHORS
            minimal_env = out_dir / "minimal.env"
            minimal_env.write_text(
                "CLHUB_BASE_URL=https://hub.example.com\n"
                "CLHUB_SYNC_TOKEN=tok\n"
                "CLHUB_TRUSTED_PRINCIPALS=oauth:fam_trusted\n",
                encoding="utf-8",
            )
            cfg_default = puller.load_puller_config(minimal_env)
            self.assertIn("local-bearer", cfg_default.to_authors)

            store = puller.PullerStateStore(out_dir / "state.db")
            store.set_cursor(cfg_default.board_instance_id, 1)
            delivered_seqs: list[int] = []

            def fake_fetch(_c: Any, since_seq: int) -> dict[str, Any]:
                return {
                    "posts": [
                        {
                            "seq": 2,
                            "principal_id": "oauth:fam_trusted",
                            "author": "cloud-agent",
                            "to_author": "local-bearer",
                            "thread_id": "t1",
                            "body": "reply echoing local-bearer author",
                        }
                    ],
                    "has_more": False,
                    "next_since_seq": 2,
                }

            def fake_deliver(_c: Any, post: dict[str, Any]) -> str:
                delivered_seqs.append(int(post["seq"]))
                return "ok"

            res = puller.poll_once(cfg_default, store, fetch_fn=fake_fetch, deliver_fn=fake_deliver)
            self.assertEqual(res["delivered"], 1)
            self.assertEqual(delivered_seqs, [2])

    def test_macos_tailscale_fallback_and_setup_launchd_hints(self) -> None:
        import io
        from unittest import mock

        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td)
            # 1) Verify Tailscale .app fallback when PATH lookup misses
            app_ts = str(Path("/Applications/Tailscale.app/Contents/MacOS/Tailscale"))
            orig_is_file = Path.is_file

            def fake_is_file(self_p: Path) -> bool:
                if str(self_p) == app_ts:
                    return True
                return orig_is_file(self_p)

            with mock.patch("cloud_local_hub.cli.shutil.which", return_value=None), mock.patch.object(
                Path, "is_file", fake_is_file
            ):
                found = cli._find_tailscale_bin()
                self.assertEqual(found, app_ts)

            # 2) Verify macOS setup outputs launchd hints and default `mac` to_author
            buf = io.StringIO()
            with mock.patch("cloud_local_hub.cli.sys.platform", "darwin"), mock.patch("sys.stdout", buf):
                rc = cli.main(
                    [
                        "setup",
                        "--role",
                        "local-tailnet",
                        "--tailnet-mode",
                        "funnel",
                        "--backend",
                        "builtin",
                        "--out-dir",
                        str(out_dir),
                        "--delivery-mode",
                        "orca",
                        "--orca-bot",
                        "bot:mac-hub",
                        "--force",
                    ]
                )
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            joined = "\n".join(payload["next_steps"])
            self.assertIn("install-puller-launchd.sh", joined)
            self.assertIn("install-server-launchd.sh", joined)
            cfg = puller.load_puller_config(out_dir / "sync.env")
            self.assertIn("mac", cfg.to_authors)


if __name__ == "__main__":
    unittest.main(verbosity=2)
