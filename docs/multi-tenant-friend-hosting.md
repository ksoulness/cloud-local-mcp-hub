# 多租户朋友子域名托管指南（单台 VPS 托多套隔离 Hub · Cloudflare 1010 放行 · OAuth 一次性配对码）

> 适用场景：你已经在自己的 VPS 上跑着主站 `https://hub.example.com`（[模式 A](deploy-self-hosted-vps.md)），现在要用**自有域名 + 同台 VPS + 现有 Cloudflare Tunnel**，为朋友托管一套**完全独立隔离**的 Hub 子域名 `https://friend-a.example.com`——同时支持 Muse 等**静态 Bearer** 客户端，以及 ChatGPT / Dot 网页版这类**只支持 OAuth 2.1** 的客户端。
>
> 全文地址一律占位符：`hub.example.com`、`friend-a.example.com`、`100.x.y.z`、`REPLACE_WITH_...`、`XXXX-YYYY`。**严禁把真实域名 / Tailnet IP / 令牌 / 指纹 / 邮箱 / 主机名或用户名写进代码或文档。**

---

## 0. 场景三 · 与「自用（场景二）」的核心差异对照

本文只讲**场景三 · 给别人用 · 朋友子域名托管隔离实例**。三大场景总览见 [README](../README.md)：**场景一**（自用 · 本地叠号下行通道）→ [docs/usage-and-diehao.md](usage-and-diehao.md)；**场景二**（自用 · 云端 Agent 接入自己主站 MCP）→ [docs/client-onboarding.md](client-onboarding.md)。

| 对比维度 | 场景二 · 自用主站 | 场景三 · 朋友隔离实例 |
| :--- | :--- | :--- |
| 域名 | `hub.example.com` | `friend-a.example.com`（独立子域 + 独立 DNS / 隧道 Public Hostname） |
| 回环端口对（backend / guard） | 主站那一对（如 `8788` / `8789`） | 该朋友独占的一对（如 `8790` / `8791`），每人间隔 4 个端口留余量 |
| 目录 / sqlite / ws | 主站目录 | 独立目录、独立 sqlite / `ws`，不与主站或其他朋友共享 |
| `board_id` | `hub-main-v1` | `hub-friend-a-v1` |
| `client_tokens.json` | 主站那份 | 该朋友自己一份（只签他在用的客户端） |
| `TASK_GATEWAY_TOKEN` | 主站主令牌 | 每个朋友实例**各自独立**的主令牌 |
| 内网与密码库 | 你自己的机器、你自己的密码管理器（如 Bitwarden / 1Password / KeePass 等） | **零内网、零密码库暴露**：朋友电脑**不入管理员 Tailnet、绝不连管理员电脑或 NAS 密码库**（你的密码管理器，如 Bitwarden / 1Password / KeePass 等）；交接文案严禁出现密码库 / NAS / Tailnet / 源站信息 |
| 交付方式 | 自己在自己机器上配 | 管理员在**自己密码库**留存备查，**直接私下把明文隔离受限 Bearer + `SHA256[:16]` 指纹发给朋友**填写；若朋友含 OAuth 2.1 客户端（或为免返工），服务端**直接部署独立隔离的 `gembridge-<friend>`**（`ALLOW_SHELL=0`、`BUILTIN_MEMORY=0`、`MemoryMax=128M`），授权时现签 **5 分钟一次性配对码**发给朋友 |
| 朋友侧要做的 | — | ① 把 MCP 入口改成固定地址 `https://friend-a.example.com/mcp/notes`；② 更新**朋友自己电脑**的 `sync.env`（`CLHUB_BASE_URL` / `CLHUB_SYNC_TOKEN` / `CLHUB_TRUSTED_PRINCIPALS`）并**重启 puller**；③ 停掉旧的 `pinggy` 等每小时续期隧道（迁移步骤见 §5.3） |

**一句话红线**：朋友拿到的只有 `https://friend-a.example.com` 这一个 HTTPS 入口 + 给他那几条受限 Bearer；源站 IP / 端口 / 目录 / 隧道 UUID / `TASK_GATEWAY_TOKEN` / 你的密码库 / 你的 Tailnet，**一个字都不出现在交接文案里**。

