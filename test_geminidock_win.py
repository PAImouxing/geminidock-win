#!/usr/bin/env python3
"""Unit and mock-E2E tests for GeminiDock-Win (never sends real messages to Gemini)."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import textwrap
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

    def test_dispatch_lock_reclaims_dead_pid(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sd = Path(td)
            lock_path = sd / "dispatch.lock"
            # PID 999999 is non-existent; DispatchLock should reclaim it cleanly.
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
                        print(json.dumps({"ok": True, "submitted": True, "foreground_unchanged": True}))
                        sys.exit(0)
                    if cmd == "poll-state":
                        print(json.dumps({"ok": True, "busy": False, "text_tail": "Mock UI reply"}))
                        sys.exit(0)
                    """
                ).strip(),
                encoding="utf-8",
            )

            env = os.environ.copy()
            env["GEMINIDOCK_HELPER_BIN"] = str(mock_helper)
            env["GEMINIDOCK_STATE_DIR"] = str(state_dir)

            # 1) dry-run leaves no leftover .gemini-task directory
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

            # 2) file mode completes cleanly when mock writes DONE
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

            # 3) status lists the completed task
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

    def test_mcp_protocol_both_framings(self) -> None:
        # NDJSON framing
        init_req = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}).encode("utf-8") + b"\n"
        msg, framed = mcp_server.read_framed_message(io.BytesIO(init_req))
        self.assertFalse(framed)
        resp = mcp_server.handle_message(msg)
        self.assertIsNotNone(resp)
        self.assertEqual(resp["result"]["serverInfo"]["name"], "geminidock-win")

        # Content-Length framing
        body = json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}).encode("utf-8")
        raw = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body
        msg2, framed2 = mcp_server.read_framed_message(io.BytesIO(raw))
        self.assertTrue(framed2)
        resp2 = mcp_server.handle_message(msg2)
        tool_names = [t["name"] for t in resp2["result"]["tools"]]
        self.assertEqual(tool_names, ["check", "dispatch", "followup", "status"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
