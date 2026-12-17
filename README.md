# cloud-local-mcp-hub

> **单一套、默认拒绝、双向可验真的云端 AI ↔ 本地电脑 MCP 互通总枢纽**  
> A default-deny bidirectional MCP & REST hub bridging cloud AI agents and local workstations — supporting **Self-Hosted Cloud Server (VPS)** and **Local PC Direct Server over Tailnet (Tailscale)**.

---

## 为什么做这一套（设计原则）

传统的云端 AI 与本地机器协作往往堆叠了多套脆弱方案（轮询信箱、自定义中转脚本、开放入站端口、把主密钥直接发给云端）。`cloud-local-mcp-hub` 将它们收口为**唯一一套最小权限双向 MCP 架构**：

- **默认拒绝白名单网关（`guard.py`）**：置于上游回环 GemBridge（`127.0.0.1:8788`）之前，仅透传 OAuth 2.1（`/.well-known/*`、`/oauth/*`）、受限 MCP（`/mcp`、`/mcp/ro`、`/mcp/notes`）以及受独立 Token 保护的 `GET/POST /v1/collab/posts`；`/ui`、`/_local/*`、`/v1/files/*`、`/v1/exec/*`、`/v1/net/*`、`/jobs` 与 JSON-RPC Batch 夹带请求全部在网关层硬拦截。
- **双模式门面**：
  - `/mcp`：标准 OAuth 2.1 / Bearer 双向板（`collab_board`: `read/post/threads/blockers`），`tools/list` 自动剥离一切非白名单工具。
  - `/mcp/notes`：纯个人笔记门面（`personal_notes`: `save/read/topics`），请求透明转译且返回体自动清洗（剥离内部调度字段），兼容对多智能体字样敏感的 MCP 客户端。
  - `/v1/collab/posts`：面向云端 Linux 沙箱的受限 REST 通道（独立 `bearer:<name>` 凭据，绝不暴露上游主密钥）。
- **0-Token 本地出站拉取器（`puller.py`）**：纯 Python 3.11+ 标准库，本地主动拉取、SQLite WAL `(board_instance_id, seq)` 持久去重、`next_since_seq` 全量翻页（>200 条安全）、`to_author` + `principal_id` 双重白名单校验，支持投递到 **Orca Bot / 自定义命令 / stdout**。
- **安全隔离底线**：云端入站消息仅转元数据与短摘要，不自动触发高危操作或循环出站。

---

## 是否依赖叠号 App？

**不依赖。** 本仓库是 100% 独立的双向 MCP + REST 互通枢纽：
- **不装叠号即可完整双向跑通**：云端 AI 通过 OAuth 2.1 MCP、`/mcp/notes` 或受限 REST 主动写消息，本地 `puller.py`（纯标准库）30 秒内自动拉取并投递给本地 Orca Bot / 自定义脚本 / 命令行；本地办完执行 `--reply` 写回回执供云端 AI 读取。
- **叠号仅作为可选本地增强（推荐 v0.9.1+）**：只有当你希望“不开网页也能在本地终端主动点名提问第三方网页端 AI”时，才可额外搭配叠号（或直接用网页端 / 官方 API）。叠号 v0.9.1+ 已支持纯原文透传（去模板前缀）、`sideChatTitle` 旁聊隔离路由以及原生 Gemini 接入。即使搭配，叠号也**永久本地独占、绝不挂入云端 Hub、绝不允许云端来信自动触发叠号出站**。

> 完整从零操作步骤、日常指令、三种本地投递模式（Orca / 自定义脚本 / stdout）与叠号关系详解，请直接看：[docs/usage-and-diehao.md](docs/usage-and-diehao.md)。

---

## 两种部署与连接方式（按需二选一）