其余章节照旧：隔离五件套见 §1，后端选型见 §2，隧道 + Cloudflare 1010 放行 + 公网自验见 §3，OAuth 5 分钟配对码见 §4，朋友端交接模板与 puller 白名单收口见 §5（旧临时隧道迁移见 §5.3，从旧本机 / 旧库切到新托管子域的 puller 迁移收尾见 §5.4）。

---

## 1. 隔离五件套：单台 VPS 上的多租户物理隔离

一个朋友 = 一套完全独立的实例。五件套缺一不可，**不得与主站或其他朋友共享任何一件**：

| 隔离维度 | 主站（自用） | 朋友 A | 朋友 B |
| :--- | :--- | :--- | :--- |
| **子域名** | `hub.example.com` | `friend-a.example.com` | `friend-b.example.com` |
| **回环端口对**（backend / guard） | `127.0.0.1:8788` / `8789` | `127.0.0.1:8790` / `8791` | `127.0.0.1:8794` / `8795` |
| **独立目录与数据/工作区** | `/home/hubuser/gembridge` | `/home/hubuser/friends/friend-a/{state,logs,ws}` | `/home/hubuser/friends/friend-b/{state,logs,ws}` |
| **独立 `board_id`** | `hub-main-v1` | `hub-friend-a-v1` | `hub-friend-b-v1` |
| **独立 `client_tokens.json`** | 主站那份 | `/home/hubuser/friends/friend-a/client_tokens.json` | `/home/hubuser/friends/friend-b/client_tokens.json` |

- **端口规则**：backend 用 `P`、guard 用 `P+1`，相邻朋友实例间隔 4 个端口留余量；一律绑定 `127.0.0.1`，**绝不绑 `0.0.0.0`**，VPS 防火墙不放任何入站端口。
- **每个朋友实例独立的 `TASK_GATEWAY_TOKEN`**：一个实例的主令牌泄露不影响其他实例与主站。
- **每个朋友只签发给「他实际在用的客户端」的独立受限令牌**（一条客户端一条凭据），登记时只记录 `sha256(token)[:16]` 指纹。

```mermaid
flowchart LR
  subgraph VPS["你的 VPS（全部只监听 127.0.0.1）"]
    CF[cloudflared 隧道]
    G0["guard 127.0.0.1:8789"] --> B0["主站 backend 127.0.0.1:8788"]
    GA["guard 127.0.0.1:8791"] --> BA["朋友A backend 127.0.0.1:8790"]
    GB["guard 127.0.0.1:8795"] --> BB["朋友B backend 127.0.0.1:8794"]
    CF --> G0
    CF --> GA
    CF --> GB
  end
  Main["hub.example.com（自用）"] --> CF
  FriendA["friend-a.example.com（朋友 A）"] --> CF
  FriendB["friend-b.example.com（朋友 B）"] --> CF
```

### 隔离底线（写死，不随需求放宽）

- **朋友不入 Tailnet**：朋友设备不加入你的 Tailnet，不存在任何 `100.x.y.z` 路由可从朋友侧摸到你的机器。
- **不连宿主机密码库 / NAS**：不给朋友任何密码库条目（你的密码管理器，如 Bitwarden / 1Password / KeePass 等）或 NAS 入口，也不把任何宿主机凭据写进交接文案。
- **零共享凭据**：实例之间不共享 `client_tokens.json`、不共享 SQLite 数据库、不共享 `TASK_GATEWAY_TOKEN`、不共享工作区与 `board_id`。
- **公网只出唯一入口**：朋友侧只看到 `https://friend-a.example.com`，看不到源站 IP / 端口 / 用户 / 目录 / 隧道 UUID。

---

## 2. 后端一步选型矩阵（先选对，避免装完返工）

先问清朋友要用哪几家云端 AI，**再决定后端**——不要先装轻量后端再换 GemBridge。

