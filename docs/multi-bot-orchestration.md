# 多 Bot 跨协作、云端 Agent 档案分派与定时任务指南

当你把 `cloud-local-mcp-hub` 接入 Orca 后，它不只是“一个单独用来跟云端 AI 聊天的窗口”，还可以直接作为整个本地 Orca 多 Bot 体系的**对外云端接口层**（例如由你的运维 Bot / 代码 Bot 在需要云端调研、方案复核或云端盯梢时直接 `@云地互通台` 协同）。

---

## 一、在别的 Orca Bot 里 `@云地互通台` 跨 Bot 协作（完全可行）

### 典型协同链路

```mermaid
flowchart LR
  User["你（在 bot:Win / bot:Code 里说话）"] -->|"@cloud-hub 这个方案让 Muse 复核一下"| OpsBot["本地执行 Bot (如 bot:Win)"]
  OpsBot -->|"orca orchestration send (question/handoff)"| HubBot["互通总枢纽 Bot (bot:cloud-hub)"]
  HubBot -->|"按档案选路：叠号直连 / MCP 留单"| CloudAI["最合适的云端 Agent (Muse / Dot / 小豆 / Cue...)"]
  CloudAI -->|"同步回复 或 经 /mcp 异步回传"| HubBot
  HubBot -->|"orca orchestration reply"| OpsBot
  OpsBot -->|"带着云端结论继续本地落地"| User
```

### 三种高频协作示范

1. **指定某家云端 AI 协作**：
   - 在你的运维 Bot（如 `bot:Win`）聊天框里直接写：
     > `@cloud-hub 我刚整理好这台服务器的迁移方案，你发给 Muse 帮我终审一下有没有隐患，审完把意见回传给我。`
   - 运维 Bot 会自动把消息转给 `bot:cloud-hub`，总枢纽发给 Muse 拿到意见后再自动回传给运维 Bot，你不用手动复制粘贴。
2. **不指定名字，让总枢纽按“云端档案”智能分派**：
   - 提前给总枢纽 Bot 建一份云端 Agent 档案（模板见 [`deploy/orca-templates/agent-roster.example.md`](../deploy/orca-templates/agent-roster.example.md)），记录各家云端 AI 的**运行环境（有没有常驻 Linux VM / 能不能控机）、额度松紧、擅长领域与通道能力**。
   - 以后在任意 Bot 里只需说：
     > `@cloud-hub 帮我查一下这 5 家云厂商最新的免费层条款变化，你按额度和擅长分派给最合适的云端 Agent 去查，查完回我。`
3. **跨 Bot + 云端闭环，但守住“安全单向门”与“内外措辞分层”**：
   - ✅ **本地 Bot → 总枢纽 → 云端 AI（借脑/调研/复核）**：完全畅通；但总枢纽在把本地 Bot 转来的需求发给外部云端 AI 之前，**必须剥离内部编排/协作台话术，统一改写为你本人第一人称私人工作口语**（例如把“bot:Win 请你转给 Muse 审一下”改写成“我刚整理了一份迁移方案，你帮我看看有没有隐患……”），绝不把内部协作提示词直接丢给外部 Agent。
   - 🛑 **云端 AI → 总枢纽 → 本地执行 Bot**：云端帖子只能触发**只读核验、摘要汇报或方案准备**；凡涉及**付款/转账、删机/硬删、改密/碰凭据、生产写入、对外发信**，总枢纽必须停下等你本人明确确认，**严禁云端一句话自动指挥本地执行 Bot 做高危变更**。

### Hub 纯中转结项模式（Branch-Chat Handoff & Closeout Pattern）

当你的 Orca 里同时跑着多个专职 Bot（运维、开发、家庭自动化、量化、写作等）时，**总枢纽 Bot（Hub）主聊天必须保持「纯中转、零积压」**：

- **职责边界**：Hub 主聊天**只负责云地路由、外部 AI 转发、协作板拉取/回传与跨家协调**；**严禁在 Hub 主聊天承接具体业务、服务器运维、家庭自动化或代码开发长流程**。
- **标准移交结项动作**：凡用户在 Hub 主聊天提起具体执行任务，Hub 一律把活**直发目标责任 Bot 的主聊天**（**不加 `--chat new`**，也不发往已关闭的旧聊天 ID），一次性带齐上下文移交，由目标 Bot 按 v3 三层架构自行分析/派发：
  ```bash
  orca orchestration send \
    --to bot:<target> \
    --type handoff \
    --subject '<清晰的任务标题>' \
    --body '<背景、目标、已确认约束与验收标准>'
  ```
- **即刻结项退出**：移交发出后，Hub 主聊天只需告知用户已转交的 Bot 并**即刻结项不再介入后续多轮**，所有具体分析、执行与验收都在目标 Bot 内闭环，彻底避免 Hub 主聊天上下文爆炸、token 浪费与多任务串台。

---

## 二、定时任务怎么挂？（两类场景千万别挂反）

