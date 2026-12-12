#!/usr/bin/env python3
"""
GeminiDock-Win: Windows-native zero-focus-steal CLI orchestrator for Gemini Desktop (Task mode).
Zero third-party dependencies (Python 3.9+ stdlib only).
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_HELPER = SCRIPT_DIR / "gemini-uia-helper.exe"
DEFAULT_STATE_DIR = Path(
    os.environ.get("GEMINIDOCK_STATE_DIR")
    or (Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "geminidock-win" / "state")
)

STILL_ACTIVE = 259
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return code.value == STILL_ACTIVE
        return False
    finally:
        kernel32.CloseHandle(handle)


class DispatchLock:
    """Atomic Windows file lock with live-PID stale lock recovery."""

    def __init__(self, state_dir: Path, timeout_sec: float = 30.0) -> None:
        self.state_dir = state_dir
        self.lock_path = state_dir / "dispatch.lock"
        self.timeout_sec = timeout_sec
        self._acquired = False

    def __enter__(self) -> "DispatchLock":
        self.state_dir.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + self.timeout_sec
        while True:
            try:
                fd = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(
                        {"pid": os.getpid(), "created_at": time.time()},
                        fh,
                        ensure_ascii=False,
                    )
                self._acquired = True
                return self
            except FileExistsError:
                if self._try_break_stale_lock():
                    continue
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"Timed out waiting for dispatch lock: {self.lock_path}")
                time.sleep(0.25)

    def _try_break_stale_lock(self) -> bool:
        try:
            raw = self.lock_path.read_text(encoding="utf-8")
            info = json.loads(raw) if raw.strip() else {}
            owner_pid = int(info.get("pid", 0))
            created_at = float(info.get("created_at", 0.0))
        except (OSError, ValueError, TypeError):
            # Lock file might be half-written; only clear if older than 5s.
            try:
                age = time.time() - self.lock_path.stat().st_mtime
                if age > 5.0:
                    self.lock_path.unlink(missing_ok=True)
                    return True
            except OSError:
                return True
            return False

        # Reclaim if owner process is dead or lock held abnormally long (>180s).
        if not is_pid_alive(owner_pid) or (time.time() - created_at) > 180.0:
            try:
                self.lock_path.unlink(missing_ok=True)
                return True
            except OSError:
                return False
        return False

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._acquired:
            try:
                self.lock_path.unlink(missing_ok=True)
            except OSError:
                pass
            self._acquired = False


def get_helper_bin() -> Path:
    env_bin = os.environ.get("GEMINIDOCK_HELPER_BIN")
    return Path(env_bin) if env_bin else DEFAULT_HELPER


def run_helper(args: List[str], timeout_sec: float = 45.0) -> Tuple[int, Dict[str, Any]]:
    helper = get_helper_bin()
    if not helper.exists():
        return 15, {
            "ok": False,
            "code": 15,
            "error": f"Helper binary missing: {helper}. Run build.ps1 first.",
        }
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    cmd = [str(helper)] + args
    if helper.suffix.lower() == ".py":
        cmd = [sys.executable, str(helper)] + args

    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_sec,
        creationflags=creationflags,
    )
    out = (proc.stdout or "").strip()
    if not out:
        return proc.returncode or 1, {
            "ok": False,
            "code": proc.returncode or 1,
            "error": (proc.stderr or "Empty output from helper").strip(),
        }
    last_line = out.splitlines()[-1].strip()
    try:
        parsed = json.loads(last_line)
    except json.JSONDecodeError:
        parsed = {"ok": proc.returncode == 0, "raw": out}
    return proc.returncode, parsed


def result_is_done(result_path: Path) -> bool:
    if not result_path.exists():
        return False
    try:
        lines = [ln.strip() for ln in result_path.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    except OSError:
        return False
    return bool(lines) and lines[-1] == "DONE"


def build_task_prompt(
    task_id: str,
    target_dir: Path,
    brief_text: str,
    result_path: Path,
    mode: str,
    use_gembridge_hint: bool,
) -> str:
    bridge_line = (
        "- 你已挂载 GemBridge / 本地文件 MCP 工具，请直接通过文件工具读取和修改目标目录内的代码。\n"
        if use_gembridge_hint
        else "- 请直接使用本机工作区文件能力读取和修改目标目录内的代码。\n"
    )
    output_contract = (
        f"- 完成后，必须把「修改文件清单 / 核心改动说明 / 自检结果 / 遗留风险」写入 `{result_path}`，"
        "并且**最后一行必须单独写 `DONE`**（不要加标点或代码块包裹 `DONE`）。"
        if mode == "file"
        else "- 完成后，请在回复末尾给出「修改/方案摘要 / 风险提示」，最后一行单独写 `DONE`。"
    )
    extra_rules = (os.environ.get("GEMINIDOCK_EXTRA_RULES") or "").strip()
    extra_block = f"  4. {extra_rules}\n" if extra_rules else ""
    return (
        f"[NEW_TASK_ISOLATION id={task_id}]\n"
        "请忽略本窗口此前任何无关历史上下文，严格执行以下独立工程任务：\n\n"
        f"- **目标目录**：`{target_dir}`\n"
        f"- **结果文件**：`{result_path}`\n"
        f"{bridge_line}"
        "- **绝对红线**：\n"
        "  1. 仅修改任务书明确允许的文件范围，严禁越权改动目标目录外的无关路径或系统敏感目录。\n"
        "  2. 严禁执行 `git commit`、`git push`、`rm -rf` 等破坏性或远端提交命令（交由主代理审核 diff 后收口）。\n"
        "  3. 仅编写与运行离线单元测试/静态检查，严禁触发外部生产接口或真实账号端到端消息发送。\n"
        f"{extra_block}"
        f"{output_contract}\n\n"
        "---\n"
        "## 任务书正文\n\n"
        f"{brief_text.strip()}\n"
    )


def load_tasks(state_dir: Path) -> Dict[str, Any]:
    path = state_dir / "tasks.json"
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def save_task_record(state_dir: Path, task_id: str, record: Dict[str, Any]) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    tasks = load_tasks(state_dir)
    tasks[task_id] = record
    # Keep latest 100 tasks to prevent unbounded growth.
    if len(tasks) > 100:
        ordered = sorted(tasks.items(), key=lambda kv: float(kv[1].get("created_at", 0.0)))
        tasks = dict(ordered[-100:])
    tmp = state_dir / f"tasks.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp"
    tmp.write_text(json.dumps(tasks, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(state_dir / "tasks.json"))


def cmd_check(_args: argparse.Namespace) -> int:
    code, data = run_helper(["check"])
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return code


def cmd_dump(_args: argparse.Namespace) -> int:
    code, data = run_helper(["dump"])
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return code


def cmd_status(args: argparse.Namespace) -> int:
    state_dir = Path(args.state_dir)
    tasks = load_tasks(state_dir)
    items = sorted(tasks.values(), key=lambda r: float(r.get("created_at", 0.0)), reverse=True)
    if not args.all:
        items = items[:10]
    print(json.dumps({"ok": True, "state_dir": str(state_dir), "tasks": items}, ensure_ascii=False, indent=2))
    return 0


def cmd_dispatch(args: argparse.Namespace) -> int:
    target_dir = Path(args.dir).resolve()
    if not target_dir.exists() or not target_dir.is_dir():
        print(json.dumps({"ok": False, "code": 2, "error": f"Target directory does not exist: {target_dir}"}, ensure_ascii=False))
        return 2

    if args.brief_file:
        brief_text = Path(args.brief_file).read_text(encoding="utf-8").strip()
    else:
        brief_text = (args.brief or "").strip()

    if not brief_text:
        print(json.dumps({"ok": False, "code": 2, "error": "Brief text is empty."}, ensure_ascii=False))
        return 2

    state_dir = Path(args.state_dir)
    task_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    task_dir = target_dir / ".gemini-task" / task_id
    prompt_file = task_dir / "prompt.txt"
    result_path = task_dir / "result.md"

    task_dir.mkdir(parents=True, exist_ok=True)
    full_prompt = build_task_prompt(
        task_id=task_id,
        target_dir=target_dir,
        brief_text=brief_text,
        result_path=result_path,
        mode=args.mode,
        use_gembridge_hint=args.gembridge_hint,
    )
    prompt_file.write_text(full_prompt, encoding="utf-8")

    record: Dict[str, Any] = {
        "task_id": task_id,
        "dir": str(target_dir),
        "mode": args.mode,
        "result_path": str(result_path),
        "status": "dispatching",
        "created_at": time.time(),
        "dry_run": bool(args.dry_run),
    }

    if not args.dry_run:
        save_task_record(state_dir, task_id, record)

    helper = get_helper_bin()
    use_single_proc_watch = (
        not args.dry_run
        and not args.no_wait
        and args.mode == "ui"
        and helper.suffix.lower() == ".exe"
    )

    if use_single_proc_watch:
        watch_args = [
            "dispatch-watch",
            "--prompt-file",
            str(prompt_file),
            "--mode",
            "ui",
            "--result-file",
            str(result_path),
            "--new-chat" if not args.reuse_chat else "--no-new-chat",
            "--require-task-mode" if args.require_task_mode else "--no-require-task-mode",
            "--timeout-sec",
            str(max(10.0, args.timeout * 60.0)),
            "--poll-ms",
            str(max(80, int(args.poll_interval * 1000))),
        ]
        with DispatchLock(state_dir):
            code, res = run_helper(watch_args, timeout_sec=max(60.0, args.timeout * 60.0 + 30.0))
        if code != 0 or not res.get("ok"):
            record["status"] = "failed"
            record["error"] = res.get("error", "Helper dispatch-watch failed")
            save_task_record(state_dir, task_id, record)
            print(json.dumps({"ok": False, "code": code, "task_id": task_id, "helper": res}, ensure_ascii=False, indent=2))
            return code or 1
        reply_text = str(res.get("result") or "").strip()
        result_path.write_text(reply_text + ("\n" if reply_text.endswith("DONE") else "\nDONE\n"), encoding="utf-8")
        record["status"] = "done"
        record["finished_at"] = time.time()
        save_task_record(state_dir, task_id, record)
        print(
            json.dumps(
                {
                    "ok": True,
                    "task_id": task_id,
                    "status": "done",
                    "result_path": str(result_path),
                    "dispatch_ms": res.get("dispatch_ms"),
                    "total_ms": res.get("total_ms"),
                    "foreground_unchanged": res.get("foreground_unchanged"),
                    "cloaked_after": res.get("cloaked_after"),
                    "result": reply_text,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    helper_args = [
        "dispatch",
        "--prompt-file",
        str(prompt_file),
        "--new-chat" if not args.reuse_chat else "--no-new-chat",
        "--require-task-mode" if args.require_task_mode else "--no-require-task-mode",
    ]
    if args.dry_run:
        helper_args.append("--dry-run")

    with DispatchLock(state_dir):
        code, res = run_helper(helper_args, timeout_sec=60.0)

    if code != 0 or not res.get("ok"):
        record["status"] = "failed"
        record["error"] = res.get("error", "Helper dispatch failed")
        if not args.dry_run:
            save_task_record(state_dir, task_id, record)
        else:
            _cleanup_dry_run_dir(task_dir)
        print(json.dumps({"ok": False, "code": code, "task_id": task_id, "helper": res}, ensure_ascii=False, indent=2))
        return code or 1

    if args.dry_run:
        _cleanup_dry_run_dir(task_dir)
        print(json.dumps({"ok": True, "dry_run": True, "task_id": task_id, "helper": res}, ensure_ascii=False, indent=2))
        return 0

    record["status"] = "running"
    record["dispatched_at"] = time.time()
    save_task_record(state_dir, task_id, record)

    if args.no_wait:
        print(json.dumps({"ok": True, "task_id": task_id, "status": "running", "result_path": str(result_path), "helper": res}, ensure_ascii=False, indent=2))
        return 0

    return _wait_for_completion(
        state_dir=state_dir,
        task_id=task_id,
        record=record,
        result_path=result_path,
        mode=args.mode,
        timeout_min=args.timeout,
        poll_sec=args.poll_interval,
        max_nudge=args.max_nudge,
    )


def _cleanup_dry_run_dir(task_dir: Path) -> None:
    try:
        for child in task_dir.glob("*"):
            child.unlink(missing_ok=True)
        task_dir.rmdir()
        parent = task_dir.parent
        if parent.name == ".gemini-task" and not any(parent.iterdir()):
            parent.rmdir()
    except OSError:
        pass


def _wait_for_completion(
    state_dir: Path,
    task_id: str,
    record: Dict[str, Any],
    result_path: Path,
    mode: str,
    timeout_min: float,
    poll_sec: float,
    max_nudge: int,
) -> int:
    deadline = time.monotonic() + max(10.0, timeout_min * 60.0)
    idle_strikes = 0
    nudges = 0
    last_tail = ""
    last_ui_poll = 0.0
    file_check_step = max(0.08, min(poll_sec, 0.2))

    while time.monotonic() < deadline:
        if mode == "file" and result_is_done(result_path):
            record["status"] = "done"
            record["finished_at"] = time.time()
            save_task_record(state_dir, task_id, record)
            content = result_path.read_text(encoding="utf-8", errors="replace")
            print(
                json.dumps(
                    {
                        "ok": True,
                        "task_id": task_id,
                        "status": "done",
                        "result_path": str(result_path),
                        "result": content,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0

        now = time.monotonic()
        # In file mode, avoid launching helper processes on every 150ms file check; poll UI only every 6s for stall detection.
        if mode == "file" and (now - last_ui_poll) < 6.0:
            time.sleep(file_check_step)
            continue

        last_ui_poll = now
        code, poll = run_helper(["poll-state"], timeout_sec=30.0)
        if code == 0 and poll.get("ok"):
            busy = bool(poll.get("busy"))
            last_tail = str(poll.get("reply") or poll.get("text_tail") or "")
            if busy:
                idle_strikes = 0
            else:
                idle_strikes += 1
                if mode == "ui" and idle_strikes >= 2 and last_tail.strip():
                    result_path.write_text(last_tail.strip() + "\nDONE\n", encoding="utf-8")
                    record["status"] = "done"
                    record["finished_at"] = time.time()
                    save_task_record(state_dir, task_id, record)
                    print(
                        json.dumps(
                            {
                                "ok": True,
                                "task_id": task_id,
                                "status": "done",
                                "result_path": str(result_path),
                                "result": last_tail.strip(),
                            },
                            ensure_ascii=False,
                            indent=2,
                        )
                    )
                    return 0

                if mode == "file" and idle_strikes >= 3:
                    if nudges < max_nudge:
                        nudges += 1
                        idle_strikes = 0
                        nudge_file = result_path.parent / f"nudge_{nudges}.txt"
                        nudge_file.write_text(
                            f"请继续完成任务并把最终结果写入 `{result_path}`，最后一行单独写 `DONE`。",
                            encoding="utf-8",
                        )
                        with DispatchLock(state_dir):
                            run_helper(["dispatch", "--prompt-file", str(nudge_file), "--no-new-chat", "--no-require-task-mode"])
                    else:
                        record["status"] = "stalled"
                        record["finished_at"] = time.time()
                        save_task_record(state_dir, task_id, record)
                        print(
                            json.dumps(
                                {
                                    "ok": False,
                                    "code": 16,
                                    "task_id": task_id,
                                    "error": "Generation stopped before DONE appeared in result.md",
                                    "result_path": str(result_path),
                                    "ui_tail": last_tail[-1200:],
                                },
                                ensure_ascii=False,
                                indent=2,
                            )
                        )
                        return 16

        time.sleep(file_check_step if mode == "file" else max(0.15, poll_sec))

    record["status"] = "timeout"
    record["finished_at"] = time.time()
    save_task_record(state_dir, task_id, record)
    print(
        json.dumps(
            {
                "ok": False,
                "code": 124,
                "task_id": task_id,
                "error": f"Timed out after {timeout_min} min waiting for completion.",
                "result_path": str(result_path),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 124


def cmd_followup(args: argparse.Namespace) -> int:
    state_dir = Path(args.state_dir)
    tasks = load_tasks(state_dir)
    rec = tasks.get(args.task_id)
    if not rec:
        print(json.dumps({"ok": False, "code": 2, "error": f"Unknown task_id: {args.task_id}"}, ensure_ascii=False))
        return 2

    result_path = Path(rec["result_path"])
    followup_file = result_path.parent / f"followup-{int(time.time())}.txt"
    followup_file.parent.mkdir(parents=True, exist_ok=True)
    prompt = (
        f"[FOLLOWUP task_id={args.task_id}]\n"
        f"{args.text.strip()}\n\n"
        f"完成后请更新 `{result_path}` 并在最后一行单独写 `DONE`。"
    )
    followup_file.write_text(prompt, encoding="utf-8")

    if not args.dry_run and result_path.exists():
        # Archive previous DONE marker so polling waits for the new completion.
        prev = result_path.read_text(encoding="utf-8", errors="replace").rstrip()
        if prev.endswith("DONE"):
            result_path.write_text(prev[:-4].rstrip() + "\n\n---\n(Followup in progress)\n", encoding="utf-8")

    helper_args = [
        "dispatch",
        "--prompt-file",
        str(followup_file),
        "--no-new-chat",
        "--no-require-task-mode",
    ]
    if args.dry_run:
        helper_args.append("--dry-run")

    with DispatchLock(state_dir):
        code, res = run_helper(helper_args, timeout_sec=60.0)

    if code != 0 or not res.get("ok"):
        print(json.dumps({"ok": False, "code": code, "task_id": args.task_id, "helper": res}, ensure_ascii=False, indent=2))
        return code or 1

    if args.dry_run:
        followup_file.unlink(missing_ok=True)
        print(json.dumps({"ok": True, "dry_run": True, "task_id": args.task_id, "helper": res}, ensure_ascii=False, indent=2))
        return 0

    return _wait_for_completion(
        state_dir=state_dir,
        task_id=args.task_id,
        record=rec,
        result_path=result_path,
        mode=str(rec.get("mode", "file")),
        timeout_min=args.timeout,
        poll_sec=args.poll_interval,
        max_nudge=args.max_nudge,
    )


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="geminidock-win", description="Windows zero-focus-steal orchestrator for Gemini Desktop (Task mode).")
    p.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR), help="State directory for dispatch.lock and tasks.json")
    sub = p.add_subparsers(dest="command", required=True)

    sp_check = sub.add_parser("check", help="Check Gemini.exe window, virtual desktop, and Task mode state.")
    sp_check.set_defaults(func=cmd_check)

    sp_dump = sub.add_parser("dump", help="Dump visible UIA buttons for diagnostics.")
    sp_dump.set_defaults(func=cmd_dump)

    sp_status = sub.add_parser("status", help="Show recent or all tracked tasks.")
    sp_status.add_argument("--all", action="store_true", help="Show all stored tasks")
    sp_status.set_defaults(func=cmd_status)

    sp_disp = sub.add_parser("dispatch", help="Dispatch a new Task-mode job to Gemini Desktop.")
    sp_disp.add_argument("--dir", required=True, help="Target project absolute directory")
    sp_disp.add_argument("--brief", default="", help="Inline task brief text")
    sp_disp.add_argument("--brief-file", default="", help="Path to UTF-8 task brief file")
    sp_disp.add_argument("--mode", choices=["file", "ui"], default="file", help="Completion detection mode")
    sp_disp.add_argument("--timeout", type=float, default=15.0, help="Timeout in minutes")
    sp_disp.add_argument("--poll-interval", type=float, default=0.18, help="Polling interval in seconds (default 0.18s)")
    sp_disp.add_argument("--max-nudge", type=int, default=1, help="Auto-nudge count if stopped before DONE")
    sp_disp.add_argument("--reuse-chat", action="store_true", help="Reuse current chat instead of clicking New chat")
    sp_disp.add_argument("--no-require-task-mode", dest="require_task_mode", action="store_false", default=True, help="Disable hard Task mode gate")
    sp_disp.add_argument("--gembridge-hint", action="store_true", help="Include GemBridge/MCP file-access hint in prompt")
    sp_disp.add_argument("--no-wait", action="store_true", help="Return immediately after submitting")
    sp_disp.add_argument("--dry-run", action="store_true", help="Verify background SetValue + Send button ready without clicking Send")
    sp_disp.set_defaults(func=cmd_dispatch)

    sp_fu = sub.add_parser("followup", help="Send a follow-up prompt in the active task thread.")
    sp_fu.add_argument("--task-id", required=True, help="Existing task_id")
    sp_fu.add_argument("--text", required=True, help="Follow-up instruction")
    sp_fu.add_argument("--timeout", type=float, default=15.0, help="Timeout in minutes")
    sp_fu.add_argument("--poll-interval", type=float, default=0.18, help="Polling interval in seconds (default 0.18s)")
    sp_fu.add_argument("--max-nudge", type=int, default=1, help="Auto-nudge count")
    sp_fu.add_argument("--dry-run", action="store_true", help="Verify without clicking Send")
    sp_fu.set_defaults(func=cmd_followup)

    return p


def main(argv: Optional[List[str]] = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