| 朋友的客户端组合 | 后端选择 | 理由 |
| :--- | :--- | :--- |
| 含 **ChatGPT / Dot 网页版、Gemini 网页版**等仅支持 **OAuth 2.1 DCR** 的客户端 | **直接部署独立隔离的 GemBridge 后端**（`gembridge-friend-a.service`） | 原生 OAuth 2.1 动态注册（DCR + PKCE S256），无需事后迁移 |
| 只用**静态 Bearer** 客户端（Muse、小豆、Today AI、Codex CLI 等） | 可选更轻量的 **`cloud-local-mcp-hub-builtin`** 后端（`clhub backend`） | 零依赖、内存更省，静态 Bearer 就够用 |

### 2.1 GemBridge 后端（含 OAuth 2.1 客户端时必选）

```ini
# /etc/systemd/system/gembridge-friend-a.service（按实际用户名/路径修改）
[Service]
Type=simple
User=hubuser
WorkingDirectory=/home/hubuser/friends/friend-a
EnvironmentFile=/home/hubuser/friends/friend-a/gateway.env
Environment=TASK_GATEWAY_PUBLIC_URL=https://friend-a.example.com
Environment=TASK_GATEWAY_ALLOW_SHELL=0
Environment=TASK_GATEWAY_BUILTIN_MEMORY=0
MemoryMax=128M
Restart=always
RestartSec=3
```

- `TASK_GATEWAY_PUBLIC_URL` 必须精确等于该子域的 HTTPS 入口，否则 OAuth 发现端点会返回主站地址。
- `TASK_GATEWAY_ALLOW_SHELL=0`、`TASK_GATEWAY_BUILTIN_MEMORY=0`：把朋友实例的 shell 与内置记忆面**全部关掉**，只留 `/mcp/notes` 的 `personal_notes` 读写。
- `MemoryMax=128M`：**每套 GemBridge 实占约 50–60 MB 常驻内存**，部署前先核 VPS 内存余量（`free -m` + `systemctl status`），别把主站顶到 OOM。已在 1 GB 小机跑了主站的话，按余量排期（[deploy-self-hosted-vps.md](deploy-self-hosted-vps.md) 第 6 节的 zram / 内存封顶加固同样适用）。
- 前置 guard（`clhub guard`）**原生透传 `/.well-known/*`、`/oauth/*`（含 `/mcp/notes` 的资源路径归并改写 `_normalize_notes_resource_value`）**，与主站同一份 guard 逻辑，无需改代码；`guard.env` 里的 `GUARD_BACKEND_URL` 指向本实例的 backend 端口、`GUARD_CLIENT_TOKENS_FILE` 指向本实例自己的 `client_tokens.json`。
- **cloudflared 必须指向 guard（`127.0.0.1:<P+1>`）**，绝不能直接指向 backend（`<P>`）。

### 2.2 内置后端（纯静态 Bearer 场景）

```bash
clhub backend --host 127.0.0.1 --port 8790
```

只暴露 `/mcp`、`/mcp/notes` 与受限 REST，无 OAuth 2.1 能力——**朋友要用 ChatGPT / Dot 网页版时不要走这一档**。

---

## 3. 服务端前置一步配齐（不必等朋友开始）+ Cloudflare `error code: 1010` 避坑

服务端这几步一次性做完，朋友那边随时可以开；不要等朋友连不上才回头补。

### 3.1 隧道 + DNS：同一条隧道新增 Public Hostname

不需要新建隧道，在现有隧道上再加一条 Public Hostname：

```
Cloudflare Zero Trust -> Networks -> Tunnels -> <你的隧道> -> Public Hostname -> Add
  Subdomain : friend-a
  Domain    : example.com
  Service   : http://127.0.0.1:8791        # ← 该朋友的 guard 端口，不是 backend
```

保存后 Cloudflare 会自动创建对应 DNS CNAME（`friend-a` → `<TUNNEL_UUID>.cfargotunnel.com`）；手工维护配置时对应 [`deploy/vps-cloudflared/cloudflared-config.example.yml`](../deploy/vps-cloudflared/cloudflared-config.example.yml)：

```yaml
ingress:
  - hostname: hub.example.com
    service: http://127.0.0.1:8789
  - hostname: friend-a.example.com
    service: http://127.0.0.1:8791
  - service: http_status:404
```

