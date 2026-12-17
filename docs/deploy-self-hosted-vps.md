# 模式 A：自建云端服务器部署指南（VPS + Cloudflare Tunnel）

适合需要 **24×7 在线收件、本地电脑零入站端口、本地休眠时云端照常排队** 的场景。

## 1. 在 VPS 上安装与配置

```bash
# 1) 克隆本仓库并创建虚拟环境
git clone https://github.com/ksoulness/cloud-local-mcp-hub.git ~/cloud-local-mcp-hub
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

4 项检查应全部通过：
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
