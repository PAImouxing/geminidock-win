**简体中文** | [English](README.en.md)

# geminidock-win

把 Windows 版官方 Gemini 桌面端（任务模式）封装成后台 CLI 和 Stdio MCP 工具，给 Antigravity、Claude Code、Codex、Cursor 干活。

把边界清晰的编码、补单测、写文档、看 `git diff` 派给本机已登录的 Gemini 桌面端去跑，主控工具继续干别的；跑完后结果落在 `.gemini-task/` 里，主控直接审 `git diff` 收口。不抓 Cookie，不反代接口，也不抢鼠标、不切桌面、不动剪贴板。

> [!IMPORTANT]
> **平台范围**：本项目只面向 **Windows 10 / 11 (x64)** 和官方 [Gemini Windows 桌面端](https://gemini.google/desktop)（需已登录且界面有「任务 / Task」模式）。macOS 用户请直接用原版 [hejingzhouai/geminidock](https://github.com/hejingzhouai/geminidock)。

## 让 AI 帮着装

不想手动敲命令，直接把下面这句话发给你的 Antigravity、Claude Code、Codex 或 Cursor：

```text
请阅读 https://raw.githubusercontent.com/PAImouxing/geminidock-win/main/docs/AGENT_SETUP.md 并按步骤在当前 Windows 电脑上帮我自动安装、编译和配置 GeminiDock-Win；遇到需要我手动操作的步骤时停下来一步步指导我。
```

它会自动跑完环境检查、克隆、本机编译、单元测试、MCP 注册和可选的 GemBridge 安装；只有把 Gemini 拖到虚拟桌面 2、配对授权这类需要你动手点的步骤才会停下来提示。

## 工作原理与风控边界

很多人看到这类工具第一反应是担心封号或者是不是反代。说清楚它做了什么、没做什么：

- **不是反代，不碰凭证**：不抓包、不读 Chrome Cookie、不抽 OAuth Token、不走第三方中转服务器，也不绕过官方限流。
- **纯本机 UI Automation 交互**：底层调用 Windows 原生 `CUIAutomation8`（`IUIAutomation2.AutoSetFocus = 0`），直接把任务书填进本机 `Gemini.exe` 的输入框并点击发送，全程不抬升窗口、不抢焦点、不动剪贴板。
- **风控与使用底线**：
  - 按个人订阅正常节奏低频使用，不要拿来多号轮切或 7×24 高频刷量；
  - 默认内置了 `4s` 最小发信间隔，界面出现验证码、登录墙或限流提示会自动停手冷却；
  - 本工具只做本地操作辅助，无法对第三方服务商后续的政策或风控规则变化作担保，请结合自身账号情况理性使用。

## 什么活适合派过去

Gemini 桌面端的任务模式目前不能单独调思考强度（effort），定位用对了很省主力额度，用错了反而增加返工：

| 适合派给 geminidock-win | 建议留在主力 Agent（Antigravity / Claude Code / Codex） |
| :--- | :--- |
| 单文件或明确白名单内的功能实现、局部改造、Bug 修复 | 跨多模块大型重构、从零搭复杂架构 |
| 补单元测试、类型标注、注释、文档整理 | 需要高思考强度的复杂竞态排障 |
| 传入 `git_diff_cwd` 做独立 Code Review | 需要宿主机联网/鉴权的命令（`npm install` / `git push` / `ssh`） |
| 仓内代码阅读、日志梳理、结构分析 | 需要强上下文连续性与精细审批的主线开发 |

## 跑起来是什么样

在虚拟桌面 2 展开挂着 `Gemini.exe`，桌面 1 运行自检：

```text
> powershell -ExecutionPolicy Bypass -File .\doctor.ps1 -DryRunTest

[1] Checking Gemini.exe window & Task mode (read-only)...
{
  "ok": true,
  "in_other_virtual_desktop": true,
  "editor_placeholder": "描述任务",
  "is_task_mode": true,
  "busy": false,
  "gemini_memory_mb": 732.5,
  "safety": { "cooldown_active": false, "safety_state": "ok" },
  "helper_health": { "poll_median_ms": 109.0, "slow_warning": false },
  "available_skills": ["coco-backend-guard", "coco-vitest-handoff"]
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

`foreground_unchanged: true` 表示前台窗口没动，`cloaked_after: 2` 表示 Gemini 还老实待在虚拟桌面 2。`--dry-run` 只填字确认发送按钮亮了再清空，不会真发消息。

## 为什么这样设计

1. **关掉 `AutoSetFocus`，不碰键鼠和剪贴板。** 常见的桌面脚本要么把窗口拉到前台，要么占剪贴板发 `Ctrl+V`，正在写代码时非常烦。把 `IUIAutomation2.AutoSetFocus` 设为 `0` 之后，填字、切模式、点按钮全在后台走，桌面 1 完全无感。
2. **派出去就返回，后台自己盯。** 以前同步等 15 分钟很容易撞上 MCP 客户端超时。现在 `no_wait: true` 会起一个独立的后台进程盯着 `result.md`，主控按需轮询 `status`；同一个仓库默认只允许一个写码任务在跑，跨项目和只读评审可以并发，后台进程不会误读别人窗口的状态；超时退场前若仍归属当前窗口会自动点击停止，避免后台空跑改仓。
3. **关键处一定停下来问人。** 界面弹出「要运行吗 / Allow once」这类确认卡时，后台直接暂停返回退出码 `19`，不会当成卡死乱催促；必须人确认后带着 `user_confirmed: true` 调 `approve` 才会点白名单按钮。
4. **交活不只信总结，做完扫一遍 `git diff`。** 派单前记下仓库的 `HEAD` 和脏文件基线，任务写完 `DONE` 后自动对照 `allowed_files` 白名单查有没有改出界、有没有偷偷 `git commit`、有没有把 `[REDACTED` 写进源码，同时附带纯只读的 `quality_warnings` 提示（绝不擅自删 `DONE` 循环重跑），交由主控决定是否 `followup`。
5. **不提交黑盒二进制，本机直接编译 + CI 静态防回归。** 仓库里只有纯 Python（3.9+ 标准库）和一个 C# 源文件，用 Windows 自带的 `.NET Framework 4.x` `csc.exe` 几秒编出来；单测与 Windows CI 内置源码静态扫描，硬禁止引入抢焦 API 与凭证路径访问。

## 环境前提

| 条件 | 说明 |
| :--- | :--- |
| **系统** | Windows 10 / 11 (x64) |
| **Gemini 桌面端** | 已安装并登录官方 [Gemini Windows 桌面端](https://gemini.google/desktop)，账号有「任务（Task）」模式 |
| **Python** | Python 3.9+（仅用标准库，零 `pip` 依赖） |
| **编译器** | Windows 自带 `C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe` |
| **本地读写桥接（可选）** | 想让 Gemini 直接改你本地仓库文件时，配合 [GemBridge](https://github.com/mingzi206-gh/GemBridge)（只做 Code Review 走 `mode="ui"` 可不装） |

## 四步上手

### 第 1 步：克隆、编译并跑单测

```powershell
git clone https://github.com/PAImouxing/geminidock-win.git "$env:USERPROFILE\.local\share\geminidock-win"
cd "$env:USERPROFILE\.local\share\geminidock-win"

powershell -ExecutionPolicy Bypass -File .\build.ps1
python .\test_geminidock_win.py
```

### 第 2 步：注册 MCP 到宿主 Agent

脚本会自动识别本机 `python.exe` 绝对路径，修改已有配置前会生成 `.bak` 备份：

```powershell
# 支持 antigravity / cursor / claude / codex / all / print（加 -InstallSkill 同时安装宿主 Skill 到 ~/.agents/skills/）
powershell -ExecutionPolicy Bypass -File .\setup-agent.ps1 -Agent antigravity -InstallSkill
powershell -ExecutionPolicy Bypass -File .\setup-agent.ps1 -Agent codex -InstallSkill
```

注册完成后**完全退出并重启一次宿主客户端**，让 `geminidock-win` MCP 生效。`-InstallSkill` 会刻意避开 `~/.gemini/config/skills/`，防止 Gemini 桌面端误读「派活给自己」造成套娃。

### 第 3 步：把 Gemini 放到虚拟桌面 2 并做干跑验收

1. 打开 `Gemini.exe` 并登录，保持窗口**正常展开（不要点右上角 `-` 最小化）**；
2. 按 `Win + Tab`，把 Gemini 窗口拖到「桌面 2」，自己切回「桌面 1」；
3. 运行零发送干跑自检：

```powershell
powershell -ExecutionPolicy Bypass -File .\doctor.ps1 -DryRunTest
```

看到 `is_task_mode: true`、`foreground_unchanged: true`、`dry-run exit code: 0` 就说明通了。

### 第 4 步（可选）：配合 GemBridge 直接读写本地仓库

如果 Windows 版 Gemini 桌面端暂时还没开放原生「关联本地文件夹」，可以用 [GemBridge](https://github.com/mingzi206-gh/GemBridge) 把本地项目挂给 Gemini（支持改前快照回滚和 `.env`/`.ssh` 隔离）：

- **日常推荐安全档位**：用 `--standard` 启动（允许文件读写与白名单测试命令，禁用自由终端）。
- **省掉每次重启改网址**：配合免费的 Tailscale Funnel（获得永久不变的 `https://<设备>.ts.net/mcp`）和 `gembridge service install`（注册 Windows 计划任务开机后台静默自启），在 Gemini 桌面端「自定义 → 关联应用」绑一次以后就不用管了。
- **提醒**：不要在 GemBridge 的「MCP 聚合」里反向启用 `geminidock-win`，避免 Gemini 自己套娃操控自己。

详细步骤与排错见 [docs/AGENT_SETUP.md](docs/AGENT_SETUP.md)。

## 日常使用

### 口头指挥（通过 MCP）

配置好以后直接在 Antigravity / Claude Code / Cursor 里说就行：

- *「用 `geminidock` 派给 Gemini，去 `D:\repo\my-app` 给 `src/parser.py` 补单元测试，只允许改 `tests/test_parser.py`。」*
- *「把我当前仓库的 `git diff` 通过 `geminidock` 丢给 Gemini 做一次只读 Code Review。」*
- *「查一下刚才那个任务的进度和 `audit` 自检结果。」*
- *「在刚才那个任务线程里追问，再补两个空输入用例。」*

### 暴露的 MCP 工具

支持 stdio JSON-RPC 2.0（换行分帧和 `Content-Length` 分帧都认），支持 `notifications/cancelled`，只读工具均标注 `readOnlyHint: true`。

| 工具 | 只读 | 做什么 | 常用参数 |
| :--- | :---: | :--- | :--- |
| `check` | 是 | 看窗口、虚拟桌面、Task 模式、内存占用、冷却态、Helper 耗时健康、可用 `gemini-skills` | 无 |
| `dispatch` | 否 | 派任务（支持异步后台盯盘、上下文打包、白名单、规则装配、可选进展延寿） | `dir`, `brief_text`, `mode`, `allowed_files`, `skill_profiles`, `context_files`, `context_dirs`, `git_diff_cwd`, `git_diff_base`, `git_diff_staged`, `gembridge_hint`, `extend_on_progress`, `no_wait`, `wait_seconds`, `dry_run` |
| `status` | 是 | 看近期任务列表，或按 `task_id` 短等轮询进度、正文和 `audit`（含只读 `quality_warnings`） | `task_id`, `wait_seconds`, `max_chars`, `all` |
| `approve` | 否 | 点确认卡上的按钮（强制 `user_confirmed: true`） | `task_id`, `button`, `user_confirmed`, `no_wait`, `wait_seconds` |
| `followup` | 否 | 在原任务线程里追问或急停纠偏（默认核对/切回原会话，`interrupt: true` 先停再发新指令） | `task_id`, `text`, `interrupt`, `no_wait`, `wait_seconds`, `force_current_chat`, `dry_run` |
| `cancel` | 否 | 杀掉后台 watcher，并在后台点 Gemini 的停止按钮 | `task_id` |
| `list_chats` | 是 | 列出侧边栏里的会话标题 | 无 |
| `read_chat` | 是 | 读当前或指定标题会话的最新回复和确认卡状态 | `title`, `max_chars` |

传 `context_files`、`context_dirs`、`git_diff_cwd` 时会自动跳过 `.git`、`node_modules`、二进制、软链，硬拦截 `.env*`、`.ssh`、`*.pem`/`*.key`、`id_rsa`、`cookies`、`credentials.json`，也会挡掉 `-` 开头的 `git_diff_base` 参数注入。

### 命令行速查

```powershell
# 看状态、列会话、读当前回复
python .\geminidock_win.py check
python .\geminidock_win.py list-chats
python .\geminidock_win.py read-chat

# 干跑校验 / 异步派发写码 / 派发 diff 评审
python .\geminidock_win.py dispatch --dir D:\repo\app --brief "补单元测试" --dry-run
python .\geminidock_win.py dispatch --dir D:\repo\app --brief "实现 xxx" --allowed-file src/foo.py --no-wait
python .\geminidock_win.py dispatch --dir D:\repo\app --brief "审一下这些改动" --mode ui --git-diff-cwd D:\repo\app --git-diff-base HEAD --no-wait

# 查单任务进度 / 人工批准确认卡 / 取消 / 解冷却
python .\geminidock_win.py status --task-id <id> --wait-seconds 20
python .\geminidock_win.py approve --task-id <id> --button 允许一次 --user-confirmed --no-wait
python .\geminidock_win.py cancel --task-id <id>
python .\geminidock_win.py reset-cooldown
```

## 目录和文件

跑起来会在目标项目和本机状态目录生成这几样东西：

```text
<目标项目>/
└── .gemini-task/
    └── <task_id>/
        ├── prompt.txt       发给 Gemini 的完整任务书
        ├── context.md       上下文超过 24 KiB 时自动落盘到这里，避免编辑器卡顿
        └── result.md        Gemini 写完后末行单独写 DONE

%LOCALAPPDATA%\geminidock-win\state\
├── tasks.json               任务状态、会话标题和交活后的 diff 自检结果
├── safety.json              发信间隔（默认 4s）、冷却状态、当前前台任务 ID
├── helper_metrics.json      最近 50 次 helper 耗时与超时观测样本（只读告警，不自动重启）
└── logs\                    后台 watcher 日志，不往项目仓库里塞垃圾
```

项目自己的私有护栏规则可以放进本仓库的 `gemini-skills/*.md`（已被 `.gitignore` 忽略），`check` 会列出可用规则名，`dispatch` 传 `skill_profiles` 就会自动拼进任务书。

## 常见问题（FAQ）

1. **为什么不能把 `Gemini.exe` 点最小化？**
   - Chromium/Electron 窗口最小化后会挂起渲染器，UIA 拿不到控件树。把窗口保持展开、丢到 Windows 虚拟桌面 2 就能既看不见又不断联。
2. **派活时用的是哪个模型？**
   - 直接沿用 Gemini 桌面端当前选中的模型，在客户端界面底部的模型选择器里切一下即可。
3. **可以同时派好几个任务吗？**
   - 可以，但有边界：**跨项目写码**和**只读 `mode="ui"` 评审**支持连续 `no_wait: true` 并发；**同一个项目目录**默认只允许 1 个写码任务在跑（防双写互盖），真要同仓并行写码请先开独立 `git worktree`。
4. **中途弹出命令确认卡会卡死吗？**
   - 不会误判卡死。检测到「要运行吗 / Allow once」等卡片时，任务会自动暂停为 `needs_approval`（退出码 `19`）并把卡片内容和按钮名回传主控，你同意后主控再调 `approve(user_confirmed=True)` 后台点击放行。
5. **Gemini 挂久了变慢怎么办？**
   - `check` 会顺带汇报 `gemini_memory_mb` 和 `process_count`，超过 2048 MB 会给出 `memory_warning: true`。没有在跑任务时重启一次 `Gemini.exe` 或清理旧对话即可恢复流畅。

## 故障排查速查表

| 现象 / 退出码 | 常见原因 | 怎么处理 |
| :--- | :--- | :--- |
| **退出码 `11`** | 没打开 `Gemini.exe`，或者点了右上角最小化 `-` | 打开并保持窗口展开，拖到虚拟桌面 2 不要最小化 |
| **退出码 `12`** | 窗口停在设置/非输入页，没法确认进入 Task 模式 | 切回 Gemini 新任务/主界面，再跑 `doctor.ps1` |
| **退出码 `14`** | 找不到输入框、提交未触发或 `followup` 找不到原会话标题 | 跑 `python geminidock_win.py dump` 看当前按钮；确认要在当前窗口追问可传 `force_current_chat: true` |
| **退出码 `16`** | 生成停了但 `result.md` 末行没有 `DONE` | 先看已生成的 `result.md` 和返回的 `ui_tail`，用 `followup` 催它补齐收尾 |
| **退出码 `18`** | 当前对话正在生成，或同一目录已有写码任务在跑 | 用 `status` 看在跑的 `active_task_id`，等跑完、换 `git worktree` 或改只读 `mode="ui"` |
| **退出码 `19`** | 命中操作确认卡（`needs_approval`） | 审阅返回的 `approval.excerpt` 后，明确批准再调 `approve(user_confirmed=True)` |
| **退出码 `20`** | 命中验证码、登录墙或限流冷却（`blocked_safety`） | 去 Gemini 桌面端人工解验证码/重登/等配额恢复，再跑 `python geminidock_win.py reset-cooldown` |
| **退出码 `124`** | 超过 `--timeout` 还没完成 | 改用 `no_wait: true` 搭配 `status(task_id, wait_seconds=20)` 异步轮询 |

## 安全与隐私边界

- **纯本地运行**：没有遥测、不上传配置、不外传任何凭证；错误日志与结果回执会对常见 Cookie/Token 模式做兜底脱敏。
- **不越权自动点确认**：确认卡必须经过终端用户确认并由调用方显式传 `user_confirmed: true`，且底层 C# 只允许点击白名单内的确认按钮文本。
- **内置任务红线**：默认任务书禁止 `git commit`、`git push`、`rm -rf` 和写入 `[REDACTED]`，并在交活时做机械 `git diff` 复核。

## 致谢

- [hejingzhouai/geminidock](https://github.com/hejingzhouai/geminidock)：macOS 原版思路和 `.gemini-task` 交接约定。
- [mingzi206-gh/GemBridge](https://github.com/mingzi206-gh/GemBridge)：本地仓库 Remote MCP 网关、改前快照和原子 patch 思路。

## 许可

[MIT](LICENSE)
