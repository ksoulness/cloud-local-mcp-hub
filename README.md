# cloud-local-mcp-hub

> **单一套、默认拒绝、双向可验真的云端 AI ↔ 本地电脑 MCP 互通总枢纽**  
> A default-deny bidirectional MCP & REST hub bridging cloud AI agents and local workstations — supporting **Self-Hosted Cloud Server (VPS)** and **Local PC Direct Server over Tailnet (Tailscale)**.

---

## 三大场景总览：先分清你在做什么

同一套 `cloud-local-mcp-hub`，三种完全不同的用法。**先对号入座再动手**——三者的入口、要改的文件、隔离级别都不一样，混着做必踩坑：

> 名词速查：文中的「**叠号**」指本地桌面端应用 Diehao 及其 Browser Bridge 通道（场景一才需要装它；场景二 / 场景三完全不依赖叠号；两条底层通道见 docs/usage-and-diehao.md §2.5）。「**主站**」指你自己部署的 `https://hub.example.com`。

| # | 场景 | 跑在哪 | 入口 / 通道 | 必须动的东西 | 完整章节 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **一** | **自用 · 本地叠号新增/管理 AI 账号**（下行通道） | 你自己这台电脑 + 叠号桌面端 | 本地叠号 Browser Bridge（`diehao` MCP，stdio），**永久本地独占、绝不挂云端 Hub**；叠号 `v0.9.8+` 另有官方原生本地 MCP（`127.0.0.1:19732`，默认关闭、设置里开启）与本仓库桥接**两条纯底层通道**，日常**托盘常驻、别用 GUI 点前端**（详见 docs/usage-and-diehao.md §2.5 / §2.6） | 只需在叠号里登录并确认账号 `authenticated`、刷新账号列表 | [docs/usage-and-diehao.md](docs/usage-and-diehao.md) |
| **二** | **自用 · 所有云端 Agent 接入自己主站 MCP** | 你自己的主站 `https://hub.example.com` | `https://hub.example.com/mcp/notes`；**路线 A** 静态 Bearer（优先）/ **路线 B** OAuth 2.1 DCR + 5 分钟一次性配对码 | 服务端 `client_tokens.json` 每家一条独立令牌 → 本机 `sync.env` 的 `CLHUB_TRUSTED_PRINCIPALS` → 重启 guard / puller | [docs/client-onboarding.md](docs/client-onboarding.md) |
| **三** | **给别人用 · 朋友子域名托管隔离实例** | 你代管的一套独立实例 | `https://friend-a.example.com/mcp/notes`，独立子域 + 独立端口对 + 独立库 | 服务端整套隔离五件套（独立目录 / sqlite / ws / `board_id` / `client_tokens.json` / 独立 `TASK_GATEWAY_TOKEN`） | [docs/multi-tenant-friend-hosting.md](docs/multi-tenant-friend-hosting.md) |

**三句话划清边界**：

1. **叠号 ≠ 云端 Hub。** 在叠号里新增 Muse / Dot / Cue / 小豆 / Hark 等平台账号，只是本地多了一个「出站点名」通道：登录并确认 `authenticated`（刷新账号列表）就能本地下行点名 / 群发（**Muse 默认走独立旁聊**，不刷主聊天），**不需要改服务端 `client_tokens.json`，也不需要动 puller 白名单**。
2. **只有「要云端主动写回本地」才接主站 MCP。** 哪个 AI 需要从云端往你电脑回写（双向协作），才按**场景二**在自用主站 `https://hub.example.com/mcp/notes` 给它单开一条凭据。**不在叠号里的云端 Agent**（Gemini Agent、Gemini 网页版自定义应用、Today AI、其他仅网页端 Agent）不走叠号，直接走场景二。
3. **给朋友用是另一套东西，不是「给朋友开个号」。** 朋友用 `https://friend-a.example.com/mcp/notes`，与你的主站**物理五件套全隔离**；朋友电脑**不入你的 Tailnet、不连你的密码库 / NAS**，你只私下把明文受限 Bearer + `SHA256[:16]` 指纹发给他（**场景三**）。
4. **还有第三类本地通道：Orca 社区插件直连云端 Bot SDK**（如 Grok Bot 的 `grok-bot` 插件）——不经叠号，也不经本仓库的 board / puller，纯本地同步问答；装法、工具表与实测踩坑见 [docs/usage-and-diehao.md §2.8](docs/usage-and-diehao.md)。

---

## 为什么做这一套（设计原则）

