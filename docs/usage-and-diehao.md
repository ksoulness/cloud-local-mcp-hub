# 详细使用说明与常见问题（含：是否依赖叠号 App？）

这份文档手把手说明 `cloud-local-mcp-hub` 的**完整日常用法**，并明确回答一个最常被问到的问题：**这套方案到底依不依赖叠号 App？**

> **三大场景先分清**（总览见 [README](../README.md)）：本文只讲 **场景一 · 自用 · 本地叠号新增/管理 AI 账号（下行通道）**；云端 Agent 接入自己主站 MCP = **场景二** → [docs/client-onboarding.md](client-onboarding.md)；给别人托管隔离子域名 = **场景三** → [docs/multi-tenant-friend-hosting.md](multi-tenant-friend-hosting.md)。

---

## 一、场景一：自用 · 本地叠号新增/管理 AI 账号（下行通道）

> 一句话：**叠号是「你本地主动点名云端 AI」的下行通道，永久本地独占；它和云端 Hub 的 `/mcp/notes` 上行入口是两条互不替代的路。**

### 1.1 职责边界：叠号（本地）vs 云端 MCP 入口

| 对比维度 | 叠号（本地 Browser Bridge，`diehao` MCP） | 云端 MCP 入口（`https://hub.example.com/mcp/notes`） |
| :--- | :--- | :--- |
| 方向 | **下行**：本地 → 云端 AI（点名 / 群发） | **上行与回写**：云端 AI → 本地（`puller.py` 30 秒拉回） |
| 跑在哪 | 只在这台电脑，stdio，**永久本地独占、绝不挂入云端 Hub** | 服务端（VPS + Tunnel，或本地电脑 + Tailnet） |
| 能做什么 | 单发 `Muse：` / 并发 `全体：`、`diehao_list_accounts` 查账号 | 云端 AI 主动 `personal_notes` 保存 / 读取、回执、定时任务写回 |
| 新增一个 AI 账号要改什么 | **只登录并确认 `authenticated`**；`client_tokens.json` 与 `CLHUB_TRUSTED_PRINCIPALS` **都不动** | `client_tokens.json` 独立签发令牌 + `CLHUB_TRUSTED_PRINCIPALS` 加 `bearer:<name>` 或 `oauth:fam_*` |
| 覆盖哪些 AI | 叠号已支持平台的原生协议账号 / API·CLI 外部成员（Muse / Dot / Cue / 小豆 / Hark …） | 任何支持 Streamable HTTP MCP 的客户端（含叠号里没有的 Gemini Agent / Today AI） |

### 1.2 在叠号里新增 / 管理一个 AI 账号（4 步，全在本地）

1. 在叠号桌面端登录该平台账号（Muse / Dot / Cue / 小豆 / Hark）；
2. 确认登录态：调 `diehao_list_accounts`，或 `python deploy/diehao-bridge/diehao_mcp.py --status`，看到该账号 `authenticated`（不是就回叠号桌面端补登）；叠号 `v0.9.8+` 的原生本地 MCP 也提供同名 `diehao_list_accounts` 工具，用法见 §2.5；
3. 刷新账号列表（再调一次 `diehao_list_accounts`）；
4. 直接本地下行点名或群发：`Muse：...` / `Dot：...` / `全体：...`。**发往 Muse 默认传 `sideChatTitle` 走独立旁聊**（`DIEHAO_MUSE_SIDE_CHAT` 热配置，配置方法见本文 2.3 节），别刷进主聊天。

做完这 4 步就完事——**不需要**改服务端 `client_tokens.json`（叠号请求根本不经过云端 Hub），**不需要**往 `CLHUB_TRUSTED_PRINCIPALS` 加任何东西（那条白名单只管云端回写），**不需要**重启 `guard` / `puller`。

### 1.3 什么时候才需要再按「场景二」接一次

只有这个 AI 还要**从云端主动写回你本地**（定时任务写回、长耗时任务回帖、云端沙箱结果落盘）时，才在**自用主站** `https://hub.example.com/mcp/notes` 给它单开一条凭据——按 [docs/client-onboarding.md](client-onboarding.md) 的场景二走（路线 A 静态 Bearer 或路线 B OAuth 2.1）。叠号账号照旧保留，两条通道分工共存、互不影响。

### 1.4 不在叠号里的云端 Agent：不绕叠号，直接走场景二

