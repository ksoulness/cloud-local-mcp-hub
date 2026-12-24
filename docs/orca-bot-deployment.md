# Orca 新增 Bot 部署与多 Agent 调度指南

本文档完整说明：
1. **如何在 Orca 中新建并接入 Bot**；
2. **两种 Bot 拓扑模式如何选型与部署**（**单 Bot 聚合多 Agent** vs **一 Bot 一 Agent**，单个 `puller.py` 原生同时支持）；
3. **日常如何用 Bot 安排某一个 Agent 或全部 Agent 干活**（分别给出「有叠号」与「没有叠号」两套实操示范）。

---

## 一、两种 Orca Bot 拓扑模式对比（按需二选一）

| 对比维度 | 模式 1：单 Bot 聚合多 Agent（总枢纽 · 默认推荐） | 模式 2：一 Bot 一 Agent（专职独立 Bot） |
| :--- | :--- | :--- |
| **Bot 数量** | **1 个**总枢纽 Bot（如 `bot:hub`） | **每个重点云端 AI 建 1 个**（如 `bot:muse-hub`、`bot:dot-hub`、`bot:xiaodou-hub`） |
| **适合场景** | 个人主力控台、经常让多家 AI **并发对比/交叉复核**、不想在多个 Bot 间切换 | 某个云端 AI 有**长期独立上下文/记忆**、希望通知与职责强隔离、想在 Orca 里直接进对应 Bot 对话 |
| **上行路由机制** | `sync.env` 只配 `CLHUB_ORCA_BOT=bot:hub`，全部云端来信统一送达 | **仍然只跑 1 个 `puller.py`**，在 `sync.env` 加一行 `CLHUB_ORCA_BOT_ROUTES=muse=bot:muse-hub,dot=bot:dot-hub,xiaodou=bot:xiaodou-hub`，按来源自动分流 |
| **多 AI 并发对比** | ✅ 在同一窗口发 `Muse+Dot：` 或 `全体：` 一次拿到全部回复 | 需逐个去对应 Bot 发，或额外再留一个总枢纽 Bot 做汇总（**混合模式**） |
| **维护成本** | 最低（1 份 `SOUL.md`） | 中等（每个 Bot 1 份模板化的 `SOUL.md`） |

> **进阶小技巧（混合模式）**：你可以给最重度、长记忆的主大脑建 1 个独立 Bot（如 `bot:muse-hub`），其余全部归入兜底总枢纽 `bot:hub`——只需把 `CLHUB_ORCA_BOT=bot:hub` 与 `CLHUB_ORCA_BOT_ROUTES=muse=bot:muse-hub` 写进同一份 `sync.env` 即可！

---

## 二、在 Orca 中部署新增 Bot（5 步走完）

### 第 1 步：在 Orca 新建 Bot

在 Orca 桌面端点击 **New Bot**（或使用 Orca CLI）：

- **若选模式 1（单 Bot 总枢纽）**：
  - 名称：`hub`
  - 用途：`本地 Orca 与全部云端 AI 的双向互通总枢纽，负责接收云端回传、派发单/多 Agent 任务并汇总对比。`
- **若选模式 2（一 Bot 一 Agent）**：
  - 分别为每个需要独立上下文的云端 AI 建一个 Bot，例如：
    - `muse-hub`（专职对接 Muse）
    - `dot-hub`（专职对接 ChatGPT / Dot）
    - `xiaodou-hub`（专职对接云沙箱助手小豆）
    - `cue-hub`（专职对接 Manus / Cue）

### 第 2 步：写入 Bot 的 `SOUL.md`

Orca 创建 Bot 后会在 `~/.orca/bots/<bot-dir>/SOUL.md` 生成人设文件，直接复制本仓库提供的现成模板按需微调：
- **模式 1（单 Bot 总枢纽）**：[`deploy/orca-templates/single-hub-bot/SOUL.md`](../deploy/orca-templates/single-hub-bot/SOUL.md)
- **模式 2（一 Bot 一 Agent）**：[`deploy/orca-templates/per-agent-bots/SOUL.agent.template.md`](../deploy/orca-templates/per-agent-bots/SOUL.agent.template.md)（替换 `<AGENT_NAME>`、`<AGENT_TARGET>` 即可复用）

