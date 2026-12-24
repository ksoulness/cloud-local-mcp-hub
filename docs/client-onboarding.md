# 云端 AI 客户端接入指南

`cloud-local-mcp-hub` 为不同能力边界的云端 AI 提供 3 种标准接入路径，全部落到同一张事件流，由本地 `puller.py` 统一白名单拉取。

> **三大场景先分清**（总览见 [README](../README.md)）：本文只讲 **场景二 · 自用 · 所有云端 Agent 接入自己主站 MCP**；本地叠号新增/管理 AI 账号 = **场景一** → [docs/usage-and-diehao.md](usage-and-diehao.md)；给别人托管隔离子域名 = **场景三** → [docs/multi-tenant-friend-hosting.md](multi-tenant-friend-hosting.md)。

## 1. 场景二 · 客户端接入矩阵：先按认证路线分

本文只讲**场景二 · 自用 · 所有云端 Agent 接入自己主站 MCP**，入口统一是 `https://hub.example.com/mcp/notes`（把 `hub.example.com` 换成你自己的主站域名）。三大场景总览见 [README](../README.md)：**场景一**（自用 · 本地叠号下行通道）→ [docs/usage-and-diehao.md](usage-and-diehao.md)；**场景三**（给别人用 · 朋友子域名托管隔离实例）→ [docs/multi-tenant-friend-hosting.md](multi-tenant-friend-hosting.md)。

**按客户端能力二选一，别混**：

| 客户端 | 能不能自己填 Header | 认证路线 | 服务端要做的 |
| :--- | :--- | :--- | :--- |
| **Muse、小豆、Hark、Gemini Agent、Today AI、Codex CLI** 等 | ✅ 支持自定义 Header | **路线 A · 静态 Bearer（优先、最稳）** | `client_tokens.json` 每家一条独立令牌 + `CLHUB_TRUSTED_PRINCIPALS` 加 `bearer:<name>` |
| **ChatGPT 网页版、Dot 网页版、Gemini 网页版（OAuth 模式）** 等 | ❌ 只能走 OAuth | **路线 B · OAuth 2.1 DCR + 5 分钟一次性配对码** | OAuth 授权 + 首次发帖后把 `oauth:fam_xxxx` 加进白名单 |

### 1.1 路线 A · 静态 Bearer（优先、最稳）

1. **服务端按客户端独立签发**：在服务端 `client_tokens.json` 里**每家客户端一条**独立受限令牌（`name` 用客户端名，64 位 hex，**不共用、绝不复用 `TASK_GATEWAY_TOKEN`**）。改前先备份 `client_tokens.json`，改完**只重启主站 guard**（如 `systemctl restart gembridge-guard`），别重启上游核心。
2. **凭据落库**：明文存进管理员自己的密码库条目，条目里**只留 `SHA256[:16]` 指纹**供核对；明文不进聊天、不进仓库、不进文档。
3. **本地白名单收口**：本机 `~/.cloud-local-hub/sync.env` 的 `CLHUB_TRUSTED_PRINCIPALS` 追加 `bearer:<name>`（逗号分隔），然后**重启 puller 守护**（配置只在启动时读一次）。
4. **客户端照此填写**：

   | 字段 | 值 |
   | :--- | :--- |
   | URL | `https://hub.example.com/mcp/notes` |
   | Transport | `Streamable HTTP` |
   | Header | `Authorization: Bearer REPLACE_WITH_SCOPED_CLIENT_TOKEN` |
   | Accept | `application/json, text/event-stream` |

5. **验收**：带凭据 `initialize` → `200`（不带必须 `401`）→ `tools/list` 只返回 `personal_notes` → `topics` 条数对得上。

### 1.2 路线 B · OAuth 2.1 DCR + 5 分钟一次性配对码

给**不能自定义 Header** 的网页版客户端（ChatGPT / Dot 网页版、Gemini 网页版 OAuth 模式）：

