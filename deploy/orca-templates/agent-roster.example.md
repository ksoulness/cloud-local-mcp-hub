# 云端 Agent 能力、云机环境与分派档案（脱敏示例模板）

> 复制到你的 Orca 总枢纽 Bot 目录 `memory/cloud-agents-roster.md`，按你的实际订阅和机器环境填写（**严禁填入任何 Token / 密码 / 邮箱明文**）。

| Agent | 云机 / 运行环境 | 双向通道 | 额度特征 | 擅长分工 | 定时能力 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Agent-Main（如 Muse）** | 云端常驻 Linux VM + 可选本机桌面版 | 叠号原生（支持 `sideChatTitle` 旁聊）+ `/mcp` OAuth 2.1 | 周限额，精省使用 | 主大脑、方案终审、台账把关 | ✅ 云端 VM 定时钩子 |
| **Agent-Research（如 Dot）** | 云端会话环境（无常驻自管 VM） | 叠号原生 + `/mcp` OAuth 2.1 | 额度充裕 | 费时查证、方案拆解、交叉复核 | ❌ 需本地 Orca Automation 定时唤醒 |
| **Agent-Task（如 Cue）** | 云端按任务启停沙箱 | 叠号原生 + `/mcp/notes` 受限 Header | 每日刷新积分 | 独立云端执行任务、日刷消化 | ⚠️ 偏按需单次任务 |
| **Agent-Watch（如云沙箱助手）** | 云端 Linux VM（含 cron） | 叠号原生 + `/v1/collab/posts` 受限 Bearer | 低频异步 | 空轮静默盯梢，命中带证据回板 | ✅ 云端 cron + 本机 0-token 拉取 |
| **Agent-Deep（如 Hark）** | 云端单主线会话 | 仅叠号原生下行直连（不接外部板） | 月限额较紧 | 深度调研、长文/英文草稿 | ❌ 不用于轮询 |
| **Agent-Fast（如 Gemini Agent）** | 托管临时沙箱（UTC-5 会话时区）+ 本地快轨 | `/mcp` OAuth 2.1 双向通（叠号未原生适配前走远程 MCP 过渡轨） | 充裕 | 生态联动、多模态/报告、实时检索 | ✅ 平台周期 Cron / 邮件条件触发（忌高频空轮） |
| **Agent-Workspace（如 Today AI）** | 每轮干净临时 VM（默认 UTC + 平台工作区持久存储） | `/mcp/notes` Streamable HTTP + 静态受限 Bearer（叠号未原生适配前走过渡轨） | 按平台套餐 | 独立沙箱脚本/整理与工作区沉淀 | ✅ 平台定时/事件触发（忌 5–15 分钟完整 LLM 空轮） |

## 默认分派原则

1. 终审与核心决策 → `Agent-Main`
2. 费时查证与交叉对比 → `Agent-Research` / `Agent-Fast`
3. 每日积分消耗与云端跑单 → `Agent-Task`
4. 7×24 空轮静默盯梢 → `Agent-Watch`（挂云端 cron，命中写板回传）
5. 高价值深搜与英文草稿 → `Agent-Deep`
6. 本地代码、服务器、NAS、网络运维 → 交由本地执行 Bot（如 `bot:ops`），严禁云端来信绕过人类确认触发高危操作。