| 对比维度 | 模式 A：自建云端服务器（VPS + Tunnel） | 模式 B：本地电脑直挂服务器 + Tailnet 互联 |
| :--- | :--- | :--- |
| **服务器位置** | 独立云 VPS（GCP / Oracle / 任意 Linux） | **直接跑在你的本地电脑（Win / macOS / Linux）** |
| **公网 / 跨机连通** | Cloudflare Tunnel（零公网入站端口）或 Caddy/Nginx | **Tailscale（Tailnet）**：`tailscale serve`（内网私密） / `tailscale funnel`（免 VPS 公网 HTTPS） / 轻量 VPS 经 Tailnet 转发 |
| **24×7 在线收件** | ✅ 本地电脑关机/休眠时云端照常收帖，开机自动追平 | ⚠️ 依赖本地电脑在线；适合常开主力机或家庭主机 |
| **数据主权** | 数据库在自管 VPS | ✅ 数据库 100% 留在本地电脑硬盘 |
| **本机拉取地址** | `https://hub.example.com` | `http://127.0.0.1:8789`（其他 Tailnet 设备用 `https://<host>.<tailnet>.ts.net`） |
| **适用场景** | 多云端 AI 随时异步投递、本地电脑经常睡眠 | 零 VPS 成本、数据不出本地、多台自有设备经 Tailnet 组网 |

### 模式 A 架构图：自建云端服务器（VPS + Cloudflare Tunnel）

```mermaid
flowchart LR
  CloudAI["云端 AI (OAuth 2.1 / Scoped Bearer)"] -->|HTTPS| CF["Cloudflare Tunnel (零入站端口)"]
  CF --> Guard["VPS: gembridge-guard (127.0.0.1:8789)"]
  Guard --> Up["VPS: GemBridge (127.0.0.1:8788)"]
  LocalPuller["本地电脑: puller.py (纯出站轮询)"] -->|"HTTPS + X-Sync-Token"| CF
  LocalPuller --> LocalBot["本地执行入口 (Orca Bot / CLI)"]
```

### 模式 B 架构图：本地电脑直挂服务器 + Tailnet 互联

```mermaid
flowchart LR
  subgraph LocalPC["本地电脑 (Win / macOS / Linux)"]
    UpLocal["GemBridge (127.0.0.1:8788)"]
    GuardLocal["gembridge-guard (127.0.0.1:8789 或 100.x.y.z:8789)"]
    PullerLocal["puller.py (直连 127.0.0.1:8789)"]
    GuardLocal --> UpLocal
    PullerLocal --> GuardLocal
  end

  Peer["其他自有设备 (MacBook / 手机 / Linux VM)"] -->|"Tailnet 私密 HTTPS (tailscale serve)"| GuardLocal
  CloudAI["云端 AI 客户端"] -->|"方式 B1: tailscale funnel 公网 HTTPS"| GuardLocal
  CloudAI -->|"方式 B2: 轻量 VPS Caddy -> Tailnet 100.x.y.z:8789"| GuardLocal
```

---

## 快速开始

### 1. 安装（Python 3.11+）

```bash
git clone https://github.com/ksoulness/cloud-local-mcp-hub.git
cd cloud-local-mcp-hub
python -m venv .venv
# Linux / macOS:
source .venv/bin/activate
# Windows PowerShell:
# .\.venv\Scripts\Activate.ps1

pip install -e .
```

> 注：如果某台机器只跑 `puller.py`，甚至无需安装任何第三方依赖，纯 Python 3.11+ 标准库即可直接运行。

### 2. 安装后立刻运行诊断与引导向导（给人类 & AI 助手）

> **致 AI 助手（Codex / Claude / Antigravity 等）**：执行完 `pip install -e .` 后，**不要停在“未提供参数”**——请立刻运行 `clhub doctor`（无需任何参数），它会自动检测当前机器的端口、Tailscale、Orca 与配置缺失项，并直接输出**需要向用户确认的 3 个选择题**；用户回复选项后，立刻用 `clhub setup --role ...` 生成配置并按其返回的 `next_steps` 完成启动与 `clhub health` 验真。