> 不用 Cloudflare 时，等价做法是 Caddy/Nginx 终止 TLS 后反代到 `http://127.0.0.1:8791`，VPS 防火墙保持零入站。

### 3.2 Cloudflare Browser Integrity Check → `HTTP 403 error code: 1010`

**现象**：`curl` / 脚本 / MCP 客户端拿到 `HTTP 403`，响应体是 Cloudflare 的 `error code: 1010` 页面；**VPS 侧日志里一条请求都没有**（请求根本没到你的机器）。浏览器里打开的网页版客户端一切正常。

**原因**：Cloudflare 默认开启 **Browser Integrity Check (BIC)**，它要求请求头看起来像浏览器。`Python-urllib/*`、Muse 等**非浏览器 MCP 客户端**会在边缘被直接拦成 1010。这是给朋友托管时**最容易漏配、且最容易被误判成"网关 403 默认拒绝"**的一步。

**放行**：Cloudflare 后台 **Security -> WAF -> Custom rules** 新增一条规则，动作选 **Skip**，勾选 **Browser Integrity Check**（规则集 API 等价写法：`action: "skip"`，`action_parameters: {"products": ["bic"]}`），匹配表达式按子域写：

```
(http.host eq "friend-a.example.com" and (
    starts_with(http.request.uri.path, "/mcp") or
    starts_with(http.request.uri.path, "/.well-known/") or
    starts_with(http.request.uri.path, "/oauth/")
))
```

**推荐一步到位**：按根域放行所有托管子域的这三个前缀，以后新增朋友不必再改 WAF：

```
(http.host matches "^(hub|friend-[a-z0-9-]+)\.example\.com$" and (
    starts_with(http.request.uri.path, "/mcp") or
    starts_with(http.request.uri.path, "/.well-known/") or
    starts_with(http.request.uri.path, "/oauth/")
))
```

- 只 skip 这三个前缀（`/mcp*` 覆盖 `/mcp`、`/mcp/ro`、`/mcp/notes`），**不要整站 skip**，更不要全站关 BIC（会把主站那层保护一起拿掉）；`/ui`、`/_local/*`、`/v1/*` 等仍由 guard 在网关层硬拒绝。
- 给朋友托管时出现 1010 就是 BIC 拦的；若同一子域还另开了 Bot Fight Mode 之类的浏览器类校验，同样按「只放这三条前缀」的原则处理，别为省事放开整站。

### 3.3 交接前公网 4 步自验（必须用 non-browser UA）

**用 `User-Agent: Python-urllib/3.12` 跑**——它最能复现 Muse、脚本等非浏览器客户端的真实待遇；用 `curl` 默认 UA 或浏览器跑通了不代表朋友那边能用。

```bash
UA='Python-urllib/3.12'
BASE='https://friend-a.example.com'
TOKEN='REPLACE_WITH_SCOPED_CLIENT_TOKEN'
INIT='{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"verify","version":"1.0"}}}'

# 1) 无令牌 POST /mcp/notes → 必须 401（出现 403 就回去看 3.2 的 1010）
curl -sS -o /dev/null -w "no-token: %{http_code}\n" -A "$UA" -X POST "$BASE/mcp/notes" \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' -d "$INIT"

# 2) 带静态 Bearer initialize → 200
curl -sS -o /dev/null -w "initialize: %{http_code}\n" -A "$UA" -X POST "$BASE/mcp/notes" \
  -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' -d "$INIT"

# 3) tools/list → 200，且返回的工具只有 personal_notes
curl -sS -A "$UA" -X POST "$BASE/mcp/notes" \
  -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' | grep -o '"name":"[^"]*"'
# 期望仅一行： "name":"personal_notes"

# 4) OAuth 发现端点（开了 OAuth 2.1 才验）→ 两个都必须 200
curl -sS -o /dev/null -w "oauth-as: %{http_code}\n"  -A "$UA" "$BASE/.well-known/oauth-authorization-server"
curl -sS -o /dev/null -w "oauth-prm: %{http_code}\n" -A "$UA" "$BASE/.well-known/oauth-protected-resource/mcp/notes"
```

