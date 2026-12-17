#!/usr/bin/env python3
"""Unified CLI entrypoint for cloud-local-mcp-hub (`clhub`)."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import urllib.error
import urllib.request
from pathlib import Path

from . import __version__
from .guard import run_guard
from .puller import main as puller_main


def _cmd_init_tokens(args: argparse.Namespace) -> int:
    out_dir = Path(args.out_dir).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)

    sync_token = secrets.token_urlsafe(32)
    clients: dict[str, dict[str, object]] = {}
    for raw_name in args.clients:
        name = raw_name.strip()
        if not name:
            continue
        clients[secrets.token_urlsafe(32)] = {
            "name": name,
            "read_only": False,
            "allow_rest": True,
        }

    guard_env = out_dir / "guard.env"
    sync_env = out_dir / "sync.env"
    client_tokens_file = out_dir / "client_tokens.json"

    if not args.force:
        for p in (guard_env, sync_env, client_tokens_file):
            if p.exists():
                print(f"Refusing to overwrite existing file: {p} (pass --force to replace)", file=sys.stderr)
                return 2

    guard_env.write_text(
        "\n".join(
            [
                f"GUARD_BIND_HOST={args.bind_host}",
                f"GUARD_BIND_PORT={args.bind_port}",
                f"GUARD_BACKEND_URL={args.backend_url}",
                f"GUARD_SYNC_TOKEN={sync_token}",
                f"GUARD_CLIENT_TOKENS_FILE={client_tokens_file}",
                "# Set GUARD_BACKEND_TOKEN or GUARD_GATEWAY_ENV_FILE pointing to your upstream GemBridge env",
                "GUARD_ALLOW_TAILNET_BIND=0",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    sync_env.write_text(
        "\n".join(
            [
                f"CLHUB_BASE_URL={args.base_url}",
                f"CLHUB_SYNC_TOKEN={sync_token}",
                f"CLHUB_BOARD_ID={args.board_id}",
                "CLHUB_TO_AUTHORS=local,win,hub",
                "CLHUB_TRUSTED_PRINCIPALS=" + ",".join(f"bearer:{m['name']}" for m in clients.values()),
                "CLHUB_DELIVERY_MODE=orca",
                "CLHUB_ORCA_BOT=bot:local-hub",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    client_tokens_file.write_text(json.dumps(clients, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    if os.name != "nt":
        for p in (guard_env, sync_env, client_tokens_file):
            os.chmod(p, 0o600)

    print(
        json.dumps(
            {
                "ok": True,
                "out_dir": str(out_dir),
                "files": [str(guard_env), str(sync_env), str(client_tokens_file)],
                "clients_provisioned": [m["name"] for m in clients.values()],
                "note": "Tokens were written directly to files and intentionally omitted from stdout.",
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


def _probe_status(url: str, timeout: float = 10.0) -> int:
    req = urllib.request.Request(url, method="GET", headers={"User-Agent": "clhub-health/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(resp.status)
    except urllib.error.HTTPError as err:
        code = int(err.code)
        err.close()
        return code


def _cmd_health(args: argparse.Namespace) -> int:
    base = args.base_url.rstrip("/")
    checks = {
        "oauth_discovery_200": (_probe_status(f"{base}/.well-known/oauth-protected-resource", args.timeout), 200),
        "ui_blocked_404": (_probe_status(f"{base}/ui", args.timeout), 404),
        "files_blocked_403": (_probe_status(f"{base}/v1/files/read", args.timeout), 403),
        "collab_unauth_403": (_probe_status(f"{base}/v1/collab/posts", args.timeout), 403),
    }
    all_ok = all(actual == expected for actual, expected in checks.values())
    report = {
        "ok": all_ok,
        "base_url": base,
        "checks": {k: {"actual": a, "expected": e, "pass": a == e} for k, (a, e) in checks.items()},
    }
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if all_ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="clhub", description="cloud-local-mcp-hub CLI")
    parser.add_argument("--version", action="version", version=f"cloud-local-mcp-hub {__version__}")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_guard = sub.add_parser("guard", help="Run default-deny MCP/OAuth/REST whitelist gateway")
    p_guard.add_argument("--host", default=None, help="Bind host (loopback by default; Tailnet IP with --allow-tailnet-bind)")
    p_guard.add_argument("--port", type=int, default=None, help="Bind port (default: 8789)")
    p_guard.add_argument("--allow-tailnet-bind", action="store_true", help="Allow binding directly to a Tailscale IP (100.64.0.0/10)")

    p_puller = sub.add_parser("puller", help="Run zero-token outbound puller")
    p_puller.add_argument("puller_args", nargs=argparse.REMAINDER, help="Arguments passed to puller")

    p_init = sub.add_parser("init-tokens", help="Generate isolated local guard.env, sync.env, and client_tokens.json (zero stdout secrets)")
    p_init.add_argument("--out-dir", default="~/.cloud-local-hub", help="Target directory for generated config files")
    p_init.add_argument("--base-url", default="http://127.0.0.1:8789", help="Puller base URL (e.g. https://hub.example.com or http://127.0.0.1:8789)")
    p_init.add_argument("--bind-host", default="127.0.0.1", help="Guard bind host")
    p_init.add_argument("--bind-port", type=int, default=8789, help="Guard bind port")
    p_init.add_argument("--backend-url", default="http://127.0.0.1:8788", help="Loopback upstream GemBridge URL")
    p_init.add_argument("--board-id", default="cloud-local-hub-v1", help="Unique board instance identifier")
    p_init.add_argument("--clients", nargs="*", default=["agent-a"], help="Scoped Bearer client names to provision")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing config files")

    p_health = sub.add_parser("health", help="Verify guard reachability and default-deny enforcement")
    p_health.add_argument("--base-url", default="http://127.0.0.1:8789", help="Target guard base URL")
    p_health.add_argument("--timeout", type=float, default=10.0, help="HTTP timeout seconds")

    args = parser.parse_args(argv)

    if args.cmd == "guard":
        return run_guard(host=args.host, port=args.port, allow_tailnet_bind=args.allow_tailnet_bind)
    if args.cmd == "puller":
        p_args = list(args.puller_args)
        if p_args and p_args[0] == "--":
            p_args = p_args[1:]
        return puller_main(p_args)
    if args.cmd == "init-tokens":
        return _cmd_init_tokens(args)
    if args.cmd == "health":
        return _cmd_health(args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