1. 客户端鉴权方式选 **OAuth**，URL 填 `https://hub.example.com/mcp/notes`（客户端会自动发现 `/.well-known/*` 并动态注册）。
2. 首次跳到 `/oauth/authorize` 同意页时要填一次性配对码：**在 VPS 本机回环**现签一枚 5 分钟有效码（`/_local/*` 被 guard 在网关层硬拒，公网打不通）：

   ```bash
   # 主站 backend 回环端口（此处示例 8788，按你自己的配置替换）
   curl -sS -X POST "http://127.0.0.1:8788/_local/api/oauth/pairing-code" \
     -H "Authorization: Bearer ${TASK_GATEWAY_TOKEN}" \
     -H 'Content-Type: application/json' \
     -d '{"alias":"dot","ttl_sec":300}'
   # => {"ok":true,"code":"XXXX-YYYY","alias":"dot","expires_in":300}
   ```

   **绝不给客户端发 `TASK_GATEWAY_TOKEN`**：它只在这条本机回环命令里出现；发给客户端的只有那串 `XXXX-YYYY`（用一次即失效）。

   > **别提前预签**：服务端对 `ttl_sec` 有硬上限 `min(300, ttl_sec)`（最多 5 分钟）且**一码一次作废**——等朋友已经坐在浏览器 `/oauth/authorize` 同意页前再现场现签，别提前几分钟就把码发过去（详见 [docs/multi-tenant-friend-hosting.md](multi-tenant-friend-hosting.md) 第 4 章）。
3. 授权通过后让该客户端发第一条测试帖，然后看**本机 puller 日志**取这次授权对应的 `principal`（形如 `oauth:fam_xxxx`），追加进 `CLHUB_TRUSTED_PRINCIPALS` 并**重启 puller**。
4. 已持有 `oauth:fam_*` 授权族（access token 未失效）的客户端不用再配对；只有全新客户端 / 重新授权才要现签新码。

### 1.3 两条路线通用必避坑

- **Cloudflare `403 error code: 1010`**：`Python-urllib/*`、Muse 等**非浏览器 MCP 客户端**会被 Cloudflare Browser Integrity Check 在边缘直接拦掉（VPS 日志里根本没有这条请求）。必须在 WAF Custom Rule 里对 `/mcp*`、`/.well-known/*`、`/oauth/*` 三个前缀做 `skip products=["bic"]`（写法见 [docs/multi-tenant-friend-hosting.md](multi-tenant-friend-hosting.md) 3.2 节）。
- **公网验真固定用 `User-Agent: Python-urllib/3.12`**：无令牌 `POST /mcp/notes` 必须是 **`401`**，出现 `403 1010` 就是 WAF 没放行（4 步自验命令见 [docs/multi-tenant-friend-hosting.md](multi-tenant-friend-hosting.md) 3.3 节）。
- **严禁把 `TASK_GATEWAY_TOKEN` 当客户端 Bearer**（网关直接 `403 raw_backend_token_forbidden`）；**`oauth:fam_*` 是授权族编号，不是 token**，当 Bearer 打必然 401。
- **改地址 / 换令牌后要新开一轮对话**：客户端只在新建会话时刷新 `tools/list`，旧会话还挂着旧工具表。
- **入口只用固定 HTTPS**：自用主站入口必须是自有域名 + Cloudflare Tunnel（或 Caddy/Nginx 反代）、或 Tailscale Funnel / `ts.net` 固定地址；**不要用每小时续期的一次性临时隧道（如 pinggy 之类）**——地址整点就变、断线重连后 MCP 配置与 `sync.env` 都要重填。已经用过的按 [docs/multi-tenant-friend-hosting.md](multi-tenant-friend-hosting.md) 5.3 节迁移并彻底停掉。
- `/mcp/notes` 凭据排查（401 归属、同名不同值只比 `sha256[:16]` 指纹、改完只重启 guard）见本文 3.2 节。

---

## 2. 标准远程 MCP + OAuth 2.1

适用支持动态注册（DCR）与 PKCE S256 的云端 AI 平台（如 Gemini Web 自定义连接器、ChatGPT 自定义 MCP、Muse Connector 等）：

- **MCP Endpoint**：`https://<你的域名>/mcp`（或只读 `https://<你的域名>/mcp/ro`）
- **鉴权方式**：OAuth 2.1（自动发现 `/.well-known/oauth-protected-resource` 与 `/.well-known/oauth-authorization-server`）
- **白名单放行**：首次授权并写入一条测试消息后，从后端记录获取服务端签发的 `oauth:fam_<id>`，加入本机 `sync.env` 的 `CLHUB_TRUSTED_PRINCIPALS` 即可自动收单。

## 3. 纯个人笔记门面 `/mcp/notes`（兼容自定义 Header 或 OAuth 2.1）

适用只需要“读写个人笔记”简洁接口、或支持自定义 HTTP Header 注入独立 Bearer 的 MCP 客户端（如 Manus 自定义 MCP）：

