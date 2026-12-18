# 模式 B：本地电脑直挂服务器 + Tailnet 互联指南

适合 **不想单独维护云 VPS、希望数据 100% 留在本地电脑、且多台设备通过 Tailscale（Tailnet）加密直连** 的场景。

`cloud-local-mcp-hub` 在本模式下支持 **3 种 Tailnet 拓扑**，按你的客户端范围选择：

---

## 子模式 B1：Tailnet 私密内网互联（`tailscale serve`，零公网暴露）

**适用**：你的 MacBook、备用 Linux VM、手机或局域网外设备都在同一个 Tailnet 内。

1. 在本地电脑启动上游 GemBridge（`127.0.0.1:8788`）。
2. 一键启动网关并挂上 `tailscale serve`（自动签发有效 HTTPS 证书）：
   - **Windows PowerShell**：
     ```powershell
     .\deploy\local-tailnet\start-local-tailnet.ps1 -Mode serve -StartPuller
     ```
   - **macOS / Linux**：
     ```bash
     ./deploy/local-tailnet/start-local-tailnet.sh serve
     ```
3. 同一 Tailnet 内的其他机器通过 MagicDNS 地址直接访问：
   ```text
   https://<你的本地主机名>.<你的tailnet>.ts.net/mcp
   ```
4. 本机 `sync.env` 直接填 `CLHUB_BASE_URL=http://127.0.0.1:8789`；其他 Tailnet 机器（例如 MacBook）的 `sync.env` 填 `CLHUB_BASE_URL=https://<你的本地主机名>.<你的tailnet>.ts.net`。

---

## 子模式 B2：免 VPS 直连云端 AI（`tailscale funnel`，公网 HTTPS 直达本地网关）

**适用**：需要让 **Gemini Web / ChatGPT / Muse / Manus / 云端沙箱** 等公网云端 AI 连接你本地电脑，但**不想买或不想在 VPS 上存数据**。

1. 在 Tailscale 管理后台为当前主机开启 Funnel 权限（参考 [`deploy/local-tailnet/tailnet-acl.example.hujson`](../deploy/local-tailnet/tailnet-acl.example.hujson)）。
2. 启动网关并开启 `tailscale funnel`（`guard.py` 仍然严格绑定 `127.0.0.1:8789`，仅通过白名单网关对外暴露）：
   - **Windows PowerShell**：
     ```powershell
     .\deploy\local-tailnet\start-local-tailnet.ps1 -Mode funnel -StartPuller
     ```
   - **macOS / Linux**：
     ```bash
     ./deploy/local-tailnet/start-local-tailnet.sh funnel
     ```
3. 云端 AI 客户端直接填写 Tailscale 提供的公网 HTTPS 地址：
   - 标准 MCP：`https://<你的本地主机名>.<你的tailnet>.ts.net/mcp`
   - 纯个人笔记门面：`https://<你的本地主机名>.<你的tailnet>.ts.net/mcp/notes`
4. 立即验真：
   ```bash
   clhub health --base-url https://<你的本地主机名>.<你的tailnet>.ts.net
   ```

---

## 子模式 B3：自定义域名 + 轻量 VPS 边缘反代经 Tailnet 回源本地电脑

**适用**：你希望云端 AI 看到的是**自有自定义域名**（如 `https://hub.example.com`），但服务端与 SQLite 数据库全部跑在本地电脑上，VPS 只做无状态 HTTPS 边缘转发。

1. **在本地电脑**：使用 `tailnet-ip` 模式启动网关（`guard.py` 校验仅允许绑定在 Tailscale `100.64.0.0/10` 网段，绝不监听局域网或 `0.0.0.0`）：
   - **Windows PowerShell**：
     ```powershell
     .\deploy\local-tailnet\start-local-tailnet.ps1 -Mode tailnet-ip -StartPuller
     ```
   - **macOS / Linux**：
     ```bash
     ./deploy/local-tailnet/start-local-tailnet.sh tailnet-ip
     ```
2. **在 Tailscale ACL**：仅放行边缘 VPS（`tag:hub-edge-proxy`）访问本地电脑（`tag:hub-local-host`）的 `8789` 单端口（模板见 [`deploy/local-tailnet/tailnet-acl.example.hujson`](../deploy/local-tailnet/tailnet-acl.example.hujson)）。
3. **在边缘 VPS**：部署 Caddy 反向代理（模板见 [`deploy/local-tailnet/caddy-vps-edge.example.Caddyfile`](../deploy/local-tailnet/caddy-vps-edge.example.Caddyfile)），将 `hub.example.com` 经 Tailnet WireGuard 转发至本地电脑的 `http://100.x.y.z:8789`。

---

## 模式 B 运行建议

- 本地电脑睡眠或关机期间，云端 AI 无法写入本地服务；如果云端 AI 需要 24×7 异步留言，推荐切回 [模式 A（自建云端 VPS）](deploy-self-hosted-vps.md)。
- **macOS 用户专享**：`start-local-tailnet.sh` 已自动兼容 Mac App Store / Standalone 版 Tailscale（`/Applications/Tailscale.app/Contents/MacOS/Tailscale`）与 `.venv/bin/python3`；如需开机自启后台保活，请直接使用 [docs/deploy-macos.md](deploy-macos.md) 中的 `launchd` 安装脚本。
- 无论选择哪种模式，两套模式的**网关代码、MCP 端点、客户端配置格式、本地拉取器与安全策略完全一致**，随时可以通过只改 `CLHUB_BASE_URL` 无缝切换。