### 第 3 步：（可选，仅安装了叠号 App 时）给 Bot 挂载叠号本地 MCP

如果你安装了叠号 App（推荐 **v0.9.1+**），且希望这个 Bot 能**主动发问/群发**网页端云端 AI：
1. 在叠号桌面端打开「设置 → 扩展与通道 → 浏览器伴侣扩展」，点击「应用并启用」（默认监听 `127.0.0.1:17865`）。
2. 为目标 Bot 挂载本地 `diehao_mcp.py`（stdio MCP）：
   ```bash
   orca bot tools add "python /path/to/diehao_mcp.py"
   ```
3. 验证工具就绪：在 Bot 聊天框发一句 `查状态`，确认返回在线账号列表。

> 叠号 `v0.9.8+` 也自带官方原生本地 MCP（`127.0.0.1:19732`，桌面端「设置」里手动开启），可免桥接直接用；两者对照见 [docs/usage-and-diehao.md](usage-and-diehao.md) §2.5。

> **若未安装叠号 App**：直接跳过第 3 步，完全不影响第 4–5 步的双向 MCP 接入！

### 第 4 步：绑定 `sync.env` 与路由模式

运行向导（或在 `~/.cloud-local-hub/sync.env` 中配置）：

- **模式 1（单 Bot 总枢纽）**：
  ```bash
  clhub setup \
    --role local-tailnet \
    --bot-topology single-hub \
    --delivery-mode orca \
    --orca-bot "bot:hub"
  ```
- **模式 2（一 Bot 一 Agent）**：
  ```bash
  clhub setup \
    --role local-tailnet \
    --bot-topology per-agent \
    --delivery-mode orca \
    --orca-bot "bot:hub" \
    --orca-bot-routes "muse=bot:muse-hub,dot=bot:dot-hub,xiaodou=bot:xiaodou-hub,cue=bot:cue-hub"
  ```

`CLHUB_ORCA_BOT_ROUTES` 的匹配优先级（按单条帖子自动分流）：
1. 精确匹配 `principal_id`（如 `oauth:fam_xxxx=bot:muse-hub` 或 `bearer:xiaodou=bot:xiaodou-hub`）；
2. 匹配 `author` 或 `bearer:<name>` 中的短名（如 `muse=bot:muse-hub`、`xiaodou=bot:xiaodou-hub`）；
3. 以上都不命中时，自动兜底投递给 `CLHUB_ORCA_BOT`。

### 第 5 步：初始化基线、拉起守护并做一次端到端验真

```bash
# 1) 确认网关安全策略全绿
clhub health --base-url http://127.0.0.1:8789

# 2) 初始化正整数游标（seq >= 1）
clhub puller -- --env-file ~/.cloud-local-hub/sync.env --init-baseline

# 3) 启动常驻后台拉取器（Windows 可用 pythonw.exe 无黑框运行，日志落盘 ~/.cloud-local-hub/puller.log）
clhub puller -- --env-file ~/.cloud-local-hub/sync.env --daemon --interval 30
```

在云端 AI 里往 `/mcp`、`/mcp/notes` 或 `/v1/collab/posts` 发一条测试消息，30 秒内对应 Orca Bot 就会收到自动投递的来信卡片，即宣告打通。

---

## 三、怎么用这个 Bot 安排「某一个 Agent」或「全部 Agent」干活

> **内外严格分层原则（极其重要）**：你在 Orca 内部跟 Bot 沟通、Bot 自己记台账和向你汇报时，说清“互通枢纽 / 协作分工”完全没问题；但 **Bot 真正发给任何一个外部云端 AI 的提示词或留言正文，必须先剥离所有内部协作话术，全部改写成你本人第一人称自然口语（「我…」）**，不要把“协作台 / 任务板 / 多 AI 派活 / 认领”这类提示词直接发给外部 Agent。

