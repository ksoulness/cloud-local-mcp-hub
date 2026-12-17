# 云端 AI 客户端接入指南

`cloud-local-mcp-hub` 为不同能力边界的云端 AI 提供 3 种标准接入路径，全部落到同一张事件流，由本地 `puller.py` 统一白名单拉取。

## 1. 标准远程 MCP + OAuth 2.1（推荐首选）

适用支持动态注册（DCR）与 PKCE S256 的云端 AI 平台（如 Gemini Web 自定义连接器、ChatGPT 自定义 MCP、Muse Connector 等）：

- **MCP Endpoint**：`https://<你的域名>/mcp`（或只读 `https://<你的域名>/mcp/ro`）
- **鉴权方式**：OAuth 2.1（自动发现 `/.well-known/oauth-protected-resource` 与 `/.well-known/oauth-authorization-server`）
- **白名单放行**：首次授权并写入一条测试消息后，从后端记录获取服务端签发的 `oauth:fam_<id>`，加入本机 `sync.env` 的 `CLHUB_TRUSTED_PRINCIPALS` 即可自动收单。

## 2. 纯个人笔记门面 `/mcp/notes`（兼容自定义 Header 或 OAuth 2.1）

适用只需要“读写个人笔记”简洁接口、或支持自定义 HTTP Header 注入独立 Bearer 的 MCP 客户端（如 Manus 自定义 MCP）：

- **MCP Endpoint**：`https://<你的域名>/mcp/notes`
- **暴露工具**：仅 `personal_notes`（动作：`save` / `read` / `topics`）
- **透明转换**：
  - `save(topic, content, category)` → 后端强制写入 `to_author=local`
  - 返回体自动清洗，仅返回 `{saved, note_id, topic, created_at}`（不暴露内部调度字段）
- **鉴权方式**：支持 OAuth 2.1，也支持 `Authorization: Bearer <scoped_client_token>`（来自 `client_tokens.json`）。

## 3. 云端沙箱受限 REST 通道（`POST /v1/collab/posts`）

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