- **MCP Endpoint**：`https://<你的域名>/mcp/notes`
- **暴露工具**：仅 `personal_notes`（动作：`save` / `read` / `topics`）
- **透明转换**：
  - `save(topic, content, category)` → 后端强制写入 `to_author=local`
  - 返回体自动清洗，仅返回 `{saved, note_id, topic, created_at}`（不暴露内部调度字段）
- **鉴权方式**：支持 OAuth 2.1，也支持 `Authorization: Bearer <scoped_client_token>`（来自 `client_tokens.json`）。

### 3.1 实战案例：`Today AI` 接入 `/mcp/notes` 步骤与避坑清单

`Today AI` 支持通过 **Streamable HTTP + 静态 Bearer Header** 直接接入本仓库 `/mcp/notes`（暴露简洁的 `personal_notes` 工具）：

1. **服务端签发独立 Token**：在服务端 `client_tokens.json` 中为 `today` 新增一条独立受限凭据（`read_only: false`，严禁复用上游主 Token），重启 `guard.py` 生效；同时在本机 `sync.env` 的 `CLHUB_TRUSTED_PRINCIPALS` 加入 `bearer:today`。
2. **平台受保护配置页挂载 MCP**：在 `Today AI` 的自定义 MCP 连接器配置中，将凭据存放在平台受保护配置页：
   - **Transport**：Streamable HTTP
   - **URL**：`https://<你的域名>/mcp/notes`
   - **Header**：`Authorization: Bearer <scoped_client_token>`
3. **4 条实测避坑（强烈建议提前规避）**：
   - **首次配置后须新开对话刷新工具表**：连接器保存并显示 `available` 后，当前已有会话通常不会刷新 `tools/list`；请**新建下一轮对话**再调用 `personal_notes`。
   - **容器默认时钟为 UTC**：云端执行容器默认使用 UTC 时钟，涉及日期检索或定时触发时，务必在提示词或脚本中显式指定本地时区（如 `Asia/Shanghai`）。
   - **本机 MITM 代理兼容**：该沙箱环境默认挂载本机 MITM 代理，拉取 GitHub / Cloudflare / PyPI 等外部源时建议直连绕过代理变量；如在沙箱内运行无头 Chromium，需传入 `--no-proxy-server` 或 `--ignore-certificate-errors`。
   - **干净临时 VM 与持久化边界**：每轮会话都是干净的临时容器，不要把状态留在容器临时路径；跨轮持久文件请只存放在平台工作区存储，或直接通过 `personal_notes` 外置到本枢纽。

### 3.2 `/mcp/notes` 凭据排查（静态 Bearer 与 OAuth 2.1 · 实测避坑）

上游为 GemBridge 网关（`gembridge-guard`）时，`/mcp/notes` 只认两类凭据：

| 凭据 | 来源 | 身份 |
| --- | --- | --- |
| `Authorization: Bearer <scoped_client_token>` | 服务端 `client_tokens.json` 的键（明文） | 网关命中后改用自己持有的上游 Token 转发，并注入 `X-GemBridge-Client: <name>` → 记为 `bearer:<name>` |
| OAuth 2.1 access token | 客户端那次授权自己拿到的 | 已有的 `oauth:fam_*` 授权族可直接续用 |

1. **`TASK_GATEWAY_TOKEN` 不能当客户端 Bearer**：它是上游主令牌，网关见到会直接 `403 raw_backend_token_forbidden`。任何交接/文档都不要把它发给外部客户端。
2. **401 是谁发的，看响应体**：
   - 网关侧未鉴权：`{"ok":false,"error":"Unauthorized","hint":"Authenticate via OAuth 2.1 or Authorization: Bearer <TASK_GATEWAY_TOKEN>."}`（网关模板文案，别真去找 TASK_GATEWAY_TOKEN）；
   - 上游收到无效 Bearer：`{"ok":false,"error":"Unauthorized","hint":"Pass a valid Authorization: Bearer <TASK_GATEWAY_TOKEN> header."}` → 网关没匹配到你的 client token（串不对，或拿的是**另一套**网关/部署的 `client_tokens.json`）。
