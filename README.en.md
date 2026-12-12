[简体中文](README.md) | **English**

# geminidock-win

Turn the official Windows Gemini Desktop app (Task mode) into a background CLI and Stdio MCP server for Antigravity, Claude Code, Codex, and Cursor.

Offload scoped coding, unit tests, and `git diff` reviews to your signed-in Gemini Desktop window while your primary agent keeps working. Results land in `.gemini-task/`, and your main agent reviews the final `git diff`. No cookie scraping, no private API proxying, no mouse hijacking, and no clipboard clobbering.

## What It Looks Like

Keep `Gemini.exe` expanded on Virtual Desktop 2, then run the probe from Desktop 1:

```text
> powershell -ExecutionPolicy Bypass -File .\doctor.ps1 -DryRunTest

[1] Checking Gemini.exe window & Task mode (read-only)...
{
  "ok": true,
  "in_other_virtual_desktop": true,
  "editor_placeholder": "Describe a task",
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

`foreground_unchanged: true` means your active window stayed put; `cloaked_after: 2` means Gemini stayed on Virtual Desktop 2. `--dry-run` writes the prompt, verifies the Send button lights up, and clears the editor without sending anything.

## Setup

Needs Windows 10/11 (x64), Python 3.9+ (stdlib only), and the signed-in [Windows Gemini Desktop app](https://gemini.google/desktop) with Task mode. The native UIA helper compiles with the built-in `.NET Framework 4.x` `csc.exe`—no Visual Studio required.

No binaries are committed. Build locally in a few seconds:

```powershell
git clone https://github.com/PAImouxing/geminidock-win.git "$env:USERPROFILE\.local\share\geminidock-win"
cd "$env:USERPROFILE\.local\share\geminidock-win"