四步全绿（`no-token: 401` / `initialize: 200` / 工具表只有 `personal_notes` / 两个发现端点 `200`）才算服务端配齐，此时再发交接文案给朋友。

---

## 4. 零主密钥暴露的 OAuth 授权：5 分钟一次性配对码（Pairing Code）

**红线：`TASK_GATEWAY_TOKEN` 绝不交给朋友。** 它是该实例的上游主令牌（`guard` 见到客户端拿它当 Bearer 会直接 `403 raw_backend_token_forbidden`），不进聊天、不进交接文案、不进任何客户端配置。朋友侧无论走静态 Bearer 还是 OAuth 2.1，都拿不到它。

OAuth 2.1 客户端（Dot / ChatGPT 网页版、Gemini 网页版等）**第一次**授权会跳到同意页 `https://friend-a.example.com/oauth/authorize`，要求填**一次性配对码**。此时在 VPS 本机现签一枚（**必须在 VPS 本机回环执行**：`/_local/*` 已被 guard 在网关层硬拒绝 `403`，公网打不通；用的是该实例自己的 `TASK_GATEWAY_TOKEN` 与 backend 端口）：

```bash
curl -sS -X POST "http://127.0.0.1:${BACKEND_PORT}/_local/api/oauth/pairing-code" \
  -H "Authorization: Bearer ${TASK_GATEWAY_TOKEN}" \
  -H 'Content-Type: application/json' \
  -d '{"alias":"dot","ttl_sec":300}'
# 返回（示例）：
# {"ok":true,"code":"XXXX-YYYY","alias":"dot","expires_in":300}
```

- 把返回的 `XXXX-YYYY` 单独发给朋友，他填进同意页即完成授权；**用一次即自动失效**，5 分钟（`ttl_sec: 300`）过期。
- **`ttl_sec` 有硬上限 `min(300, ttl_sec)`（最多 5 分钟），且一码一次作废**：所以**不要提前预签**——等朋友已经坐在浏览器 `/oauth/authorize` 同意页前再现场现签。
- `alias` 只用于对账标识这次配对属于哪个客户端（如 `dot`、`muse`），对应后端记录里的 `oauth:fam_<id>`。
- 一次授权签一枚新码；码不要贴进长期聊天记录或任何文档。
- 已经持有 `oauth:fam_*` 授权族（且 access token 未失效）的客户端**不需要**再配对；只有全新客户端 / 重新授权才要。
- 网关会把 `/mcp/notes` 的 OAuth `resource` 归并成 `/mcp`（`_normalize_notes_resource_value`），原本发给 `/mcp` 的 OAuth token 在 `/mcp/notes` 上依然有效；但多数客户端改 URL 后会自行重新授权，仍会落到配对码页。

---

## 5. 朋友端「零依赖交接」模板 + 本机 puller 白名单收口

### 5.1 交接文案模板（可直接复制，只替换占位符）

```text
【你的 MCP 入口】
  URL       : https://friend-a.example.com/mcp/notes
  Transport : Streamable HTTP
  Header    : Authorization: Bearer REPLACE_WITH_SCOPED_CLIENT_TOKEN
  Accept    : application/json, text/event-stream
  令牌指纹  : SHA256[:16] = REPLACE_WITH_FINGERPRINT   （只用于核对是不是这一条）

【静态 Bearer 客户端（如 Muse）】
  直接把上面的 URL + Header 填进自定义 MCP，保存后新开一轮对话再调 personal_notes。

【OAuth 2.1 客户端（如 ChatGPT / Dot 网页版）】
  鉴权方式选 OAuth，URL 填 https://friend-a.example.com/mcp/notes；
  跳到授权同意页时找我要一枚一次性配对码（5 分钟内有效，用一次即失效）。

【本地拉取器】
  CLHUB_BASE_URL=https://friend-a.example.com
  CLHUB_SYNC_TOKEN=REPLACE_WITH_SYNC_TOKEN
  CLHUB_TRUSTED_PRINCIPALS=bearer:friend-a,bearer:muse
  改完重启 puller 守护；别把 sync.env 提交到任何仓库。

【请顺手做】
  停用/删掉之前用过的临时隧道（如 pinggy 之类）和旧地址：删掉每小时续期的自动化、结束 pinggy 进程，
  只保留上面这个固定入口；
  改完 sync.env 要重启 puller；换地址后客户端工具表通常要新开对话才会刷新。
```

