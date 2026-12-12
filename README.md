**简体中文** | [English](README.en.md)

# geminidock-win

把 Windows 版官方 Gemini 桌面端变成后台 MCP 工具，给 Antigravity、Claude Code、Codex、Cursor 干活。

把写代码、补单测、看 `git diff` 这些活派给本机已登录的 Gemini 桌面端（任务模式）去跑，主控工具继续干别的；跑完后结果落在 `.gemini-task/` 里，主控直接审 `git diff` 收口。不抓 Cookie，不反代接口，也不抢鼠标、不切桌面、不动剪贴板。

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
  "gemini_memory_mb": 719.3,
  "safety": { "cooldown_active": false, "safety_state": "ok" },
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
  "dispatch_ms": 379
}
```

`foreground_unchanged: true` 表示前台窗口没动，`cloaked_after: 2` 表示 Gemini 还老实待在虚拟桌面 2。`--dry-run` 只把字填进去确认发送按钮亮了再清空，不会真发消息。

## 安装

需要 Windows 10/11 (x64)、Python 3.9+（不用装任何 pip 包）、已登录并有「任务」模式的 [Gemini Windows 桌面端](https://gemini.google/desktop)。编译用的是系统自带的 `.NET Framework 4.x` `csc.exe`，不用装 Visual Studio。

仓库里没有预编译的 `.exe`，拉下来本机直接编：

```powershell
git clone https://github.com/PAImouxing/geminidock-win.git "$env:USERPROFILE\.local\share\geminidock-win"
cd "$env:USERPROFILE\.local\share\geminidock-win"