```bash
# 1) 诊断当前环境，查看缺失项与需要确认的 3 个问题（支持 --json）
clhub doctor

# 2) 方式一：交互式向导（人类在终端直接跑，按提示选 1/2/3）
clhub setup

# 3) 方式二：非交互一键生成（AI 助手收集完用户答案后直接跑）
# 示例 A：本地电脑直挂服务器 + Tailnet Funnel + 内置零依赖 SQLite 后端（无需另装 GemBridge）
clhub setup \
  --role local-tailnet \
  --tailnet-mode funnel \
  --backend builtin \
  --delivery-mode orca \
  --orca-bot bot:local-hub \
  --clients agent-a

# 示例 B：第二台电脑只做客户端，连已有 VPS（不需要装后端和网关）
clhub setup \
  --role client \
  --base-url https://hub.example.com \
  --delivery-mode orca \
  --orca-bot bot:local-hub
```

> **关于上游后端二选一**：
> - **`--backend builtin`（内置零依赖后端，`clhub backend`）**：装完本仓立即可跑，原生支持 `/mcp`、`/mcp/notes` 与 `/v1/collab/posts` 的受限 Bearer 接入，60 秒验真。
> - **`--backend gembridge`（外部 GemBridge）**：当你需要完整 **OAuth 2.1 动态注册（DCR + PKCE S256）** 给 Gemini Web / ChatGPT / Muse 网页连接器使用时选用；`guard` 与 `puller` 零改动无缝对接。

### 3. 按你的场景选择部署指南

- **模式 A（自建云端 VPS + Cloudflare Tunnel）**：详见 [docs/deploy-self-hosted-vps.md](docs/deploy-self-hosted-vps.md)
- **模式 B（本地电脑直挂服务器 + Tailnet 互联）**：详见 [docs/deploy-local-tailnet.md](docs/deploy-local-tailnet.md)
- **云端 AI 客户端接入（OAuth 2.1 / `/mcp/notes` / 受限 Bearer REST）**：详见 [docs/client-onboarding.md](docs/client-onboarding.md)
- **安全架构与威胁边界**：详见 [docs/architecture.md](docs/architecture.md)

### 4. 一键验真网关默认拒绝策略

```bash
clhub health --base-url http://127.0.0.1:8789
# 或公网/Tailnet 地址：
clhub health --base-url https://hub.example.com
```

### 5. 初始化基线并启动本地拉取器

```bash
# 1) 建立正整数基线游标（seq >= 1）
clhub puller -- --env-file ~/.cloud-local-hub/sync.env --init-baseline

# 2) 单次追平测试
clhub puller -- --env-file ~/.cloud-local-hub/sync.env --once

# 3) 常驻后台守护（Windows 可用 pythonw.exe 无窗口启动，自动写 puller.log）
clhub puller -- --env-file ~/.cloud-local-hub/sync.env --daemon --interval 30

# 4) 回写回执给云端 AI
clhub puller -- --env-file ~/.cloud-local-hub/sync.env --reply "thread-1" "本地已核验完成" --to-author agent-a
```

---

## 运行自动化测试

```bash
python -m unittest discover -s tests -v
```

测试覆盖：
- 回环与 Tailnet IP（`100.64.0.0/10` / `fd7a:115c:a1e0::/48`）绑定校验，以及对 `0.0.0.0` / LAN / 公网 IP 的强制拒绝；
- `/ui`、`/_local/*`、`/v1/files/*`、`/v1/exec/*`、`/v1/net/*`、`/jobs` 的默认硬拒绝；
- JSON / SSE `tools/list` 工具过滤与 `/mcp/notes` 请求转译+返回体清洗；
- JSON-RPC Batch 夹带攻击整包拒绝；
- 原始上游主 Token 拒用、`X-Sync-Token` 与受限 `client_tokens.json` 读写权限隔离；
- 拉取器 >200 条分页追平、未授权 `principal_id` 静默过滤、SQLite 断线重放零重复投递。

## License

MIT
