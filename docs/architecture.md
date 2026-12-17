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
