**简体中文** | [English](README.en.md)

# geminidock-win

把 Windows 版官方 Gemini 桌面端（Task 模式）封装成一个后台运行的 CLI 和 Stdio MCP Server，供 Antigravity、Claude Code、Codex、Cursor 这类主控 Agent 调用。

写这个东西的初衷很简单：主力编码 Agent 额度烧得太快，个人订阅的 Gemini 桌面端额度又经常闲着；我不想走逆向抓 Cookie 反代那套（容易失效也有风控），也不想用模拟键鼠/抢焦点/占剪贴板的脚本打断工作流。

底层直接调 Windows 原生 `CUIAutomation8`（`IUIAutomation2.AutoSetFocus = 0`），不抢前台焦点、不切虚拟桌面、不动剪贴板。把 `Gemini.exe` 展开放在 Windows 虚拟桌面 2，自己在桌面 1 正常写代码，把边界清楚的模块实现、补单测、Code Review 丢过去跑，跑完后主控 Agent 直接审 `git diff` 收口。

## 环境要求

- Windows 10 / 11 (x64)
- 已安装并登录官方 [Gemini Windows 桌面端](https://gemini.google/desktop)，账号有「任务（Task）」模式
- Python 3.9+（仅用标准库，无 `pip` 依赖）
- Windows 自带 `.NET Framework 4.x` 编译器 `C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe`（不用装 Visual Studio）
- 需要让 Gemini 直接修改本地仓库时，配合 [GemBridge](https://github.com/mingzi206-gh/GemBridge) 挂载本机目录（只读评审走 `mode="ui"` 可不装）

## 安装与验证

仓库不提交预编译二进制，`build.ps1` 会用系统自带的 `UIAutomationCore.dll` 和 `csc.exe` 在本机直接编出 `gemini-uia-helper.exe`：

```powershell
git clone https://github.com/PAImouxing/geminidock-win.git "$env:USERPROFILE\.local\share\geminidock-win"
cd "$env:USERPROFILE\.local\share\geminidock-win"

# 1. 编译原生 UIA 助手并跑离线单测
powershell -ExecutionPolicy Bypass -File .\build.ps1
python .\test_geminidock_win.py

# 2. 注册到宿主 MCP 配置（支持 antigravity / cursor / claude / all / print，会先生成 .bak 备份）
powershell -ExecutionPolicy Bypass -File .\setup-agent.ps1 -Agent antigravity

# 3. 零发送干跑自检（不会真的点发送）
powershell -ExecutionPolicy Bypass -File .\doctor.ps1 -DryRunTest
```

改完配置重启一次宿主客户端即可。如果要让 AI 代理自动帮你走完安装和 GemBridge 配对，可以参考 [docs/AGENT_SETUP.md](docs/AGENT_SETUP.md)。

## 主要机制

- **后台零抢焦投递**：全链路只用 UIA `ValuePattern` / `InvokePattern` / `TogglePattern`，代码里没有 `SetForegroundWindow`、键鼠模拟和剪贴板读写。每次 `dispatch` 前强制校验处于「任务（Task）」模式，确认失败返回退出码 `12`，不会误发到普通对话里。
- **脱离式异步任务 + 短长轮询**：`dispatch` 支持 `no_wait: true`，提交后会拉起独立的 Windows 后台 Watcher 进程监听 `result.md` 或 UI 回复并写回 `tasks.json`，配合 `status(task_id, wait_seconds=20)` 轮询，避开 MCP 宿主长同步阻塞超时；同时支持 `notifications/cancelled` 与 `cancel` 随时停掉。
- **确认卡安全门禁 (`needs_approval`)**：Gemini 弹出「要运行吗 / Allow once」等操作确认卡时，Watcher 会直接暂停并把卡片内容和按钮列表回传主控（退出码 `19`），不会误判卡死乱催促；必须经人工同意后携带 `user_confirmed: true` 调用 `approve` 才会触发白名单按钮。
- **上下文打包与防泄密**：`dispatch` 可直接传 `context_files`、`context_dirs`、`git_diff_cwd`（含 `git_diff_base` / `git_diff_staged`，带防 `-` 参数注入校验），硬拦截 `.env`、`.ssh`、`*.pem`/`*.key`、`id_rsa`、`cookies`、`credentials.json` 等敏感文件与软链；上下文超过 `24 KiB` 自动落盘到 `.gemini-task/<task_id>/context.md`，避免往编辑器塞超大文本卡顿。
- **并发隔离与交活机械自检**：同一项目目录默认禁止两个写码任务（`mode="file"`）同时写盘防覆盖，跨项目写码和只读 `mode="ui"` 评审可并发；非当前前台窗口的任务 Watcher 不会误读别人的界面状态。任务完成后自动对比派发前的 Git 基线，输出 `newly_changed_files`、`diff_stat`、`head_changed`（检测违规 `git commit`）、`scope_violations`（对照 `allowed_files` 白名单）以及 `[REDACTED` 占位符误写检查。
- **护号限速与熔断**：两次真实发信之间默认保持 `4s` 最小间隔；界面出现验证码、登录墙或限流提示时自动进入冷却期（退出码 `20`），人工处理后运行 `python geminidock_win.py reset-cooldown` 解除。
- **本地规则装配**：把项目专属规则放到本地 `gemini-skills/*.md`（已被 `.gitignore` 忽略），`check` 会列出可用规则名，`dispatch` 传 `skill_profiles` 即可自动拼进任务书。

## MCP 工具

Server 实现了 stdio JSON-RPC 2.0（同时兼容换行分帧和 `Content-Length` 分帧），只读工具均已标注 `readOnlyHint: true`。

| 工具 | 只读 | 用途 | 主要参数 |
| :--- | :---: | :--- | :--- |
| `check` | 是 | 检查 Gemini 窗口、虚拟桌面、Task 模式、内存占用、冷却态与可用 `gemini-skills` | 无 |
| `dispatch` | 否 | 派发新任务（支持异步 Watcher、上下文打包、白名单与规则装配） | `dir`, `brief_text`, `mode`, `allowed_files`, `skill_profiles`, `context_files`, `context_dirs`, `git_diff_cwd`, `git_diff_base`, `git_diff_staged`, `gembridge_hint`, `no_wait`, `wait_seconds`, `dry_run` |
| `status` | 是 | 查历史任务列表，或按 `task_id` 短长轮询单任务进度、结果与 `audit` 自检报告 | `task_id`, `wait_seconds`, `max_chars`, `all` |
| `approve` | 否 | 响应 `needs_approval` 确认卡（强制 `user_confirmed: true`） | `task_id`, `button`, `user_confirmed`, `no_wait`, `wait_seconds` |
| `followup` | 否 | 在原任务线程继续追问（默认自动切回原会话标题防串台） | `task_id`, `text`, `no_wait`, `wait_seconds`, `force_current_chat`, `dry_run` |
| `cancel` | 否 | 终止后台 Watcher 并点击 Gemini 停止按钮 | `task_id` |
| `list_chats` | 是 | 列出侧边栏可见会话标题 | 无 |
| `read_chat` | 是 | 读取当前或指定标题会话的最新回复与确认卡状态 | `title`, `max_chars` |

## 常用退出码

| 退出码 | 含义 |
| :---: | :--- |
| `0` | 成功 |
| `11` | 未找到 `Gemini.exe` 或窗口已最小化 |
| `12` | 未能确认/切换到 Task 模式 |
| `14` | 找不到输入框、提交失败或会话切换失败 |
| `16` | 生成停止但 `result.md` 未出现末行 `DONE` |
| `18` | 当前窗口忙碌或同目录已有写码任务在跑 |
| `19` | 命中确认卡，等待人工审批 (`needs_approval`) |
| `20` | 触发验证码 / 登录墙 / 限流冷却熔断 (`blocked_safety`) |
| `124` | 等待超时 |

## 已知限制与使用建议

- **不要最小化 `Gemini.exe`**：Chromium/Electron 窗口最小化后会挂起渲染，UIA 拿不到控件树（代码会返回 `11` 退出，不会强行拉前台）。正确用法是保持窗口展开，丢到 Windows 虚拟桌面 2（`Win + Tab` 拖过去）。
- **分工边界**：Gemini 桌面端 Task 模式不能独立调 reasoning effort，更适合边界清楚的单/少文件改动、补单元测试、写文档、以及传入 `git_diff_cwd` 做独立 Code Review；大型跨模块架构重构和复杂排障还是留在主力 Agent 里做更省返工成本。
- **合规与安全**：本项目只通过系统标准 UIA 接口操作本机客户端，不碰 Cookie/Token，不做 API 反代；不要拿来高频刷量。配合 GemBridge 时建议日常开 `--standard` 模式，且所有改动由主控 Agent 审完 `git diff` 再提交。

## 致谢

- [hejingzhouai/geminidock](https://github.com/hejingzhouai/geminidock)（macOS 原版思路与 `.gemini-task` 交接方式）
- [mingzi206-gh/GemBridge](https://github.com/mingzi206-gh/GemBridge)（本机仓库 Remote MCP 网关与改前快照）

## License

[MIT](LICENSE)