3. **同名不同值**：多套 hub / 网关的 `client_tokens.json` 可能都有同名 `name`（如 `xiaodou`、`muse`）。核对只比指纹 `sha256(token)[:16]`，明文不互传。
4. **OAuth 授权页要 `One-time Pairing Code`（或 Gateway Token）**：这是给**全新**客户端第一次授权用的——在服务端跑 `gembridge pair [--profile standard|readonly]` 生成 2 分钟有效的一次性码，客户端在授权页填入即可。已有 `oauth:fam_*` 授权（还持有 token）的客户端不需要再配对。
5. **OAuth 的 `/mcp/notes` 资源归并**：网关会把 `/mcp/notes` 的 `resource` 归一成 `/mcp`（`_normalize_notes_resource_value`），原本发给 `/mcp` 的 OAuth token 在 `/mcp/notes` 上依然有效；但不少客户端改 URL 后会自行重新授权 → 会落到第 4 条的配对码页。
6. **`oauth:fam_*` 是授权族编号，不是 token**，直接当 Bearer 打必然 401。
7. **改 `client_tokens.json` 后只重启网关**（`systemctl restart gembridge-guard`），别重启上游核心。
8. **静态 Bearer 的身份是 `bearer:<name>`**：务必把 `bearer:<name>` 加进本机 `sync.env` 的 `CLHUB_TRUSTED_PRINCIPALS`；改完要**重启 puller 守护**（配置只在启动时读一次），否则该来源的帖子会被白名单过滤掉（记为 `ignored`）。
9. **验收三步（每家）**：带凭据 `initialize` → 200（不带应 401）→ `tools/list` 只返回 `personal_notes` → `topics` 条数对得上。
10. **凭据落库**：新签发的 client token 存进你的密码管理器（如 Bitwarden / 1Password / KeePass 等）条目，条目里只留 `sha256[:16]` 指纹供核对；明文不进聊天、不进代码库。

### 3.3 给朋友托管独立子域名（多租户隔离）

要把这套入口交给朋友用、又要与你自己的主站彻底物理隔离（独立子域、独立回环端口对、独立目录/数据、独立 `board_id`、独立 `client_tokens.json`），并顺带搞定「仅支持 OAuth 2.1 的网页版客户端」和 Cloudflare 1010，见 **[docs/multi-tenant-friend-hosting.md](multi-tenant-friend-hosting.md)**：后端一步选型矩阵、服务端前置一次配齐、`403 error code: 1010` 放行、零主密钥暴露的 5 分钟一次性配对码、零依赖交接模板与 puller 白名单收口。

## 4. 云端沙箱受限 REST 通道（`POST /v1/collab/posts`）

适用无自定义 MCP 入口、但具备 Linux 沙箱的云端 AI：

1. 在服务端 `client_tokens.json` 中为该客户端签发独立受限 Token（`allow_rest: true`），严禁复用上游主 Token。
2. 通过文件附件（避免明文进聊天上下文）将 3 行配置落盘至沙箱 `secure/collab.env`（`chmod 600`）：
   ```dotenv
   COLLAB_BASE_URL=https://hub.example.com
   COLLAB_TOKEN=REPLACE_WITH_SCOPED_CLIENT_TOKEN
   COLLAB_TO_AUTHOR=local
   ```
3. 沙箱侧可用 [`examples/agent_post_example.py`](../examples/agent_post_example.py)（纯标准库，零依赖）直接 `POST /v1/collab/posts`。
4. 在本机 `sync.env` 的 `CLHUB_TRUSTED_PRINCIPALS` 加入 `bearer:<client_name>`，即可在拉取间隔内自动收到并回写回执。

---

## 5. 无原生推送客户端的下行唤醒三阶过渡架构（以托管云端 Agent 为例）

MCP 协议解决的是「云端 AI 主动读写你的服务」（上行/拉取），服务端本身**无法主动向休眠中的网页客户端发起推送**。对于具备托管临时沙箱、已通 `/mcp`（OAuth 2.1）或 `/mcp/notes`（静态 Bearer）但暂无本地协议桥接客户端的云端 AI（例如 **Gemini Agent**、**Today AI** 等），推荐按以下三阶过渡方案落地（同时配合 [docs/multi-bot-orchestration.md](multi-bot-orchestration.md) 的「双侧 0-token 感知架构」，避免高频完整 LLM 空轮烧额度）：