**Gemini Agent**、**Gemini 网页版自定义应用**、**Today AI** 及其他仅网页端的 Agent 截至 2026-12-20 上游尚未原生适配，**不走叠号**——直接按 [docs/client-onboarding.md](client-onboarding.md) 的场景二在自用主站挂 `/mcp/notes`，再用客户端自带定时读板 + 本地 `puller.py` 闭环。这类**会话级临时沙箱 Agent** 的 3 种唤醒提速方案（平台周期定时读板 / Gmail 邮件条件触发器 / 网页端直唤）见 [docs/client-onboarding.md](client-onboarding.md) 第 6 章。

---

## 二、是否依赖叠号 App？推荐安装吗？装与不装分别有什么效果？

### 2.1 先给明确结论
- **是否依赖？完全不依赖！** 本仓库是 100% 独立的双向 MCP + REST 枢纽，不装叠号也能完整跑通「云端 AI 主动写消息 → 本地 30 秒自动拉回 → 本地 `--reply` 写回执给云端读」。
- **是否推荐安装？看你的使用习惯**：
  - **不需要装叠号**：如果你只需要云端 AI 定时/异步把结果推回本地，或者习惯直接在浏览器/手机 App 里找各家 AI 说话，或者只用官方 API / 多台自有设备 Tailnet 互通——**只装本仓库最轻量、最省心**。
  - **强烈推荐搭配叠号（推荐 `v0.9.8+`——官方原生本地 MCP，已实测 `v0.9.13`；最低 `v0.9.1+`，本地独占）**：如果你日常同时使用多个**网页版云端 AI**（ChatGPT / Gemini Web / Muse / Manus / 豆包 / Hark 等），希望在本地 **Orca 同一个聊天窗里随时主动点名提问、一键多 AI 并发对比**，不用来回切浏览器标签页——**叠号 + 双向 MCP 刚好互补，体验提升巨大**。建议直接覆盖升级到 **`v0.9.8+`** 或最新（`v0.9.4+` 起的并发锁与流式恢复加固已并入，已实测 `v0.9.13` 覆盖升级向下兼容）。
  - **暂未原生适配平台的平滑过渡**：截至 2026-12-20，叠号上游 `v0.9.5` 尚未合并 **Gemini Agent** 与 **Today AI** 的原生协议适配；这两家在原生适配前统一走 `cloud-local-mcp-hub` 远程 MCP 过渡轨（`/mcp` 或 `/mcp/notes` + 平台定时/事件触发读板，详见 [docs/client-onboarding.md](client-onboarding.md)），待上游合并原生支持后即可无缝切回本地秒发。

### 2.2 装叠号 vs 不装叠号：效果逐项对比

| 实际使用效果 | 不装叠号（仅本仓库） | 装叠号 v0.9.8+（本仓库 + 叠号本地独占；官方原生本地 MCP，已实测覆盖升级到 `v0.9.13`） |
| :--- | :--- | :--- |
| **云端 AI 主动推结果到本地电脑** | ✅ 100% 自动（MCP / `/mcp/notes` / REST → `puller.py`） | ✅ 100% 自动（走本仓库，不经叠号） |
| **本地写回执/留单给云端 AI 读取** | ✅ 100% 支持（`clhub puller -- --reply ... --to-author <agent>`） | ✅ 100% 支持 |
| **本地主动拍醒休眠中的网页 AI 立刻回答** | ❌ 需手动切浏览器/手机 App 提问，或等云端定时任务触发 | ✅ 在 Orca 聊天窗直接发 `Dot：...` / `Muse：...` 秒级同步拿到原文回复 |
| **一键让多个/全部云端 AI 并发对比同一问题** | ❌ 需分别到各网页端复制粘贴，或发异步单等各自拉取 | ✅ 一句 `Muse+Dot：...` 或 `全体：...` 并发返回、分段原样展示 |
| **策略拒写外部板的网页 AI（如部分单主线平台）** | ⚠️ 无法异步回推，只能网页手动复制 | ✅ 可走叠号本地点名同步拿结果，依然能纳入统一工作台 |
| **Muse 旁聊隔离（不污染主会话）** | 通过网页端手工切旁聊 | ✅ v0.9.1+ + 内置 [`diehao_mcp.py`](../deploy/diehao-bridge/diehao_mcp.py) 单发与广播双路透传 `sideChatTitle`（仅发给 Muse），并支持 `diehao.env` 热配置免重启 |
| **多台自有设备（Win / Mac / Linux）Tailnet 互通** | ✅ 原生支持 | ✅ 原生支持 |
| **安装与维护复杂度** | 极低（纯 Python） | 需在本机装叠号桌面端并保持各网页账号登录态 |
| **安全隔离红线** | 默认拒绝网关 + `principal_id` 白名单 | 同左，且**严禁把叠号挂进云端 Hub，严禁云端来信自动触发叠号出站** |