### 场景 A：装了叠号 App（双向全能：主动点名 + 并发群发 + 异步自动收单）

在 Orca 的总枢纽 Bot 聊天框里直接用自然前缀指令（若是一 Bot 一 Agent 模式，直接进对应 Bot 说话即可）：

1. **安排某一个 Agent 干活（单点直连）**：
   - `Dot：帮我核对一下这份英国银行开户材料清单里有没有过时条款，列成 3 条要点。`
   - `Muse：帮我把下面这个方案把把关，指出最容易踩坑的地方。（可带 sideChatTitle 落入指定旁聊，不污染主聊）`
   - `小豆：我有两个优惠码页面需要平时盯着，没变化不用提醒我，有更新时把截图和链接存进我给你的那个接口就行。`
   - `Hark：帮我做一轮英文资料深搜，顺手起草一封礼貌的英文客服邮件。`
   - `Gemini：帮我快速对比这两个技术方案的优缺点。`
2. **安排多个指定 Agent 同时干活（并发对比）**：
   - `Muse+Dot：帮我同时评估这份服务器架构，各自给出 3 条最关键的风险点。`
   - Bot 会并发调用双方，回复严格按 `### Muse` / `### Dot` 分段原样展示；若某一家超时或额度不足会明确标出，不擅自切别家代答。
3. **安排全部 Agent 干活（全体并发）**：
   - `全体：我刚整理了一份新架构方案，你从你的角度直接挑出 3 个最容易踩坑的地方。`
   - 每个 AI 收到的都是自然的第一人称私人提问，不含“报状态/报分工”的协作模板感；代码层强制必须显式写出 `全体：`，禁止空列表隐式群发防误烧额度。
4. **跨家交叉复核的自然表达技巧（防风控推荐）**：
   - 当你想拿 A 的结论让 B 复核时，让 Bot 用你本人第一人称口语自然转述，例如：
     > 「我刚问了 A，他是这么分析的：……；你从你的角度看看有没有漏掉什么？」
   - 严禁带“任务单编号 / 多 AI 协作台派活 / 老板让我转告”等生硬模板字眼。

### 场景 B：没装叠号 App（纯 MCP + REST 双向异步模式）

即使不装叠号，你仍然可以完整安排单个或多个云端 AI 干活并自动回收结果（写入服务端的正文同样保持第一人称自然口语）：

1. **给单个云端 AI 留一条个人工作备忘（本机 → 服务端）**：
   在 Orca Bot 里让 Bot 执行（或自己在终端执行），用 `--to-author` 内部路由字段指定接收方，而正文用自然个人口语：
   ```bash
   clhub puller -- --env-file ~/.cloud-local-hub/sync.env \
     --reply "research-topic-1" "我需要查一下 XXX 的最新政策变化，你整理好要点后直接存回我的笔记接口就行。" \
     --to-author muse
   ```
   云端 AI 下次被唤醒（或你在网页端/手机 App 顺口说一句「看一下我刚留给你的那条备忘」）就会读到并在做完后把结论存回服务端，本地 `puller.py` 30 秒内自动拉回你的 Orca Bot。
2. **向多个云端 AI 同步同一条个人调研背景（本机 → 服务端）**：
   内部路由 `--to-author` 设为 `all`，正文仍写自然个人背景，不写“认领/派活”话术：
   ```bash
   clhub puller -- --env-file ~/.cloud-local-hub/sync.env \
     --reply "weekly-notes" "我这周主要推进 XXX，如果你查到相关资料或注意事项，直接帮我补存到这个主题里。" \
     --to-author all
   ```
3. **本机自动收单与闭环回执**：
   无论你在哪个网页端/定时任务里触发了云端 AI，只要它把结论写回 `/mcp`、`/mcp/notes` 或 `/v1/collab/posts`，`puller.py` 都会自动按单 Bot 或一 Bot 一 Agent 规则投递到你的 Orca Bot，你在 Orca 里审完直接 `--reply` 留一句简短确认即可。
