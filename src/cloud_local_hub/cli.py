#!/usr/bin/env python3
"""Unified CLI entrypoint for cloud-local-mcp-hub (`clhub`)."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from . import __version__
from .backend import run_backend
from .guard import run_guard
from .puller import PullerStateStore, load_env_file, main as puller_main


def _port_open(host: str, port: int, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _find_tailscale_bin() -> str:
    found = shutil.which("tailscale") or shutil.which("tailscale.exe")
    if found:
        return found
    for candidate in (
        Path("/opt/homebrew/bin/tailscale"),
        Path("/usr/local/bin/tailscale"),
        Path("/Applications/Tailscale.app/Contents/MacOS/Tailscale"),
    ):
        if candidate.is_file():
            return str(candidate)
    return ""


def _detect_tailscale() -> dict[str, Any]:
    ts_bin = _find_tailscale_bin()
    if not ts_bin:
        return {"installed": False, "logged_in": False, "ipv4": "", "dns_name": "", "bin": ""}
    info: dict[str, Any] = {"installed": True, "logged_in": False, "ipv4": "", "dns_name": "", "bin": ts_bin}
    try:
        res = subprocess.run([ts_bin, "status", "--json"], capture_output=True, text=True, timeout=3, check=False)
        if res.returncode == 0 and res.stdout.strip():
            data = json.loads(res.stdout)
            self_node = data.get("Self") or {}
            ips = self_node.get("TailscaleIPs") or []
            ipv4 = next((ip for ip in ips if "." in str(ip)), "")
            dns = str(self_node.get("DNSName") or "").rstrip(".")
            backend_state = str(data.get("BackendState") or "")
            info["logged_in"] = backend_state == "Running" and bool(ipv4)
            info["ipv4"] = str(ipv4)
            info["dns_name"] = dns
    except Exception:
        pass
    return info


def _detect_orca() -> str:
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
    return ""


def _write_mode_600(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    if os.name != "nt":
        os.chmod(path, 0o600)


def _provision_configs(
    *,
    out_dir: Path,
    role: str,
    base_url: str,
    bind_host: str,
    bind_port: int,
    backend_url: str,
    backend_mode: str,
    board_id: str,
    clients: list[str],
    delivery_mode: str,
    orca_bot: str,
    orca_bot_routes: str = "",
    delivery_cmd: str,
    allow_tailnet_bind: bool,
    force: bool,
) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    sync_token = secrets.token_urlsafe(32)
    backend_token = secrets.token_urlsafe(32) if backend_mode == "builtin" else ""

    client_map: dict[str, dict[str, Any]] = {}
    for raw_name in clients:
        name = raw_name.strip()
        if not name:
            continue
        client_map[secrets.token_urlsafe(32)] = {
            "name": name,
            "read_only": False,
            "allow_rest": True,
        }

    guard_env = out_dir / "guard.env"
    backend_env = out_dir / "backend.env"
    sync_env = out_dir / "sync.env"
    client_tokens_file = out_dir / "client_tokens.json"

    planned: list[Path] = [sync_env]
    if role != "client":
        planned.extend([guard_env, client_tokens_file])
        if backend_mode == "builtin":
            planned.append(backend_env)

    if not force:
        for p in planned:
            if p.exists():
                raise FileExistsError(f"Refusing to overwrite existing file: {p} (pass --force to replace)")

    written: list[str] = []
    if role != "client":
        if backend_mode == "builtin":
            _write_mode_600(
                backend_env,
                "\n".join(
                    [
                        f"TASK_GATEWAY_TOKEN={backend_token}",
                        f"CLHUB_BACKEND_DB={out_dir / 'backend_board.db'}",
                        f"CLHUB_PUBLIC_BASE_URL={base_url}",
                    ]
                )
                + "\n",
            )
            written.append(str(backend_env))
            gw_ref_line = f"GUARD_GATEWAY_ENV_FILE={backend_env}"
        else:
            gw_ref_line = "# Set GUARD_GATEWAY_ENV_FILE=/path/to/gembridge/gateway.env or GUARD_BACKEND_TOKEN=..."

        _write_mode_600(
            guard_env,
            "\n".join(
                [
                    f"GUARD_BIND_HOST={bind_host}",
                    f"GUARD_BIND_PORT={bind_port}",
                    f"GUARD_BACKEND_URL={backend_url}",
                    f"GUARD_SYNC_TOKEN={sync_token}",
                    f"GUARD_CLIENT_TOKENS_FILE={client_tokens_file}",
                    gw_ref_line,
                    f"GUARD_ALLOW_TAILNET_BIND={'1' if allow_tailnet_bind else '0'}",
                ]
            )
            + "\n",
        )
        written.append(str(guard_env))
        _write_mode_600(client_tokens_file, json.dumps(client_map, indent=2, ensure_ascii=False) + "\n")
        written.append(str(client_tokens_file))

    sync_lines = [
        f"CLHUB_BASE_URL={base_url}",
        f"CLHUB_SYNC_TOKEN={sync_token if role != 'client' else 'REPLACE_WITH_SERVER_GUARD_SYNC_TOKEN'}",
        f"CLHUB_BOARD_ID={board_id}",
        "CLHUB_TO_AUTHORS=local,local-bearer,win,mac,hub",
        "CLHUB_TRUSTED_PRINCIPALS=" + ",".join(f"bearer:{m['name']}" for m in client_map.values()),
        f"CLHUB_DELIVERY_MODE={delivery_mode}",
        f"CLHUB_ORCA_BOT={orca_bot}",
    ]
    if orca_bot_routes:
        sync_lines.append(f"CLHUB_ORCA_BOT_ROUTES={orca_bot_routes}")
    else:
        sync_lines.append("# Optional one-bot-per-agent routing: CLHUB_ORCA_BOT_ROUTES=muse=bot:muse-hub,dot=bot:dot-hub")
    if delivery_cmd:
        sync_lines.append(f"CLHUB_DELIVERY_CMD={delivery_cmd}")
    orca_bin = _detect_orca()
    if orca_bin and delivery_mode == "orca":
        sync_lines.append(f"CLHUB_ORCA_BIN={orca_bin}")
    _write_mode_600(sync_env, "\n".join(sync_lines) + "\n")
    written.append(str(sync_env))

    return {
        "ok": True,
        "role": role,
        "backend_mode": backend_mode,
        "out_dir": str(out_dir),
        "files": written,
        "clients_provisioned": [m["name"] for m in client_map.values()],
        "note": "Tokens were written directly to files and intentionally omitted from stdout.",
    }


def _cmd_init_tokens(args: argparse.Namespace) -> int:
    try:
        res = _provision_configs(
            out_dir=Path(args.out_dir).expanduser(),
            role="vps",
            base_url=args.base_url.rstrip("/"),
            bind_host=args.bind_host,
            bind_port=args.bind_port,
            backend_url=args.backend_url.rstrip("/"),
            backend_mode="gembridge",
            board_id=args.board_id,
            clients=list(args.clients),
            delivery_mode="orca",
            orca_bot="bot:local-hub",
            delivery_cmd="",
            allow_tailnet_bind=False,
            force=args.force,
        )
    except FileExistsError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps(res, indent=2, ensure_ascii=False))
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
        "healthz_200": (_probe_status(f"{base}/healthz", args.timeout), 200),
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


def _cmd_doctor(args: argparse.Namespace) -> int:
    out_dir = Path(args.out_dir).expanduser()
    guard_env = out_dir / "guard.env"
    sync_env = out_dir / "sync.env"
    backend_env = out_dir / "backend.env"
    client_tokens = out_dir / "client_tokens.json"
    state_db = out_dir / "puller_state.db"

    sync_vals = load_env_file(sync_env)
    board_id = sync_vals.get("CLHUB_BOARD_ID", "cloud-local-hub-v1")
    cursor: int | None = None
    if state_db.is_file():
        try:
            cursor = PullerStateStore(state_db).get_cursor(board_id)
        except Exception:
            cursor = None

    ts = _detect_tailscale()
    orca_bin = _detect_orca()
    port_8788 = _port_open("127.0.0.1", 8788)
    port_8789 = _port_open("127.0.0.1", 8789)

    missing: list[str] = []
    if not sync_env.is_file():
        missing.append("sync.env 未生成（尚未运行 clhub setup）")
    if not guard_env.is_file() and not sync_env.is_file():
        missing.append("guard.env 未生成（若本机仅作客户端连已有 VPS 则不需要）")
    if not port_8788 and guard_env.is_file():
        missing.append("上游后端 127.0.0.1:8788 未运行（可运行 clhub backend 或启动外部 GemBridge）")
    if not port_8789 and guard_env.is_file():
        missing.append("白名单网关 127.0.0.1:8789 未运行（运行 clhub guard 或 local-tailnet 启动脚本）")
    if sync_env.is_file() and (cursor is None or cursor <= 0):
        missing.append("拉取器正基线游标尚未初始化（运行 clhub puller -- --init-baseline）")

    questions_for_user = [
        {
            "id": "role",
            "question": "1) 这台电脑要怎么部署？",
            "options": [
                "local-tailnet：本地电脑直挂服务器 + Tailnet 互联（serve 内网 / funnel 免 VPS 公网 / tailnet-ip 配边缘反代）",
                "client：这台电脑只跑本地拉取器，连接你已经搭好的云端 VPS（如 https://hub.example.com）",
                "vps：这台机器就是云端 VPS 服务端（配合 Cloudflare Tunnel 或 Caddy）",
            ],
        },
        {
            "id": "backend",
            "question": "2) 若本机跑服务端，上游后端选哪种？",
            "options": [
                "builtin（推荐快速上手）：使用内置零依赖 SQLite 后端（支持 /mcp、/mcp/notes 与 /v1/collab/posts 的受限 Bearer 接入）",
                "gembridge：对接已安装的外部 GemBridge（需要完整 OAuth 2.1 动态注册给 Gemini Web / ChatGPT / Muse 时选这个）",
            ],
        },
        {
            "id": "delivery",
            "question": "3) 本地收到云端消息后如何投递到 Orca（以及采用哪种 Bot 模式）？",
            "options": [
                f"orca 单总枢纽 Bot（推荐，一个 Bot 管全部 Agent；当前检测：{'已找到 ' + orca_bin if orca_bin else '未在 PATH 找到'}）",
                "orca 一 Bot 一 Agent（通过 CLHUB_ORCA_BOT_ROUTES 按云端来源自动分流到各自独立 Bot）",
                "command（喂给自定义本机脚本）或 stdout（直接输出 JSON 调试）",
            ],
        },
    ]

    next_commands = [
        "交互式一键向导：clhub setup",
        "或 AI 助手确认上述 3 项后直接非交互执行（示例 · 模式 B 本地直挂 + 内置后端）："
        " clhub setup --role local-tailnet --tailnet-mode funnel --backend builtin --delivery-mode orca --orca-bot bot:local-hub",
        "或仅作第二台电脑客户端连已有 VPS："
        " clhub setup --role client --base-url https://hub.example.com --delivery-mode orca --orca-bot bot:local-hub",
    ]

    report = {
        "ok": len(missing) == 0,
        "version": __version__,
        "config_dir": str(out_dir),
        "files": {
            "guard_env": guard_env.is_file(),
            "backend_env": backend_env.is_file(),
            "sync_env": sync_env.is_file(),
            "client_tokens": client_tokens.is_file(),
            "state_db": state_db.is_file(),
        },
        "runtime": {
            "upstream_8788_listening": port_8788,
            "guard_8789_listening": port_8789,
            "puller_baseline_cursor": cursor,
            "orca_bin": orca_bin or None,
            "tailscale": ts,
        },
        "missing_steps": missing,
        "questions_to_ask_user": questions_for_user if not sync_env.is_file() else [],
        "recommended_next_commands": next_commands,
    }

    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0

    print(f"=== cloud-local-mcp-hub v{__version__} 安装诊断与下一步引导 ===")
    print(f"配置目录：{out_dir}")
    print(
        f"文件状态：guard.env={'OK' if guard_env.is_file() else '缺失'} | "
        f"backend.env={'OK' if backend_env.is_file() else '无'} | "
        f"sync.env={'OK' if sync_env.is_file() else '缺失'} | "
        f"client_tokens.json={'OK' if client_tokens.is_file() else '缺失'}"
    )
    print(
        f"运行状态：8788后端={'在线' if port_8788 else '未启动'} | "
        f"8789网关={'在线' if port_8789 else '未启动'} | "
        f"拉取游标={cursor if cursor is not None else '未初始化'}"
    )
    ts_summary = (
        f"已登录 ({ts['ipv4']} / {ts['dns_name'] or '无MagicDNS'})"
        if ts["logged_in"]
        else ("已安装但未登录" if ts["installed"] else "未安装")
    )
    print(f"周边工具：Tailscale={ts_summary} | Orca={orca_bin or '未检测到'}")

    if not missing:
        print("\n状态：所有配置与服务均已就绪！可运行 `clhub health` 做安全验真。")
        return 0

    print("\n待完成项：")
    for item in missing:
        print(f"  - {item}")

    if not sync_env.is_file():
        print("\n请先确认以下 3 个问题（若是 AI 助手安装，请把这 3 题直接发给用户确认）：")
        for q in questions_for_user:
            print(f"  {q['question']}")
            for opt in q["options"]:
                print(f"    • {opt}")

    print("\n下一步执行命令：")
    for cmd in next_commands:
        print(f"  {cmd}")
    return 0


def _prompt_choice(prompt: str, choices: list[str], default: str) -> str:
    joined = "/".join(choices)
    while True:
        raw = input(f"{prompt} [{joined}] (默认 {default}): ").strip().lower()
        if not raw:
            return default
        if raw in choices:
            return raw
        print(f"请输入有效选项：{joined}")


def _cmd_setup(args: argparse.Namespace) -> int:
    out_dir = Path(args.out_dir).expanduser()
    ts = _detect_tailscale()
    interactive = not args.role

    if interactive:
        if not sys.stdin.isatty():
            print(
                "当前为非交互终端且未传 --role；请先运行 `clhub doctor` 查看需向用户确认的 3 个问题，"
                "再传入 `--role local-tailnet|client|vps` 等参数执行 `clhub setup`。",
                file=sys.stderr,
            )
            return 2
        print(f"=== cloud-local-mcp-hub v{__version__} 交互式部署向导 ===")
        role = _prompt_choice(
            "1) 本机角色 (local-tailnet=本地直挂+Tailnet, client=仅客户端连VPS, vps=云端VPS服务端)",
            ["local-tailnet", "client", "vps"],
            "local-tailnet",
        )
        tailnet_mode = "serve"
        if role == "local-tailnet":
            tailnet_mode = _prompt_choice(
                "   Tailnet 暴露方式 (serve=仅Tailnet内网, funnel=免VPS公网HTTPS, tailnet-ip=绑定100.x.y.z配边缘反代)",
                ["serve", "funnel", "tailnet-ip"],
                "funnel",
            )
        backend_mode = "builtin"
        if role != "client":
            backend_mode = _prompt_choice(
                "2) 上游后端 (builtin=内置零依赖SQLite后端, gembridge=外部完整OAuth GemBridge)",
                ["builtin", "gembridge"],
                "builtin",
            )
        default_url = (
            f"https://{ts['dns_name']}"
            if (role == "local-tailnet" and ts.get("dns_name"))
            else ("https://hub.example.com" if role != "local-tailnet" else "http://127.0.0.1:8789")
        )
        raw_url = input(f"3) 服务端访问地址 (默认 {default_url}): ").strip()
        base_url = (raw_url or default_url).rstrip("/")
        delivery_mode = _prompt_choice("4) 本地收单投递方式", ["orca", "command", "stdout"], "orca")
        orca_bot = args.orca_bot
        orca_bot_routes = args.orca_bot_routes
        delivery_cmd = args.delivery_cmd
        if delivery_mode == "orca":
            topo = _prompt_choice(
                "   Orca Bot 拓扑 (single-hub=单Bot管全部Agent, per-agent=一Bot一Agent按来源自动分流)",
                ["single-hub", "per-agent"],
                "single-hub",
            )
            raw_bot = input(f"   默认/兜底 Orca Bot 名称 (默认 {orca_bot}): ").strip()
            orca_bot = raw_bot or orca_bot
            if topo == "per-agent":
                raw_routes = input(
                    "   每 Agent 映射表 (如 muse=bot:muse-hub,dot=bot:dot-hub,xiaodou=bot:xiaodou-hub): "
                ).strip()
                orca_bot_routes = raw_routes
        elif delivery_mode == "command":
            delivery_cmd = input("   自定义接收脚本命令 (例如 python handler.py): ").strip()
        raw_clients = input("5) 需要签发的受限 Bearer 客户端名，逗号分隔 (默认 agent-a): ").strip()
        clients = [c.strip() for c in (raw_clients or "agent-a").split(",") if c.strip()]
    else:
        role = args.role
        tailnet_mode = args.tailnet_mode
        backend_mode = args.backend
        if args.base_url:
            base_url = args.base_url.rstrip("/")
        elif role == "local-tailnet":
            base_url = "http://127.0.0.1:8789"
        else:
            base_url = "https://hub.example.com"
        delivery_mode = args.delivery_mode
        orca_bot = args.orca_bot
        orca_bot_routes = args.orca_bot_routes
        if args.bot_topology == "per-agent" and not orca_bot_routes:
            orca_bot_routes = ",".join(f"{c.strip()}=bot:{c.strip()}-hub" for c in args.clients if c.strip())
        delivery_cmd = args.delivery_cmd
        clients = list(args.clients)

    bind_host = "127.0.0.1"
    allow_tailnet = False
    if role == "local-tailnet" and tailnet_mode == "tailnet-ip":
        if not ts.get("ipv4"):
            print(
                "无法自动探测本机 Tailscale IPv4（`tailscale ip -4` 无输出）。请确认 Tailscale 在线后重试，"
                "或改用 --tailnet-mode serve/funnel；严禁把别台机器的 Tailnet 地址硬写进 guard.env。",
                file=sys.stderr,
            )
            return 2
        bind_host = ts["ipv4"]
        allow_tailnet = True

    try:
        res = _provision_configs(
            out_dir=out_dir,
            role=role,
            base_url=base_url,
            bind_host=bind_host,
            bind_port=args.bind_port,
            backend_url=args.backend_url.rstrip("/"),
            backend_mode=backend_mode,
            board_id=args.board_id,
            clients=clients,
            delivery_mode=delivery_mode,
            orca_bot=orca_bot,
            orca_bot_routes=orca_bot_routes,
            delivery_cmd=delivery_cmd,
            allow_tailnet_bind=allow_tailnet,
            force=args.force,
        )
    except FileExistsError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    next_steps: list[str] = []
    is_macos = sys.platform == "darwin"
    is_win = os.name == "nt"
    daemon_hint = (
        f"./deploy/macos/install-puller-launchd.sh --env-file \"{out_dir / 'sync.env'}\""
        if is_macos
        else (
            f".\\deploy\\windows\\install-puller-task.ps1 -EnvFile \"{out_dir / 'sync.env'}\""
            if is_win
            else f"clhub puller -- --env-file \"{out_dir / 'sync.env'}\" --daemon --interval 30"
        )
    )
    if role == "client":
        next_steps.append(f"1. 打开 {out_dir / 'sync.env'}，把 CLHUB_SYNC_TOKEN 替换为你服务端 guard.env 中的 GUARD_SYNC_TOKEN。")
        next_steps.append(f"2. 初始化正基线：clhub puller -- --env-file \"{out_dir / 'sync.env'}\" --init-baseline")
        next_steps.append(f"3. 启动脱离宿主进程树的常驻拉取器：{daemon_hint}")
    else:
        if backend_mode == "builtin":
            next_steps.append(f"1. 启动内置回环后端（终端 1）：clhub backend --db \"{out_dir / 'backend_board.db'}\"")
        else:
            next_steps.append(f"1. 编辑 {out_dir / 'guard.env'} 填好外部 GemBridge 的 GUARD_GATEWAY_ENV_FILE，并确保 127.0.0.1:8788 已启动。")
        if role == "local-tailnet":
            if is_macos:
                next_steps.append(
                    f"2. 启动本地网关并挂 Tailscale（终端 2）："
                    f" ./deploy/local-tailnet/start-local-tailnet.sh {tailnet_mode} --env-dir \"{out_dir}\""
                    f" （如需开机自启后台守护，改用 ./deploy/macos/install-server-launchd.sh --env-dir \"{out_dir}\" --tailnet-mode {tailnet_mode}）"
                )
            else:
                next_steps.append(
                    f"2. 启动本地网关并挂 Tailscale（终端 2）："
                    f" .\\deploy\\local-tailnet\\start-local-tailnet.ps1 -Mode {tailnet_mode} -EnvDir \"{out_dir}\""
                    f" （macOS/Linux 用 ./deploy/local-tailnet/start-local-tailnet.sh {tailnet_mode} --env-dir \"{out_dir}\"）"
                )
        else:
            next_steps.append("2. 启动白名单网关并配 Cloudflare Tunnel -> http://127.0.0.1:8789（详见 docs/deploy-self-hosted-vps.md）。")
        next_steps.append(f"3. 安全验真：clhub health --base-url {base_url}")
        next_steps.append(f"4. 初始化拉取基线并启动守护：clhub puller -- --env-file \"{out_dir / 'sync.env'}\" --init-baseline && {daemon_hint}")

    res["next_steps"] = next_steps
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="clhub", description="cloud-local-mcp-hub CLI")
    parser.add_argument("--version", action="version", version=f"cloud-local-mcp-hub {__version__}")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_doc = sub.add_parser("doctor", help="Inspect installation state and print exact next steps / user prompts")
    p_doc.add_argument("--out-dir", default="~/.cloud-local-hub", help="Config directory to inspect")
    p_doc.add_argument("--json", action="store_true", help="Emit machine-readable JSON report")

    p_setup = sub.add_parser("setup", help="Interactive or non-interactive guided deployment setup")
    p_setup.add_argument("--role", choices=["local-tailnet", "client", "vps"], default="", help="Deployment role (omit for interactive wizard)")
    p_setup.add_argument("--tailnet-mode", choices=["serve", "funnel", "tailnet-ip"], default="funnel", help="Tailnet exposure mode for local-tailnet")
    p_setup.add_argument("--backend", choices=["builtin", "gembridge"], default="builtin", help="Upstream loopback backend type")
    p_setup.add_argument("--out-dir", default="~/.cloud-local-hub", help="Directory for generated config files")
    p_setup.add_argument("--base-url", default="", help="Base URL for puller/public metadata")
    p_setup.add_argument("--bind-port", type=int, default=8789, help="Guard listen port")
    p_setup.add_argument("--backend-url", default="http://127.0.0.1:8788", help="Loopback upstream backend URL")
    p_setup.add_argument("--board-id", default="cloud-local-hub-v1", help="Unique board instance ID")
    p_setup.add_argument("--delivery-mode", choices=["orca", "command", "stdout"], default="orca", help="Local delivery mode")
    p_setup.add_argument("--bot-topology", choices=["single-hub", "per-agent"], default="single-hub", help="Orca bot topology: one hub bot vs one bot per cloud agent")
    p_setup.add_argument("--orca-bot", default="bot:local-hub", help="Default/fallback Orca bot name when delivery-mode=orca")
    p_setup.add_argument("--orca-bot-routes", default="", help="Optional per-agent routes, e.g. muse=bot:muse-hub,dot=bot:dot-hub")
    p_setup.add_argument("--delivery-cmd", default="", help="Custom handler command when delivery-mode=command")
    p_setup.add_argument("--clients", nargs="*", default=["agent-a"], help="Scoped Bearer client names to provision")
    p_setup.add_argument("--force", action="store_true", help="Overwrite existing config files")

    p_backend = sub.add_parser("backend", help="Run built-in lightweight loopback SQLite backend (127.0.0.1:8788)")
    p_backend.add_argument("--host", default="127.0.0.1", help="Loopback bind host")
    p_backend.add_argument("--port", type=int, default=8788, help="Loopback bind port")
    p_backend.add_argument("--db", type=Path, default=None, help="Path to SQLite board database")

    p_guard = sub.add_parser("guard", help="Run default-deny MCP/OAuth/REST whitelist gateway")
    p_guard.add_argument("--host", default=None, help="Bind host (loopback by default; Tailnet IP with --allow-tailnet-bind)")
    p_guard.add_argument("--port", type=int, default=None, help="Bind port (default: 8789)")
    p_guard.add_argument("--allow-tailnet-bind", action="store_true", help="Allow binding directly to a Tailscale IP (100.64.0.0/10)")

    p_puller = sub.add_parser("puller", help="Run zero-token outbound puller")
    p_puller.add_argument("puller_args", nargs=argparse.REMAINDER, help="Arguments passed to puller")

    p_init = sub.add_parser("init-tokens", help="Generate isolated local guard.env, sync.env, and client_tokens.json")
    p_init.add_argument("--out-dir", default="~/.cloud-local-hub", help="Target directory for generated config files")
    p_init.add_argument("--base-url", default="http://127.0.0.1:8789", help="Puller base URL")
    p_init.add_argument("--bind-host", default="127.0.0.1", help="Guard bind host")
    p_init.add_argument("--bind-port", type=int, default=8789, help="Guard bind port")
    p_init.add_argument("--backend-url", default="http://127.0.0.1:8788", help="Loopback upstream URL")
    p_init.add_argument("--board-id", default="cloud-local-hub-v1", help="Unique board instance identifier")
    p_init.add_argument("--clients", nargs="*", default=["agent-a"], help="Scoped Bearer client names to provision")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing config files")

    p_health = sub.add_parser("health", help="Verify guard reachability and default-deny enforcement")
    p_health.add_argument("--base-url", default="http://127.0.0.1:8789", help="Target guard base URL")
    p_health.add_argument("--timeout", type=float, default=10.0, help="HTTP timeout seconds")

    args = parser.parse_args(argv)

    if args.cmd == "doctor":
        return _cmd_doctor(args)
    if args.cmd == "setup":
        return _cmd_setup(args)
    if args.cmd == "backend":
        return run_backend(host=args.host, port=args.port, db_path=args.db)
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