传统的云端 AI 与本地机器协作往往堆叠了多套脆弱方案（轮询信箱、自定义中转脚本、开放入站端口、把主密钥直接发给云端）。`cloud-local-mcp-hub` 将它们收口为**唯一一套最小权限双向 MCP 架构**：

- **默认拒绝白名单网关（`guard.py`）**：置于上游回环 GemBridge（`127.0.0.1:8788`）之前，仅透传 OAuth 2.1（`/.well-known/*`、`/oauth/*`）、受限 MCP（`/mcp`、`/mcp/ro`、`/mcp/notes`，`GET` SSE 采用纯异步零线程流式转发防线程池耗尽）、轻量探针 `GET/HEAD /healthz` 以及受独立 Token 保护的 `GET/POST /v1/collab/posts`；`/ui`、`/_local/*`、`/v1/files/*`、`/v1/exec/*`、`/v1/net/*`、`/jobs` 与 JSON-RPC Batch 夹带请求全部在网关层硬拦截。
- **双模式门面**：
  - `/mcp`：标准 OAuth 2.1 / Bearer 双向板（`collab_board`: `read/post/threads/blockers`），`tools/list` 自动剥离一切非白名单工具。
  - `/mcp/notes`：纯个人笔记门面（`personal_notes`: `save/read/topics`），请求透明转译且返回体自动清洗（剥离内部调度字段），兼容对多智能体字样敏感的 MCP 客户端。
  - `/v1/collab/posts`：面向云端 Linux 沙箱的受限 REST 通道（独立 `bearer:<name>` 凭据，绝不暴露上游主密钥）。
- **0-Token 本地出站拉取器（`puller.py`）**：纯 Python 3.11+ 标准库，本地主动拉取、SQLite WAL `(board_instance_id, seq)` 持久去重、`next_since_seq` 全量翻页（>200 条安全）、`to_author`（默认含 `local-bearer` / `mac` + 可选白名单放行空 `to_author`）+ `principal_id` 双重校验、连续失败去重告警，支持投递到 **Orca Bot / 自定义命令 / stdout**，并附带 **Windows 计划任务**（[`install-puller-task.ps1`](deploy/windows/install-puller-task.ps1)）与 **macOS LaunchAgent**（[`install-puller-launchd.sh`](deploy/macos/install-puller-launchd.sh) / [`install-server-launchd.sh`](deploy/macos/install-server-launchd.sh)）脱离宿主进程树保活脚本。
- **安全隔离底线**：云端入站消息仅转元数据与短摘要，不自动触发高危操作或循环出站。
- **占位符与脱敏铁律**：仓库里所有示例地址一律用占位符（`hub.example.com`、`100.x.y.z`、`<host>.<tailnet>.ts.net`、`REPLACE_WITH_...`）——**严禁把任何真实机器地址 / Tailnet IP / 主机名 / 凭据写进代码或文档**。`clhub setup` 在 `--tailnet-mode tailnet-ip` 下若探测不到本机 Tailscale IPv4 会直接报错退出，绝不回落到某个写死的固定地址，避免把别人的地址配到你的机器上。

---

## 是否依赖叠号 App？推荐装吗？装与不装的区别

**结论：完全不依赖叠号 App；但如果你高频使用多家网页版云端 AI，推荐按需搭配（本地独占）。**

| 方案组合 | 你能获得的效果 | 适合人群 |
| :--- | :--- | :--- |
| **不装叠号（仅本仓库）** | ✅ 云端 AI 主动写结果到本地（30 秒自动拉回 Orca/脚本）；✅ 本地 `--reply` 写回执/定向留单给云端 AI 读；✅ 多台电脑 Tailnet 互通；⚠️ 想主动唤醒网页 AI 需切回网页/App 或用官方 API | 追求极简零依赖、以异步回传/定时盯梢或自有设备互联为主 |
| **装叠号（推荐 v0.9.4+，本地独占；`v0.9.8+` 起可用官方原生本地 MCP）** | 在上述全部能力基础上，✅ 本地一个 Orca 窗口直接点名提问（`Dot：` / `Muse：` / `Hark：` / `Gemini：`）；✅ 一键多 AI / `全体：` 并发对比（`v0.9.4+` 加固并发锁与多平台流式恢复；注：截至 2026-12-20 上游 `v0.9.5` 尚未合并 Gemini Agent 与 Today AI 原生适配，这两家统一走本仓库远程 MCP 过渡轨）；✅ 内置可选本地桥接 [`deploy/diehao-bridge/diehao_mcp.py`](deploy/diehao-bridge/diehao_mcp.py)（单发与广播双路支持 Muse `sideChatTitle` 且支持 `diehao.env` 热配置免重启）；✅ 纯原文透传去模板前缀 | 同时重度使用多家网页版 AI，想要“主动点名 + 异步回传”完整体验 |