powershell -ExecutionPolicy Bypass -File .\build.ps1
python .\test_geminidock_win.py
powershell -ExecutionPolicy Bypass -File .\setup-agent.ps1 -Agent antigravity
powershell -ExecutionPolicy Bypass -File .\doctor.ps1 -DryRunTest
```

`setup-agent.ps1` 支持 `antigravity`、`cursor`、`claude`、`all`、`print`，改配置前会自动备份 `.bak`。改完重启一次宿主客户端生效。

如果要让 Gemini 直接修改你本机仓库里的文件，可以搭配 [GemBridge](https://github.com/mingzi206-gh/GemBridge) 挂本地目录（只做代码评审走 `mode="ui"` 可以不装）。完整配置和排错步骤在 [docs/AGENT_SETUP.md](docs/AGENT_SETUP.md)。

## 为什么这样设计

1. **用 `CUIAutomation8` 关掉 `AutoSetFocus`，不碰键鼠和剪贴板。** 常见的桌面脚本要么把窗口拉到前台，要么占剪贴板发 `Ctrl+V`，人在写代码时非常烦。把 `IUIAutomation2.AutoSetFocus` 设为 `0` 之后，填字、切模式、点按钮全在后台走，桌面 1 完全无感。
2. **不抓 Cookie，不逆向网页协议。** 逆向接口随时会因为前端改版挂掉，Windows 下 Chrome v20 的 Cookie 也不好读。直接操作官方客户端虽然多了「不能最小化」的限制，但干净、透明、省维护。
3. **派出去就返回，后台自己盯。** 以前同步等 15 分钟很容易撞上 MCP 客户端超时。现在 `no_wait: true` 会起一个独立的后台进程盯着 `result.md`，主控按需轮询 `status`；同一个仓库默认只允许一个写码任务在跑，跨项目和只读评审可以并发，后台进程不会去误读别人窗口的状态。
4. **关键处一定停下来问人。** 界面弹出「要运行吗 / Allow once」这类确认卡时，后台直接暂停返回退出码 `19`，不会当成卡死乱催促；必须人确认后带着 `user_confirmed: true` 调 `approve` 才会点白名单里的按钮。遇到验证码、登录墙或限流（退出码 `20`）立刻冷却停手，不反复撞风控。
5. **交活不只信嘴上说的，做完扫一遍 `git diff`。** 派单前记下仓库的 `HEAD` 和脏文件基线，任务写完 `DONE` 后自动对照 `allowed_files` 白名单查有没有改出界、有没有偷偷 `git commit`、有没有把 `[REDACTED` 写进源码，把清单直接附在返回结果里。

## 目录和文件

跑起来会在目标项目和本机状态目录放这几样东西：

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
└── logs\                    后台 watcher 日志，不往项目仓库里塞垃圾
```

项目自己的规则可以丢进本仓库根目录的 `gemini-skills/*.md`（已被 `.gitignore` 忽略），`check` 会自动列出来，`dispatch` 传 `skill_profiles` 就会直接拼进任务书里，不用主控每次手抄一遍。

## MCP 工具

支持 stdio JSON-RPC 2.0（换行分帧和 `Content-Length` 分帧都认），支持 `notifications/cancelled`，只读工具标了 `readOnlyHint: true`。

| 工具 | 只读 | 做什么 | 常用参数 |
| --- | --- | --- | --- |
| `check` | 是 | 看窗口、虚拟桌面、Task 模式、内存占用、冷却态、可用 `gemini-skills` | 无 |
| `dispatch` | 否 | 派任务（支持异步后台盯盘、上下文打包、白名单、规则装配） | `dir`, `brief_text`, `mode`, `allowed_files`, `skill_profiles`, `context_files`, `context_dirs`, `git_diff_cwd`, `git_diff_base`, `git_diff_staged`, `gembridge_hint`, `no_wait`, `wait_seconds`, `dry_run` |
| `status` | 是 | 看近期任务列表，或按 `task_id` 短等轮询进度、正文和 `audit` 自检 | `task_id`, `wait_seconds`, `max_chars`, `all` |
| `approve` | 否 | 点确认卡上的按钮（必须 `user_confirmed: true`） | `task_id`, `button`, `user_confirmed`, `no_wait`, `wait_seconds` |
| `followup` | 否 | 在原任务线程里追问（默认先核对/切回原会话标题，防发错窗口） | `task_id`, `text`, `no_wait`, `wait_seconds`, `force_current_chat`, `dry_run` |
| `cancel` | 否 | 杀掉后台 watcher，并在后台点 Gemini 的停止按钮 | `task_id` |
| `list_chats` | 是 | 列出侧边栏里的会话标题 | 无 |
| `read_chat` | 是 | 读当前或指定标题会话的最新回复和确认卡状态 | `title`, `max_chars` |

发 `context_files`、`context_dirs`、`git_diff_cwd` 时会自动跳过 `.git`、`node_modules`、二进制、软链，硬拦截 `.env*`、`.ssh`、`*.pem`/`*.key`、`id_rsa`、`cookies`、`credentials.json`，也会挡掉 `-` 开头的 `git_diff_base` 参数注入。

## 命令行速查

这些命令 MCP 会自己调，也可以直接在终端里跑：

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

常用退出码：`0` 成功 · `11` 找不到窗口或最小化了 · `12` 没切到 Task 模式 · `14` 输入/提交/切会话失败 · `16` 停了但没见 `DONE` · `18` 窗口忙或同目录已有写码任务 · `19` 等人工确认卡 · `20` 命中验证码/登录墙/限流冷却 · `124` 超时。

## 注意事项

- **不要点右上角最小化 `-`。** Electron 窗口最小化后会停掉渲染，UIA 读不到控件（脚本会报 `11` 退出，不会强行弹窗）。把窗口展开，按 `Win + Tab` 拖到虚拟桌面 2 放着就行。
- **挑合适的活派。** Gemini 桌面端 Task 模式不能单独调思考深度，用来做边界明确的单/少文件修改、补测试、写文档、看 `git diff` 很省心；跨很多模块的大重构或复杂竞态排障，留在主控 Agent 里做反而少返工。
- **别拿来刷量。** 正常按订阅额度低频用，默认已留了 4 秒发信间隔。配 GemBridge 时平时用 `--standard`（禁用自由终端），改完主控看过 `git diff` 再提交。

## 致谢

- [hejingzhouai/geminidock](https://github.com/hejingzhouai/geminidock)：macOS 原版思路和 `.gemini-task` 交接约定。
- [mingzi206-gh/GemBridge](https://github.com/mingzi206-gh/GemBridge)：本地仓库 Remote MCP 网关、改前快照和原子 patch 思路。

## 许可

[MIT](LICENSE)
