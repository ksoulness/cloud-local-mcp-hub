# 详细使用说明与常见问题（含：是否依赖叠号 App？）

这份文档手把手说明 `cloud-local-mcp-hub` 的**完整日常用法**，并明确回答一个最常被问到的问题：**这套方案到底依不依赖叠号 App？**

---

## 一、先说结论：是否依赖叠号 App？

**结论：完全不依赖叠号 App！**

`cloud-local-mcp-hub` 是一套 **100% 独立的开源双向 MCP + REST 通信枢纽**：
- 服务端只依赖标准 Python（`starlette` + `uvicorn`）与上游 GemBridge；
- 本地拉取器 `puller.py` 甚至只用 **Python 3.11+ 标准库（零第三方依赖）**；
- 云端 AI 通过标准 **MCP（OAuth 2.1 / 自定义 Header）** 或 **受限 REST** 读写消息，本地通过 `puller.py` 自动拉取并写回回执——**全程不需要安装、登录或启动叠号 App**。

### 那叠号 App 是干什么用的？（可选增强，非必需）

理解清「推」和「拉」的区别就一目了然了：

- **云端 AI → 本地电脑（上行）**：云端 AI 在对话或定时任务里调用本仓库的 MCP / REST 写入一条消息，本地 `puller.py` 30 秒内自动拉回并投递给你的本地 Bot / 脚本。→ **纯靠本仓库，不需要叠号**。
- **本地电脑 → 云端 AI 回执（双向闭环）**：本地办完后执行 `clhub puller -- --reply <thread_id> "<内容>" --to-author <agent>` 写回服务端，云端 AI 下次读板即可拿到回执。→ **纯靠本仓库，不需要叠号**。
- **本地电脑主动唤醒/同步提问外部网页 AI（可选下行）**：绝大多数云端网页 AI（ChatGPT、Gemini Web、Muse、Manus、豆包等）**不提供被动入站 Webhook**——如果云端 AI 当前没有在运行，你无法靠 MCP 把它“远程叫醒”。如果你希望在本地命令行/Orca 里直接主动发问，有三种平替方式：
  1. **直接用浏览器 / 官方网页端或手机 App**（零额外软件）；
  2. **调用各家官方 API**（适合无网页上下文依赖的场景）；
  3. **可选搭配叠号 App（本地独占，推荐 v0.9.1+）**：把已登录的网页 AI 聚合为一个本地出站工具，让你在本地直接发问并拿回原样回复。**叠号 v0.9.1+** 新增了三项与本架构高度契合的改进：
     - **纯对话原样透传**：无历史与网页上下文时移除 `用户当前问题:` 等硬编码模板前缀，大幅降低对自动化格式敏感平台的误拦截；
     - **`sideChatTitle` 旁聊路由**：Browser Bridge 的 `start_chat` 支持可选 `sideChatTitle`，可把发往 Muse 的消息稳定路由进指定旁聊，不污染主会话；
     - **原生接入 Gemini**：v0.9.1 起直接内置原生 Gemini 服务商入口（无需再手工配置自定义站点预设）。

| 能力 | 仅安装本仓库（**零叠号**） | 本仓库 + 可选叠号 App（本地独占） |
| :--- | :--- | :--- |
| 云端 AI 主动发消息 / 回报结果到本地电脑 | ✅ 全自动 | ✅ 全自动 |
| 本地电脑写回执给云端 AI 读取 | ✅ 全自动（`--reply`） | ✅ 全自动（`--reply`） |
| 多台自有设备（Win / Mac / Linux）经 Tailnet 互通 | ✅ 原生支持 | ✅ 原生支持 |
| 本地直接同步主动点名提问网页端 AI | 需切回网页端或调官方 API | ✅ 可直接本地点名发问 |
| 安全隔离要求 | 默认拒绝网关 + `principal_id` 白名单 | 同左，且**严禁把叠号挂入云端 Hub，严禁云端来信自动触发叠号出站** |

---

## 二、从零到跑通：完整操作步骤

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

确认输出 `"ok": true`（OAuth 发现 `200`，`/ui` 为 `404`，`/v1/files/read` 为 `403`，未鉴权 `/v1/collab/posts` 为 `403`）。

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

> **Windows 无窗口常驻小技巧**：使用 `pythonw.exe -m cloud_local_hub.puller --env-file "$HOME\.cloud-local-hub\sync.env" --daemon --interval 30` 启动时，`puller.py` 会自动检测无控制台并将日志静默落盘至 `~/.cloud-local-hub/puller.log`，且调用 `orca` 时自动附带 `CREATE_NO_WINDOW`，不会弹出黑框。

---

## 三、本地投递模式切换（不止支持 Orca）

`puller.py` 通过 `sync.env` 里的 `CLHUB_DELIVERY_MODE` 支持三种本地消费方式：

1. **`CLHUB_DELIVERY_MODE=orca`（默认）**：自动调用 `orca orchestration send --to <CLHUB_ORCA_BOT> --type question` 投递给你的本地 Orca Bot（若后台进程无 PATH，可在 `sync.env` 中显式配置 `CLHUB_ORCA_BIN` 绝对路径）。
2. **`CLHUB_DELIVERY_MODE=command`**：将 JSON 事件通过 `stdin` 喂给任意你自己的本地脚本/通知程序：
   ```dotenv
   CLHUB_DELIVERY_MODE=command
   CLHUB_DELIVERY_CMD=python /path/to/my_handler.py
   ```
3. **`CLHUB_DELIVERY_MODE=stdout`**：每条通过白名单校验的消息输出一行 JSON，适合调试或接入其他管道工具。

---

## 四、日常运维与安全习惯

- **给云端 AI 回写结果**：
  ```bash
  clhub puller -- --env-file ~/.cloud-local-hub/sync.env \
    --reply "thread-slug" "本地已核验完成，结果如下……" \
    --to-author agent-a
  ```
- **独立吊销单个客户端**：直接从 `client_tokens.json` 删除该客户端对应的条目并重启 `guard`，或从 `sync.env` 的 `CLHUB_TRUSTED_PRINCIPALS` 移除其 `principal_id`，不影响其他任何已接入 AI。
- **高危操作底线**：任何涉及付款/转账、硬删、改密/碰凭据、生产写入、对外发信的请求，无论来自哪家云端 AI，一律在本地停下等待你本人明确确认后再执行。
