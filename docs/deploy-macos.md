# macOS 完整部署与保活指南（Apple Silicon M 系列 / Intel 通用）

这份指南覆盖在 **MacBook / Mac mini / Mac Studio** 上部署 `cloud-local-mcp-hub` 的两种主流用法，并解决 macOS 下的 3 个真实常见坑（App Store 版 Tailscale CLI 不在 `PATH`、LaunchAgent 环境变量丢失 Homebrew/Orca 路径、终端退出连带杀死守护进程）。

---

## 1. 环境准备（Python 3.11+）

macOS 系统自带的 `/usr/bin/python3`（Xcode CLT）通常版本偏旧（3.9），建议用 Homebrew 或 `uv` 安装 Python 3.11+：

```bash
# 方式 A：Homebrew（Apple Silicon 在 /opt/homebrew/bin，Intel 在 /usr/local/bin）
brew install python@3.12

# 克隆并安装到独立虚拟环境
git clone https://github.com/REPLACE_WITH_YOUR_GITHUB_ACCOUNT/cloud-local-mcp-hub.git ~/cloud-local-mcp-hub
cd ~/cloud-local-mcp-hub
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e .

# 装完立刻诊断环境（会自动识别 /Applications/Tailscale.app 与 /Applications/Orca.app）
clhub doctor
```

> **Tailscale 路径说明**：无论你是从 Mac App Store、官网 `.dmg`（`/Applications/Tailscale.app/Contents/MacOS/Tailscale`）还是 Homebrew 安装 Tailscale，`clhub doctor` 与 `deploy/local-tailnet/start-local-tailnet.sh` 均已自动兼容检测，无需手动改 `PATH`。

---

## 2. 按场景选一种部署方式

### 场景 A：MacBook 作为第二台客户端，连已有 VPS 或家里主机（最轻量）

适合家里已有 VPS（模式 A）或常开主控电脑，MacBook 只需收发消息并投递到本机 Orca：

```bash
# 1) 生成 client 配置
clhub setup \
  --role client \
  --base-url https://hub.example.com \
  --delivery-mode orca \
  --orca-bot bot:hub

# 2) 编辑 ~/.cloud-local-hub/sync.env：
#    - 将 CLHUB_SYNC_TOKEN 替换为服务端的 GUARD_SYNC_TOKEN
#    - 确认 CLHUB_TRUSTED_PRINCIPALS 已填入受信云端 principal_id
#    （CLHUB_TO_AUTHORS 已默认包含 local,local-bearer,win,mac,hub）

# 3) 建立正基线游标
clhub puller -- --env-file ~/.cloud-local-hub/sync.env --init-baseline

# 4) 注册脱离终端/Orca 进程树的 macOS LaunchAgent（开机自启 + 崩溃自动拉起）
chmod +x ./deploy/macos/install-puller-launchd.sh
./deploy/macos/install-puller-launchd.sh
```

### 场景 B：Mac mini / 常开 Mac 直接当服务器（模式 B · 本地直挂 + Tailnet）

适合无 VPS、数据 100% 留在 Mac 本地硬盘，配合 `tailscale serve`（内网私密）或 `tailscale funnel`（公网 HTTPS）接入云端 AI 与其他设备：

```bash
# 1) 一键生成本地后端 + 网关 + 拉取器配置
clhub setup \
  --role local-tailnet \
  --tailnet-mode funnel \
  --backend builtin \
  --delivery-mode orca \
  --orca-bot bot:hub \
  --clients agent-a

# 2) 方式一：前台调试启动（先开终端 1 跑后端，再开终端 2 跑网关）
clhub backend --db ~/.cloud-local-hub/backend_board.db
# 终端 2：
chmod +x ./deploy/local-tailnet/start-local-tailnet.sh
./deploy/local-tailnet/start-local-tailnet.sh funnel

# 2) 方式二：直接注册为开机自启 LaunchAgent（backend + guard 全后台保活）
chmod +x ./deploy/macos/install-server-launchd.sh ./deploy/macos/install-puller-launchd.sh
./deploy/macos/install-server-launchd.sh --env-dir ~/.cloud-local-hub --tailnet-mode funnel

# 3) 安全验真（5 项全绿）
clhub health --base-url http://127.0.0.1:8789

# 4) 初始化基线并启用拉取器 LaunchAgent
clhub puller -- --env-file ~/.cloud-local-hub/sync.env --init-baseline
./deploy/macos/install-puller-launchd.sh
```

> 若使用外部完整 OAuth 2.1 GemBridge（`--backend gembridge`），安装服务端 LaunchAgent 时加上 `--no-backend`，只托管 `guard`。

---

## 3. macOS LaunchAgent 日常运维命令

LaunchAgent 配置文件位于 `~/Library/LaunchAgents/com.cloudlocalhub.*.plist`，已内置 `RunAtLoad=true`、`KeepAlive=true`、`ThrottleInterval=10` 以及完整的 Homebrew + `Orca.app` PATH：

```bash
# 查看拉取器运行状态
launchctl print "gui/$(id -u)/com.cloudlocalhub.puller" | head -n 30

# 实时查看日志
tail -f ~/.cloud-local-hub/puller.log
# （模式 B 服务端日志：~/.cloud-local-hub/guard.log 与 backend.log）

# 卸载拉取器 LaunchAgent
./deploy/macos/install-puller-launchd.sh --uninstall

# 卸载模式 B 服务端 LaunchAgent
./deploy/macos/install-server-launchd.sh --uninstall
```

---

## 4. 在 macOS 上搭配叠号 App（可选）

- 叠号官方提供 **macOS Universal `.dmg`（同时支持 M 系列与 Intel，推荐直接升级 `v0.9.8+`（官方原生本地 MCP，已实测覆盖升级到 `v0.9.13`）；注：截至 2026-12-20 上游 `v0.9.5` 尚未合并 Gemini Agent 与 Today AI 原生适配，这两家过渡期统一走本仓库远程 MCP）**；首次打开若遇 macOS 未公证提示，可在 Finder 右键选择「打开」，或对 `.app` 执行 `xattr -cr /Applications/<叠号>.app`。
- **本地桥接即插即用**：安装 `pip install -e ".[diehao]"` 后，仓库自带的 [`deploy/diehao-bridge/diehao_mcp.py`](../deploy/diehao-bridge/diehao_mcp.py) 会自动定位 macOS 叠号数据库 `~/Library/Application Support/com.ldjx.accountmanager/accounts.db`（只读模式，不打印密钥）。如需固定 Muse 路由到指定旁聊，复制 [`deploy/diehao-bridge/diehao.env.example`](../deploy/diehao-bridge/diehao.env.example) 到 `~/.cloud-local-hub/diehao.env` 填写 `DIEHAO_MUSE_SIDE_CHAT` 即可热生效（单发与广播双路仅对 Muse 生效，传 `main`/`主聊天` 临时切回主聊）。
- **多机防互踢提醒**：如果你已经在另一台常开的 Windows 电脑上登录了同一批主力云端账号并开着叠号，**不建议在 MacBook 上再同时挂同一批号**（容易触发会话互踢或平台风控）；直接在 MacBook 的 Orca 里调用主控电脑的总枢纽 Bot 即可。只有当你打算把主控迁到 Mac，或使用不同账号组时，再在 Mac 上装叠号。
- **防休眠提醒（仅模式 B 服务器）**：如果拿 MacBook/Mac mini 长期跑模式 B 服务端，建议关闭自动休眠或使用 `caffeinate -s` / 系统设置「接通电源时防止自动休眠」。
