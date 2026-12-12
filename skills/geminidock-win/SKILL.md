---
name: geminidock-win
description: 通过 Windows 后台零抢焦 MCP 工具 geminidock-win，将编码、补单测、文档或 Git Diff 评审任务派发给本机 Gemini 桌面端（任务模式）异步执行并审单回收。
---

# 用本机 Windows Gemini 桌面端当后台子代理（geminidock-win）

当你需要把边界清晰的编码、单测、文档整理或 `git diff` 独立评审派给本机 `Gemini.exe` 后台执行，同时主控继续处理其他事项时，使用 `geminidock-win` MCP 工具。

> **防套娃红线**：本 Skill 仅安装在宿主代理目录（如 `~/.agents/skills/geminidock-win/`），**切勿**放入 `~/.gemini/config/skills/`，避免 Gemini 桌面端误读「派活给自己」。

## 推荐调用流程

1. **派前检查（可选）**：调用 `check` 确认 `is_task_mode: true`、`in_other_virtual_desktop: true`、`safety.cooldown_active: false` 与 `helper_health.slow_warning: false`。
2. **异步派发（推荐 `no_wait: true`）**：
   - 写码任务：传 `dir`、`brief_text`、`allowed_files`（修改白名单）、`mode: "file"`、`no_wait: true`、`wait_seconds: 10`，必要时传 `gembridge_hint: true` 与 `skill_profiles`。
   - 只读评审：传 `dir`、`brief_text`、`mode: "ui"`、`git_diff_cwd`（可选 `git_diff_base` / `git_diff_staged`）、`no_wait: true`。
3. **短长轮询查进度**：调用 `status(task_id=..., wait_seconds=20)`，完成后同时审阅 `result`、`audit`（含 `scope_violations` / `head_changed` / `redacted_leak_files` / `quality_warnings`）。
4. **同线程追问与急停纠偏**：
   - 完成后补改：`followup(task_id=..., text=..., no_wait=true)`；
   - 运行中方向跑偏需立即改向：`followup(task_id=..., text=..., interrupt=true, no_wait=true)`。
5. **确认卡分级自主审批（退出码 19 / `needs_approval`）**：
   - **低风险（`approval.agent_can_decide == true` 且符合当前任务书目标）**：例如本地 GemBridge 工具授权、只读检查或离线单测，主控 Agent 可**直接自行判断并选择合适按钮**（常规优先 `允许一次` / `Allow once`，受信任本地工具可按需选 `始终允许`，不符合意图则点 `不允许` / `拒绝`），携带 `user_confirmed: true, approved_by: "agent", reason: "<判断依据>"` 调用 `approve` 放行，无需打断用户。
   - **高风险（`approval.risk_level == "high"`，如破坏性删除、远端推送、凭证/账单）或意图模糊**：底层硬禁止 Agent 自动放行；必须先把 `approval.excerpt` 与 `approval.buttons` 原样展示给终端用户，待用户明确批准后再带 `user_confirmed: true, approved_by: "human"` 调用 `approve`（或由主控直接点 `拒绝` / `不允许`）。

## 退出码速查
- `0`：正常完成或异步派发成功。
- `11` / `12`：`Gemini.exe` 未打开/被最小化，或不在任务模式。
- `16`：生成提前停止但 `result.md` 末行无 `DONE`，可用 `followup` 续尾。
- `18`：同仓库已有写码任务在跑（防双写互盖），请等待或换独立 `git worktree`。
- `19`：命中确认卡暂停，等待终端用户批准后调用 `approve(user_confirmed=true)`。
- `20`：命中验证码/登录墙/限流冷却，人工处理后执行 `python geminidock_win.py reset-cooldown`。
- `124`：超时（已安全尝试停止本任务），可审阅部分进度或用 `followup` 续做。