### 2.3 两种方式分别怎么用？
- **不装叠号怎么用**：
  1. 本机运行 `clhub doctor` → `clhub setup` → 启动网关与 `puller.py --daemon`；
  2. 云端 AI 接入你的 `/mcp`、`/mcp/notes` 或 `/v1/collab/posts`；
  3. 需要给某个云端 AI 留单时，用 `clhub puller -- --reply <thread> "<任务>" --to-author <agent>` 写入，或直接在网页端发问让它把结论写回你的服务，本地 Orca Bot 30 秒内自动收到。
- **装了叠号（推荐 v0.9.8+——官方原生本地 MCP，已实测 v0.9.13；最低 v0.9.1+）怎么用**：
  1. 安装可选依赖 `pip install -e ".[diehao]"`，在叠号桌面端开启「设置 → 扩展与通道 → 浏览器伴侣扩展（Browser Bridge）」并给 Orca Bot 挂上本仓库自带的本地 stdio 桥接 [`deploy/diehao-bridge/diehao_mcp.py`](../deploy/diehao-bridge/diehao_mcp.py)（自动只读读取本机叠号 SQLite 配对密钥，支持 Windows / macOS / Linux，零硬编码个人配置）；叠号 `v0.9.8+` 也可改用官方原生本地 MCP（§2.5），两条通道都行；日常保持托盘常驻、别用 GUI 去点（§2.6）；
  2. **DIY 热配置 Muse 默认旁聊绑定（可选，免重启 MCP 即时生效）**：复制 [`deploy/diehao-bridge/diehao.env.example`](../deploy/diehao-bridge/diehao.env.example) 为 `~/.cloud-local-hub/diehao.env`（或脚本同目录 `diehao.env`），设置 `DIEHAO_MUSE_SIDE_CHAT=你的旁聊标题`。四级解析优先级：
     1. 单次显式传参 `sideChatTitle` / `--side-chat-title`（传 `main` / `__main__` / `主聊天` 强制走主聊）；
     2. 环境变量 `DIEHAO_MUSE_SIDE_CHAT`；
     3. 每次调用动态热读取配置文件（`DIEHAO_CONFIG_PATH` → `~/.cloud-local-hub/diehao.env` → `<script_dir>/diehao.env`）；
     4. 均未配置时默认走主聊（完全通用，零硬编码）。
     - 单发（`diehao_chat`）与广播（`diehao_broadcast`）均严格**仅对 `providerId == "muse"` 附带 `sideChatTitle`**，绝不透传给 Dot / Cue / Hark / 小豆等其他平台；可通过 `diehao_list_accounts` 或 `python deploy/diehao-bridge/diehao_mcp.py --status` 的 `museDefaultSideChat` 字段即时核验当前生效绑定。
  3. 需要**主动找单个 AI** 时直接发 `Dot：...` / `Muse：...` / `Hark：...` / `Gemini：...`；
  4. 需要**多家或全体并发**时直接发 `Muse+Dot：...` 或 `全体：...`；
  5. 云端 AI 跑完长耗时任务或定时盯梢后，依然走本仓库的双向 MCP 主动写回，本地 `puller.py` 自动拉回——**叠号管「主动出站拍醒」，双向 MCP 管「异步主动回传」**。

### 2.4 叠号能力边界与常见问题（实测核实）
- **哪些账号能走叠号 Browser Bridge？**
  - ✅ **原生协议账号**（如 Muse / Hark / Cue / Dot / 小豆）与 **「API / CLI 外部成员」**（OpenAI 兼容 API 或本机 CLI）都会通过 Browser Bridge 暴露，可被本地 Orca Bot 直接调用；
  - ⏳ **暂未原生适配的云端 Agent**（截至 2026-12-20 上游 `v0.9.5` 尚未合并 **Gemini Agent** 与 **Today AI**）：过渡期直接走本仓库远程 `/mcp` 或 `/mcp/notes` 双向互通，待上游原生适配上线后可无缝切回本地秒发（这类非叠号的会话级临时沙箱 Agent 如何按分钟级 / 秒级被唤醒：见 [docs/client-onboarding.md](client-onboarding.md) 第 6 章的 3 种唤醒提速方案）；
  - ❌ **「自定义 AI 站点 / 网页隔离会话」**（例如手动添加的 DeepSeek / Grok / Claude 网页隔离窗口）**不走 Browser Bridge**，只能在叠号桌面端手动交互。其中支持远程 MCP 的网页端（如 Claude 网页版）可直接挂本仓库 `/mcp` 实现云端主动上行；若需要从 Orca 下行点名调用，可改配对应的 OpenAI 兼容 API 成员。
