# 模式 A：自建云端服务器部署指南（VPS + Cloudflare Tunnel）

适合需要 **24×7 在线收件、本地电脑零入站端口、本地休眠时云端照常排队** 的场景。

## 1. 在 VPS 上安装与配置

```bash
# 1) 克隆本仓库并创建虚拟环境
git clone https://github.com/REPLACE_WITH_YOUR_GITHUB_ACCOUNT/cloud-local-mcp-hub.git ~/cloud-local-mcp-hub
cd ~/cloud-local-mcp-hub
python3 -m venv .venv
.venv/bin/pip install -e .

# 2) 生成隔离凭据文件（不会向终端打印明文）
.venv/bin/clhub init-tokens \
  --out-dir ~/gembridge \
  --base-url https://hub.example.com \
  --clients sandbox-agent
```

确认 `~/gembridge/guard.env` 中已设置：
- `GUARD_BIND_HOST=127.0.0.1`
- `GUARD_BIND_PORT=8789`
- `GUARD_BACKEND_URL=http://127.0.0.1:8788`
- `GUARD_GATEWAY_ENV_FILE=/home/hubuser/gembridge/gateway.env`（或直接填 `GUARD_BACKEND_TOKEN`）
- `GUARD_ALLOW_TAILNET_BIND=0`

## 2. 启用 systemd 双服务（均仅监听回环）

参考模板：
- [`deploy/vps-cloudflared/gembridge.service`](../deploy/vps-cloudflared/gembridge.service)
- [`deploy/vps-cloudflared/gembridge-guard.service`](../deploy/vps-cloudflared/gembridge-guard.service)

按实际用户名修改后启用：

```bash
sudo cp deploy/vps-cloudflared/gembridge.service /etc/systemd/system/
sudo cp deploy/vps-cloudflared/gembridge-guard.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now gembridge.service gembridge-guard.service
```

## 3. 配置 Cloudflare Tunnel（零公网入站端口）

参考模板 [`deploy/vps-cloudflared/cloudflared-config.example.yml`](../deploy/vps-cloudflared/cloudflared-config.example.yml)，将你的域名（例如 `hub.example.com`）指向 **`http://127.0.0.1:8789`**（**严禁直接指向 `8788`**）。

> 不使用 Cloudflare 时，也可用 Caddy/Nginx 终止 TLS 后反代至 `http://127.0.0.1:8789`，并关闭 `8788`/`8789` 的公网防火墙端口。

## 4. 公网安全验真

```bash
clhub health --base-url https://hub.example.com
```

5 项检查应全部通过：
- `healthz_200`: `200`（网关轻量探针，2s 环回探测上游 `8788`；异常返 `503`）
- `oauth_discovery_200`: `200`
- `ui_blocked_404`: `404`
- `files_blocked_403`: `403`
- `collab_unauth_403`: `403`

## 5. 在本地电脑启动 0-Token 出站拉取器

将 `sync.env`（仅含 `CLHUB_BASE_URL=https://hub.example.com` 与 `CLHUB_SYNC_TOKEN`）放到本机 `~/.cloud-local-hub/sync.env`（严禁入仓），然后执行：

```bash
clhub puller -- --env-file ~/.cloud-local-hub/sync.env --init-baseline
clhub puller -- --env-file ~/.cloud-local-hub/sync.env --daemon --interval 30
```

本地电脑无需开放任何防火墙入站端口，也无需配置任何入站 Tailnet ACL。

> **Windows 保活重要提示**：不要只在终端或 AI Agent 会话里直接启动 `pythonw.exe ... --daemon`——那样进程仍挂在宿主进程树下，终端或 Orca 重启时会被静默回收且无崩溃日志。请直接使用仓库内置脚本注册脱离宿主进程树的计划任务（登录自启 + 每 5 分钟巡检保活 + 取消 72h 上限）：
> ```powershell
> .\deploy\windows\install-puller-task.ps1
> ```

## 6. 生产高可用加固清单（实测推荐）

如果你把本套服务长期部署在 1 GB 内存左右的小型 VPS 上，建议补齐以下 4 项加固：

1. **systemd 统一自愈与内存封顶**：`gembridge`（`MemoryMax=128M`）、`gembridge-guard`（`MemoryMax=64M`，大流量可调至 `128M`）与 `cloudflared` 全部设置 `Restart=always`、`RestartSec=3`（仓库内两份 `.service` 模板已预置）。
2. **小内存 VPS 启用 256M 持久化 zram（zstd）**：零磁盘磨损、零额外费用，防止突发内存尖峰触发 OOM Kill。
3. **SQLite 每日原子热备（严禁直接 `cp` 正在写入的 WAL 数据库）**：每日定时在 VPS 上使用 Python `sqlite3.backup()` 导出 `collab.db` 与 `oauth.db` 并执行 `PRAGMA quick_check`，打包附带 `.sha256` 校验拉回异地/NAS，保留最近 14 份快照。
4. **外网 5 分钟探活 + 本机连续失败告警**：
   - 外网监控（如 Uptime Kuma / 独立哨兵）每 5 分钟探测 `GET https://hub.example.com/healthz`（期望 `200`）；
   - 本机 `sync.env` 配置 `CLHUB_ALERT_BOT=bot:<你的运维Bot>` 与 `CLHUB_ALERT_THRESHOLD=3`，连续 3 次轮询超时自动告警且去重，恢复后自动清零重新布防。