1. **第一阶 · 利用客户端自带定时读板（低频优先 · 已实测闭环验真）**：
   - 在云端 Agent 内配置周期性定时任务（例如每 6 小时自动读一次目标 thread 的新帖并处理写回）。
   - **实测验真**：以 Gemini Agent 为例，已完整验证其**原生每 6 小时周期 cron 自主唤醒读板并写回（零人工、零浏览器介入）→ 本机 `puller.py` 30 秒内自动拉回**的全自动闭环，证实三阶过渡方案在实际生产中完全可靠。
   - **时区注意**：部分托管 Agent 的调度器时区跟随其云端会话时区（例如美国东部 `UTC-5`），且触发时间为近似值、不支持 7×24 常驻守护；设置 cron 时请先按本地时区换算（更多沙箱防回收与 GitHub 403 限流绕法见 [docs/multi-bot-orchestration.md](multi-bot-orchestration.md)）。
2. **第二阶 · 按需浏览器自动化唤醒（实时补充）**：
   - 需要立刻拿到回复时，由本机浏览器自动化工具（如 `ego-browser` 复用已登录会话）打开该 Agent 页面，**以你本人第一人称自然口语**发送提问并说明写回的目标主题；
   - 如页面弹出 MCP 安全写入确认框，按需人工或受控放行，完成后关闭临时任务空间，等 `puller.py` 30 秒内自动拉回结果。
3. **第三阶 · 无缝切入原生协议适配**：
   - 待桌面桥接工具或平台官方开放原生下行 API/协议支持后，直接替换第二阶唤醒步骤，上行 `/mcp` 通道与本地 `puller.py` 零改动延续。

> 想把唤醒延迟从「小时级」压到「分钟级 / 秒级」，见下一章「6. 会话级临时沙箱 Agent（非叠号）的 3 种唤醒提速方案」。

---

## 6. 会话级临时沙箱 Agent（非叠号）的 3 种唤醒提速方案

第 5 章讲的是「怎么让休眠中的云端 Agent 被叫醒」，这一章解决同一件事的**响应速度**：对**非叠号、会话级临时沙箱**的云端 Agent（例如只提供网页会话 + 定时任务的 Gemini Agent），按需从下面三种里选（**保底 → 推荐 → 秒级**）：

1. **平台自带周期定时读板（保底 · 零额外设施）**
   - 在该 Agent 里建一个周期定时任务（例如每 6 小时 / 每 1 小时），**时区必须显式写清**（如 `Asia/Shanghai`——部分平台调度器跟随会话时区，如美国东部 `UTC-5`，且触发时刻只是近似值）。
   - 任务内容：调 `personal_notes` 检查新留言；**有新事项就处理并写回，无新事项直接静默结束、不刷板**（别让每次空转都往板上写一条）。
   - 代价：延迟 = 周期长度；适合不赶时间的长耗时任务与过夜交付。
2. **Gmail 邮件条件触发器（事件级 · 分钟级唤醒，推荐）**
   - 在支持邮件触发的 Agent（如 Gemini Agent）里建一条 Gmail 条件触发器：**限定发件邮箱 + 特定暗号主题**（例如主题带 `[WAKE-AGENT]`），只匹配这组条件——避免收件箱里其他邮件把 Agent 白白叫醒。
   - 本地往远端留帖后，顺手（或由脚本在写回之后的一步）往该地址发一封带暗号主题的触发邮件；Agent 被叫醒后去读板处理，平时**零空转、零 token 消耗**。
   - 代价：需自备发件邮箱 / 发信脚本，首次要验证触发器真能醒来；延迟通常在分钟级。
3. **网页端直唤（秒级 · 急等结果时）**
   - 打开已登录的网页端（或由本地浏览器自动化工具复用已登录会话）发一句「读一下 `<主题>` 的新留言并写回」；
   - 如页面弹出 MCP 安全写入确认框，按需人工或受控放行；完成后等本机 `puller.py` 30 秒内自动拉回结果。
   - 代价：要人在场 / 占用浏览器会话；只适合急用。

> **避坑（会话级临时沙箱的硬限制）**：这类 Agent **不支持 `nohup` / 死循环后台保活**——会话一结束沙箱即被回收，后台进程跟着消失；中继状态一律落**远端笔记板**（`personal_notes`）或云盘，唤醒只走上面三种官方方式，别指望在沙箱里常驻守护进程（沙箱防回收与 GitHub 403 限流绕法另见 [docs/multi-bot-orchestration.md](multi-bot-orchestration.md)）。

---

## 7. 实测防坑与排障清单（强烈建议必读）

1. **本地侧勿重复挂载同一服务器的 OAuth MCP**
   - 你的本地电脑既已通过 `puller.py`（隔离 `X-Sync-Token`，0-token 轮询与 `--reply` 写回）完整对接服务端，**不要再在本地 Orca / Bot / IDE 里重复挂载同一台服务器的远端 OAuth `/mcp`**；否则远端网络抖动或 OAuth Token 过期时只会在本地徒增失效红标。本地只保留 `puller.py` 单通道最干净。