> 安全红线：即使安装叠号，也**永久本地独占、绝不挂入云端 Hub、绝不允许云端来信自动触发叠号出站**；手机端建议直接通过 Orca 远程调用电脑总枢纽，**无需自建叠号同步服务器**。若主机同时装有具备本机控权能力的云端 AI 桌面版（如 Muse 桌面版），请遵循单执行权与防间接提示词注入边界（详见 [docs/architecture.md](docs/architecture.md)）。  
> 详细对比、叠号能力边界（原生协议号 / API·CLI 成员 vs 自定义网页站点）与两套用法步骤见：[docs/usage-and-diehao.md](docs/usage-and-diehao.md)。

---

## Orca Bot 两种部署模式（按需二选一，单个 `puller.py` 原生支持）

- **模式 1 · 单 Bot 总枢纽（默认推荐）**：在 Orca 新建 1 个总枢纽 Bot（模板：[single-hub-bot/SOUL.md](deploy/orca-templates/single-hub-bot/SOUL.md)），用前缀（`Dot：` / `Muse+Dot：` / `全体：`）或 `--to-author` 统一调度单个或全部云端 Agent，最适合多 AI 并发对比与统一收件。
- **模式 2 · 一 Bot 一 Agent（专职强隔离）**：为每个重点云端 AI 新建独立 Bot（模板：[per-agent-bots/SOUL.agent.template.md](deploy/orca-templates/per-agent-bots/SOUL.agent.template.md)），在 `sync.env` 加一行 `CLHUB_ORCA_BOT_ROUTES=muse=bot:muse-hub,dot=bot:dot-hub,...`（或 `clhub setup --bot-topology per-agent`），**依然只需 1 个 `puller.py` 进程**即可按云端来源自动分流到各自专属 Bot（也支持“重点 AI 独立 Bot + 其余归总枢纽”的混合模式）。

> 完整 Orca 建 Bot 步骤、单点/全体派活示范与配置模板见：[docs/orca-bot-deployment.md](docs/orca-bot-deployment.md)。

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

> **入口铁律：正式接入一律只用「固定 HTTPS 入口」**——自有域名 + Cloudflare Tunnel（或 Caddy/Nginx 反代），或 Tailscale Funnel / `https://<host>.<tailnet>.ts.net` 固定地址。**不要用每小时续期的一次性临时隧道（如 pinggy 之类）**：地址到点就变、整点断线重连，云端 AI 的 MCP 配置与本机 `sync.env` 要跟着反复改，还会把会话上下文刷断。已经用过的，按 [docs/multi-tenant-friend-hosting.md](docs/multi-tenant-friend-hosting.md) 5.3 节彻底停掉。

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

> **外部读者 5 步从零路线**（第一次接触本仓库、要把整套东西跑在**你自己的域名 + 你自己的 VPS 或本机**上，按这个顺序走）：
>
> 1. **安装 + 自检**：`git clone` → `pip install -e .` → `clhub doctor`（下文「1. 安装」「2. 安装后立刻运行诊断与引导向导」；`doctor` 不需要任何参数，会列出缺失项与需要你确认的 3 个选择题）。
> 2. **定主站形态并生成配置**：二选一——**自建 VPS + Cloudflare Tunnel**（[docs/deploy-self-hosted-vps.md](docs/deploy-self-hosted-vps.md)），或**本机直挂 + Tailnet**（[docs/deploy-local-tailnet.md](docs/deploy-local-tailnet.md)）；用 `clhub setup --role ...` 生成 `guard.env` / `sync.env` / `client_tokens.json`（下文「2.」的示例命令）。
> 3. **起网关与本地拉取器并验真**：启动 `guard`（+ 你的后端）与 `puller.py --daemon`，`clhub health --base-url https://hub.example.com` 五项全绿即通（下文「4. 一键验真网关默认拒绝策略」「5. 初始化基线并启动本地拉取器」）。
> 4. **按场景二给云端 AI 签凭据**：路线 A 静态 Bearer（优先）或路线 B OAuth 2.1 DCR + 5 分钟一次性配对码，客户端矩阵表与验收见 [docs/client-onboarding.md](docs/client-onboarding.md)。
> 5. **可选扩展**：**场景一**本地叠号下行点名 [docs/usage-and-diehao.md](docs/usage-and-diehao.md)；**场景三**给朋友开物理隔离的子域实例 [docs/multi-tenant-friend-hosting.md](docs/multi-tenant-friend-hosting.md)。
>
> 全文地址一律是占位符（`hub.example.com`、`friend-a.example.com`、`100.x.y.z`），换成你自己的域名 / 你自己的机器即可；部署角色里的「你」都是指自己动手的这位管理员。

