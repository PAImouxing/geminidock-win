[简体中文](README.md) | **English**

# geminidock-win

Wraps the official Windows Gemini Desktop app (Task mode) into a background CLI and Stdio MCP server so host agents like Antigravity, Claude Code, Codex, and Cursor can offload coding and code review tasks to your Gemini subscription.

Built with two constraints in mind: no cookie scraping / private API proxying, and no focus stealing, cursor hijacking, or clipboard clobbering. Under the hood it uses Windows native `CUIAutomation8` (`IUIAutomation2.AutoSetFocus = 0`). Keep `Gemini.exe` expanded on Windows Virtual Desktop 2 while you work normally on Desktop 1.

## Requirements

- Windows 10 / 11 (x64)
- Official [Gemini Desktop for Windows](https://gemini.google/desktop), signed in with Task mode enabled
- Python 3.9+ (stdlib only, no `pip` packages)
- Built-in `.NET Framework 4.x` compiler at `C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe` (no Visual Studio needed)
- Optional: [GemBridge](https://github.com/mingzi206-gh/GemBridge) if you want Gemini Desktop to read/write your local repository directly (not needed for read-only `mode="ui"` reviews)

## Build & Setup

No prebuilt binaries are committed. `build.ps1` generates the interop assembly from your local `UIAutomationCore.dll` and compiles `gemini-uia-helper.exe` in place:

```powershell
git clone https://github.com/PAImouxing/geminidock-win.git "$env:USERPROFILE\.local\share\geminidock-win"
cd "$env:USERPROFILE\.local\share\geminidock-win"

# 1. Build native UIA helper and run offline tests
powershell -ExecutionPolicy Bypass -File .\build.ps1
python .\test_geminidock_win.py

# 2. Register MCP server (supports antigravity / cursor / claude / all / print; creates .bak backup)
powershell -ExecutionPolicy Bypass -File .\setup-agent.ps1 -Agent antigravity

# 3. Zero-submit background dry-run check
powershell -ExecutionPolicy Bypass -File .\doctor.ps1 -DryRunTest
```

Restart your host client after registering MCP. See [docs/AGENT_SETUP.md](docs/AGENT_SETUP.md) for the guided setup and GemBridge notes.

## How It Works

- **No focus steal, Task-mode gated**: Uses UIA `ValuePattern`, `InvokePattern`, and `TogglePattern` only—zero `SetForegroundWindow`, synthetic input, or clipboard access. Every `dispatch` verifies Task mode is active and aborts with exit code `12` instead of accidentally posting into regular Chat mode.
- **Detached async watcher & short long-polling**: `dispatch` with `no_wait: true` spawns a detached Windows background watcher that tracks `result.md` / UI state in `tasks.json`. Poll with `status(task_id, wait_seconds=20)` to avoid host MCP timeouts; abort anytime with `cancel` or JSON-RPC `notifications/cancelled`.
- **Confirmation card gate (`needs_approval`)**: When Gemini pauses on an action prompt (`Do you want to run` / `Allow once` / `要运行吗`), the watcher halts with exit code `19` instead of nudging or marking stalled. Continuing requires an explicit `approve` call with `user_confirmed: true` and an allowlisted button name.
- **Safe context packing**: `dispatch` accepts `context_files`, `context_dirs`, and `git_diff_cwd` (`git_diff_base` / `git_diff_staged`, guarded against git flag injection). Sensitive paths (`.env*`, `.ssh`, `*.pem`/`*.key`, `id_rsa`, `cookies`, `credentials.json`) and symlinks are blocked. Contexts over `24 KiB` are written to `.gemini-task/<task_id>/context.md` instead of freezing the editor.
- **Concurrency isolation & post-run diff audit**: Same-directory `mode="file"` tasks are mutually excluded by default (cross-project and read-only `mode="ui"` tasks can run concurrently), and background watchers will not misread another task's active window. On completion, a git baseline diff audit reports `newly_changed_files`, `diff_stat`, unauthorized `git commit` (`head_changed`), `allowed_files` violations, and accidental `[REDACTED` leaks.
- **Pacing & safety cooldown**: Enforces a minimum `4s` interval between real dispatches and trips a cooldown (exit code `20`) on captcha, auth wall, or rate-limit banners (`python geminidock_win.py reset-cooldown` to clear after resolving).
- **Local rule profiles**: Drop project-specific markdown rules into `gemini-skills/` (gitignored). `check` lists `available_skills`, and `dispatch` can mount them via `skill_profiles`.

## MCP Tools

Stdio JSON-RPC 2.0 (supports both newline-delimited and `Content-Length` framing). Read-only tools declare `readOnlyHint: true`.

| Tool | Read-only | Purpose | Key arguments |
| :--- | :---: | :--- | :--- |
| `check` | Yes | Inspect Gemini window, Virtual Desktop, Task mode, memory usage, cooldown, and `available_skills` | none |
| `dispatch` | No | Submit a Task-mode job with optional async watcher, context packer, whitelist, and skill profiles | `dir`, `brief_text`, `mode`, `allowed_files`, `skill_profiles`, `context_files`, `context_dirs`, `git_diff_cwd`, `git_diff_base`, `git_diff_staged`, `gembridge_hint`, `no_wait`, `wait_seconds`, `dry_run` |
| `status` | Yes | List tasks or long-poll a single `task_id` for state, result text, and post-run `audit` | `task_id`, `wait_seconds`, `max_chars`, `all` |
| `approve` | No | Click an allowlisted button on a `needs_approval` card (requires `user_confirmed: true`) | `task_id`, `button`, `user_confirmed`, `no_wait`, `wait_seconds` |
| `followup` | No | Continue an existing `task_id` thread (verifies/selects recorded chat title by default) | `task_id`, `text`, `no_wait`, `wait_seconds`, `force_current_chat`, `dry_run` |
| `cancel` | No | Terminate the background watcher and click Gemini's Stop button | `task_id` |
| `list_chats` | Yes | List visible sidebar chat titles | none |
| `read_chat` | Yes | Read latest reply, busy state, and confirmation card from current or selected chat | `title`, `max_chars` |

## Exit Codes

`0` success · `11` window missing/minimized · `12` Task mode gate failed · `14` editor/submit/chat-switch error · `16` stalled before `DONE` · `18` window busy or same-repo write conflict · `19` `needs_approval` · `20` `blocked_safety` (captcha/auth/rate-limit cooldown) · `124` timeout.

## Caveats

- **Do not minimize `Gemini.exe`**: Chromium suspends rendering when iconic and breaks UIA (guarded with exit code `11`). Keep the window expanded on Virtual Desktop 2.
- **Task sizing**: Gemini Desktop Task mode does not expose reasoning-effort knobs. It works best for scoped file edits, unit tests, docs, and `git_diff_cwd` code reviews—keep large cross-module refactors in your primary agent.
- **Safety**: Operates strictly via local UI Automation with no credential extraction or API proxying. Pair with `GemBridge --standard` (no arbitrary shell) and review `git diff` before committing.

## Credits

- [hejingzhouai/geminidock](https://github.com/hejingzhouai/geminidock)
- [mingzi206-gh/GemBridge](https://github.com/mingzi206-gh/GemBridge)

## License

[MIT](LICENSE)
