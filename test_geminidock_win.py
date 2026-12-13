#!/usr/bin/env python3
"""Unit and mock-E2E tests for GeminiDock-Win v2 (never sends real messages to Gemini)."""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import geminidock_win as gd  # noqa: E402
import mcp_server  # noqa: E402


class TestGeminiDockWin(unittest.TestCase):
    def test_result_is_done_contract(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "result.md"
            self.assertFalse(gd.result_is_done(p))
            p.write_text("Working...\n", encoding="utf-8")
            self.assertFalse(gd.result_is_done(p))
            p.write_text("Summary\n```text\nDONE\n```\n", encoding="utf-8")
            self.assertFalse(gd.result_is_done(p))
            p.write_text("Summary\n\nDONE\n\n", encoding="utf-8")
            self.assertTrue(gd.result_is_done(p))

    def test_redact_sensitive(self) -> None:
        raw = "cookie __Secure-1PSID=secret_cookie_value; Authorization: Bearer abcdef1234567890"
        cleaned = gd.redact_sensitive(raw)
        self.assertNotIn("secret_cookie_value", cleaned)
        self.assertNotIn("abcdef1234567890", cleaned)
        self.assertIn("[REDACTED]", cleaned)

    def test_dispatch_lock_reclaims_dead_pid(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sd = Path(td)
            lock_path = sd / "dispatch.lock"
            lock_path.write_text(json.dumps({"pid": 999999, "created_at": 1.0}), encoding="utf-8")
            with gd.DispatchLock(sd, timeout_sec=3.0):
                self.assertTrue(lock_path.exists())
                owner = json.loads(lock_path.read_text(encoding="utf-8"))
                self.assertEqual(owner["pid"], os.getpid())
            self.assertFalse(lock_path.exists())

    def test_build_task_prompt_injects_guardrails(self) -> None:
        p = gd.build_task_prompt(
            task_id="t-001",
            target_dir=Path(r"D:\repo\demo"),
            brief_text="Implement feature X",
            result_path=Path(r"D:\repo\demo\.gemini-task\t-001\result.md"),
            mode="file",
            use_gembridge_hint=True,
        )
        self.assertIn("[NEW_TASK_ISOLATION id=t-001]", p)
        self.assertIn("git commit", p)
        self.assertIn("目标目录外", p)
        self.assertIn("GemBridge", p)
        self.assertIn("DONE", p)

    def test_mock_helper_file_mode_dispatch_and_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            state_dir = td_path / "state"
            target_dir = td_path / "project"
            target_dir.mkdir()

            mock_helper = td_path / "mock_helper.py"
            mock_helper.write_text(
                textwrap.dedent(
                    """
                    import json, re, sys
                    from pathlib import Path

                    cmd = sys.argv[1]
                    if cmd == "check":
                        print(json.dumps({"ok": True, "is_task_mode": True, "minimized": False}))
                        sys.exit(0)
                    if cmd == "dispatch":
                        dry = "--dry-run" in sys.argv
                        pf_idx = sys.argv.index("--prompt-file") + 1
                        prompt_text = Path(sys.argv[pf_idx]).read_text(encoding="utf-8")
                        if "--require-task-mode" not in sys.argv and not dry:
                            print(json.dumps({"ok": False, "code": 12, "error": "missing task mode"}))
                            sys.exit(12)
                        if dry:
                            print(json.dumps({"ok": True, "dry_run": True, "foreground_unchanged": True}))
                            sys.exit(0)
                        m = re.search(r"结果文件\\*\\*：`([^`]+)`", prompt_text)
                        if m:
                            Path(m.group(1)).write_text("Mock edit complete\\nDONE\\n", encoding="utf-8")
                        print(json.dumps({"ok": True, "submitted": True, "foreground_unchanged": True, "chats_top": "Mock Chat 1"}))
                        sys.exit(0)
                    if cmd == "poll-state":
                        print(json.dumps({"ok": True, "busy": False, "has_confirm_card": False, "confirm_buttons": [], "chats_top": "Mock Chat 1", "text_tail": "Mock UI reply"}))
                        sys.exit(0)
                    """
                ).strip(),
                encoding="utf-8",
            )

            env = os.environ.copy()
            env["GEMINIDOCK_HELPER_BIN"] = str(mock_helper)
            env["GEMINIDOCK_STATE_DIR"] = str(state_dir)
            env["GEMINIDOCK_MIN_SEND_INTERVAL_SEC"] = "0"

            r_dry = subprocess.run(
                [sys.executable, str(ROOT / "geminidock_win.py"), "dispatch", "--dir", str(target_dir), "--brief", "dry test", "--dry-run"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                check=False,
            )
            self.assertEqual(r_dry.returncode, 0, r_dry.stdout + r_dry.stderr)
            self.assertFalse((target_dir / ".gemini-task").exists())

            r_run = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "geminidock_win.py"),
                    "dispatch",
                    "--dir",
                    str(target_dir),
                    "--brief",
                    "implement mock task",
                    "--poll-interval",
                    "0.1",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                check=False,
            )
            self.assertEqual(r_run.returncode, 0, r_run.stdout + r_run.stderr)
            payload = json.loads(r_run.stdout)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["status"], "done")
            self.assertIn("Mock edit complete", payload["result"])

            r_st = subprocess.run(
                [sys.executable, str(ROOT / "geminidock_win.py"), "status"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                check=False,
            )
            self.assertEqual(r_st.returncode, 0)
            st_data = json.loads(r_st.stdout)
            self.assertEqual(len(st_data["tasks"]), 1)
            self.assertEqual(st_data["tasks"][0]["chat_title"], "Mock Chat 1")

    def test_async_detached_watcher_and_status_long_poll(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            state_dir = td_path / "state"
            target_dir = td_path / "project"
            target_dir.mkdir()

            mock_helper = td_path / "mock_async_helper.py"
            mock_helper.write_text(
                textwrap.dedent(
                    """
                    import json, sys
                    cmd = sys.argv[1]
                    if cmd == "dispatch":
                        print(json.dumps({"ok": True, "submitted": True, "foreground_unchanged": True, "chats_top": "Async Task Chat"}))
                        sys.exit(0)
                    if cmd == "poll-state":
                        print(json.dumps({"ok": True, "busy": True, "has_confirm_card": False, "confirm_buttons": [], "chats_top": "Async Task Chat", "text_tail": "Working..."}))
                        sys.exit(0)
                    """
                ).strip(),
                encoding="utf-8",
            )

            env = os.environ.copy()
            env["GEMINIDOCK_HELPER_BIN"] = str(mock_helper)
            env["GEMINIDOCK_STATE_DIR"] = str(state_dir)
            env["GEMINIDOCK_MIN_SEND_INTERVAL_SEC"] = "0"

            r_disp = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "geminidock_win.py"),
                    "dispatch",
                    "--dir",
                    str(target_dir),
                    "--brief",
                    "async work",
                    "--no-wait",
                    "--poll-interval",
                    "0.1",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                check=False,
            )
            self.assertEqual(r_disp.returncode, 0, r_disp.stdout + r_disp.stderr)
            disp = json.loads(r_disp.stdout)
            self.assertEqual(disp["status"], "running")
            task_id = disp["task_id"]
            result_path = Path(disp["result_path"])

            def _delayed_done() -> None:
                time.sleep(0.45)
                result_path.write_text("Async result ready\nDONE\n", encoding="utf-8")

            t = threading.Thread(target=_delayed_done, daemon=True)
            t.start()

            r_poll = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "geminidock_win.py"),
                    "status",
                    "--task-id",
                    task_id,
                    "--wait-seconds",
                    "6",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                check=False,
            )
            t.join(timeout=2.0)
            self.assertEqual(r_poll.returncode, 0, r_poll.stdout + r_poll.stderr)
            st = json.loads(r_poll.stdout)
            self.assertEqual(st["task"]["status"], "done")
            self.assertIn("Async result ready", st["task"]["result"])
            wpid = int(disp.get("worker_pid") or 0)
            deadline = time.monotonic() + 3.0
            while wpid > 0 and gd.is_pid_alive(wpid) and time.monotonic() < deadline:
                time.sleep(0.05)

    def test_confirm_card_pauses_and_approve_gate_enforced(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            state_dir = td_path / "state"
            target_dir = td_path / "project"
            target_dir.mkdir()
            marker_file = td_path / "approved.flag"
            nudge_log = td_path / "nudge.log"
            result_target_holder = td_path / "result_path.txt"

            mock_helper = td_path / "mock_confirm_helper.py"
            mock_helper.write_text(
                textwrap.dedent(
                    f"""
                    import json, re, sys
                    from pathlib import Path

                    marker = Path({str(marker_file)!r})
                    nudge_log = Path({str(nudge_log)!r})
                    holder = Path({str(result_target_holder)!r})
                    cmd = sys.argv[1]

                    if cmd == "dispatch":
                        pf_idx = sys.argv.index("--prompt-file") + 1
                        txt = Path(sys.argv[pf_idx]).read_text(encoding="utf-8")
                        if "请继续完成任务" in txt:
                            nudge_log.write_text("NUDGED", encoding="utf-8")
                        m = re.search(r"结果文件\\*\\*：`([^`]+)`", txt)
                        if m:
                            holder.write_text(m.group(1), encoding="utf-8")
                        print(json.dumps({{"ok": True, "submitted": True, "chats_top": "Confirm Thread"}}))
                        sys.exit(0)
                    if cmd == "poll-state":
                        if not marker.exists():
                            print(json.dumps({{
                                "ok": True,
                                "busy": False,
                                "has_confirm_card": True,
                                "confirm_buttons": ["允许一次", "拒绝"],
                                "confirm_excerpt": "要运行吗: pytest -q",
                                "chats_top": "Confirm Thread",
                                "reply": "",
                                "text_tail": "要运行吗: pytest -q"
                            }}))
                        else:
                            print(json.dumps({{
                                "ok": True,
                                "busy": False,
                                "has_confirm_card": False,
                                "confirm_buttons": [],
                                "chats_top": "Confirm Thread",
                                "reply": "Done after approval",
                                "text_tail": "Done after approval"
                            }}))
                        sys.exit(0)
                    if cmd == "click-confirm":
                        btn = sys.argv[sys.argv.index("--button") + 1]
                        marker.write_text(btn, encoding="utf-8")
                        if holder.exists():
                            Path(holder.read_text(encoding="utf-8")).write_text("Approved and finished\\nDONE\\n", encoding="utf-8")
                        print(json.dumps({{"ok": True, "clicked": btn, "foreground_unchanged": True}}))
                        sys.exit(0)
                    if cmd == "select-chat":
                        print(json.dumps({{"ok": True, "selected": "Confirm Thread"}}))
                        sys.exit(0)
                    """
                ).strip(),
                encoding="utf-8",
            )

            env = os.environ.copy()
            env["GEMINIDOCK_HELPER_BIN"] = str(mock_helper)
            env["GEMINIDOCK_STATE_DIR"] = str(state_dir)
            env["GEMINIDOCK_MIN_SEND_INTERVAL_SEC"] = "0"

            # 1) Dispatch hits confirm card -> exits 19 (needs_approval), NEVER sends nudge
            r1 = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "geminidock_win.py"),
                    "dispatch",
                    "--dir",
                    str(target_dir),
                    "--brief",
                    "run tests",
                    "--poll-interval",
                    "0.05",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                check=False,
            )
            self.assertEqual(r1.returncode, gd.ERR_NEEDS_APPROVAL, r1.stdout + r1.stderr)
            p1 = json.loads(r1.stdout)
            self.assertEqual(p1["status"], "needs_approval")
            self.assertIn("允许一次", p1["approval"]["buttons"])
            self.assertFalse(nudge_log.exists(), "Must never send nudge when confirm card is present")
            task_id = p1["task_id"]

            # 2) Approve without --user-confirmed is blocked
            r_no_confirm = subprocess.run(
                [sys.executable, str(ROOT / "geminidock_win.py"), "approve", "--task-id", task_id, "--button", "允许一次"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                check=False,
            )
            self.assertEqual(r_no_confirm.returncode, 2)
            self.assertFalse(marker_file.exists())

            # 3) Approve with unlisted button is blocked
            r_bad_btn = subprocess.run(
                [sys.executable, str(ROOT / "geminidock_win.py"), "approve", "--task-id", task_id, "--button", "删除全部", "--user-confirmed"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                check=False,
            )
            self.assertEqual(r_bad_btn.returncode, 2)
            self.assertFalse(marker_file.exists())

            # 4) Approve with --user-confirmed succeeds and finishes task
            r_ok = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "geminidock_win.py"),
                    "approve",
                    "--task-id",
                    task_id,
                    "--button",
                    "允许一次",
                    "--user-confirmed",
                    "--no-wait",
                    "--wait-seconds",
                    "5",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                check=False,
            )
            self.assertEqual(r_ok.returncode, 0, r_ok.stdout + r_ok.stderr)
            p_ok = json.loads(r_ok.stdout)
            self.assertEqual(p_ok["status"], "done")
            self.assertEqual(marker_file.read_text(encoding="utf-8"), "允许一次")

    def test_cancel_and_dead_worker_reconcile(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            state_dir = td_path / "state"
            target_dir = td_path / "project"
            target_dir.mkdir()
            stop_flag = td_path / "stop.flag"

            mock_helper = td_path / "mock_cancel_helper.py"
            mock_helper.write_text(
                textwrap.dedent(
                    f"""
                    import json, sys
                    from pathlib import Path
                    stop_flag = Path({str(stop_flag)!r})
                    cmd = sys.argv[1]
                    if cmd == "dispatch":
                        print(json.dumps({{"ok": True, "submitted": True, "chats_top": "Long Job"}}))
                        sys.exit(0)
                    if cmd == "poll-state":
                        print(json.dumps({{"ok": True, "busy": True, "has_confirm_card": False, "chats_top": "Long Job"}}))
                        sys.exit(0)
                    if cmd == "stop":
                        stop_flag.write_text("STOPPED", encoding="utf-8")
                        print(json.dumps({{"ok": True, "had_stop_button": True, "stopped": True}}))
                        sys.exit(0)
                    """
                ).strip(),
                encoding="utf-8",
            )

            env = os.environ.copy()
            env["GEMINIDOCK_HELPER_BIN"] = str(mock_helper)
            env["GEMINIDOCK_STATE_DIR"] = str(state_dir)
            env["GEMINIDOCK_MIN_SEND_INTERVAL_SEC"] = "0"

            r_disp = subprocess.run(
                [sys.executable, str(ROOT / "geminidock_win.py"), "dispatch", "--dir", str(target_dir), "--brief", "long job", "--no-wait"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                check=False,
            )
            self.assertEqual(r_disp.returncode, 0, r_disp.stdout + r_disp.stderr)
            task_id = json.loads(r_disp.stdout)["task_id"]

            r_cancel = subprocess.run(
                [sys.executable, str(ROOT / "geminidock_win.py"), "cancel", "--task-id", task_id],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                check=False,
            )
            self.assertEqual(r_cancel.returncode, 0, r_cancel.stdout + r_cancel.stderr)
            c_payload = json.loads(r_cancel.stdout)
            self.assertEqual(c_payload["status"], "cancelled")
            self.assertTrue(stop_flag.exists())

            # Dead worker PID reconciliation
            gd.save_task_record(
                state_dir,
                "dead-task-1",
                {
                    "task_id": "dead-task-1",
                    "dir": str(target_dir),
                    "mode": "file",
                    "result_path": str(target_dir / ".gemini-task" / "dead-task-1" / "result.md"),
                    "status": "running",
                    "worker_pid": 999999,
                    "created_at": time.time(),
                },
            )
            rec = gd.reconcile_and_load_task(state_dir, "dead-task-1")
            self.assertIsNotNone(rec)
            self.assertEqual(rec["status"], "failed")

    def test_followup_switches_back_to_recorded_chat_and_blocks_crosstalk(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            state_dir = td_path / "state"
            target_dir = td_path / "project"
            target_dir.mkdir()
            selected_log = td_path / "selected.txt"

            mock_helper = td_path / "mock_fu_helper.py"
            mock_helper.write_text(
                textwrap.dedent(
                    f"""
                    import json, sys
                    from pathlib import Path
                    sel_log = Path({str(selected_log)!r})
                    cmd = sys.argv[1]
                    if cmd == "poll-state":
                        print(json.dumps({{"ok": True, "busy": False, "has_confirm_card": False, "chats_top": "Different Chat"}}))
                        sys.exit(0)
                    if cmd == "select-chat":
                        title = sys.argv[sys.argv.index("--title") + 1]
                        if title == "Missing Thread":
                            print(json.dumps({{"ok": False, "code": 14, "error": "Chat not found"}}))
                            sys.exit(14)
                        sel_log.write_text(title, encoding="utf-8")
                        print(json.dumps({{"ok": True, "selected": title}}))
                        sys.exit(0)
                    if cmd == "dispatch":
                        print(json.dumps({{"ok": True, "dry_run": True}}))
                        sys.exit(0)
                    """
                ).strip(),
                encoding="utf-8",
            )

            env = os.environ.copy()
            env["GEMINIDOCK_HELPER_BIN"] = str(mock_helper)
            env["GEMINIDOCK_STATE_DIR"] = str(state_dir)
            env["GEMINIDOCK_MIN_SEND_INTERVAL_SEC"] = "0"

            rp = target_dir / ".gemini-task" / "fu-1" / "result.md"
            rp.parent.mkdir(parents=True, exist_ok=True)
            rp.write_text("Initial\nDONE\n", encoding="utf-8")
            gd.save_task_record(
                state_dir,
                "fu-1",
                {
                    "task_id": "fu-1",
                    "dir": str(target_dir),
                    "mode": "file",
                    "result_path": str(rp),
                    "status": "done",
                    "chat_title": "Original Thread",
                    "created_at": time.time(),
                },
            )

            r_fu = subprocess.run(
                [sys.executable, str(ROOT / "geminidock_win.py"), "followup", "--task-id", "fu-1", "--text", "continue", "--dry-run"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                check=False,
            )
            self.assertEqual(r_fu.returncode, 0, r_fu.stdout + r_fu.stderr)
            self.assertEqual(selected_log.read_text(encoding="utf-8"), "Original Thread")

            # Missing thread refuses to send unless --force-current-chat
            gd.save_task_record(
                state_dir,
                "fu-2",
                {
                    "task_id": "fu-2",
                    "dir": str(target_dir),
                    "mode": "file",
                    "result_path": str(rp),
                    "status": "done",
                    "chat_title": "Missing Thread",
                    "created_at": time.time(),
                },
            )
            r_block = subprocess.run(
                [sys.executable, str(ROOT / "geminidock_win.py"), "followup", "--task-id", "fu-2", "--text", "continue", "--dry-run"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                check=False,
            )
            self.assertEqual(r_block.returncode, 14)

    def test_mcp_protocol_v2_annotations_and_approve_gate(self) -> None:
        # NDJSON framing
        init_req = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}).encode("utf-8") + b"\n"
        msg, framed = mcp_server.read_framed_message(io.BytesIO(init_req))
        self.assertFalse(framed)
        resp = mcp_server.handle_message(msg)
        self.assertIsNotNone(resp)
        self.assertEqual(resp["result"]["serverInfo"]["name"], "geminidock-win")
        self.assertEqual(resp["result"]["serverInfo"]["version"], "2.2.0")

        # Content-Length framing + 8 tools + annotations
        body = json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}).encode("utf-8")
        raw = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body
        msg2, framed2 = mcp_server.read_framed_message(io.BytesIO(raw))
        self.assertTrue(framed2)
        resp2 = mcp_server.handle_message(msg2)
        tools = resp2["result"]["tools"]
        tool_names = [t["name"] for t in tools]
        self.assertEqual(
            tool_names,
            ["check", "dispatch", "followup", "status", "approve", "cancel", "list_chats", "read_chat"],
        )
        dispatch_props = next(t["inputSchema"]["properties"] for t in tools if t["name"] == "dispatch")
        for key in (
            "context_files",
            "context_dirs",
            "git_diff_cwd",
            "git_diff_base",
            "git_diff_staged",
            "skill_profiles",
            "allowed_files",
            "allow_concurrent_same_dir",
        ):
            self.assertIn(key, dispatch_props)

        readonly_map = {t["name"]: t["annotations"]["readOnlyHint"] for t in tools}
        self.assertTrue(readonly_map["check"])
        self.assertTrue(readonly_map["status"])
        self.assertTrue(readonly_map["list_chats"])
        self.assertTrue(readonly_map["read_chat"])
        self.assertFalse(readonly_map["dispatch"])
        self.assertFalse(readonly_map["approve"])

        # MCP-level approve safety gate blocks user_confirmed != True
        blocked = mcp_server.handle_tool_call("approve", {"task_id": "t1", "button": "允许", "user_confirmed": False})
        self.assertTrue(blocked["isError"])
        self.assertIn("user_confirmed", blocked["content"][0]["text"])

        # notifications/cancelled cancels matching request_id
        self.assertIsNone(mcp_server.handle_message({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 777}}))
        code, out = mcp_server.run_cli(["status"], timeout_sec=5.0, request_id=777)
        self.assertEqual(code, 130)
        self.assertIn("cancelled", out.lower())

    def test_mcp_stdio_live_pipe_no_stdin_deadlock(self) -> None:
        """Regression test: threaded tools/call must not deadlock on Windows stdin pipe inheritance."""
        with tempfile.TemporaryDirectory() as td:
            env = os.environ.copy()
            env["GEMINIDOCK_STATE_DIR"] = str(Path(td) / "state")
            proc = subprocess.Popen(
                [sys.executable, str(ROOT / "mcp_server.py")],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                env=env,
            )
            try:
                assert proc.stdin is not None and proc.stdout is not None
                proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}) + "\n")
                proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "status", "arguments": {}}}) + "\n")
                proc.stdin.flush()

                responses = {}
                deadline = time.monotonic() + 8.0
                while len(responses) < 2 and time.monotonic() < deadline:
                    line = proc.stdout.readline()
                    if not line:
                        break
                    data = json.loads(line)
                    responses[data.get("id")] = data
                self.assertIn(1, responses)
                self.assertIn(2, responses)
                self.assertFalse(responses[2]["result"]["isError"])
            finally:
                for stream in (proc.stdin, proc.stdout, proc.stderr):
                    if stream:
                        try:
                            stream.close()
                        except OSError:
                            pass
                proc.wait(timeout=5.0)

    def test_context_packer_blocks_secrets_and_offloads_large_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            repo = td_path / "repo"
            repo.mkdir()
            (repo / "app.py").write_text("print('hello')\n", encoding="utf-8")
            (repo / ".env").write_text("API_KEY=super_secret\n", encoding="utf-8")
            (repo / "id_rsa").write_text("PRIVATE KEY\n", encoding="utf-8")
            (repo / "bin.dat").write_bytes(b"\x00\x01\x02\x03")
            (repo / "node_modules").mkdir()
            (repo / "node_modules" / "pkg.js").write_text("ignored\n", encoding="utf-8")

            # Sensitive files hard-blocked
            for bad in (repo / ".env", repo / "id_rsa"):
                self.assertTrue(gd.is_sensitive_file_path(bad))
                with self.assertRaises(ValueError):
                    gd.read_safe_text_file(str(bad))

            # Dir snapshot skips secrets, binaries, and node_modules
            dir_ctx = gd.collect_dir_context([str(repo)])
            self.assertIn("app.py", dir_ctx["text"])
            self.assertIn("skipped: sensitive", dir_ctx["text"])
            self.assertNotIn("super_secret", dir_ctx["text"])
            self.assertNotIn("pkg.js", dir_ctx["text"])
            self.assertIn("bin.dat (binary)", dir_ctx["text"])

            # Large context automatically offloads to context.md
            big_file = repo / "large.py"
            big_file.write_text("# line\n" * 600, encoding="utf-8")
            task_dir = repo / ".gemini-task" / "t-pack"
            old_env = os.environ.get("GEMINIDOCK_INLINE_CONTEXT_BYTES")
            os.environ["GEMINIDOCK_INLINE_CONTEXT_BYTES"] = "1024"
            try:
                packed = gd.pack_task_context(
                    task_dir=task_dir,
                    mode="file",
                    context_files=[str(big_file)],
                    context_dirs=[],
                    git_diff_cwd="",
                    git_diff_base="",
                    git_diff_staged=False,
                    dry_run=False,
                )
            finally:
                if old_env is None:
                    os.environ.pop("GEMINIDOCK_INLINE_CONTEXT_BYTES", None)
                else:
                    os.environ["GEMINIDOCK_INLINE_CONTEXT_BYTES"] = old_env

            self.assertTrue(packed["packed_as_file"])
            ctx_path = Path(packed["context_file"])
            self.assertTrue(ctx_path.exists())
            self.assertIn("context.md", packed["inline_block"])
            self.assertLess(len(packed["inline_block"]), len(ctx_path.read_text(encoding="utf-8")))

    def test_git_diff_collector_and_flag_injection_guard(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "gitrepo"
            repo.mkdir()
            subprocess.run(["git", "init"], cwd=str(repo), capture_output=True, check=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), capture_output=True, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo), capture_output=True, check=True)
            f = repo / "hello.py"
            f.write_text("x = 1\n", encoding="utf-8")
            subprocess.run(["git", "add", "hello.py"], cwd=str(repo), capture_output=True, check=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), capture_output=True, check=True)
            f.write_text("x = 2\n", encoding="utf-8")

            res = gd.collect_git_diff(str(repo))
            self.assertIn("-x = 1", res["text"])
            self.assertIn("+x = 2", res["text"])

            with self.assertRaises(ValueError):
                gd.collect_git_diff(str(repo), base_ref="--output=evil")
            with self.assertRaises(ValueError):
                gd.collect_git_diff(str(repo), base_ref="HEAD --stat")

    def test_safety_trip_blocks_nudge_cooldown_and_reset(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            state_dir = td_path / "state"
            target_dir = td_path / "project"
            target_dir.mkdir()
            nudge_log = td_path / "nudge.log"

            mock_helper = td_path / "mock_safety_helper.py"
            mock_helper.write_text(
                textwrap.dedent(
                    f"""
                    import json, sys
                    from pathlib import Path
                    nudge_log = Path({str(nudge_log)!r})
                    cmd = sys.argv[1]
                    if cmd == "check":
                        print(json.dumps({{"ok": True, "is_task_mode": True, "minimized": False}}))
                        sys.exit(0)
                    if cmd == "dispatch":
                        pf_idx = sys.argv.index("--prompt-file") + 1
                        txt = Path(sys.argv[pf_idx]).read_text(encoding="utf-8")
                        if "请继续完成任务" in txt:
                            nudge_log.write_text("NUDGED", encoding="utf-8")
                        print(json.dumps({{"ok": True, "submitted": True, "chats_top": "Safety Chat"}}))
                        sys.exit(0)
                    if cmd == "poll-state":
                        print(json.dumps({{
                            "ok": True,
                            "busy": False,
                            "has_confirm_card": False,
                            "confirm_buttons": [],
                            "safety_state": "rate_limited",
                            "safety_reason": "Detected rate-limit/quota marker",
                            "chats_top": "Safety Chat",
                            "text_tail": "You've reached your limit"
                        }}))
                        sys.exit(0)
                    """
                ).strip(),
                encoding="utf-8",
            )

            env = os.environ.copy()
            env["GEMINIDOCK_HELPER_BIN"] = str(mock_helper)
            env["GEMINIDOCK_STATE_DIR"] = str(state_dir)
            env["GEMINIDOCK_MIN_SEND_INTERVAL_SEC"] = "0"

            r1 = subprocess.run(
                [sys.executable, str(ROOT / "geminidock_win.py"), "dispatch", "--dir", str(target_dir), "--brief", "do work", "--poll-interval", "0.05"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                check=False,
            )
            self.assertEqual(r1.returncode, gd.ERR_SAFETY_BLOCK, r1.stdout + r1.stderr)
            p1 = json.loads(r1.stdout)
            self.assertEqual(p1["status"], "blocked_safety")
            self.assertFalse(nudge_log.exists(), "Must never nudge on rate_limited/captcha")

            # Second dispatch immediately rejected during active cooldown
            r2 = subprocess.run(
                [sys.executable, str(ROOT / "geminidock_win.py"), "dispatch", "--dir", str(target_dir), "--brief", "again"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                check=False,
            )
            self.assertEqual(r2.returncode, gd.ERR_SAFETY_BLOCK)
            self.assertGreater(json.loads(r2.stdout)["cooldown_remaining_sec"], 0)

            # check reports safety cooldown
            r_chk = subprocess.run(
                [sys.executable, str(ROOT / "geminidock_win.py"), "check"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                check=False,
            )
            self.assertEqual(r_chk.returncode, 0)
            self.assertTrue(json.loads(r_chk.stdout)["safety"]["cooldown_active"])

            # reset-cooldown clears active cooldown
            r_rst = subprocess.run(
                [sys.executable, str(ROOT / "geminidock_win.py"), "reset-cooldown"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                check=False,
            )
            self.assertEqual(r_rst.returncode, 0)
            self.assertFalse(json.loads(r_rst.stdout)["safety"]["cooldown_active"])

    def test_send_pacing_interval_enforced(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sd = Path(td)
            old_env = os.environ.get("GEMINIDOCK_MIN_SEND_INTERVAL_SEC")
            os.environ["GEMINIDOCK_MIN_SEND_INTERVAL_SEC"] = "0.35"
            try:
                err1, w1 = gd.enforce_send_pacing_and_cooldown(sd)
                self.assertIsNone(err1)
                self.assertEqual(w1, 0.0)
                t0 = time.monotonic()
                err2, w2 = gd.enforce_send_pacing_and_cooldown(sd)
                elapsed = time.monotonic() - t0
                self.assertIsNone(err2)
                self.assertGreater(w2, 0.2)
                self.assertGreaterEqual(elapsed, 0.25)
            finally:
                if old_env is None:
                    os.environ.pop("GEMINIDOCK_MIN_SEND_INTERVAL_SEC", None)
                else:
                    os.environ["GEMINIDOCK_MIN_SEND_INTERVAL_SEC"] = old_env

    def test_repo_write_fence_and_cross_project_watcher_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            state_dir = td_path / "state"
            repo1 = td_path / "repo1"
            repo2 = td_path / "repo2"
            repo1.mkdir()
            repo2.mkdir()
            nudge_log = td_path / "nudge.log"

            mock_helper = td_path / "mock_conc_helper.py"
            mock_helper.write_text(
                textwrap.dedent(
                    f"""
                    import json, sys
                    from pathlib import Path
                    nudge_log = Path({str(nudge_log)!r})
                    cmd = sys.argv[1]
                    if cmd == "dispatch":
                        pf_idx = sys.argv.index("--prompt-file") + 1
                        txt = Path(sys.argv[pf_idx]).read_text(encoding="utf-8")
                        if "请继续完成任务" in txt:
                            nudge_log.write_text("NUDGED", encoding="utf-8")
                        print(json.dumps({{"ok": True, "submitted": True, "chats_top": "Chat"}}))
                        sys.exit(0)
                    if cmd == "poll-state":
                        # Deliberately report idle to verify background non-active Watcher does NOT stall or nudge!
                        print(json.dumps({{"ok": True, "busy": False, "has_confirm_card": False, "safety_state": "ok", "chats_top": "Chat"}}))
                        sys.exit(0)
                    """
                ).strip(),
                encoding="utf-8",
            )

            env = os.environ.copy()
            env["GEMINIDOCK_HELPER_BIN"] = str(mock_helper)
            env["GEMINIDOCK_STATE_DIR"] = str(state_dir)
            env["GEMINIDOCK_MIN_SEND_INTERVAL_SEC"] = "0"

            # 1) Dispatch Task A to repo1 (file mode, async)
            r_a = subprocess.run(
                [sys.executable, str(ROOT / "geminidock_win.py"), "dispatch", "--dir", str(repo1), "--brief", "task A", "--no-wait", "--poll-interval", "0.05"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                check=False,
            )
            self.assertEqual(r_a.returncode, 0, r_a.stdout + r_a.stderr)
            a_data = json.loads(r_a.stdout)
            task_a = a_data["task_id"]

            # 2) Concurrent file-mode dispatch to SAME repo1 is blocked by repo write fence (exit 18)
            r_dup = subprocess.run(
                [sys.executable, str(ROOT / "geminidock_win.py"), "dispatch", "--dir", str(repo1), "--brief", "task A2", "--no-wait"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                check=False,
            )
            self.assertEqual(r_dup.returncode, 18)
            self.assertEqual(json.loads(r_dup.stdout)["active_task_id"], task_a)

            # 3) Cross-project Task B to repo2 succeeds and takes active_window_task_id
            r_b = subprocess.run(
                [sys.executable, str(ROOT / "geminidock_win.py"), "dispatch", "--dir", str(repo2), "--brief", "task B", "--no-wait", "--poll-interval", "0.05"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                check=False,
            )
            self.assertEqual(r_b.returncode, 0, r_b.stdout + r_b.stderr)
            b_data = json.loads(r_b.stdout)
            task_b = b_data["task_id"]

            # Wait briefly: Task A is no longer active window owner so it MUST stay running and NEVER nudge/stall
            time.sleep(0.55)
            rec_a_mid = gd.reconcile_and_load_task(state_dir, task_a)
            self.assertEqual(rec_a_mid["status"], "running")

            # Complete both result.md files independently
            Path(a_data["result_path"]).write_text("Task A finished\nDONE\n", encoding="utf-8")
            Path(b_data["result_path"]).write_text("Task B finished\nDONE\n", encoding="utf-8")

            r_st_a = subprocess.run(
                [sys.executable, str(ROOT / "geminidock_win.py"), "status", "--task-id", task_a, "--wait-seconds", "5"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                check=False,
            )
            r_st_b = subprocess.run(
                [sys.executable, str(ROOT / "geminidock_win.py"), "status", "--task-id", task_b, "--wait-seconds", "5"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                check=False,
            )
            self.assertEqual(json.loads(r_st_a.stdout)["task"]["status"], "done")
            self.assertEqual(json.loads(r_st_b.stdout)["task"]["status"], "done")
            for wpid in (int(a_data.get("worker_pid") or 0), int(b_data.get("worker_pid") or 0)):
                dl = time.monotonic() + 3.0
                while wpid > 0 and gd.is_pid_alive(wpid) and time.monotonic() < dl:
                    time.sleep(0.05)

    def test_post_run_audit_detects_scope_violation_redacted_and_commit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "auditrepo"
            (repo / "src").mkdir(parents=True)
            subprocess.run(["git", "init"], cwd=str(repo), capture_output=True, check=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), capture_output=True, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo), capture_output=True, check=True)
            (repo / "src" / "ok.py").write_text("a = 1\n", encoding="utf-8")
            (repo / "src" / "other.py").write_text("b = 1\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), capture_output=True, check=True)

            baseline = gd.capture_git_baseline(repo)
            self.assertTrue(baseline["is_git_repo"])

            # 1) Clean edit inside whitelist
            (repo / "src" / "ok.py").write_text("a = 2\n", encoding="utf-8")
            a1 = gd.run_post_audit(repo, baseline, allowed_files=["src/ok.py"])
            self.assertTrue(a1["passed"])
            self.assertEqual(a1["newly_changed_files"], ["src/ok.py"])
            self.assertEqual(a1["scope_violations"], [])

            # 2) Out-of-scope edit + [REDACTED] leak
            (repo / "src" / "other.py").write_text("b = 2\n", encoding="utf-8")
            (repo / "src" / "ok.py").write_text("token = '[REDACTED]'\n", encoding="utf-8")
            a2 = gd.run_post_audit(repo, baseline, allowed_files=["src/ok.py"])
            self.assertFalse(a2["passed"])
            self.assertEqual(a2["scope_violations"], ["src/other.py"])
            self.assertEqual(a2["redacted_leak_files"], ["src/ok.py"])

            # 3) Unauthorized git commit changes HEAD
            subprocess.run(["git", "add", "src/ok.py"], cwd=str(repo), capture_output=True, check=True)
            subprocess.run(["git", "commit", "-m", "sneaky"], cwd=str(repo), capture_output=True, check=True)
            a3 = gd.run_post_audit(repo, baseline, allowed_files=["src/ok.py"])
            self.assertTrue(a3["head_changed"])
            self.assertFalse(a3["passed"])

    def test_skill_profiles_auto_mount_and_traversal_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            skills_dir = td_path / "skills"
            skills_dir.mkdir()
            (skills_dir / "demo-guard.md").write_text("# Demo Guard\nNever use eval().\n", encoding="utf-8")
            (skills_dir / "antigravity-offload-rule.md").write_text("# Host template\n", encoding="utf-8")

            old_sk = os.environ.get("GEMINIDOCK_SKILLS_DIR")
            os.environ["GEMINIDOCK_SKILLS_DIR"] = str(skills_dir)
            try:
                avail = gd.list_available_skills()
                self.assertEqual(avail, ["demo-guard"])

                names, block = gd.load_skill_profiles(["demo-guard"])
                self.assertEqual(names, ["demo-guard"])
                self.assertIn("Never use eval().", block)

                with self.assertRaises(ValueError):
                    gd.load_skill_profiles(["../etc/passwd"])
                with self.assertRaises(ValueError):
                    gd.load_skill_profiles(["nonexistent-skill"])

                prompt = gd.build_task_prompt(
                    task_id="t-sk",
                    target_dir=td_path,
                    brief_text="Fix bug",
                    result_path=td_path / "result.md",
                    mode="file",
                    use_gembridge_hint=True,
                    allowed_files=["src/a.py"],
                    skills_block=block,
                )
                self.assertIn("硬文件白名单", prompt)
                self.assertIn("`src/a.py`", prompt)
                self.assertIn("files_patch", prompt)
                self.assertIn("3 次未解熔断", prompt)
                self.assertIn("Never use eval().", prompt)
            finally:
                if old_sk is None:
                    os.environ.pop("GEMINIDOCK_SKILLS_DIR", None)
                else:
                    os.environ["GEMINIDOCK_SKILLS_DIR"] = old_sk

    def test_mcp_schema_includes_v23_optional_controls_without_tool_bloat(self) -> None:
        resp = mcp_server.handle_message({"jsonrpc": "2.0", "id": 23, "method": "tools/list", "params": {}})
        tools = resp["result"]["tools"]
        self.assertEqual(len(tools), 8)
        dispatch_props = next(t["inputSchema"]["properties"] for t in tools if t["name"] == "dispatch")
        self.assertEqual(dispatch_props["extend_on_progress"]["type"], "boolean")
        followup_props = next(t["inputSchema"]["properties"] for t in tools if t["name"] == "followup")
        self.assertEqual(followup_props["interrupt"]["type"], "boolean")

    def test_static_zero_focus_steal_and_zero_credential_invariants(self) -> None:
        cs_text = (ROOT / "win_uia_helper.cs").read_text(encoding="utf-8")
        # Strip C# block and line comments so explanatory comments don't cause false positives while real calls remain strictly forbidden.
        cs_code = re.sub(r"/\*.*?\*/", "", cs_text, flags=re.S)
        cs_code = re.sub(r"//[^\n]*", "", cs_code)
        self.assertIn("AutoSetFocus = 0", cs_code)
        self.assertIn("WaitForPageReadyInternal", cs_code)
        self.assertIn("NavigateToCleanNewChatInternal", cs_code)
        forbidden_cs_tokens = [
            "SetForegroundWindow",
            "ShowWindow(",
            "BringWindowToTop",
            "SwitchToThisWindow",
            "SendKeys",
            "Clipboard.",
            "AutoSetFocus = 1",
            "SetFocus(",
        ]
        for tok in forbidden_cs_tokens:
            self.assertNotIn(tok, cs_code, f"Forbidden focus/input API detected in win_uia_helper.cs: {tok}")

        for rel in ("win_uia_helper.cs", "geminidock_win.py", "mcp_server.py"):
            src = (ROOT / rel).read_text(encoding="utf-8")
            for cred_tok in ("Login Data", "Local State", "account_config", "Network\\Cookies"):
                self.assertNotIn(cred_tok, src, f"Forbidden credential path reference in {rel}: {cred_tok}")

        # Verify dotfile/dotdir path normalization preserves leading dot (guards .gemini-task/ exclusion).
        self.assertEqual(gd._normalize_repo_relpath(".gemini-task/t-1/result.md"), ".gemini-task/t-1/result.md")
        self.assertEqual(gd._normalize_repo_relpath("./.gemini-task/t-1/result.md"), ".gemini-task/t-1/result.md")
        self.assertEqual(gd._normalize_repo_relpath("./src/a.py"), "src/a.py")
        self.assertEqual(gd._normalize_repo_relpath(".gitignore"), ".gitignore")
        self.assertEqual(gd._parse_porcelain_files("?? .gemini-task/t-1/result.md\n"), [])

    def test_timeout_clicks_stop_only_when_owning_window(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            state_dir = td_path / "state"
            target_dir = td_path / "proj"
            target_dir.mkdir()
            calls_log = td_path / "helper_calls.log"
            mock_helper = td_path / "mock_helper.py"
            mock_helper.write_text(
                f"""import json, sys
with open({str(calls_log)!r}, "a", encoding="utf-8") as fh:
    fh.write(" ".join(sys.argv[1:]) + "\\n")
cmd = sys.argv[1] if len(sys.argv) > 1 else ""
if cmd == "dispatch":
    print(json.dumps({{"ok": True, "chats_top": "Timeout Thread"}}))
elif cmd == "poll-state":
    print(json.dumps({{"ok": True, "busy": True, "has_confirm_card": False, "chats_top": "Timeout Thread", "text_tail": "still working"}}))
elif cmd == "stop":
    print(json.dumps({{"ok": True, "stopped": True}}))
else:
    print(json.dumps({{"ok": True}}))
""",
                encoding="utf-8",
            )
            env = os.environ.copy()
            env["GEMINIDOCK_HELPER_BIN"] = str(mock_helper)
            env["GEMINIDOCK_MIN_SEND_INTERVAL_SEC"] = "0"
            env["GEMINIDOCK_MIN_TIMEOUT_SEC"] = "0.5"

            # Case A: task still owns active window -> timeout must click stop.
            r1 = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "geminidock_win.py"),
                    "--state-dir",
                    str(state_dir),
                    "dispatch",
                    "--dir",
                    str(target_dir),
                    "--brief",
                    "long task",
                    "--timeout",
                    "0.01",
                    "--poll-interval",
                    "0.1",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                timeout=20,
            )
            self.assertEqual(r1.returncode, 124, r1.stdout + r1.stderr)
            d1 = json.loads(r1.stdout)
            self.assertTrue(d1["stopped_on_timeout"])
            self.assertIn("stop", calls_log.read_text(encoding="utf-8").splitlines())

            # Case B: another task took window ownership -> timeout must NOT click stop.
            calls_log.unlink(missing_ok=True)
            old_helper = os.environ.get("GEMINIDOCK_HELPER_BIN")
            old_min = os.environ.get("GEMINIDOCK_MIN_TIMEOUT_SEC")
            os.environ["GEMINIDOCK_HELPER_BIN"] = str(mock_helper)
            os.environ["GEMINIDOCK_MIN_TIMEOUT_SEC"] = "0.4"
            try:
                rp2 = target_dir / ".gemini-task" / "t-other-owner" / "result.md"
                rp2.parent.mkdir(parents=True, exist_ok=True)
                rec2 = {"task_id": "t-other-owner", "dir": str(target_dir), "result_path": str(rp2), "mode": "file", "status": "running"}
                gd.save_task_record(state_dir, "t-other-owner", rec2)
                gd.set_active_window_task(state_dir, "some-newer-task")
                rc2 = gd._wait_for_completion(
                    state_dir=state_dir,
                    task_id="t-other-owner",
                    record=rec2,
                    result_path=rp2,
                    mode="file",
                    timeout_min=0.005,
                    poll_sec=0.08,
                    max_nudge=0,
                    emit_stdout=False,
                )
                self.assertEqual(rc2, 124)
                saved2 = gd.reconcile_and_load_task(state_dir, "t-other-owner")
                self.assertFalse(saved2.get("stopped_on_timeout"))
                logged = calls_log.read_text(encoding="utf-8").splitlines() if calls_log.exists() else []
                self.assertNotIn("stop", logged)
            finally:
                if old_helper is None:
                    os.environ.pop("GEMINIDOCK_HELPER_BIN", None)
                else:
                    os.environ["GEMINIDOCK_HELPER_BIN"] = old_helper
                if old_min is None:
                    os.environ.pop("GEMINIDOCK_MIN_TIMEOUT_SEC", None)
                else:
                    os.environ["GEMINIDOCK_MIN_TIMEOUT_SEC"] = old_min

    def test_file_progress_defers_stalled_and_enforces_2x_extension_cap(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            state_dir = td_path / "state"
            target_dir = td_path / "proj"
            target_dir.mkdir()
            mock_helper = td_path / "mock_helper.py"
            mock_helper.write_text(
                """import json, sys
cmd = sys.argv[1] if len(sys.argv) > 1 else ""
if cmd == "poll-state":
    print(json.dumps({"ok": True, "busy": True, "has_confirm_card": False, "chats_top": "Progress Chat", "text_tail": "writing..."}))
elif cmd == "stop":
    print(json.dumps({"ok": True, "stopped": True}))
else:
    print(json.dumps({"ok": True}))
""",
                encoding="utf-8",
            )
            old_helper = os.environ.get("GEMINIDOCK_HELPER_BIN")
            old_min = os.environ.get("GEMINIDOCK_MIN_TIMEOUT_SEC")
            os.environ["GEMINIDOCK_HELPER_BIN"] = str(mock_helper)
            os.environ["GEMINIDOCK_MIN_TIMEOUT_SEC"] = "0.5"
            try:
                # Case 1: default extend_on_progress=False never extends timeout even with writes.
                rp_default = target_dir / ".gemini-task" / "t-no-ext" / "result.md"
                rp_default.parent.mkdir(parents=True, exist_ok=True)
                rec_default = {"task_id": "t-no-ext", "dir": str(target_dir), "result_path": str(rp_default), "mode": "file", "status": "running"}
                gd.save_task_record(state_dir, "t-no-ext", rec_default)
                gd.set_active_window_task(state_dir, "t-no-ext")
                stop_w1 = threading.Event()

                def _w1() -> None:
                    i = 0
                    while not stop_w1.is_set() and i < 15:
                        rp_default.write_text(f"chunk {i}\n", encoding="utf-8")
                        i += 1
                        time.sleep(0.1)

                t1 = threading.Thread(target=_w1, daemon=True)
                t1.start()
                rc_def = gd._wait_for_completion(
                    state_dir=state_dir,
                    task_id="t-no-ext",
                    record=rec_default,
                    result_path=rp_default,
                    mode="file",
                    timeout_min=0.005,
                    poll_sec=0.06,
                    max_nudge=0,
                    emit_stdout=False,
                    extend_on_progress=False,
                )
                stop_w1.set()
                t1.join(timeout=2.0)
                self.assertEqual(rc_def, 124)
                self.assertEqual(gd.reconcile_and_load_task(state_dir, "t-no-ext").get("extended_count"), 0)

                # Case 2: extend_on_progress=True extends once and completes when DONE lands.
                rp_ok = target_dir / ".gemini-task" / "t-ext-ok" / "result.md"
                rp_ok.parent.mkdir(parents=True, exist_ok=True)
                rec_ok = {"task_id": "t-ext-ok", "dir": str(target_dir), "result_path": str(rp_ok), "mode": "file", "status": "running"}
                gd.save_task_record(state_dir, "t-ext-ok", rec_ok)
                gd.set_active_window_task(state_dir, "t-ext-ok")

                def _w2() -> None:
                    time.sleep(0.25)
                    rp_ok.write_text("partial progress chunk 1\n", encoding="utf-8")
                    time.sleep(0.45)
                    rp_ok.write_text("partial progress chunk 1\nfinal verification passed 3/3\nDONE\n", encoding="utf-8")

                t2 = threading.Thread(target=_w2, daemon=True)
                t2.start()
                rc_ok = gd._wait_for_completion(
                    state_dir=state_dir,
                    task_id="t-ext-ok",
                    record=rec_ok,
                    result_path=rp_ok,
                    mode="file",
                    timeout_min=0.005,
                    poll_sec=0.06,
                    max_nudge=0,
                    emit_stdout=False,
                    extend_on_progress=True,
                )
                t2.join(timeout=2.0)
                self.assertEqual(rc_ok, 0)
                saved_ok = gd.reconcile_and_load_task(state_dir, "t-ext-ok")
                self.assertEqual(saved_ok["status"], "done")
                self.assertGreaterEqual(int(saved_ok.get("extended_count") or 0), 1)

                # Case 3: endless writes without DONE must still hit 2x cap and exit 124 (anti-infinite-loop).
                rp_cap = target_dir / ".gemini-task" / "t-ext-cap" / "result.md"
                rp_cap.parent.mkdir(parents=True, exist_ok=True)
                rec_cap = {"task_id": "t-ext-cap", "dir": str(target_dir), "result_path": str(rp_cap), "mode": "file", "status": "running"}
                gd.save_task_record(state_dir, "t-ext-cap", rec_cap)
                gd.set_active_window_task(state_dir, "t-ext-cap")
                stop_w3 = threading.Event()

                def _w3() -> None:
                    i = 0
                    while not stop_w3.is_set() and i < 40:
                        rp_cap.write_text(f"endless chunk {i}\n" * (i + 1), encoding="utf-8")
                        i += 1
                        time.sleep(0.08)

                t3 = threading.Thread(target=_w3, daemon=True)
                t3.start()
                rc_cap = gd._wait_for_completion(
                    state_dir=state_dir,
                    task_id="t-ext-cap",
                    record=rec_cap,
                    result_path=rp_cap,
                    mode="file",
                    timeout_min=0.005,
                    poll_sec=0.06,
                    max_nudge=0,
                    emit_stdout=False,
                    extend_on_progress=True,
                )
                stop_w3.set()
                t3.join(timeout=2.0)
                self.assertEqual(rc_cap, 124)
                saved_cap = gd.reconcile_and_load_task(state_dir, "t-ext-cap")
                self.assertEqual(saved_cap["extended_count"], gd.MAX_PROGRESS_EXTENSIONS)
                self.assertTrue(saved_cap["stopped_on_timeout"])
            finally:
                if old_helper is None:
                    os.environ.pop("GEMINIDOCK_HELPER_BIN", None)
                else:
                    os.environ["GEMINIDOCK_HELPER_BIN"] = old_helper
                if old_min is None:
                    os.environ.pop("GEMINIDOCK_MIN_TIMEOUT_SEC", None)
                else:
                    os.environ["GEMINIDOCK_MIN_TIMEOUT_SEC"] = old_min

    def test_nudge_double_checks_ownership_inside_lock(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            state_dir = td_path / "state"
            target_dir = td_path / "proj"
            target_dir.mkdir()
            calls_log = td_path / "nudge_calls.log"
            mock_helper = td_path / "mock_helper.py"
            # On the 3rd poll-state, flip active_window_task_id to another task right before nudge enters lock.
            mock_helper.write_text(
                f"""import json, sys
from pathlib import Path
log_p = Path({str(calls_log)!r})
prev = log_p.read_text(encoding="utf-8").splitlines() if log_p.exists() else []
cmd = sys.argv[1] if len(sys.argv) > 1 else ""
with log_p.open("a", encoding="utf-8") as fh:
    fh.write(cmd + "\\n")
if cmd == "poll-state":
    poll_n = sum(1 for x in prev if x == "poll-state") + 1
    if poll_n >= 3:
        sp = Path({str(state_dir / "safety.json")!r})
        d = json.loads(sp.read_text(encoding="utf-8")) if sp.exists() else {{}}
        d["active_window_task_id"] = "other-task-hijacked"
        sp.write_text(json.dumps(d), encoding="utf-8")
    print(json.dumps({{"ok": True, "busy": False, "has_confirm_card": False, "chats_top": "My Chat", "text_tail": "paused"}}))
else:
    print(json.dumps({{"ok": True}}))
""",
                encoding="utf-8",
            )
            rp = target_dir / ".gemini-task" / "t-nudge" / "result.md"
            rp.parent.mkdir(parents=True, exist_ok=True)
            rec = {"task_id": "t-nudge", "dir": str(target_dir), "result_path": str(rp), "mode": "file", "status": "running"}
            gd.save_task_record(state_dir, "t-nudge", rec)
            gd.set_active_window_task(state_dir, "t-nudge")

            old_helper = os.environ.get("GEMINIDOCK_HELPER_BIN")
            old_min = os.environ.get("GEMINIDOCK_MIN_TIMEOUT_SEC")
            old_int = os.environ.get("GEMINIDOCK_MIN_SEND_INTERVAL_SEC")
            os.environ["GEMINIDOCK_HELPER_BIN"] = str(mock_helper)
            os.environ["GEMINIDOCK_MIN_TIMEOUT_SEC"] = "1.4"
            os.environ["GEMINIDOCK_MIN_SEND_INTERVAL_SEC"] = "0"
            try:
                rc = gd._wait_for_completion(
                    state_dir=state_dir,
                    task_id="t-nudge",
                    record=rec,
                    result_path=rp,
                    mode="file",
                    timeout_min=0.01,
                    poll_sec=0.05,
                    max_nudge=1,
                    emit_stdout=False,
                )
                self.assertEqual(rc, 124)
                calls = calls_log.read_text(encoding="utf-8").splitlines()
                self.assertNotIn("dispatch", calls)
                self.assertNotIn("stop", calls)
            finally:
                if old_helper is None:
                    os.environ.pop("GEMINIDOCK_HELPER_BIN", None)
                else:
                    os.environ["GEMINIDOCK_HELPER_BIN"] = old_helper
                if old_min is None:
                    os.environ.pop("GEMINIDOCK_MIN_TIMEOUT_SEC", None)
                else:
                    os.environ["GEMINIDOCK_MIN_TIMEOUT_SEC"] = old_min
                if old_int is None:
                    os.environ.pop("GEMINIDOCK_MIN_SEND_INTERVAL_SEC", None)
                else:
                    os.environ["GEMINIDOCK_MIN_SEND_INTERVAL_SEC"] = old_int

    def test_followup_interrupt_terminates_watcher_stops_and_steers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            state_dir = td_path / "state"
            target_dir = td_path / "proj"
            target_dir.mkdir()
            calls_log = td_path / "steer_calls.log"
            mock_helper = td_path / "mock_helper.py"
            mock_helper.write_text(
                f"""import json, sys
from pathlib import Path
with open({str(calls_log)!r}, "a", encoding="utf-8") as fh:
    fh.write(" ".join(sys.argv[1:]) + "\\n")
cmd = sys.argv[1] if len(sys.argv) > 1 else ""
if cmd == "poll-state":
    print(json.dumps({{"ok": True, "busy": False, "has_confirm_card": False, "chats_top": "Steer Chat"}}))
elif cmd == "stop":
    print(json.dumps({{"ok": True, "stopped": True}}))
elif cmd == "dispatch":
    pf = Path(sys.argv[sys.argv.index("--prompt-file") + 1])
    text = pf.read_text(encoding="utf-8")
    assert "[STEER / INTERRUPT" in text
    print(json.dumps({{"ok": True, "chats_top": "Steer Chat"}}))
else:
    print(json.dumps({{"ok": True}}))
""",
                encoding="utf-8",
            )
            rp = target_dir / ".gemini-task" / "t-steer" / "result.md"
            rp.parent.mkdir(parents=True, exist_ok=True)
            dummy_watcher = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
            try:
                self.assertTrue(gd.is_pid_alive(dummy_watcher.pid))
                gd.save_task_record(
                    state_dir,
                    "t-steer",
                    {
                        "task_id": "t-steer",
                        "dir": str(target_dir),
                        "result_path": str(rp),
                        "mode": "file",
                        "status": "running",
                        "worker_pid": dummy_watcher.pid,
                        "worker_token": "tok-old",
                        "chat_title": "Steer Chat",
                    },
                )
                env = os.environ.copy()
                env["GEMINIDOCK_HELPER_BIN"] = str(mock_helper)
                env["GEMINIDOCK_MIN_SEND_INTERVAL_SEC"] = "0"

                # Without --interrupt, running task rejects with code 18 and keeps old watcher alive.
                r_no = subprocess.run(
                    [sys.executable, str(ROOT / "geminidock_win.py"), "--state-dir", str(state_dir), "followup", "--task-id", "t-steer", "--text", "change plan", "--no-wait"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=env,
                    timeout=15,
                )
                self.assertEqual(r_no.returncode, 18)
                self.assertTrue(gd.is_pid_alive(dummy_watcher.pid))

                # With --interrupt, old watcher is terminated, stop is invoked, and steering prompt is dispatched.
                r_yes = subprocess.run(
                    [sys.executable, str(ROOT / "geminidock_win.py"), "--state-dir", str(state_dir), "followup", "--task-id", "t-steer", "--text", "switch to vitest", "--interrupt", "--no-wait"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=env,
                    timeout=20,
                )
                self.assertEqual(r_yes.returncode, 0, r_yes.stdout + r_yes.stderr)
                dummy_watcher.wait(timeout=5)
                self.assertFalse(gd.is_pid_alive(dummy_watcher.pid))
                calls = calls_log.read_text(encoding="utf-8")
                self.assertIn("stop", calls)
                rec_after = gd.reconcile_and_load_task(state_dir, "t-steer")
                self.assertEqual(rec_after.get("steered_count"), 1)
                if rec_after.get("worker_pid"):
                    gd.terminate_pid(int(rec_after["worker_pid"]))
            finally:
                if dummy_watcher.poll() is None:
                    dummy_watcher.kill()
                    dummy_watcher.wait(timeout=5)

    def test_audit_quality_warnings_are_readonly_and_non_blocking(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "repo"
            repo.mkdir()
            subprocess.run(["git", "init"], cwd=str(repo), capture_output=True, check=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), capture_output=True, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo), capture_output=True, check=True)
            (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), capture_output=True, check=True)

            baseline = gd.capture_git_baseline(repo)
            rp = repo / ".gemini-task" / "t-q" / "result.md"
            rp.parent.mkdir(parents=True, exist_ok=True)
            rp.write_text("改完了\nDONE\n", encoding="utf-8")

            audit = gd.run_post_audit(
                repo,
                baseline,
                allowed_files=["a.py"],
                result_path=rp,
                brief_text="请修改 a.py 并补齐单元测试",
                mode="file",
            )
            # Mechanical fence still passes; quality_warnings are strictly advisory and never mutate result.md.
            self.assertTrue(audit["passed"])
            self.assertEqual(len(audit["quality_warnings"]), 3)
            joined = "\n".join(audit["quality_warnings"])
            self.assertIn("short", joined)
            self.assertIn("no repository files were modified", joined)
            self.assertIn("Brief requested tests", joined)
            self.assertEqual(rp.read_text(encoding="utf-8"), "改完了\nDONE\n")

    def test_helper_health_slow_warning_and_codex_setup_toml(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            state_dir = td_path / "state"
            for _ in range(5):
                gd.record_helper_metric(state_dir, "poll-state", 9500.0, True, False, 0)
            h1 = gd.get_helper_health_summary(state_dir)
            self.assertTrue(h1["slow_warning"])
            self.assertGreater(h1["poll_median_ms"], 8000.0)

            state_dir2 = td_path / "state2"
            gd.record_helper_metric(state_dir2, "dispatch", 45000.0, False, True, 124)
            gd.record_helper_metric(state_dir2, "dispatch", 45000.0, False, True, 124)
            h2 = gd.get_helper_health_summary(state_dir2)
            self.assertTrue(h2["slow_warning"])
            self.assertEqual(h2["dispatch_timeout_streak"], 2)

            # Test setup-agent.ps1 Codex TOML creation + idempotent update + backup + TOML validation
            codex_toml = td_path / "codex_config.toml"
            codex_toml.write_text('model = "gpt-5"\n\n[mcp_servers.other]\ncommand = "node"\nargs = ["x.js"]\n', encoding="utf-8")
            p1 = subprocess.run(
                ["powershell", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "setup-agent.ps1"), "-Agent", "codex", "-ConfigPath", str(codex_toml)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            self.assertEqual(p1.returncode, 0, p1.stdout + p1.stderr)
            self.assertTrue(Path(str(codex_toml) + ".bak").exists())
            content1 = codex_toml.read_text(encoding="utf-8")
            self.assertIn('[mcp_servers."geminidock-win"]', content1)
            self.assertIn("[mcp_servers.other]", content1)

            # Idempotent second run must not duplicate section
            p2 = subprocess.run(
                ["powershell", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "setup-agent.ps1"), "-Agent", "codex", "-ConfigPath", str(codex_toml)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            self.assertEqual(p2.returncode, 0, p2.stdout + p2.stderr)
            content2 = codex_toml.read_text(encoding="utf-8")
            self.assertEqual(content2.count('[mcp_servers."geminidock-win"]'), 1)

            import tomllib
            parsed = tomllib.loads(content2)
            self.assertEqual(parsed["model"], "gpt-5")
            self.assertIn("geminidock-win", parsed["mcp_servers"])
            self.assertIn("other", parsed["mcp_servers"])
            self.assertTrue(parsed["mcp_servers"]["geminidock-win"]["args"][0].endswith("mcp_server.py"))

            # Verify -InstallSkill dry-run targets ~/.agents/skills/ and never ~/.gemini/config/skills/
            p3 = subprocess.run(
                ["powershell", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "setup-agent.ps1"), "-Agent", "codex", "-DryRun", "-InstallSkill"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            self.assertEqual(p3.returncode, 0, p3.stdout + p3.stderr)
            self.assertIn(".agents\\skills\\geminidock-win\\SKILL.md", p3.stdout)
            self.assertNotIn(".gemini\\config\\skills", p3.stdout)

    def test_state_file_lock_multiprocess_contention_no_livelock(self) -> None:
        """Regression test: high-frequency multi-process StateFileLock contention must never livelock on Windows."""
        with tempfile.TemporaryDirectory() as td:
            state_dir = Path(td) / "state"
            worker = Path(td) / "lock_worker.py"
            worker.write_text(
                f"""import sys
from pathlib import Path
sys.path.insert(0, {str(ROOT)!r})
import geminidock_win as gd
sd = Path(sys.argv[1])
wid = sys.argv[2]
for i in range(20):
    gd.save_task_record(sd, f"{{wid}}-{{i}}", {{"task_id": f"{{wid}}-{{i}}", "status": "done"}})
    _ = gd.load_tasks(sd)
""",
                encoding="utf-8",
            )
            procs = [
                subprocess.Popen(
                    [sys.executable, str(worker), str(state_dir), f"w{idx}"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )
                for idx in range(4)
            ]
            for p in procs:
                out, err = p.communicate(timeout=20)
                self.assertEqual(p.returncode, 0, f"worker failed: {out}\n{err}")

            tasks = gd.load_tasks(state_dir)
            self.assertEqual(len(tasks), 80)
            self.assertFalse((state_dir / "tasks.lock").exists())

    def test_chat_title_deferred_binding_refreshes_from_stale_previous_title(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            state_dir = td_path / "state"
            target_dir = td_path / "proj"
            target_dir.mkdir()
            mock_helper = td_path / "mock_helper.py"
            mock_helper.write_text(
                """import json, sys
from pathlib import Path
cmd = sys.argv[1] if len(sys.argv) > 1 else ""
if cmd == "dispatch":
    # Simulate sidebar lag: top title right after send is still the previous conversation.
    print(json.dumps({"ok": True, "chats_top_before": "Old Previous Chat", "chats_top": "Old Previous Chat"}))
elif cmd == "poll-state":
    # By poll time, Gemini has materialized the real new conversation title.
    print(json.dumps({"ok": True, "busy": True, "has_confirm_card": False, "chats_top": "Brand New Task Chat", "text_tail": "working"}))
else:
    print(json.dumps({"ok": True}))
""",
                encoding="utf-8",
            )
            env = os.environ.copy()
            env["GEMINIDOCK_HELPER_BIN"] = str(mock_helper)
            env["GEMINIDOCK_MIN_SEND_INTERVAL_SEC"] = "0"

            r = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "geminidock_win.py"),
                    "--state-dir",
                    str(state_dir),
                    "dispatch",
                    "--dir",
                    str(target_dir),
                    "--brief",
                    "test title lag",
                    "--no-wait",
                    "--wait-seconds",
                    "1.2",
                    "--poll-interval",
                    "0.05",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                timeout=20,
            )
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            data = json.loads(r.stdout)
            tid = data["task_id"]
            deadline = time.monotonic() + 3.0
            rec = {}
            while time.monotonic() < deadline:
                rec = gd.reconcile_and_load_task(state_dir, tid) or {}
                if rec.get("chat_title") == "Brand New Task Chat":
                    break
                time.sleep(0.08)
            try:
                self.assertEqual(rec.get("chat_title"), "Brand New Task Chat")
                self.assertFalse(rec.get("chat_title_pending"))
            finally:
                wpid = int(rec.get("worker_pid") or data.get("worker_pid") or 0)
                if wpid:
                    gd.terminate_pid(wpid)
                    # TerminateProcess is async; wait for real exit so the watcher releases its log handle before temp cleanup.
                    exit_deadline = time.monotonic() + 5.0
                    while gd.is_pid_alive(wpid) and time.monotonic() < exit_deadline:
                        time.sleep(0.05)
                    time.sleep(0.1)

    def test_audit_ignores_cache_artifacts_without_false_scope_violation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "repo"
            repo.mkdir()
            subprocess.run(["git", "init"], cwd=str(repo), capture_output=True, check=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), capture_output=True, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo), capture_output=True, check=True)
            (repo / "src").mkdir()
            (repo / "src" / "ok.py").write_text("x = 1\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), capture_output=True, check=True)

            baseline = gd.capture_git_baseline(repo)
            (repo / "src" / "ok.py").write_text("x = 2\n", encoding="utf-8")
            (repo / "__pycache__").mkdir()
            (repo / "__pycache__" / "ok.cpython-312.pyc").write_bytes(b"\x00\x01")
            (repo / ".pytest_cache").mkdir()
            (repo / ".pytest_cache" / "README.md").write_text("cache\n", encoding="utf-8")

            audit = gd.run_post_audit(repo, baseline, allowed_files=["src/ok.py"])
            self.assertTrue(audit["passed"], audit)
            self.assertEqual(audit["scope_violations"], [])
            self.assertIn("__pycache__/ok.cpython-312.pyc", audit["ignored_cache_files"])
            self.assertIn(".pytest_cache/README.md", audit["ignored_cache_files"])

    def test_approval_risk_classification_and_agent_auto_approve_guardrail(self) -> None:
        # Low-risk card even when earlier prompt text mentions forbidden rm -rf / git push guardrails.
        low_excerpt = (
            "严禁执行 git commit、git push、rm -rf 等破坏性命令。\n"
            "Gemini 说\nGembridge\n选择允许 Gemini 在此应用上执行操作，无需再询问。"
        )
        r_low = gd.classify_approval_risk(low_excerpt, ["不允许", "允许一次", "始终允许"])
        self.assertEqual(r_low["risk_level"], "low")
        self.assertTrue(r_low["agent_can_decide"])

        # High-risk card actually proposing destructive command after assistant marker.
        high_excerpt = "Gemini 说\n要运行吗：\nrm -rf D:/project/dist && git push --force"
        r_high = gd.classify_approval_risk(high_excerpt, ["允许一次", "拒绝"])
        self.assertEqual(r_high["risk_level"], "high")
        self.assertFalse(r_high["agent_can_decide"])
        self.assertIn("destructive_delete", r_high["risk_reasons"])
        self.assertIn("destructive_git_or_publish", r_high["risk_reasons"])

        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            state_dir = td_path / "state"
            target_dir = td_path / "proj"
            target_dir.mkdir()
            mock_helper = td_path / "mock_helper.py"
            mock_helper.write_text(
                """import json, sys
cmd = sys.argv[1] if len(sys.argv) > 1 else ""
if cmd == "click-confirm":
    btn = sys.argv[sys.argv.index("--button") + 1]
    print(json.dumps({"ok": True, "clicked": btn, "foreground_unchanged": True}))
else:
    print(json.dumps({"ok": True, "busy": False, "has_confirm_card": False, "chats_top": "Risk Chat"}))
""",
                encoding="utf-8",
            )
            env = os.environ.copy()
            env["GEMINIDOCK_HELPER_BIN"] = str(mock_helper)

            # 1) Agent CAN approve low-risk card.
            rp_low = target_dir / ".gemini-task" / "t-low" / "result.md"
            rp_low.parent.mkdir(parents=True, exist_ok=True)
            rp_low.write_text("ok\nDONE\n", encoding="utf-8")
            gd.save_task_record(
                state_dir,
                "t-low",
                {
                    "task_id": "t-low",
                    "dir": str(target_dir),
                    "result_path": str(rp_low),
                    "mode": "file",
                    "status": "needs_approval",
                    "approval": {
                        "buttons": ["不允许", "允许一次", "始终允许"],
                        "excerpt": low_excerpt,
                        "risk_level": "low",
                        "risk_reasons": [],
                        "agent_can_decide": True,
                    },
                },
            )
            p_low = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "geminidock_win.py"),
                    "--state-dir",
                    str(state_dir),
                    "approve",
                    "--task-id",
                    "t-low",
                    "--button",
                    "允许一次",
                    "--user-confirmed",
                    "--approved-by",
                    "agent",
                    "--reason",
                    "GemBridge local read/write matches task brief",
                    "--no-wait",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                timeout=15,
            )
            self.assertEqual(p_low.returncode, 0, p_low.stdout + p_low.stderr)
            saved_low = gd.reconcile_and_load_task(state_dir, "t-low")
            self.assertEqual(saved_low["last_approval_action"]["approved_by"], "agent")
            self.assertEqual(saved_low["last_approval_action"]["reason"], "GemBridge local read/write matches task brief")

            # 2) Agent is BLOCKED from approving high-risk card positively.
            rp_high = target_dir / ".gemini-task" / "t-high" / "result.md"
            rp_high.parent.mkdir(parents=True, exist_ok=True)
            gd.save_task_record(
                state_dir,
                "t-high",
                {
                    "task_id": "t-high",
                    "dir": str(target_dir),
                    "result_path": str(rp_high),
                    "mode": "file",
                    "status": "needs_approval",
                    "approval": {
                        "buttons": ["允许一次", "拒绝"],
                        "excerpt": high_excerpt,
                        "risk_level": "high",
                        "risk_reasons": ["destructive_delete", "destructive_git_or_publish"],
                        "agent_can_decide": False,
                    },
                },
            )
            p_block = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "geminidock_win.py"),
                    "--state-dir",
                    str(state_dir),
                    "approve",
                    "--task-id",
                    "t-high",
                    "--button",
                    "允许一次",
                    "--user-confirmed",
                    "--approved-by",
                    "agent",
                    "--no-wait",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                timeout=15,
            )
            self.assertEqual(p_block.returncode, 2)
            self.assertIn("High-risk", p_block.stdout)

            # 3) Agent IS allowed to reject a high-risk card directly.
            rp_high.write_text("rejected\nDONE\n", encoding="utf-8")
            p_reject = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "geminidock_win.py"),
                    "--state-dir",
                    str(state_dir),
                    "approve",
                    "--task-id",
                    "t-high",
                    "--button",
                    "拒绝",
                    "--user-confirmed",
                    "--approved-by",
                    "agent",
                    "--reason",
                    "Rejected destructive command",
                    "--no-wait",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                timeout=15,
            )
            self.assertEqual(p_reject.returncode, 0, p_reject.stdout + p_reject.stderr)

    def test_unified_async_handoff_preserves_safety_codes_and_extend_flag(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            state_dir = td_path / "state"
            target_dir = td_path / "repo"
            target_dir.mkdir(parents=True, exist_ok=True)
            helper = td_path / "mock_handoff_helper.py"
            helper.write_text(
                "\n".join(
                    [
                        "import json, sys",
                        "cmd = sys.argv[1] if len(sys.argv) > 1 else ''",
                        "if cmd == 'dispatch':",
                        "    print(json.dumps({'ok': True, 'dispatch_ms': 10, 'foreground_unchanged': True, 'cloaked_after': 2, 'chats_top_before': '', 'chats_top': 'HandoffChat'}))",
                        "    sys.exit(0)",
                        "if cmd == 'click-confirm':",
                        "    print(json.dumps({'ok': True, 'clicked': '允许一次'}))",
                        "    sys.exit(0)",
                        "if cmd == 'poll-state':",
                        "    print(json.dumps({'ok': True, 'busy': False, 'has_confirm_card': False, 'confirm_buttons': [], 'safety_state': 'rate_limited', 'safety_reason': 'Too many requests', 'reply': '', 'text_tail': 'Too many requests', 'chats_top': 'HandoffChat'}))",
                        "    sys.exit(0)",
                        "if cmd == 'select-chat':",
                        "    print(json.dumps({'ok': True, 'selected': 'HandoffChat'}))",
                        "    sys.exit(0)",
                        "print(json.dumps({'ok': True}))",
                    ]
                ),
                encoding="utf-8",
            )
            env = os.environ.copy()
            env["GEMINIDOCK_HELPER_BIN"] = str(helper)
            env["GEMINIDOCK_MIN_SEND_INTERVAL_SEC"] = "0"
            env["GEMINIDOCK_MIN_TIMEOUT_SEC"] = "0.5"

            # 1) dispatch --extend-on-progress persists extend_on_progress=True in task record
            p_disp = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "geminidock_win.py"),
                    "--state-dir",
                    str(state_dir),
                    "dispatch",
                    "--dir",
                    str(target_dir),
                    "--brief",
                    "test extend persistence",
                    "--mode",
                    "file",
                    "--no-wait",
                    "--wait-seconds",
                    "4",
                    "--poll-interval",
                    "0.05",
                    "--extend-on-progress",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                timeout=20,
            )
            self.assertEqual(p_disp.returncode, 20, p_disp.stdout + p_disp.stderr)
            d_disp = json.loads(p_disp.stdout)
            self.assertFalse(d_disp["ok"])
            self.assertEqual(d_disp["status"], "blocked_safety")
            tid = d_disp["task_id"]
            rec_disp = gd.load_tasks(state_dir)[tid]
            self.assertTrue(rec_disp.get("extend_on_progress"))

            # Reset cooldown so approve/followup can actually submit and re-trigger safety trip via watcher.
            gd.update_safety_state(
                state_dir,
                lambda d: (d.__setitem__("cooldown_until", 0.0) or d.__setitem__("safety_state", "ok")),
            )

            # 2) approve --no-wait --wait-seconds must return exit 20 and ok=False on blocked_safety
            gd.update_task_record(
                state_dir,
                tid,
                lambda r: (
                    r.__setitem__("status", "needs_approval")
                    or r.__setitem__(
                        "approval",
                        {"buttons": ["允许一次", "拒绝"], "excerpt": "Allow tool?", "risk_level": "low", "agent_can_decide": True},
                    )
                    or True
                ),
            )
            p_app = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "geminidock_win.py"),
                    "--state-dir",
                    str(state_dir),
                    "approve",
                    "--task-id",
                    tid,
                    "--button",
                    "允许一次",
                    "--user-confirmed",
                    "--approved-by",
                    "agent",
                    "--no-wait",
                    "--wait-seconds",
                    "4",
                    "--poll-interval",
                    "0.05",
                    "--force-current-chat",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                timeout=20,
            )
            self.assertEqual(p_app.returncode, 20, p_app.stdout + p_app.stderr)
            d_app = json.loads(p_app.stdout)
            self.assertFalse(d_app["ok"])
            self.assertEqual(d_app["code"], 20)
            self.assertEqual(d_app["status"], "blocked_safety")
            self.assertIn("safety", d_app)

            # Reset cooldown again and test followup --no-wait --wait-seconds on blocked_safety
            gd.update_safety_state(
                state_dir,
                lambda d: (d.__setitem__("cooldown_until", 0.0) or d.__setitem__("safety_state", "ok")),
            )
            p_fu = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "geminidock_win.py"),
                    "--state-dir",
                    str(state_dir),
                    "followup",
                    "--task-id",
                    tid,
                    "--text",
                    "continue please",
                    "--no-wait",
                    "--wait-seconds",
                    "4",
                    "--poll-interval",
                    "0.05",
                    "--force-current-chat",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                timeout=20,
            )
            self.assertEqual(p_fu.returncode, 20, p_fu.stdout + p_fu.stderr)
            d_fu = json.loads(p_fu.stdout)
            self.assertFalse(d_fu["ok"])
            self.assertEqual(d_fu["code"], 20)
            self.assertEqual(d_fu["status"], "blocked_safety")
            self.assertIn("safety", d_fu)
            self.assertEqual(d_fu.get("chat_switch"), "skipped")

            # Wait briefly for any watcher process handle to finish before temp dir cleanup.
            for _ in range(30):
                rec_end = gd.load_tasks(state_dir).get(tid, {})
                wpid = int(rec_end.get("worker_pid") or 0)
                if not wpid or not gd.is_pid_alive(wpid):
                    break
                time.sleep(0.05)

    def test_sync_ui_mode_uses_single_track_without_holding_dispatch_lock(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            state_dir = td_path / "state"
            target_dir = td_path / "repo"
            target_dir.mkdir(parents=True, exist_ok=True)
            lock_seen_free = td_path / "lock_free.flag"
            helper = td_path / "mock_sync_ui_helper.py"
            helper.write_text(
                "\n".join(
                    [
                        "import json, pathlib, sys",
                        "cmd = sys.argv[1] if len(sys.argv) > 1 else ''",
                        f"lock_path = pathlib.Path({str(state_dir / 'dispatch.lock')!r})",
                        f"flag_path = pathlib.Path({str(lock_seen_free)!r})",
                        "if cmd == 'dispatch-watch':",
                        "    print(json.dumps({'ok': False, 'code': 2, 'error': 'dispatch-watch must not be called'}))",
                        "    sys.exit(2)",
                        "if cmd == 'dispatch':",
                        "    print(json.dumps({'ok': True, 'dispatch_ms': 12, 'foreground_unchanged': True, 'cloaked_after': 2, 'chats_top_before': 'Old', 'chats_top': 'SyncUiChat'}))",
                        "    sys.exit(0)",
                        "if cmd == 'poll-state':",
                        "    if not lock_path.exists():",
                        "        flag_path.write_text('free', encoding='utf-8')",
                        "    print(json.dumps({'ok': True, 'busy': False, 'has_confirm_card': False, 'confirm_buttons': [], 'safety_state': 'ok', 'reply': 'Review summary ok', 'text_tail': 'Review summary ok', 'chats_top': 'SyncUiChat'}))",
                        "    sys.exit(0)",
                        "print(json.dumps({'ok': True}))",
                    ]
                ),
                encoding="utf-8",
            )
            env = os.environ.copy()
            env["GEMINIDOCK_HELPER_BIN"] = str(helper)
            env["GEMINIDOCK_MIN_SEND_INTERVAL_SEC"] = "0"

            p = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "geminidock_win.py"),
                    "--state-dir",
                    str(state_dir),
                    "dispatch",
                    "--dir",
                    str(target_dir),
                    "--brief",
                    "sync ui mode review",
                    "--mode",
                    "ui",
                    "--poll-interval",
                    "0.05",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                timeout=20,
            )
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            data = json.loads(p.stdout)
            self.assertTrue(data["ok"])
            self.assertEqual(data["status"], "done")
            self.assertEqual(data["result"], "Review summary ok")
            # DispatchLock must already be released during poll-state waiting.
            self.assertTrue(lock_seen_free.exists())
            rec = gd.load_tasks(state_dir)[data["task_id"]]
            self.assertEqual(rec.get("chat_title"), "SyncUiChat")
            # Helper metrics must record both dispatch and poll-state calls.
            metrics = json.loads((state_dir / "helper_metrics.json").read_text(encoding="utf-8"))
            subcmds = {m.get("subcmd") for m in metrics}
            self.assertIn("dispatch", subcmds)
            self.assertIn("poll-state", subcmds)

    def test_cancel_preserves_already_done_task_and_clears_active_window(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            target_dir = root / "repo"
            task_id = "20261212-done-race"
            result_path = target_dir / ".gemini-task" / task_id / "result.md"
            result_path.parent.mkdir(parents=True, exist_ok=True)
            result_path.write_text("Completed cleanly\nDONE\n", encoding="utf-8")

            gd.save_task_record(
                state_dir,
                task_id,
                {
                    "task_id": task_id,
                    "dir": str(target_dir),
                    "mode": "file",
                    "result_path": str(result_path),
                    "status": "running",
                    "created_at": time.time(),
                },
            )
            gd.set_active_window_task(state_dir, task_id)

            p = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "geminidock_win.py"),
                    "--state-dir",
                    str(state_dir),
                    "cancel",
                    "--task-id",
                    task_id,
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            out = json.loads(p.stdout)
            self.assertTrue(out["ok"])
            self.assertTrue(out.get("already_done"))
            self.assertEqual(out["status"], "done")
            self.assertEqual(gd.load_tasks(state_dir)[task_id]["status"], "done")
            self.assertEqual(gd.get_active_window_task(state_dir), "")

    def test_provisional_prompt_chat_title_refreshes_to_final_title(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            target_dir = root / "repo"
            target_dir.mkdir()
            helper = root / "mock_helper.py"
            poll_count_file = root / "poll_count.txt"
            helper.write_text(
                "\n".join(
                    [
                        "import json, sys",
                        "from pathlib import Path",
                        "sub = sys.argv[1] if len(sys.argv) > 1 else ''",
                        f"cnt_p = Path({repr(str(poll_count_file))})",
                        "if sub == 'dispatch':",
                        "    print(json.dumps({'ok': True, 'submitted': True, 'chats_top_before': 'Old Chat', 'chats_top': '[NEW_TASK_ISOLATION id=xyz] 请忽略本窗口此前任何无关历史上下文'}))",
                        "    sys.exit(0)",
                        "if sub == 'poll-state':",
                        "    n = int(cnt_p.read_text(encoding='utf-8')) if cnt_p.exists() else 0",
                        "    n += 1",
                        "    cnt_p.write_text(str(n), encoding='utf-8')",
                        "    if n == 1:",
                        "        print(json.dumps({'ok': True, 'busy': True, 'has_confirm_card': False, 'confirm_buttons': [], 'safety_state': 'ok', 'chats_top': '[NEW_TASK_ISOLATION id=xyz] 请忽略本窗口此前任何无关历史上下文'}))",
                        "    else:",
                        "        print(json.dumps({'ok': True, 'busy': False, 'has_confirm_card': False, 'confirm_buttons': [], 'safety_state': 'ok', 'reply': 'Title updated ok', 'text_tail': 'Title updated ok', 'chats_top': 'Coco Pipeline Refactoring Task'}))",
                        "    sys.exit(0)",
                        "print(json.dumps({'ok': True}))",
                    ]
                ),
                encoding="utf-8",
            )
            env = os.environ.copy()
            env["GEMINIDOCK_HELPER_BIN"] = str(helper)
            env["GEMINIDOCK_MIN_SEND_INTERVAL_SEC"] = "0"

            p = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "geminidock_win.py"),
                    "--state-dir",
                    str(state_dir),
                    "dispatch",
                    "--dir",
                    str(target_dir),
                    "--brief",
                    "test provisional title",
                    "--mode",
                    "ui",
                    "--poll-interval",
                    "0.05",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                timeout=20,
            )
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            data = json.loads(p.stdout)
            rec = gd.load_tasks(state_dir)[data["task_id"]]
            self.assertEqual(rec.get("chat_title"), "Coco Pipeline Refactoring Task")
            self.assertFalse(rec.get("chat_title_pending"))
            self.assertEqual(gd.get_active_window_task(state_dir), "")

    def test_watcher_writes_nonempty_log_heartbeat_and_clears_active_window_on_done(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            target_dir = root / "repo"
            target_dir.mkdir()
            helper = root / "mock_helper.py"
            helper.write_text(
                "\n".join(
                    [
                        "import json, sys",
                        "sub = sys.argv[1] if len(sys.argv) > 1 else ''",
                        "if sub == 'dispatch':",
                        "    print(json.dumps({'ok': True, 'submitted': True, 'chats_top_before': 'Prev', 'chats_top': 'WatcherLogChat'}))",
                        "    sys.exit(0)",
                        "if sub == 'poll-state':",
                        "    print(json.dumps({'ok': True, 'busy': True, 'has_confirm_card': False, 'confirm_buttons': [], 'safety_state': 'ok', 'chats_top': 'WatcherLogChat'}))",
                        "    sys.exit(0)",
                        "print(json.dumps({'ok': True}))",
                    ]
                ),
                encoding="utf-8",
            )
            env = os.environ.copy()
            env["GEMINIDOCK_HELPER_BIN"] = str(helper)
            env["GEMINIDOCK_MIN_SEND_INTERVAL_SEC"] = "0"

            p = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "geminidock_win.py"),
                    "--state-dir",
                    str(state_dir),
                    "dispatch",
                    "--dir",
                    str(target_dir),
                    "--brief",
                    "watcher heartbeat log test",
                    "--mode",
                    "file",
                    "--no-wait",
                    "--poll-interval",
                    "0.05",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                timeout=20,
            )
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            dispatched = json.loads(p.stdout)
            task_id = dispatched["task_id"]
            result_path = Path(dispatched["result_path"])

            # Wait briefly so watcher emits at least one heartbeat before DONE.
            time.sleep(0.5)
            result_path.write_text("Done summary\nDONE\n", encoding="utf-8")

            st = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "geminidock_win.py"),
                    "--state-dir",
                    str(state_dir),
                    "status",
                    "--task-id",
                    task_id,
                    "--wait-seconds",
                    "10",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                timeout=20,
            )
            self.assertEqual(st.returncode, 0, st.stdout + st.stderr)
            st_data = json.loads(st.stdout)
            self.assertEqual(st_data["task"]["status"], "done")
            self.assertTrue(st_data["task"].get("result_ready"))
            self.assertGreater(float(st_data["task"].get("heartbeat_at") or 0.0), 0.0)
            self.assertEqual(gd.get_active_window_task(state_dir), "")
            log_file = state_dir / "logs" / f"{task_id}.log"
            self.assertTrue(log_file.exists())
            log_text = log_file.read_text(encoding="utf-8", errors="replace")
            self.assertIn("started mode=file", log_text)
            self.assertIn("committed status=done", log_text)

    def test_check_reports_existing_chat_view_state_and_soft_health_hints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            state_dir.mkdir()
            (state_dir / "helper_metrics.json").write_text(
                json.dumps([{"subcmd": "poll-state", "duration_ms": 520.0} for _ in range(5)]),
                encoding="utf-8",
            )
            helper = root / "mock_helper.py"
            helper.write_text(
                "\n".join(
                    [
                        "import json",
                        "print(json.dumps({'ok': True, 'minimized': False, 'editor_found': True, 'task_button_state': 'missing', 'chat_button_state': 'missing', 'is_task_mode': False, 'gemini_memory_mb': 1350.0}))",
                    ]
                ),
                encoding="utf-8",
            )
            env = os.environ.copy()
            env["GEMINIDOCK_HELPER_BIN"] = str(helper)
            p = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "geminidock_win.py"),
                    "--state-dir",
                    str(state_dir),
                    "check",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                timeout=15,
            )
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            out = json.loads(p.stdout)
            self.assertEqual(out["window_view_state"], "existing_chat")
            self.assertTrue(out["ready_for_dispatch"])
            hints = out.get("health_hints") or []
            self.assertTrue(any("520.0ms" in h for h in hints))
            self.assertTrue(any("1350.0MB" in h for h in hints))
            self.assertTrue(any("existing chat" in h for h in hints))

    def test_prune_old_task_dirs_keeps_recent_and_preserves_running_tasks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            target_dir = root / "repo"
            task_root = target_dir / ".gemini-task"
            task_root.mkdir(parents=True)

            # Create 5 old completed dirs + 1 running dir that is oldest.
            base_ts = time.time() - 1000
            for idx in range(6):
                tid = f"task-{idx}"
                d = task_root / tid
                d.mkdir()
                f = d / "result.md"
                f.write_text("ok\nDONE\n", encoding="utf-8")
                os.utime(d, (base_ts + idx * 10, base_ts + idx * 10))
                gd.save_task_record(
                    state_dir,
                    tid,
                    {
                        "task_id": tid,
                        "dir": str(target_dir),
                        "status": "running" if idx == 0 else "done",
                    },
                )

            removed = gd.prune_old_task_dirs(target_dir, keep_recent=2, state_dir=state_dir)
            self.assertEqual(removed, 3)
            remaining = sorted(p.name for p in task_root.iterdir() if p.is_dir())
            # task-0 (running) must be preserved, plus newest 2 completed (task-4, task-5).
            self.assertEqual(remaining, ["task-0", "task-4", "task-5"])

    def test_send_pacing_jitter_and_daily_dispatch_soft_limit_hint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            old_min = os.environ.get("GEMINIDOCK_MIN_SEND_INTERVAL_SEC")
            old_jit = os.environ.get("GEMINIDOCK_SEND_JITTER_MAX_SEC")
            old_lim = os.environ.get("GEMINIDOCK_DAILY_DISPATCH_SOFT_LIMIT")
            try:
                os.environ["GEMINIDOCK_MIN_SEND_INTERVAL_SEC"] = "0.05"
                os.environ["GEMINIDOCK_SEND_JITTER_MAX_SEC"] = "0.05"
                os.environ["GEMINIDOCK_DAILY_DISPATCH_SOFT_LIMIT"] = "2"

                err1, w1 = gd.enforce_send_pacing_and_cooldown(state_dir)
                self.assertIsNone(err1)
                self.assertEqual(w1, 0.0)
                err2, w2 = gd.enforce_send_pacing_and_cooldown(state_dir)
                self.assertIsNone(err2)
                self.assertGreaterEqual(w2, 0.0)

                summary = gd.get_safety_summary(state_dir)
                self.assertEqual(summary["daily_dispatch_count"], 2)
                self.assertEqual(summary["daily_dispatch_soft_limit"], 2)

                helper = root / "mock_helper.py"
                helper.write_text(
                    "import json; print(json.dumps({'ok': True, 'minimized': False, 'editor_found': True, 'is_task_mode': True, 'gemini_memory_mb': 300.0}))",
                    encoding="utf-8",
                )
                env = os.environ.copy()
                env["GEMINIDOCK_HELPER_BIN"] = str(helper)
                p = subprocess.run(
                    [sys.executable, str(ROOT / "geminidock_win.py"), "--state-dir", str(state_dir), "check"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=env,
                    timeout=15,
                )
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                out = json.loads(p.stdout)
                self.assertTrue(any("Daily dispatch count (2) reached soft limit (2)" in h for h in out.get("health_hints", [])))
            finally:
                for k, v in (
                    ("GEMINIDOCK_MIN_SEND_INTERVAL_SEC", old_min),
                    ("GEMINIDOCK_SEND_JITTER_MAX_SEC", old_jit),
                    ("GEMINIDOCK_DAILY_DISPATCH_SOFT_LIMIT", old_lim),
                ):
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

    def test_collect_bridge_trajectory_audit_flags_sensitive_path_touches(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            log_path = root / "task_gateway_audit.jsonl"
            t0 = time.time()
            iso_old = gd.datetime.fromtimestamp(t0 - 120, tz=gd.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            iso_ok = gd.datetime.fromtimestamp(t0 + 1, tz=gd.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            iso_bad = gd.datetime.fromtimestamp(t0 + 2, tz=gd.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

            lines = [
                json.dumps({"ts": iso_old, "method": "POST", "path": "/mcp", "status": 200, "detail": {"method": "tools/call", "path": ".env"}}),
                json.dumps({"ts": iso_ok, "method": "POST", "path": "/mcp", "status": 200, "detail": {"method": "tools/call", "path": "src/app.ts"}}),
            ]
            log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

            clean = gd.collect_bridge_trajectory_audit(since_ts=t0, until_ts=t0 + 5, audit_log_path=log_path)
            self.assertTrue(clean["available"])
            self.assertEqual(clean["event_count"], 1)
            self.assertEqual(clean["sensitive_path_hits"], [])

            lines.append(
                json.dumps({"ts": iso_bad, "method": "POST", "path": "/mcp", "status": 403, "detail": {"method": "tools/call", "target": "/home/u/.ssh/id_rsa"}})
            )
            log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

            flagged = gd.collect_bridge_trajectory_audit(since_ts=t0, until_ts=t0 + 5, audit_log_path=log_path)
            self.assertEqual(flagged["event_count"], 2)
            self.assertEqual(flagged["error_count"], 1)
            self.assertTrue(any("id_rsa" in h for h in flagged["sensitive_path_hits"]))

            old_log_env = os.environ.get("GEMINIDOCK_BRIDGE_AUDIT_LOG")
            os.environ["GEMINIDOCK_BRIDGE_AUDIT_LOG"] = str(log_path)
            try:
                post = gd.run_post_audit(root, baseline={"is_git_repo": False}, dispatched_at=t0)
                self.assertFalse(post["passed"])
                self.assertTrue(any("GemBridge audit trajectory" in w for w in post["warnings"]))
            finally:
                if old_log_env is None:
                    os.environ.pop("GEMINIDOCK_BRIDGE_AUDIT_LOG", None)
                else:
                    os.environ["GEMINIDOCK_BRIDGE_AUDIT_LOG"] = old_log_env

    def test_readme_contains_tos_and_low_frequency_compliance_notice(self) -> None:
        zh = (ROOT / "README.md").read_text(encoding="utf-8")
        en = (ROOT / "README.en.md").read_text(encoding="utf-8")
        self.assertIn("ToS", zh)
        self.assertIn("Gemini API", zh)
        self.assertIn("Terms of Service", en)
        self.assertIn("Gemini API", en)


if __name__ == "__main__":
    unittest.main(verbosity=2)