powershell -ExecutionPolicy Bypass -File .\build.ps1
python .\test_geminidock_win.py
powershell -ExecutionPolicy Bypass -File .\setup-agent.ps1 -Agent antigravity
powershell -ExecutionPolicy Bypass -File .\doctor.ps1 -DryRunTest
```

`setup-agent.ps1` supports `antigravity`, `cursor`, `claude`, `all`, and `print` (writes a `.bak` backup first). Restart your host client after registering MCP.

If you want Gemini Desktop to edit local repository files directly, pair it with [GemBridge](https://github.com/mingzi206-gh/GemBridge) (not needed for read-only `mode="ui"` code reviews). Full setup and troubleshooting notes live in [docs/AGENT_SETUP.md](docs/AGENT_SETUP.md).

## Why It's Built This Way

1. **`CUIAutomation8` with `AutoSetFocus = 0`, no synthetic input.** Most desktop automation steals focus or overwrites your clipboard with `Ctrl+V`. Disabling `AutoSetFocus` keeps typing, mode toggling, and button clicks in the background so Desktop 1 stays untouched.
2. **No cookies, no reverse-engineered web protocols.** Private web endpoints break whenever the frontend ships, and Windows Chrome v20 locks cookies down anyway. Driving the official app requires keeping the window unminimized, which is a fair trade for staying clean and low-maintenance.
3. **Fire-and-poll instead of blocking for 15 minutes.** Long synchronous calls trip host MCP timeouts. `no_wait: true` spawns a detached background watcher that tracks `result.md` while you poll `status`. Same-directory file-mode writes are mutually excluded by default; cross-project tasks and read-only reviews run concurrently without watchers misreading another task's window.
4. **Stop and ask a human on confirmation cards.** When Gemini pops up an action prompt (`Do you want to run` / `Allow once`), the watcher halts with exit code `19` instead of nudging it as stalled. Resuming requires an explicit `approve` call with `user_confirmed: true` and an allowlisted button name. Captchas, auth walls, and rate limits trip a cooldown (exit code `20`) immediately.
5. **Verify the repo after `DONE`, not just the model's summary.** Each dispatch records a git baseline (`HEAD` and dirty files). On completion, a post-run audit checks `newly_changed_files`, `diff_stat`, unauthorized commits (`head_changed`), `allowed_files` violations, and accidental `[REDACTED` strings in the diff.

## Files on Disk

```text
<target-repo>/
└── .gemini-task/
    └── <task_id>/
        ├── prompt.txt       full task brief sent to Gemini
        ├── context.md       auto-offloaded when packed context > 24 KiB
        └── result.md        final summary written by Gemini ending with DONE

%LOCALAPPDATA%\geminidock-win\state\
├── tasks.json               task ledger, chat titles, and post-run diff audits
├── safety.json              4s send pacing, cooldown state, active window task ID
└── logs\                    background watcher logs (kept out of your repo)
```

Drop project-specific markdown rules into `gemini-skills/*.md` (gitignored). `check` lists `available_skills`, and `dispatch` accepts `skill_profiles` so your host agent does not burn tokens re-pasting static guardrails.

## MCP Tools

Stdio JSON-RPC 2.0 (supports both newline-delimited and `Content-Length` framing, plus `notifications/cancelled`). Read-only tools declare `readOnlyHint: true`.

| Tool | Read-only | Purpose | Key arguments |
| --- | --- | --- | --- |
| `check` | Yes | Window, Virtual Desktop, Task mode, memory usage, cooldown, and `available_skills` | none |
| `dispatch` | No | Submit a job (async watcher, context packer, write whitelist, skill profiles) | `dir`, `brief_text`, `mode`, `allowed_files`, `skill_profiles`, `context_files`, `context_dirs`, `git_diff_cwd`, `git_diff_base`, `git_diff_staged`, `gembridge_hint`, `no_wait`, `wait_seconds`, `dry_run` |
| `status` | Yes | List tasks or long-poll a single `task_id` for state, result, and `audit` | `task_id`, `wait_seconds`, `max_chars`, `all` |
| `approve` | No | Click an allowlisted button on a `needs_approval` card (`user_confirmed: true` required) | `task_id`, `button`, `user_confirmed`, `no_wait`, `wait_seconds` |
| `followup` | No | Follow up in the same thread (verifies/selects recorded chat title by default) | `task_id`, `text`, `no_wait`, `wait_seconds`, `force_current_chat`, `dry_run` |
| `cancel` | No | Stop the background watcher and click Gemini's Stop button | `task_id` |
| `list_chats` | Yes | List visible sidebar chat titles | none |
| `read_chat` | Yes | Read the latest reply and confirmation card state | `title`, `max_chars` |

Context packing (`context_files`, `context_dirs`, `git_diff_cwd`) skips `.git`, `node_modules`, binaries, and symlinks, blocks `.env*`, `.ssh`, `*.pem`/`*.key`, `id_rsa`, `cookies`, and `credentials.json`, and rejects leading-dash `git_diff_base` flag injection.

## CLI Quick Reference

```powershell
python .\geminidock_win.py check
python .\geminidock_win.py list-chats
python .\geminidock_win.py dispatch --dir D:\repo\app --brief "Add unit tests" --allowed-file tests/*.py --no-wait
python .\geminidock_win.py dispatch --dir D:\repo\app --brief "Review diff" --mode ui --git-diff-cwd D:\repo\app --git-diff-base HEAD --no-wait
python .\geminidock_win.py status --task-id <id> --wait-seconds 20
python .\geminidock_win.py approve --task-id <id> --button "Allow once" --user-confirmed --no-wait
python .\geminidock_win.py cancel --task-id <id>
python .\geminidock_win.py reset-cooldown
```

Exit codes: `0` ok · `11` window missing/minimized · `12` not in Task mode · `14` submit/chat-switch error · `16` stopped without `DONE` · `18` busy or same-dir write conflict · `19` `needs_approval` · `20` `blocked_safety` cooldown · `124` timeout.

## Caveats

- **Don't minimize `Gemini.exe`.** Chromium pauses rendering when minimized and UIA stops seeing controls (exits with `11` instead of popping up the window). Keep it expanded on Virtual Desktop 2 (`Win + Tab`).
- **Pick the right tasks.** Gemini Desktop Task mode has no reasoning-effort toggle. It works best for well-scoped edits, unit tests, docs, and `git_diff_cwd` reviews—keep large cross-module refactors in your main agent.
- **Stay reasonable.** Built for low-frequency personal use with a default 4s send interval. Pair with `GemBridge --standard` (no arbitrary shell) and review `git diff` before committing.

## Credits

- [hejingzhouai/geminidock](https://github.com/hejingzhouai/geminidock): original macOS concept and `.gemini-task` handoff layout.
- [mingzi206-gh/GemBridge](https://github.com/mingzi206-gh/GemBridge): local repo Remote MCP gateway, pre-edit snapshots, and atomic patching.

## License

[MIT](LICENSE)