- **手机远程使用时，需要自建叠号同步服务器吗？**
  - **不需要**（也不建议）。如果你已经通过手机端 **Orca**（或飞书等移动入口）连接家里常开的电脑，手机直接跟电脑上的总枢纽 Bot 说话，就能远程调动整套「双向 MCP + 本地叠号桌面端 + 本地执行」。
  - 额外自建叠号同步服务器并在手机装叠号，不仅多一套公网服务维护成本，还违背「叠号永久本地独占、网页登录态不上云」的最小暴露原则，且多端同时登录同一网页账号更容易触发会话互踢或风控。
- **如果某个云端 AI 安装了电脑桌面版（如 Muse 桌面版）并具备控机权限？**
  - 它依然可以共用本仓库的 `/mcp` 统一收发账本，但必须遵守**单执行权与防间接注入**边界（不与本地 Orca 并发抢桌面/浏览器、不因云端来信自动执行控机动作、高危红线由人类本人确认），详见 [docs/architecture.md](architecture.md#3-当云端-ai-安装了桌面版并具备本机控制权时的安全边界)。

### 2.5 叠号底层直连的两条通道（选型对照表）

叠号除本仓库自带的 Browser Bridge **stdio MCP 桥接**（[`deploy/diehao-bridge/diehao_mcp.py`](../deploy/diehao-bridge/diehao_mcp.py)）外，`v0.9.8+` 起官方还自带**原生本地 MCP 服务**（默认关闭，在叠号桌面端「设置」里手动开启后监听 `127.0.0.1:19732`，Bearer 鉴权、不暴露 Cookie），外部 Agent 可直接挂载调用原生工具。两条通道**并列、按需二选一**：

| 对比维度 | 方式 A · 叠号官方原生本地 MCP（`v0.9.8+`，已实测 `v0.9.13`） | 方式 B · Browser Bridge（`127.0.0.1:17865`）+ 本地 stdio MCP 桥接（如 `deploy/diehao-bridge/diehao_mcp.py`） |
| :--- | :--- | :--- |
| 一句话 | **最省心、零中转脚本** | 适合需要**定制控制**的场景 |
| 怎么开 | 叠号桌面端「设置」里**手动开启**（默认关闭），开启后监听 `127.0.0.1:19732` | 叠号「设置 → 扩展与通道 → 浏览器伴侣扩展」应用并启用（默认 `127.0.0.1:17865`），再挂本仓库的 stdio 桥接 |
| 鉴权 | Bearer 鉴权，**不暴露 Cookie** | 本地 stdio 读取本机叠号配对密钥（不写死个人配置） |
| 能调什么 | 原生工具：`diehao_list_accounts` / `diehao_ask_account` / `diehao_start_task` / `diehao_get_task` / `diehao_list_groups` / `diehao_send_group` / `diehao_list_notes` / `diehao_upsert_note` 等 | 本仓库自带 `diehao_chat` / `diehao_broadcast` / `diehao_list_accounts`，支持 Muse 默认旁聊热配置（`sideChatTitle` / `diehao.env`）与防空列表隐式群发 |
| 额外依赖 | 无（`pip install -e .` 即可） | `pip install -e ".[diehao]"`（websockets） |
| 兼容性 | 官方原生通道 | 已实测叠号覆盖升级到 `v0.9.13` 后**完全向下兼容** |

两条通道都是**纯底层协议**，与云端 Hub 的 `/mcp/notes` 上行入口**互不替代**（分工见本文 §1.1 职责边界表）：叠号只管「本地主动出站拍醒」，云端回写仍走 `/mcp/notes` + `puller.py`。

> **升级提醒**：覆盖升级叠号桌面端前，建议先退出托盘进程并备份本地 `accounts.db`（**不要打印库内任何明文凭据**）；覆盖安装可保留登录态，升级后重启托盘即可。

### 2.6 托盘常驻 + 严禁用 GUI 去点叠号前端窗口

- 叠号目前**没有独立无头 daemon 可执行文件**：底层服务内置于桌面端进程，日常只需**关掉主窗口让它缩进系统托盘**后台静默常驻即可（**托盘常驻 = 服务在跑**，不用保持窗口打开）。
- **严禁用 Computer Use / 桌面截屏点击类技能去操作叠号前端窗口**：慢、费 token、抢焦点、容易误点；只有**首次扫码 / 新增登录账号**时才需要打开窗口。日常提问、查状态、群发一律走底层协议通道（方式 A / 方式 B，见 §2.5）。
- 覆盖升级叠号前先退出托盘进程并备份 `accounts.db`（同上，**不打印明文**）；升级后重启托盘即可。

### 2.7 排查：diehao_chat 超时 / 看似没回（MCP ~60s 上限与挂着任务）

- **现象**：MCP 宿主（如 Orca）单次工具调用约 **60 秒**就超时（报 `REQUEST_TIMEOUT`）。若叠号会话挂着未结束的云浏览器任务（窗口顶部横幅 `Browser — Waiting for … [停止任务]`），`task_done` 会迟迟不来——`task_stream` 其实秒到，**对方已回复**，别误判成对方不应答，更别连环重发。
- **桥接内置兜底**：收到流式文本后空闲 `DIEHAO_STREAM_IDLE_SEC`（默认 **12 秒**）仍无 `task_done`，就按已收到的文本返回并标 `finalizedBy: "stream_idle"`；MCP 路径的等待上限默认 **55 秒**（`DIEHAO_MCP_WAIT_CAP_SEC` 可调，CLI `--timeout` 不钳、仍可到 600）。
- **若完全无文本**：查叠号窗口有没有挂起任务，点它的「停止任务」后即可恢复；排障时也可 `python deploy/diehao-bridge/diehao_mcp.py --status` 看账号在线。

### 2.8 第三类本地出站通道：Orca 社区插件直连云端 Bot SDK（以 Grok Bot 为例）

除了「叠号 Browser Bridge（本地协议号）」与「本仓库远程 MCP（云端写回）」这两类，还有**第三类**：**Orca 社区插件把某个云端 Bot 产品的私有协议封装成 MCP 工具**（实测：`WoYun520/orca-mira-plugins` 的 `grok-bot` 插件 → 内嵌 MIT 的 `grok-bot-sdk` 直连云端 Grok Bot）。它**不经叠号、也不经本仓库 board / puller**——纯本地出站、同步问答。

**装法（Orca ≥ 1.4.291、Node ≥ 20）**

```bash
orca plugin catalog add WoYun520/orca-mira-plugins            # 第三方目录，需 --approve <指纹>
orca plugin install woyun520.grok-bot-direct --approve <指纹> # 安装前先列权限清单
```

装好后在 Orca 右侧「Grok Bot (Unofficial)」面板点「浏览器授权连接 SDK」走一次 OAuth（凭证存 Orca 的加密密钥库，不落明文）。

**它给 Bot 的 6 个工具**：`list_grok_bots` / `ask_grok_bot`（同步问、等回复）/ `draft_grok_bot` / `get_grok_bot_history` / `list_grok_bot_files` / `list_grok_bot_skills`。

**和另两类通道的差别**

| 维度 | 叠号（本地协议号） | 本仓库 MCP（场景二） | 社区插件直连 SDK |
| :--- | :--- | :--- | :--- |
| 谁发起 | 本机 | 双方（对方可写板） | 本机 |
| 时延 | 秒级 | 异步，看对方定时 | 秒 – 2 分钟 |
| 云沙箱 | 无 | 有（对方自带） | 有（可看云端 bot 的沙盒文件 / 技能） |
| 历史 / 留痕 | 本地会话 | board 帖 | 对方云端历史（**按 session 分**） |

**实测踩坑（都踩过）**

1. **新建云端 Bot 的 harness 不能乱选**：不传则默认 `box`，发消息会被拒（`SEND_REFUSED`）；要与同类 bot 一致（实测 `temporal` 可用）。
2. **面板「登录」点了一半（`LOGIN_TIMED_OUT`）之后**，SDK 发送会连续 `SEND_UNCONFIRMED`；插件随即静默回退到另一个需要另装桌面端（GBA）的通道 → 面板只显示「发送失败」。等一会儿或重登即可恢复；真实错误（httpStatus）被插件吞了。
3. **云端会话按端分开**：手机 App 的对话与 SDK 的会话不互通——手机上聊的，SDK 这边看不到。
4. **插件 MCP 工具对 Bot 是否可见**取决于该 Bot 的 `host MCP servers` 开关；没开时可以让 Bot 直接 `import` 插件 `src/mcp-server.mjs` 的 `createMcpHandler()` 在本地调（同机，走同一桥句柄 `~/.config/orca-grok-bot-sdk/sdk-bridge.json`），详见下方「宿主未开启插件 MCP 挂载时怎么直连」。
5. 这类通道**只解决「实时问答」**：它自己不会定时读板。**外部 Bot 如无云端定时读板能力，只能本机主动调、不接入协作板**——要让它像场景二那样主动回写，仍需按场景二给它开 MCP 凭据。

**宿主未开启插件 MCP 挂载（`hostMcpServers=false`）时怎么直连**

当宿主（如某个 Orca Bot）没开 `host MCP servers` 挂载开关、`tools/list` 里看不到这 6 个工具时，可以用 Node 直接 `import` 该插件的入口模块，拿它的 `createMcpHandler()` 在本地调用（同机进程、走同一桥句柄；通用示例，不写死本机路径 / UUID）：

```js
// 以插件目录 <plugin-dir>/src/mcp-server.mjs 为例；路径按你本机插件安装位置替换
import { createMcpHandler } from '<plugin-dir>/src/mcp-server.mjs';

const handler = createMcpHandler();                 // 导出名 / 调用签名以插件源码为准
const res = await handler.invoke('list_grok_bots', {});
console.log(res);
```

> 桥句柄默认 `~/.config/orca-grok-bot-sdk/sdk-bridge.json`（与插件面板共用同一份，凭据由宿主加密密钥库托管，不落明文）。

> **关于 Orca 新增 Bot 部署、单 Bot 总枢纽 vs 一 Bot 一 Agent 选型与调度指令全集**，请直接阅读专篇指南：[docs/orca-bot-deployment.md](orca-bot-deployment.md)。

### 2.9 叠号本地账号库的只读额度查询（不锁库、不泄露凭据）

想知道叠号里各账号当前的额度（`quotaText` / `quotaDetail`），可以**只读**读取叠号桌面端的本地账号库（SQLite）：把 `accounts.db` 连同 `-wal` / `-shm` 一起复制到临时目录再打开读取，读完即删临时目录——**绝不直接打开运行中叠号正在用的库**，避免抢锁 / 写坏。仓库附带现成脚本 [`deploy/diehao-bridge/diehao_quota.py`](../deploy/diehao-bridge/diehao_quota.py)，只读输出每个账号的 `quotaText` 与 `quotaDetail`（`plan` / `extra` 用量），不打印任何明文凭据。

- 库路径默认按叠号桌面端的用户数据目录推断（Windows 为 `%APPDATA%/com.ldjx.accountmanager/accounts.db`），可用 `--db` 或环境变量 `DIEHAO_ACCOUNTS_DB` 覆盖；
- **不暴露 custom 账号**：自定义站点账号本就无额度字段，脚本按空额度自然跳过，不做臆测；
- **无百分比 / 无额度字段的账号需主动问询对应的 AI 本人**，不要用缓存值硬凑；
- 数据读的是本机缓存快照，刷新以叠号窗口为准。

---

## 三、从零到跑通：完整操作步骤

### 第 0 步：装完立刻跑 `clhub doctor`（防卡在“不知道下一步做什么”）

无论你是自己安装，还是让另一台电脑上的 AI 助手（Codex / Claude / Antigravity）代装，跑完 `pip install -e .` 后**第一步永远执行**：

```bash
clhub doctor
```

`clhub doctor` 会自动扫描配置目录、`127.0.0.1:8788/8789` 端口、Tailscale 登录态与 MagicDNS、Orca CLI 路径和拉取游标，并明确列出：
- 缺哪几步；
- 需要确认的 3 个选择题（部署角色、内置 `builtin` 后端 vs 外部 `gembridge`、本地投递方式）；
- 对应的 `clhub setup` 一键配置命令（终端里直接跑 `clhub setup` 即可进入交互式问答，AI 助手则直接传 `--role / --backend / --delivery-mode` 非交互生成）。

### 第 1 步：选好你的服务器挂载方式（二选一）

1. **模式 A（自建云端 VPS + Cloudflare Tunnel）**
   - 适合需要 **24×7 在线收件**（本地电脑关机/休眠时云端 AI 照常发帖，开机自动追平）。
   - 照着 [docs/deploy-self-hosted-vps.md](deploy-self-hosted-vps.md) 在 VPS 跑起 `gembridge`（`127.0.0.1:8788`）+ `clhub guard`（`127.0.0.1:8789`）+ Cloudflare Tunnel 指向 `127.0.0.1:8789`。
2. **模式 B（本地电脑直挂服务器 + Tailnet 互联）**
   - 适合 **零 VPS、数据 100% 留本地**，用 Tailscale 组网或公网接入。
   - 照着 [docs/deploy-local-tailnet.md](deploy-local-tailnet.md) 运行一键脚本：
     - 仅自己 Tailnet 内多台电脑互通：`-Mode serve`（Windows）或 `./start-local-tailnet.sh serve`（macOS/Linux）；
     - 免 VPS 直接给云端 AI 连公网 HTTPS：`-Mode funnel` 或 `./start-local-tailnet.sh funnel`；
     - 自有域名 + 极轻量 VPS 经 Tailnet 转发到本地：`-Mode tailnet-ip` 或 `./start-local-tailnet.sh tailnet-ip`。

### 第 2 步：一键生成隔离凭据（零明文打印）

```bash
clhub init-tokens \
  --out-dir ~/.cloud-local-hub \
  --base-url https://hub.example.com \
  --clients sandbox-agent
```

> 如果是模式 B 且拉取器就跑在本地同一台电脑上，`--base-url` 直接填 `http://127.0.0.1:8789` 即可，连公网都不用绕。

生成后的 3 个文件均只留在本地配置目录（已在 `.gitignore` 中排除，严禁提交到仓库）：
- `guard.env`：网关环境变量（手动补上上游 `GUARD_BACKEND_TOKEN` 或 `GUARD_GATEWAY_ENV_FILE`）。
- `sync.env`：本地拉取器配置（包含 `CLHUB_BASE_URL`、`CLHUB_SYNC_TOKEN`、`CLHUB_TRUSTED_PRINCIPALS`）。
- `client_tokens.json`：给无 OAuth 入口的云端客户端（如云沙箱或自定义 Header MCP）用的独立受限 Bearer 表。

### 第 3 步：网关安全自检

```bash
clhub health --base-url https://hub.example.com
# 或模式 B 本机直检：
clhub health --base-url http://127.0.0.1:8789
```

确认输出 `"ok": true`（5 项全绿：`/healthz` 为 `200`，OAuth 发现 `200`，`/ui` 为 `404`，`/v1/files/read` 为 `403`，未鉴权 `/v1/collab/posts` 为 `403`）。

### 第 4 步：接入你的云端 AI

按各平台能力任选对应端点（详见 [docs/client-onboarding.md](client-onboarding.md)）：
- 支持 OAuth 2.1 的自定义 MCP（如 Gemini Web / ChatGPT / Muse）：填 `https://<你的地址>/mcp` 完成 OAuth 授权。
- 偏爱“个人笔记”极简工具定义或使用自定义 Header 的 MCP（如 Manus）：填 `https://<你的地址>/mcp/notes`。
- 带 Linux 沙箱但无自定义 MCP 入口的云端 AI：把 `COLLAB_BASE_URL` / `COLLAB_TOKEN` / `COLLAB_TO_AUTHOR` 以文件形式存为沙箱里的 `secure/collab.env`（`chmod 600`），用 [`examples/agent_post_example.py`](../examples/agent_post_example.py) 发帖。

### 第 5 步：把已授权的 `principal_id` 加入本地白名单并启动拉取器

1. 让刚连上的云端 AI 发一条测试消息，查看该帖对应的服务端签名身份 `principal_id`（例如 `oauth:fam_xxxx` 或 `bearer:sandbox-agent`）。
2. 将它加入 `~/.cloud-local-hub/sync.env` 的 `CLHUB_TRUSTED_PRINCIPALS`（逗号分隔）：
   ```dotenv
   CLHUB_TRUSTED_PRINCIPALS=oauth:fam_xxxx,bearer:sandbox-agent
   ```
3. 初始化正基线并启动拉取器：
   ```bash
   # 首次必须建立正整数基线游标（seq >= 1），避免扫到旧历史
   clhub puller -- --env-file ~/.cloud-local-hub/sync.env --init-baseline

   # 单次手动追平测试
   clhub puller -- --env-file ~/.cloud-local-hub/sync.env --once

   # 常驻后台运行（每 30 秒 0-token 轮询一次）
   clhub puller -- --env-file ~/.cloud-local-hub/sync.env --daemon --interval 30
   ```

> **Windows 脱离宿主进程树的无窗口常驻方案（强烈推荐）**：不要只在终端或 AI Agent 会话里直接跑 `pythonw.exe ... --daemon`（宿主重启时会把子进程连带静默回收且无报错日志）。请直接运行仓库自带的 Windows 计划任务安装脚本：
> ```powershell
> .\deploy\windows\install-puller-task.ps1
> ```
> 该脚本会注册登录自启 + 每 5 分钟巡检保活的计划任务（`pythonw.exe` 零黑窗、`MultipleInstances=IgnoreNew`、`ExecutionTimeLimit=PT0S` 取消 72h 限制），并自动将日志落盘至 `~/.cloud-local-hub/puller.log`。若此前配过 `HKCU\Run` 启动项，可附带 `-CleanLegacyRunKey <项名>` 一并清理防双开。

> **macOS 脱离终端/Orca 的常驻保活方案（LaunchAgent）**：直接运行仓库自带的 macOS 安装脚本，开机自启 + 崩溃自动拉起 + 自动注入 Homebrew/`Orca.app` PATH：
> ```bash
> chmod +x ./deploy/macos/install-puller-launchd.sh
> ./deploy/macos/install-puller-launchd.sh
> ```
> 完整 macOS 部署（含 Mac mini 模式 B 服务端 LaunchAgent 与 App Store 版 Tailscale 兼容说明）见 [docs/deploy-macos.md](deploy-macos.md)。

---

## 四、本地投递模式切换（不止支持 Orca）

`puller.py` 通过 `sync.env` 里的 `CLHUB_DELIVERY_MODE` 支持三种本地消费方式：

1. **`CLHUB_DELIVERY_MODE=orca`（默认）**：自动调用 `orca orchestration send --to <CLHUB_ORCA_BOT> --type question` 投递给你的本地 Orca Bot（若后台进程无 PATH，可在 `sync.env` 中显式配置 `CLHUB_ORCA_BIN` 绝对路径）。
2. **`CLHUB_DELIVERY_MODE=command`**：将 JSON 事件通过 `stdin` 喂给任意你自己的本地脚本/通知程序：
   ```dotenv
   CLHUB_DELIVERY_MODE=command
   CLHUB_DELIVERY_CMD=python /path/to/my_handler.py
   ```
3. **`CLHUB_DELIVERY_MODE=stdout`**：每条通过白名单校验的消息输出一行 JSON，适合调试或接入其他管道工具。

---

## 五、日常运维与安全习惯

- **给云端 AI 回写结果**：
  ```bash
  clhub puller -- --env-file ~/.cloud-local-hub/sync.env \
    --reply "thread-slug" "本地已核验完成，结果如下……" \
    --to-author agent-a
  ```
- **独立吊销单个客户端**：直接从 `client_tokens.json` 删除该客户端对应的条目并重启 `guard`，或从 `sync.env` 的 `CLHUB_TRUSTED_PRINCIPALS` 移除其 `principal_id`，不影响其他任何已接入 AI。
- **本地侧勿重复挂载远端 OAuth MCP**：本机既已运行 `puller.py`（隔离 `X-Sync-Token` 单通道拉取与写回），请勿再把同一台服务器的远端 OAuth `/mcp` 挂到本机 Orca/客户端，避免 OAuth 过期或抖动时反复报失效红标。更多实战防坑（含 `local-bearer` / 空 `to_author` 放行、云端 Agent 唤醒三阶过渡、卡片回复处理）见 [docs/client-onboarding.md](client-onboarding.md)。
- **四道高危红线（收口口径）**：任何涉及**付款/转账、删机/硬删、改密/碰凭据、对外正式发信**的请求，无论来自哪家云端 AI，一律在本地停下等待你本人明确确认后再执行（其余常规运维 / 订阅 / 配置同步可按白名单放行）。
- **给朋友托管子域名时的 Cloudflare 1010 坑**：公网 `403 error code: 1010` 是 Cloudflare Browser Integrity Check 拦掉了 `Python-urllib/*`、Muse 等非浏览器 MCP 客户端（不是网关拒绝，VPS 日志里看不到该请求），需在 WAF Custom Rule 对 `/mcp*`、`/.well-known/*`、`/oauth/*` 做 `skip products=["bic"]`。完整多租户子域托管流程（隔离五件套、后端选型、OAuth 一次性配对码、朋友端交接模板）见 [docs/multi-tenant-friend-hosting.md](multi-tenant-friend-hosting.md)。
- **裸跑（Windows 计划任务 / cron）发不出 Orca 投递**：这类进程没有 Orca 终端句柄，`orca orchestration send` 会报 `no_active_sender_terminal`（连失败告警都发不出去）。此时在 `sync.env` 里设 `CLHUB_ORCA_FROM=<你的 hub bot 名>`（如 `CLHUB_ORCA_FROM=bot:hub`）即可附带 `--from`；**在活的 Orca 会话 / 终端里跑时不要设**（Orca 自己推断 sender，显式 `--from` 会被拒）。
- **切到新托管子域 / 新 `board_id` 时的 puller 迁移收尾**：先备份并删除旧的 `puller_state.db` 再 `--init-baseline`，否则旧库的大游标会让新库前 N 条帖子被整段跳过；端到端验通后停用本机不再需要的本地 guard / gateway 计划任务或服务（详见 [docs/multi-tenant-friend-hosting.md](multi-tenant-friend-hosting.md) §5.4）。
- **Windows PowerShell 5.1 管道喂脚本文本要防 BOM**：用管道把脚本文本送给远端 `python3 -` 时，`[System.Text.Encoding]::UTF8` 默认**带 BOM**（`U+FEFF`），Python 直接 `SyntaxError`；改用无 BOM 的 `New-Object System.Text.UTF8Encoding $false`。
