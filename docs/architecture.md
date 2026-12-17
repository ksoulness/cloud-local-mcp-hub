# 安全架构与威胁边界

## 1. 为什么在 GemBridge 前再加一层 `guard.py`

上游 MCP 网关往往同时承载管理工具、Web UI、本地调试接口或批处理能力。直接将其暴露给公网或云端 AI 会引入过大的攻击面。`cloud_local_hub.guard` 实行**最小暴露 + 默认拒绝**：

1. **网络边界隔离**：
   - 上游 GemBridge 永远只监听 `127.0.0.1:8788`。
   - `guard.py` 默认只监听 `127.0.0.1:8789`；仅在显式设置 `GUARD_ALLOW_TAILNET_BIND=1` 时，才额外允许绑定到 **Tailscale CGNAT (`100.64.0.0/10`)** 或 **Tailscale ULA (`fd7a:115c:a1e0::/48`)** 地址。`0.0.0.0`、LAN IP 和公网 IP 在启动阶段即被硬拒绝。
2. **协议级白名单**：
   - OAuth 2.1：`/.well-known/*`、`/oauth/*`（含 RFC 9728/8707 `/mcp/notes` 资源路径归并）。
   - `/mcp`：仅放行 `collab_board` 的 `read` / `post` / `threads` / `blockers`，`tools/list` 剥离其余工具。
   - `/mcp/ro`：只读子集（禁止 `post`）。
   - `/mcp/notes`：将 `personal_notes`（`save` / `read` / `topics`）透明映射为 `collab_board`，并自动清洗返回体字段（只保留 `saved` / `note_id` / `topic` / `created_at`）。
   - JSON-RPC Batch 数组：逐项校验，空数组或任意一项违规均整包 `403`。
3. **凭据分级隔离**：
   - `GUARD_BACKEND_TOKEN`（上游主密钥）永不离开主机内存；若外部请求携带原始上游主 Token，网关直接 `403 raw_backend_token_forbidden`。
   - 云端 OAuth 客户端持独立 OAuth 令牌，获得服务端签发的不可伪造 `principal_id`（`oauth:fam_...`）。
   - 无自定义 OAuth UI 的沙箱客户端持 `client_tokens.json` 中独立受限 Bearer，每个客户端可单独设为 `read_only`、`allow_rest` 并随时独立吊销；网关向后端注入 `X-GemBridge-Client: <name>` 生成独立 `bearer:<name>` 身份。
   - 本地拉取器仅持 `X-Sync-Token`（`GUARD_SYNC_TOKEN`），仅能访问 `GET/POST /v1/collab/posts`。

## 2. 本地拉取器（`puller.py`）的纵深防御

- **正基线门禁**：首次运行必须先 `--init-baseline` 建立 `seq >= 1` 游标，防止从 `0` 误扫历史旧帖。
- **双重白名单**：只有同时满足 `to_author ∈ CLHUB_TO_AUTHORS` **且** `principal_id ∈ CLHUB_TRUSTED_PRINCIPALS` 的帖子才会被投递给本地执行入口。
- **持久化幂等去重**：SQLite WAL 按 `(board_instance_id, seq)` 主键去重，重启或游标回放不会产生重复投递。
- **防自动环路**：投递给本地 Bot 的消息默认只带元数据与短摘要（默认截断 300 字符），严禁自动触发对其他外部 AI 的出站连锁调用；高危操作必须由人类显式确认。

## 3. 当云端 AI 安装了桌面版并具备本机控制权时的安全边界

如果你在本地电脑上安装了具备直接控机能力的云端 AI 桌面端（例如 **Muse 桌面版**、Claude Desktop 或带本地执行插件的客户端），同时本地又在跑 Orca Bot 与本仓库的双向 MCP，必须遵守三条隔离原则：

1. **公网暴露面不变（零扩张）**：桌面端拥有的本地控制权只供本机交互使用，**绝不通过公网 MCP / Tunnel / Funnel 反向暴露 Shell、文件或桌面操控工具**；对外暴露面仍严格锁死在 `guard.py` 默认拒绝白名单。
2. **严防间接提示词注入（Cloud MCP → 控机）**：云端发到 MCP 板的帖子一律视为**不可信输入数据**，绝不允许“某个云端 AI 在板上写一条帖子 → 自动驱动桌面版 AI 直接点桌面/改配置/跑高危命令”。任何涉及付款、硬删、改密/碰凭据、生产写入、对外发信的操作，必须由人类本人在本地显式确认。
3. **单执行权与防资源争抢**：同一时间不要让“桌面版 AI”与“本地 Orca Bot”并发抢占同一桌面焦点、同一浏览器窗口或同一代码目录。推荐职责划分：后台代码/运维/定时巡检交由本地 Orca（无头/隔离工作区），桌面版 AI 专注主大脑交互或经你显式指定的前台任务，两者通过本仓库的 MCP 板保持状态同步。