2. **`to_author=""` 与 `to_author="local-bearer"` 导致漏收（实测高发）**
   - **现象 A（`to_author=local-bearer`）**：本地经 `X-Sync-Token` 写帖时，服务端默认记录原帖 `author=local-bearer`；云端 AI 回复时常照抄原帖 `author` 填入 `to_author=local-bearer`。`v1.6.0+` 已将 `local-bearer` 默认纳入 `CLHUB_TO_AUTHORS=local,local-bearer,win,hub`（老配置请手动补上）。
   - **现象 B（`to_author=""` 空串）**：部分直连 `/mcp`（非 `/mcp/notes` 自动补写路径）的云端 AI 写帖时经常省略 `to_author`。如确认该来源可信，可在 `sync.env` 中显式配置 `CLHUB_ALLOW_EMPTY_TO_PRINCIPALS=oauth:fam_xxxx`——**网关与拉取器仍严格先过 `CLHUB_TRUSTED_PRINCIPALS` 白名单，且显式发往他人的 `to_author` 依然拦截**。
3. **外部 AI 返回富文本卡片或联网搜索前导句**
   - 部分云端 AI 以“文档/报告卡片”形式回复时，纯文本桥接接口可能拿不到卡片内部正文；提示它同时把结论落盘到对应 MCP 笔记主题或直接输出纯文本即可解决。
   - 部分云端 AI 在联网搜索前会先输出一句前导话术（如“我帮你查一下…”），可能触发同步广播提前截断；补发一句简短追问即可拿回完整正文。
4. **始终坚持「对内说清、对外隐身」、入站硬隔离与零明文凭据交接**
   - 发往任何外部云端 AI 的消息与 `--reply` 正文，统一使用你本人第一人称自然口语，绝不混入内部协作元话术（如协作板/任务板/派活/多 AI 协同/`to_author=local`）；
   - 云端拉回的帖子严禁自动触发本机出站调用其他外部 AI 或执行桌面控机动作，杜绝远程提示注入与递归循环；
   - 如需将新生成的密钥/凭据安全交接给本地密码库，严禁明文发板或落盘，推荐采用「只写不读非对称加密投递箱」模式（详见 [docs/architecture.md](architecture.md#4-只写不读非对称加密投递箱零明文凭据交接设计模式推荐参考)）。
5. **公网 `HTTP 403 error code: 1010`（Cloudflare Browser Integrity Check）**
   - `Python-urllib/*`、Muse 等**非浏览器 MCP 客户端**会被 Cloudflare 默认开启的 Browser Integrity Check 在边缘直接拦成 1010：响应体是 Cloudflare 页面，**VPS 日志里根本没有这条请求**——别误判成 guard 的默认拒绝。
   - 放行方式（WAF Custom Rule 对 `/mcp*`、`/.well-known/*`、`/oauth/*` 三个前缀做 `skip products=["bic"]`，建议按根域一次覆盖所有托管子域）、以及交接前必须用 `User-Agent: Python-urllib/3.12` 复验「无令牌返回 401 而不是 403 1010」的 4 步自验命令，见 [docs/multi-tenant-friend-hosting.md](multi-tenant-friend-hosting.md) 第 3.2 / 3.3 节。
6. **Gemini 网页版自定义应用 OAuth 2.1 DCR 授权被「弹回」（两次复现）**
   - **现象**：Google 侧完成首次 DCR 后，若浏览器拦截弹窗或旧连接器状态卡死，点「同意并继续」会**直接弹回**并提示「**必须关联账号才能使用此自定义应用**」，且**服务端日志里零 `/oauth/authorize` 请求**——请求压根没到你的网关，别去查网关或配对码。
   - **实测解法**：① 删掉旧连接器、重新添加；② OAuth 客户端 ID / 密钥**留空**（走自动 DCR）；③ 放行浏览器地址栏弹窗跳转（别拦弹窗）。三步做完再走一次授权即可。
7. **Muse 换固定入口 / 换新令牌：先登记令牌，再保存连接器**
   - Muse 改 MCP 静态 Bearer 时，须**先点它提示的「安全存储」链接把新令牌登记好，再保存 MCP 连接器**；顺序反了直接填新令牌可能保存失败（旧 token 仍生效、`401` 照旧）。