交接文案的硬约束：

- **固定 HTTPS 入口**，不再给任何临时隧道；主动提醒朋友按本文 §5.3 彻底停掉 pinggy 等临时隧道（删续期自动化 → 结束进程 → 改 `sync.env` 并重启 puller → 新开对话刷新 `tools/list`）与旧配置。
- **只给明文单客户端 Bearer + `SHA256[:16]` 指纹**（指纹只用于核对；明文**只私下发给朋友本人**、不写进任何文档 / 群聊 / 仓库）。
- **管理员在自己密码库留存备查**（条目里留 `sha256[:16]` 指纹），交接时不提任何密码库 / NAS / Tailnet 名称。
- 头必须是 **Streamable HTTP 头**：`Authorization: Bearer <token>` 与 `Accept: application/json, text/event-stream`。
- 文案里**严禁出现**：源站 IP / 端口 / 用户名 / 目录、隧道 UUID、`TASK_GATEWAY_TOKEN`、任何密码库 / NAS / Tailnet 信息。

### 5.2 本机 puller 白名单收口（OAuth 首次发帖后必做）

- **静态 Bearer 客户端**的身份是 `bearer:<name>`：在朋友本机 `~/.cloud-local-hub/sync.env` 的 `CLHUB_TRUSTED_PRINCIPALS` 里预填（如 `bearer:friend-a,bearer:muse`）。
- **OAuth 2.1 客户端（ChatGPT / Dot 网页版）首次发帖后**：检查朋友本机 `puller` 日志，把该次 OAuth 对应的 `principal`（形如 `oauth:fam_xxxx`）补进 `CLHUB_TRUSTED_PRINCIPALS`，然后**重启 puller 守护**——配置只在启动时读一次。
- 漏这一步的典型现象：客户端侧 `tools/call` 明明 200、帖子也确实写进去了，但朋友本机 `puller` 就是收不到（被白名单静默过滤成 `ignored`）。
- 白名单收口完，让朋友用 Muse 和 Dot 各跑一次 `tools/list` + `personal_notes` 读写，确认本机 `puller` 拉回成功，这套托管就算闭环（更多凭据排查见 [docs/client-onboarding.md](client-onboarding.md) 第 3.2 节）。

### 5.3 从旧临时隧道（pinggy）迁移到固定入口

早期临时用法常拿**每小时续期的一次性临时隧道（如 pinggy 之类）**当入口：地址到点就变、整点断线重连，客户端的 MCP 配置与朋友电脑的 `sync.env` 要跟着反复改，交接文案里还多一条随时失效的公网地址。**正式接入一律只写固定 HTTPS 入口**——自有域名 + Cloudflare Tunnel（或 Caddy/Nginx 反代），或 Tailscale Funnel / `ts.net` 固定地址。还在用旧临时隧道的，按下面 4 步彻底停掉（缺一步就会被旧地址的续期顶回去）：

1. **删掉每小时续期的自动化**：`crontab -e` 里带 `pinggy` 的续期任务（Linux / macOS）、Windows 计划任务里带 `pinggy` 的项（`schtasks /query | findstr /i pinggy`）全部删掉；自己写的续期 / 看护脚本（`.sh` / `.ps1` / 自动化流程）也一并删掉——**只要续期还在跑，旧地址就会自己活回来**。
2. **结束 pinggy 进程**：`ps aux | grep -i pinggy` 找到就 `kill`（Windows：`Get-Process | Where-Object Name -like '*pinggy*'` → `Stop-Process`）；确认旧公网地址已经打不开。
3. **客户端与 `sync.env` 改到固定入口**：朋友的 MCP 客户端 URL 改成 `https://friend-a.example.com/mcp/notes`（OAuth 2.1 客户端同样改 URL，重新走 `/.well-known/*` 发现）；朋友电脑 `~/.cloud-local-hub/sync.env` 的 `CLHUB_BASE_URL=https://friend-a.example.com`，然后**重启 puller 守护**（配置只在启动时读一次）。
4. **新开一轮对话刷新 `tools/list`**：客户端只在新建会话时才重新拉工具表，旧会话还挂着旧地址的旧工具表；换地址 / 换令牌后务必新开对话再调 `personal_notes`。