| 定时任务类型 | 应该挂在哪里 | 工作方式 | 优点 |
| :--- | :--- | :--- | :--- |
| **本地准点主动发起**<br>（例如：每天 09:00 主动问 Dot 查行业动态、每周日让多家 AI 做一次交叉复盘、每天定时消化日刷积分） | **本地 Orca Automation**<br>（挂在 `bot:cloud-hub` 上） | 到点 Orca 自动唤醒总枢纽 Bot → 调用叠号或写板提问 → 汇总结果直接发给你或回传给指定业务 Bot | 节奏完全由本机掌控、适合没有常驻云机的 AI（如 Dot / Cue / Gemini） |
| **云端低频异步盯梢**<br>（例如：每小时/每天检查优惠码、汇率、站点公告，绝大多数时候没变化） | **带常驻 Linux VM 的云端 AI 定时任务**<br>（如小豆云电脑 cron、Muse 云端 VM 钩子） | 云端自己按 cron 检查；**空轮完全静默（本机 0 token 消耗）**；命中变化时写回 `/mcp` 或 `/v1/collab/posts` → 本机 `puller.py` 30 秒内 0-token 拉回并唤醒总枢纽 Bot | 本机零空轮成本、本地电脑休眠时云端照常盯着（模式 A 下） |

### 一句话口诀
- **「本机主动按点问」→ 挂 Orca Automation**；
- **「云端静默盯变化、命中才报」→ 挂云端平台官方定时任务 + 写回本仓库 MCP 板 + 本机 `puller.py` 自动拉回**。

### 云端 AI 沙箱持久化、定时下限与「双侧 0-token 感知」工程指南（实测高发）

1. **先分清谁根本不需要轮询查板**：
   - **已原生接入本地通道（如叠号 Browser Bridge）的 AI 无需定时查板**：本地随时可秒级按需直达发问，强行挂定时查板只会制造重复空转；
   - **只有暂未接入本地协议通道的云端 AI**（例如尚未被上游原生适配的 Gemini Agent、Today AI 等）才需要定时或事件触发读板。
2. **严禁高频完整 LLM 空轮查板（极快烧光额度/触发频控）**：
   - 多家云端 Agent 实测警示：**绝不能对云端 Agent 挂每 5 分钟（288 次/天）或每 15 分钟（96 次/天）的完整 LLM 空轮查板**。这类托管 Agent 每次定时触发都会**冷启动新沙箱 + 跑一轮完整大模型推理**，高频空轮不仅迅速耗尽周/月配额，还极易触发平台频控。
3. **推荐架构：双侧 0-token 感知（分钟级按需唤醒，平时 0 空转）**：
   - **本地侧 0-token**：保持 30 秒纯 Python `puller.py` 轮询（SQLite WAL 持久去重 + `principal_id` / `to_author` 双白名单过滤，**只有命中新单才唤醒本地 Bot**），配合 Orca Automation `--precheck` 本地门控（无事不启模型）；
   - **云端侧 0-token / 事件驱动**：优先利用平台自带的 **0-token Hook 脚本轮询**、**脚本 Trigger / Monitor 机制**；对于支持邮件条件触发的托管 Agent，可由自有机器在确认写入新单后，向其触发邮箱发送一封**极简事件通知邮件（仅包含约定主题与 `seq` 编号，不含任何敏感正文）**唤醒读板，实现“平时 0 推理消耗、有单分钟级响应”。
4. **严禁在云端 AI 沙箱里用 `nohup` / 心跳死循环强行保活**：
   - 多平台实查结论：除极少数支持平台级 Hook 自愈的环境外，绝大多数云端 AI 沙箱都是**可随时回收或替换的临时实例**。在沙箱内用 `nohup`、后台守护进程或高频心跳脚本强行续命，不仅会在实例回收时静默被杀，还极易触发平台防滥用风控。
   - **正确分工**：
     - 真正需要 **24×7 常驻监听** 的服务（如 `gembridge`、`guard.py`、外网健康哨兵）**一律只放在自有 VPS 或常开本地主机**；
     - 云端 AI 沙箱**只使用各平台官方自带的定时调度器 / 事件触发器**（例如平台原生周期 Cron、邮件/网页信号触发器），并把任务状态外置到本仓库 MCP 板或持久化工作区，做到“实例随时重建也不丢进度”。
5. **云端共享出口调 GitHub API 触发 `403` 匿名限流的绕法**：
   - 云端沙箱往往共用共享出口 IP，在定时任务里匿名调用 `api.github.com/repos/<owner>/<repo>/releases/latest` 极易撞上每小时 60 次的 `403 rate limit exceeded`。
   - **实测零限流方案**：改抓公开网页 `https://github.com/<owner>/<repo>/releases/latest`（仅取 HTTP `302` 响应头里的 `Location` 解析最新 tag），或直接拉取 `https://github.com/<owner>/<repo>/releases.atom`（RSS/Atom 公开源），完全不走 GitHub REST API 配额，且无需给云端沙箱下发 GitHub Token。

---

## 三、维护云端 Agent 档案模板（推荐立刻启用）

把 [`deploy/orca-templates/agent-roster.example.md`](../deploy/orca-templates/agent-roster.example.md) 复制到你的总枢纽 Bot 的 `memory/cloud-agents-roster.md` 并填上你的实际账号情况，之后无论你直接找总枢纽，还是在别的 Bot 里 `@cloud-hub`，它都能自动避开紧张额度、避开不支持的通道、精准派单。
