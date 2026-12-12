**简体中文** | [English](README.en.md)

# GeminiDock-Win

[![Platform: Windows 10/11](https://img.shields.io/badge/Windows-10%20%2F%2011%20(x64)-0078D6?logo=windows&logoColor=white)](#环境前提)
[![Zero Third-Party Deps](https://img.shields.io/badge/Deps-零第三方依赖%20(Python%203.9%2B%20%2B%20.NET%204)-3776AB)](#环境前提)
[![MCP Ready](https://img.shields.io/badge/MCP-Stdio%20Server-10B981)](#mcp-工具清单)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

把 **Windows 版官方 Gemini 桌面端（任务 / Task 模式）** 封装为**真后台、零抢鼠标、零切桌面、零碰剪贴板**的 CLI 与标准 Stdio MCP 子代理服务——让 **Antigravity、Codex、Claude Code、Cursor** 等主控智能体可以把编码、重构、写单测、源码分析等重活派给你的 Gemini 桌面端执行，**大幅节省主控端额度并盘活 Gemini 订阅额度**。

---

## 一句话让你的 AI 智能体自动帮你搭好（最推荐）

**不需要自己啃文档！** 直接复制下面这句话发给你的 **Antigravity / Codex / Claude Code / Cursor**：

```text
请阅读 https://raw.githubusercontent.com/PAImouxing/geminidock-win/main/docs/AGENT_SETUP.md 并按步骤在当前 Windows 电脑上帮我自动安装、编译和配置 GeminiDock-Win；遇到需要我手动操作的步骤时停下来一步步指导我。
```

AI 智能体会自动完成环境检测、克隆、本机零依赖编译、单元测试、MCP 注册和 `GemBridge` 安装；遇到需要你亲自操作的环节（把 Gemini 放到虚拟桌面 2、扫码/输 2 分钟配对码授权、首次同意任务条款），它会自动停下来发清晰步骤给你点完再继续验收。

---

## 为什么选择 GeminiDock-Win？

- **真正 0 抢鼠标、0 弹窗、0 切虚拟桌面**：
  - 传统 Windows UIA2 或键鼠/剪贴板脚本在操作 Electron 版 `Gemini.exe` 时会强制调用 `SetFocus()` 把窗口拉到前台或强切桌面。
  - 本项目直接调用 Windows 系统原生 **`CUIAutomation8` (`IUIAutomation2.AutoSetFocus = 0`)**，代码内**零 `SetForegroundWindow`、零鼠标/键盘模拟、零剪贴板读写**。将 Gemini 展开放在 **Windows 虚拟桌面 2**，你在桌面 1 正常工作全程无任何闪烁与打扰。
- **强制「任务（Task）」模式双保险硬门禁**：
  - 每次 `dispatch` 前自动读取并校验 `任务` / `Task` 按钮 `ToggleState == On` 与输入框占位符（`描述任务` / `Describe a task`），未处于任务模式时自动静默切换；若确认失败直接退出码 `12` 中止，**绝不在普通对话模式误发任务**。
- **单进程高速通道 + `no_wait` 并发**：
  - `dispatch-watch` 单进程常驻 `CUIAutomation8`，本地投递实测 **~0.96s**；`file` 模式每 `150ms` 内存级监听 `result.md` 末行 `DONE`（零重复 CLR 冷启动）；支持 `no_wait: true` 投完即返实现主从并行。
- **零第三方依赖，100% 源码本机编译**：
  - 不分发任何黑盒 `.exe`/`.dll`；调用 Windows 系统自带 `.NET Framework 4.x csc.exe` 与 `UIAutomationCore.dll` 本机现编，加纯 Python 3.9+ 标准库即可运行，干净透明、无杀软误报。
- **与 `GemBridge` 无缝拼装读写本地仓库**：
  - 配合开源 [GemBridge](https://github.com/mingzi206-gh/GemBridge)（官方 Remote MCP + 改前自动快照回滚 + `.env`/`.ssh` 隔离），即使 Windows 版 Gemini 桌面端暂无原生本地文件夹挂载，也能直接安全读写你的本地代码库并把结果写回 `.gemini-task/<task_id>/result.md`。

---

## 协同架构一览

```text
[主控 Agent: Antigravity / Codex / Claude Code / Cursor]
   │  职责：拆方案、写任务书、审 git diff、跑项目门禁测试
   │
   │  ① Stdio MCP: check / dispatch / followup / status
   ▼
[GeminiDock-Win (CUIAutomation8 AutoSetFocus=0 + 强制任务模式)]
   │  ② 跨虚拟桌面 2 静默投递（0 抢鼠 / 0 切屏 / 0 碰剪贴板）
   ▼
[Windows 官方 Gemini 桌面端（任务模式，消耗个人 Pro/Ultra 额度）]
   │  ③ 通过官方 Remote MCP (GemBridge) 安全读写目标本地目录
   ▼
[你的本地代码仓库] ──▶ 自动落盘 result.md (末行 DONE) ──▶ 主控 Agent 审 Diff 收口
```

---

## 环境前提

| 条件 | 要求 |
| :--- | :--- |
| **系统** | Windows 10 / 11 (x64) |
| **Gemini 桌面端** | 已安装并登录官方 Windows 版（[gemini.google/desktop](https://gemini.google/desktop)），账号已支持 **任务（Task）模式** |
| **Python** | Python 3.9+（仅用标准库，零 `pip` 依赖） |
| **编译器** | Windows 自带 `C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe`（无需安装 Visual Studio） |
| **本地读写桥接（可选）** | 若你的 Gemini 客户端「任务设置」暂不支持关联本地文件夹，建议配合 [GemBridge](https://github.com/mingzi206-gh/GemBridge) + `cloudflared` |

---

## 手动快速上手（4 步）

```powershell
# 1. 克隆到独立目录
git clone https://github.com/PAImouxing/geminidock-win.git "$env:USERPROFILE\.local\share\geminidock-win"
cd "$env:USERPROFILE\.local\share\geminidock-win"

# 2. 本机零依赖编译原生 UIA 助手并跑单元测试
powershell -ExecutionPolicy Bypass -File .\build.ps1
python .\test_geminidock_win.py

# 3. 一键注册 MCP 到宿主（支持 antigravity / cursor / claude / all / print，自动备份 .bak）
powershell -ExecutionPolicy Bypass -File .\setup-agent.ps1 -Agent antigravity

# 4. 打开 Gemini 桌面端（展开，勿最小化，推荐放虚拟桌面 2），运行零发送干跑验收
powershell -ExecutionPolicy Bypass -File .\doctor.ps1 -DryRunTest
```

配置保存后**重启宿主客户端**即可生效。详细联动 `GemBridge` 与常见排错请看 [docs/AGENT_SETUP.md](docs/AGENT_SETUP.md)。

---

## MCP 工具清单

| 工具 | 作用 | 常用参数 |
| :--- | :--- | :--- |
| `check` | 只读检测 Gemini 窗口、虚拟桌面状态、是否最小化、是否处于任务模式与是否忙碌 | 无 |
| `dispatch` | 强制任务模式后台派发新任务并回收结果 | `dir`、`brief_text`、`mode`（`file` / `ui`）、`timeout_min`、`gembridge_hint`、`no_wait`、`dry_run` |
| `followup` | 在已有 `task_id` 任务线程内继续追问 | `task_id`、`text`、`timeout_min`、`dry_run` |
| `status` | 查看在跑与最近的历史任务清单 | `all`（可选） |

---

## 使用边界与安全说明

1. **窗口不可最小化**：Chromium/Electron 最小化后会挂起渲染器导致 UIA 失效（工具会主动返回退出码 `11` 保护，绝不强行弹窗）。推荐把 Gemini **展开放在 Windows 虚拟桌面 2**，桌面 1 全程零干扰。
2. **定位为“重活低频大包”**：适合派发多文件模块编写、重构、单元测试等重活；小修几行建议主控 Agent 直接改，既省时间又避免高频自动化触发平台风控。
3. **安全护栏与审核**：内置任务书默认禁止执行 `git commit` / `git push` / `rm -rf`，且可通过环境变量 `GEMINIDOCK_EXTRA_RULES` 附加项目专属红线；强烈建议配合 `GemBridge --standard`（禁用自由 Shell + 改前自动快照）并由主控 Agent 审完 `git diff` 再提交。
4. **免责声明**：本工具仅作为个人本机桌面辅助效率工具，通过系统标准 UI Automation 接口交互，不提取任何凭证/Cookie/Token，也不反代任何订阅接口；请自行评估并遵守相关服务条款。

---

## 致谢与灵感

- [hejingzhouai/geminidock](https://github.com/hejingzhouai/geminidock)（macOS 原版思路与 `.gemini-task` 交接合同）
- [mingzi206-gh/GemBridge](https://github.com/mingzi206-gh/GemBridge)（极其出色的 Remote MCP 网关与改前快照机制）

## License

[MIT](LICENSE)