迁移完的验收：`clhub health --base-url https://friend-a.example.com` 全绿，加上 §3.3 的 4 步公网自验全绿（无令牌 `401`、带凭据 `initialize` 为 `200`、工具表只有 `personal_notes`、两个发现端点 `200`），才算迁移干净。

### 5.4 从旧本机/旧库切到新托管子域：puller 迁移收尾

把朋友（或自己）从**旧本机 / 旧库**切到**新托管子域名**时，改 `sync.env` 只是第一步，下面两件收尾不做就会踩坑：

1. **切到新空库（另一套 `board_id`）前，先备份并删除旧 `puller_state.db`**（游标表），再重新 `clhub puller -- --env-file ... --init-baseline`；否则旧库留下的大游标会让新库**前 N 条帖子被整段跳过**（拉取器以为新库的 seq 已经追到旧游标之后了）。
2. **端到端验通后，停用并禁用本机不再需要的本地 guard / gateway 计划任务或服务**（省资源，也避免客户端误指回本机旧地址）。

---

## 6. 已知兼容备忘

- `clhub guard` 只放行白名单 MCP 方法（`initialize` / `notifications/initialized` / `notifications/cancelled` / `ping` / `tools/list` / `tools/call` / `resources/list` / `resources/templates/list` / `prompts/list` / `server/discover`）。部分客户端会顺带发 `notifications/roots/list_changed` 通知，被网关默认拒绝：`403 {"ok":false,"error":"method_not_allowed"}` —— **实测不影响 `personal_notes` 读写**，日志里看到可直接忽略；只有当某客户端因此报错中断时，才需要在 `guard.py` 的 `ALLOWED_MCP_METHODS` 里按需增量放行。
- `/mcp/notes` 门面只暴露 `personal_notes`（`save` / `read` / `topics`），`tools/list` 返回体会被网关清洗成只剩这一个工具；看到工具表被裁剪是预期行为，不是故障。
- 静态 Bearer 令牌明文只在签发那一刻出现，之后只留 `sha256[:16]` 指纹；核对「是不是另一套部署的同名客户端」时只比指纹。
- **Gemini 网页版自定义应用 OAuth 2.1 DCR 授权被「弹回」**：点「同意并继续」后直接弹回并提示「必须关联账号才能使用此自定义应用」，且**服务端日志零 `/oauth/authorize` 请求**（不是网关 / 配对码的问题）。解法：删旧连接器重加、OAuth 客户端 ID / 密钥留空走自动 DCR、放行浏览器弹窗跳转——三步详见 [docs/client-onboarding.md](client-onboarding.md) 第 6 章第 6 条。
- **Windows PowerShell 5.1 管道 UTF-8 BOM**：用管道把脚本文本喂给远端 `python3 -` 时，`[System.Text.Encoding]::UTF8` 默认**带 BOM**（`U+FEFF`），Python 直接 `SyntaxError`；改用无 BOM 的 `New-Object System.Text.UTF8Encoding $false`（另见 [docs/usage-and-diehao.md](usage-and-diehao.md) 第 5 章）。

---

## 附：提交前脱敏自检

- 全部地址 / 示例一律占位符：`hub.example.com`、`friend-a.example.com`、`100.x.y.z`、`REPLACE_WITH_...`、`XXXX-YYYY`。
- 改动文件对整个仓库跑一遍正则扫描，确保零命中：真实域名、真实 Tailnet IP、真实令牌 / 指纹、真实邮箱、真实主机名或用户名。
- 服务端侧只记录 `sha256(token)[:16]` 指纹；明文凭据进密码库，不进仓库、不进聊天。