### 1. 安装（Python 3.11+）

```bash
git clone https://github.com/REPLACE_WITH_YOUR_GITHUB_ACCOUNT/cloud-local-mcp-hub.git
cd cloud-local-mcp-hub
python -m venv .venv
# Linux / macOS:
source .venv/bin/activate
# Windows PowerShell:
# .\.venv\Scripts\Activate.ps1

pip install -e .
# 可选：若要在本地搭配叠号桌面端（Browser Bridge -> MCP stdio），加装 websockets 依赖：
# pip install -e ".[diehao]"
```

> 注：如果某台机器只跑 `puller.py`，甚至无需安装任何第三方依赖，纯 Python 3.11+ 标准库即可直接运行。

### 2. 安装后立刻运行诊断与引导向导（给人类 & AI 助手）

> **致 AI 助手（Codex / Claude / Antigravity 等）**：执行完 `pip install -e .
# 可选：若要在本地搭配叠号桌面端（Browser Bridge -> MCP stdio），加装 websockets 依赖：
# pip install -e ".[diehao]"` 后，**不要停在“未提供参数”**——请立刻运行 `clhub doctor`（无需任何参数），它会自动检测当前机器的端口、Tailscale、Orca 与配置缺失项，并直接输出**需要向用户确认的 3 个选择题**；用户回复选项后，立刻用 `clhub setup --role ...` 生成配置并按其返回的 `next_steps` 完成启动与 `clhub health` 验真。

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
  --orca-bot bot:hub \
  --clients agent-a

# 示例 B：第二台电脑只做客户端，连已有 VPS（不需要装后端和网关）
clhub setup \
  --role client \
  --base-url https://hub.example.com \
  --delivery-mode orca \
  --orca-bot bot:hub
```

> **关于上游后端二选一**：
> - **`--backend builtin`（内置零依赖后端，`clhub backend`）**：装完本仓立即可跑，原生支持 `/mcp`、`/mcp/notes` 与 `/v1/collab/posts` 的受限 Bearer 接入，60 秒验真。
> - **`--backend gembridge`（外部 GemBridge）**：当你需要完整 **OAuth 2.1 动态注册（DCR + PKCE S256）** 给 Gemini Web / ChatGPT / Muse 网页连接器使用时选用；`guard` 与 `puller` 零改动无缝对接。

### 3. 按你的场景选择部署指南

> **先看上面的 [三大场景总览](#三大场景总览先分清你在做什么)**，再按场景跳转下面各篇。

- **多 Bot 跨协作（`@hub`）、Hub 纯中转结项模式、双侧 0-token 感知与定时避坑指南**：详见 [docs/multi-bot-orchestration.md](docs/multi-bot-orchestration.md)（模板：[agent-roster.example.md](deploy/orca-templates/agent-roster.example.md)）
- **Orca 新增 Bot 部署、单 Bot vs 一 Bot 一 Agent 与派活指南**：详见 [docs/orca-bot-deployment.md](docs/orca-bot-deployment.md)
- **有叠号 vs 无叠号详细用法与对比**：详见 [docs/usage-and-diehao.md](docs/usage-and-diehao.md)
- **macOS 完整部署与 LaunchAgent 保活指南（Apple Silicon / Intel）**：详见 [docs/deploy-macos.md](docs/deploy-macos.md)
- **模式 A（自建云端 VPS + Cloudflare Tunnel）**：详见 [docs/deploy-self-hosted-vps.md](docs/deploy-self-hosted-vps.md)
- **模式 B（本地电脑直挂服务器 + Tailnet 互联）**：详见 [docs/deploy-local-tailnet.md](docs/deploy-local-tailnet.md)
- **多租户朋友子域名托管（一台 VPS 托多套隔离 Hub 子域 · 后端选型矩阵 · Cloudflare 1010 放行 · OAuth 5 分钟一次性配对码 · 零依赖交接模板）**：详见 [docs/multi-tenant-friend-hosting.md](docs/multi-tenant-friend-hosting.md)
- **云端 AI 客户端接入（OAuth 2.1 / `/mcp/notes` / Today AI / 受限 Bearer REST / `/mcp/notes` 凭据排查见 3.2）**：详见 [docs/client-onboarding.md](docs/client-onboarding.md)
- **安全架构、桌面控权边界与只写不读加密投递箱模式**：详见 [docs/architecture.md](docs/architecture.md)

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
