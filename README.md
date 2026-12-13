<div align="center">

# geminidock-win

**把 Windows 官方 Gemini 桌面端（任务模式）变成零抢焦、零凭证提取的后台 CLI & MCP 子代理**

面向 **Antigravity · Claude Code · Codex · Cursor** 的异步算力卸载桥接

[![Release](https://img.shields.io/github/v/release/PAImouxing/geminidock-win?style=flat-square&color=blue)](https://github.com/PAImouxing/geminidock-win/releases)
[![Windows CI](https://img.shields.io/github/actions/workflow/status/PAImouxing/geminidock-win/ci.yml?style=flat-square&label=Windows%20CI)](https://github.com/PAImouxing/geminidock-win/actions/workflows/ci.yml)
[![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11%20x64-0078D6?style=flat-square)](https://github.com/PAImouxing/geminidock-win)
[![Python](https://img.shields.io/badge/Python-3.9%2B%20%28Zero%20Deps%29-3776AB?style=flat-square)](https://www.python.org/)
[![MCP](https://img.shields.io/badge/MCP-Stdio%20JSON--RPC-orange?style=flat-square)](https://modelcontextprotocol.io)
[![License: MIT](https://img.shields.io/badge/License-MIT-green?style=flat-square)](LICENSE)

**简体中文** · [English](README.en.md) · [AI 自动安装手册](docs/AGENT_SETUP.md) · [Releases](https://github.com/PAImouxing/geminidock-win/releases)

</div>

---

把边界清晰的编码、补单测、写文档、看 `git diff` 派给本机虚拟桌面 2 后台挂着的官方 `Gemini.exe` 去跑，主控工具继续处理主线；跑完结果落在 `.gemini-task/`，附带自动 `git diff` 越权审计，主控直接审 diff 收口。**不抓 Cookie，不反代接口，不抢鼠标焦点，不切桌面，不动剪贴板。**

> [!IMPORTANT]
> **平台范围**：仅面向 **Windows 10 / 11 (x64)** 与官方 [Gemini Windows 桌面端](https://gemini.google/desktop)（需已登录且界面支持「任务 / Task」模式）。macOS 用户请使用原版 [hejingzhouai/geminidock](https://github.com/hejingzhouai/geminidock)。

## 核心特性

- **真·零抢焦后台操控**：原生 `CUIAutomation8`（`IUIAutomation2.AutoSetFocus = 0`），窗口留在虚拟桌面 2，填词/切模式/点按钮全程不打断桌面 1 工作；内置 20s 久置白屏冷重载自愈与对话→任务模式自动切换。
- **异步派发 + 单窗口并发隔离**：`no_wait: true` 启动独立后台 Watcher 盯盘 `result.md`，同仓写码默认互斥防脏写，跨项目与只读评审可并发；支持 `followup(interrupt=true)` 急停纠偏与超时安全点停止。
- **确认卡分级自主审批**：命中「允许 / Allow once」等卡片自动暂停（退出码 `19`）；低风险卡支持主控带 `approved_by="agent"` 自主判断放行，高危操作（破坏性删除、`git push`、凭证、账单等）底层机械硬拦必须 `approved_by="human"`。
- **机械 `git diff` 验尸 + 零凭证红线**：派前记基线，交活自动查 `allowed_files` 越权、私自 `git commit`、`[REDACTED]` 泄漏（自动忽略 `__pycache__`/`.vitest` 等缓存产物）并给只读 `quality_warnings`；零预编译黑盒，本机编译 + CI 静态红线扫描。

## 30 秒上手：让 AI 帮着装

把下面这句话直接发给你的 Antigravity、Claude Code、Codex 或 Cursor：

```text
请阅读 https://raw.githubusercontent.com/PAImouxing/geminidock-win/main/docs/AGENT_SETUP.md 并按步骤在当前 Windows 电脑上帮我自动安装、编译和配置 GeminiDock-Win；遇到需要我手动操作的步骤时停下来一步步指导我。
```

它会自动跑完环境检测、克隆、本机编译、单元测试、MCP 注册和可选 GemBridge 安装；只有把 Gemini 拖到虚拟桌面 2、配对授权这类必须人工操作的步骤才会停下来提示。

## 工作架构

```mermaid
flowchart LR
    Host["Desktop 1: 主控 Agent<br/>(Antigravity / Claude / Codex / Cursor)"]
    MCP["mcp_server.py<br/>(Stdio JSON-RPC 2.0)"]
    Core["geminidock_win.py<br/>(内核互斥锁 · 异步 Watcher · 分级风控 · Diff 审计)"]
    UIA["gemini-uia-helper.exe<br/>(纯无状态 CUIAutomation8 · AutoSetFocus=0)"]
    Gem["Desktop 2: 官方 Gemini.exe<br/>(Task 模式 · 零抢焦后台运行)"]
    Bridge["可选: GemBridge Remote MCP<br/>(本地仓库安全读写 & 快照回滚)"]

    Host <-->|"MCP 工具调用"| MCP
    MCP <--> Core
    Core -->|"原子 UIA 原语"| UIA
    UIA -.->|"静默填词/读状态/点确认"| Gem
    Gem -.->|"读写代码 & result.md"| Bridge
```

- **不是反代，不碰凭证**：不抓包、不读浏览器 Cookie、不抽 OAuth Token、不经第三方中转，不绕过官方限流。
- **护号与理性使用**：默认内置 `4s` 最小发信间隔，命中验证码/登录墙/限流自动熔断冷却（退出码 `20`）；请按个人订阅正常低频节奏使用。

## 什么活适合派过去

Gemini 桌面端任务模式目前不能单独调节思考强度（effort），合理分工既省主力额度又避免返工：

| 适合派给 `geminidock-win` | 建议留在主力 Agent（Antigravity / Claude / Codex） |
| :--- | :--- |
| 单文件或明确白名单内的功能实现、局部改造、Bug 修复 | 跨多模块大型重构、从零搭复杂架构 |
| 补单元测试、类型标注、注释、文档整理 | 需要高思考强度的复杂竞态排障 |
| 传入 `git_diff_cwd` 做独立 Code Review（`mode="ui"`） | 需要宿主机联网/鉴权的命令（`npm install` / `git push` / `ssh`） |
| 仓内代码阅读、日志梳理、结构分析 | 需要强上下文连续性与精细审批的主线开发 |

## 实机运行效果

在虚拟桌面 2 展开挂着 `Gemini.exe`，桌面 1 运行零发送自检：

```text
> powershell -ExecutionPolicy Bypass -File .\doctor.ps1 -DryRunTest

[1] Checking Gemini.exe window, Task mode & health (read-only)...
{
  "ok": true,
  "in_other_virtual_desktop": true,
  "editor_placeholder": "描述任务",
  "is_task_mode": true,
  "busy": false,
  "gemini_memory_mb": 788.0,
  "safety": { "cooldown_active": false, "safety_state": "ok" },
  "helper_health": { "poll_median_ms": 110.0, "slow_warning": false },
  "available_skills": ["my-project-guard"]
}

[2] Running zero-submit --dry-run background dispatch test...
{
  "ok": true,
  "dry_run": true,
  "readback_len": 990,
  "send_button_ready": true,
  "foreground_unchanged": true,
  "cloaked_after": 2,
  "dispatch_ms": 389
}
Doctor Summary: PASS=10 WARN=0 FAIL=0
```

`foreground_unchanged: true` 表示前台窗口未受干扰，`cloaked_after: 2` 表示 Gemini 稳留在虚拟桌面 2。`--dry-run` 只填词校验发送按钮点亮并清空，绝不发送消息。

## 手动 4 步上手

**环境要求**：Windows 10/11 (x64) · 已登录官方 [Gemini Windows 桌面端](https://gemini.google/desktop) · Python 3.9+（仅标准库，零 `pip` 依赖）· 系统自带 `.NET Framework 4.x` `csc.exe` ·（可选）[GemBridge](https://github.com/mingzi206-gh/GemBridge)

### 1. 克隆、本机编译并跑单测

```powershell
git clone https://github.com/PAImouxing/geminidock-win.git "$env:USERPROFILE\.local\share\geminidock-win"
cd "$env:USERPROFILE\.local\share\geminidock-win"

powershell -ExecutionPolicy Bypass -File .\build.ps1
python .\test_geminidock_win.py
```

### 2. 注册 MCP 到宿主 Agent

自动探测本机 `python.exe` 绝对路径并备份 `.bak`，加 `-InstallSkill` 同时安装宿主 Skill 到 `~/.agents/skills/`（刻意避开 `~/.gemini/config/skills/` 防自举套娃）：

```powershell
# 支持: antigravity / cursor / claude / codex / all / print
powershell -ExecutionPolicy Bypass -File .\setup-agent.ps1 -Agent antigravity -InstallSkill
powershell -ExecutionPolicy Bypass -File .\setup-agent.ps1 -Agent codex -InstallSkill
```

完成后**完全退出并重启一次宿主客户端**使 MCP 生效。

### 3. 将 Gemini 挂在虚拟桌面 2 并干跑验收

1. 打开 `Gemini.exe` 并保持窗口**正常展开（不要最小化）**；
2. 按 `Win + Tab` 将其拖到「桌面 2」，自己切回「桌面 1」；
3. 运行零发送验收：

```powershell
powershell -ExecutionPolicy Bypass -File .\doctor.ps1 -DryRunTest
```

### 4. （可选）配对 GemBridge 实现本地仓库直接写盘

若当前 Windows 版 Gemini 桌面端未开放原生本地文件夹挂载，配合 [GemBridge](https://github.com/mingzi206-gh/GemBridge) 即可读写仓库（支持改前快照与 `.env`/`.ssh` 隔离）：
- 日常推荐 `--standard` 档位（允许文件读写与白名单单测，禁用自由终端）；
- 搭配免费 Tailscale Funnel 永久网址与 `gembridge service install` 开机静默自启，在 Gemini「自定义 → 关联应用」绑定一次长期有效；
- **切勿**在 GemBridge 的 MCP 聚合中反向启用 `geminidock-win`，避免套娃。

完整步骤与排错见 [docs/AGENT_SETUP.md](docs/AGENT_SETUP.md)。

## MCP 工具一览

支持 stdio JSON-RPC 2.0（换行与 `Content-Length` 双分帧）、`notifications/cancelled` 取消，所有只读工具均标注 `readOnlyHint: true`：

| 工具 | 只读 | 用途 | 关键参数 |
| :--- | :---: | :--- | :--- |
| `check` | 是 | 检查窗口、虚拟桌面、任务模式、内存、冷却态、Helper 延迟与可用 `gemini-skills` | 无 |
| `dispatch` | 否 | 派发任务（异步 Watcher、安全上下文打包、白名单审计、护栏装配、可选 2x 进展延寿） | `dir`, `brief_text`, `mode`, `allowed_files`, `skill_profiles`, `context_files`, `context_dirs`, `git_diff_cwd`, `git_diff_base`, `git_diff_staged`, `gembridge_hint`, `extend_on_progress`, `no_wait`, `wait_seconds`, `dry_run` |
| `status` | 是 | 列近期任务，或按 `task_id` 短长轮询（0~25s）进度、结果、确认卡与 `audit` | `task_id`, `wait_seconds`, `max_chars`, `all` |
| `approve` | 否 | 响应 `needs_approval` 确认卡（低风险支持 `approved_by="agent"`，高危硬拦仅限 `"human"`） | `task_id`, `button`, `user_confirmed`, `approved_by`, `reason`, `no_wait`, `wait_seconds` |
| `followup` | 否 | 原会话线程追问或急停纠偏（自动校验/切回原会话，`interrupt: true` 先停再发） | `task_id`, `text`, `interrupt`, `no_wait`, `wait_seconds`, `force_current_chat`, `dry_run` |
| `cancel` | 否 | 终止后台 Watcher 并在后台点击 Gemini 停止按钮 | `task_id` |
| `list_chats` | 是 | 列出侧边栏可见会话标题 | 无 |
| `read_chat` | 是 | 读取当前或指定标题会话的最新回复与确认卡状态 | `title`, `max_chars` |

> 上下文打包（`context_files` / `context_dirs` / `git_diff_cwd`）自动跳过 `.git`、`node_modules`、二进制与软链，硬拦截 `.env*`、`.ssh`、`*.pem`/`*.key`、`id_rsa`、`cookies`、`credentials.json`，并阻止 `-` 开头的 `git_diff_base` 参数注入。

---

<details>
<summary><b>命令行速查（CLI Quick Reference）</b></summary>

```powershell
# 状态 / 会话 / 读回复
python .\geminidock_win.py check
python .\geminidock_win.py list-chats
python .\geminidock_win.py read-chat

# 干跑校验 / 异步派发写码 / 派发 diff 评审
python .\geminidock_win.py dispatch --dir D:\repo\app --brief "补单元测试" --dry-run
python .\geminidock_win.py dispatch --dir D:\repo\app --brief "实现 xxx" --allowed-file src/foo.py --no-wait
python .\geminidock_win.py dispatch --dir D:\repo\app --brief "审一下这些改动" --mode ui --git-diff-cwd D:\repo\app --git-diff-base HEAD --no-wait

# 轮询 / 分级审批 / 急停纠偏 / 取消 / 解冷却
python .\geminidock_win.py status --task-id <id> --wait-seconds 20
python .\geminidock_win.py approve --task-id <id> --button 允许一次 --user-confirmed --approved-by human --no-wait
python .\geminidock_win.py followup --task-id <id> --text "改为使用 vitest" --interrupt --no-wait
python .\geminidock_win.py cancel --task-id <id>
python .\geminidock_win.py reset-cooldown
```

</details>

<details>
<summary><b>磁盘目录与状态文件布局</b></summary>

```text
<目标项目>/
└── .gemini-task/
    └── <task_id>/
        ├── prompt.txt       发给 Gemini 的完整任务书
        ├── context.md       上下文 > 24 KiB 时自动落盘，避免编辑器卡顿
        └── result.md        Gemini 写完后末行单独写 DONE

%LOCALAPPDATA%\geminidock-win\state\
├── tasks.json               任务状态、会话标题、审批审计与 diff 自检结果
├── safety.json              4s 发信间隔、冷却态、当前窗口归属任务 ID
├── helper_metrics.json      最近 50 次 helper 耗时与超时观测（只读告警，不自动重启）
└── logs\                    后台 watcher 日志（不污染目标项目仓库）
```

项目私有护栏规则可放进本仓库 `gemini-skills/*.md`（已被 `.gitignore` 忽略），`check` 会列出 `available_skills`，`dispatch` 传 `skill_profiles` 自动零主控 Token 装配。

</details>

<details>
<summary><b>常见问题（FAQ）</b></summary>

1. **为什么不能最小化 `Gemini.exe`？** Chromium/Electron 最小化会挂起渲染树导致 UIA 失效。保持展开拖到虚拟桌面 2（`Win + Tab`）即可既隐藏又在线。
2. **久置桌面 2 白屏或重载回对话模式怎么办？** `v2.3.0+` 内置 20s 零抢焦冷重载等待（`WM_NULL` 轻唤醒）并自动从「对话」切回「任务」模式，无需人工切桌面。
3. **可以同时派多个任务吗？** 跨项目写码与只读 `mode="ui"` 评审支持连续 `no_wait: true` 并发；同一目录默认写互斥（防脏写），同仓并行请用独立 `git worktree`。
4. **中途弹出确认卡会卡死吗？** 不会。检测到按钮卡片立刻暂停（退出码 `19`）并做风险分级：低风险可由主控自主带 `approved_by="agent"` 放行，高危操作强制人工批准（`approved_by="human"`）。
5. **用久了变慢怎么办？** `check` 汇报 `gemini_memory_mb`（超 2048 MB 提示 `memory_warning: true`）与 `helper_health.poll_median_ms`，空闲时重启一次 `Gemini.exe` 即可恢复。

</details>

<details>
<summary><b>退出码与故障排查速查表</b></summary>

| 退出码 | 常见原因 | 处理方式 |
| :--- | :--- | :--- |
| **`11`** | 未启动 `Gemini.exe` 或被最小化 | 恢复窗口展开，留在虚拟桌面 2 勿点最小化 |
| **`12`** | 窗口停在设置/非输入页，无法确认进入任务模式 | 切回 Gemini 主界面后重跑 `doctor.ps1` |
| **`14`** | 找不到输入框、提交未触发或 `followup` 未找到原会话 | 跑 `python geminidock_win.py dump` 诊断；确认发当前会话可传 `force_current_chat: true` |
| **`16`** | 生成提前停止且 `result.md` 末行无 `DONE` | 审阅 `result.md` 与 `ui_tail`，用 `followup` 续尾 |
| **`18`** | 窗口正忙，或同目录已有写码任务运行 | 查 `status` 等待结束、改 `git worktree` 或只读 `mode="ui"` |
| **`19`** | 命中确认卡暂停（`needs_approval`） | 低风险由主控评估带 `approved_by="agent"` 放行；高危先问人再带 `approved_by="human"` |
| **`20`** | 命中验证码/登录墙/限流冷却（`blocked_safety`） | 人工在桌面端处理后运行 `python geminidock_win.py reset-cooldown` |
| **`124`** | 超时（已安全尝试点击停止） | 改用 `no_wait: true` + `status(wait_seconds=20)`，长任务可按需开 `extend_on_progress: true` |

</details>

---

## 安全与隐私边界

- **定位与合规声明**：本项目仅定位为**单用户本机个人低频辅助 / 无障碍工作流工具**，内置单窗互斥、随机人类发送抖动（默认 4–9s）、单日派发软提醒与验证码冷却熔断。**明确禁止多号池化、凭证提取、商业代理转发或任何绕过平台服务条款（ToS）的滥用行为**；高频程序化或商业闭源自动化请使用官方 **Gemini API / Vertex AI**。
- **纯本地、零遥测、零凭证提取**：不外传任何配置与凭证，结果回执与日志自动脱敏常见 Cookie/Token；单元测试与 CI 内置源码静态扫描，硬禁止抢焦 API 与凭证路径访问。
- **分级确认卡硬护栏**：底层 C# 仅允许点击白名单按钮文本，Python/MCP 双层强制 `user_confirmed: true` 并对高危卡片硬拒 `approved_by="agent"`。
- **代码仓库围栏与轨迹审计**：默认任务书禁止 `git commit`、`git push`、`rm -rf` 与写入 `[REDACTED]`，交活自动机械核查 `git diff` 并可选关联本地 GemBridge 审计轨迹检查敏感路径访问。

## 致谢与许可

- 致谢 [hejingzhouai/geminidock](https://github.com/hejingzhouai/geminidock)（macOS 原版理念与 `.gemini-task` 交接约定）与 [mingzi206-gh/GemBridge](https://github.com/mingzi206-gh/GemBridge)（本地仓库 Remote MCP 网关与快照思路）。
- 本项目基于 [MIT License](LICENSE) 开源。
