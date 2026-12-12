#!/usr/bin/env python3
"""
Minimal zero-dependency stdio MCP server for GeminiDock-Win (Python 3.9+).
Supports both newline-delimited JSON-RPC (MCP standard stdio) and Content-Length framing.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
CLI_SCRIPT = Path(os.environ.get("GEMINIDOCK_CLI_SCRIPT") or (SCRIPT_DIR / "geminidock_win.py"))
SERVER_INFO = {"name": "geminidock-win", "version": "1.0.0"}
PROTOCOL_VERSION = "2024-11-05"

TOOLS = [
    {
        "name": "check",
        "description": "只读检查 Windows 版 Gemini 桌面端窗口、虚拟桌面隔离状态与任务模式就绪度。",
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "dispatch",
        "description": "在后台零抢焦状态下向 Windows Gemini 桌面端（强制任务模式）派发编码/分析任务并等待 result.md 完成。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "dir": {"type": "string", "description": "目标项目文件夹绝对路径"},
                "brief_text": {"type": "string", "description": "任务书正文内容"},
                "mode": {"type": "string", "enum": ["file", "ui"], "description": "回收模式：file 轮询 result.md（默认），ui 读取界面回复"},
                "timeout_min": {"type": "number", "description": "超时时间（分钟），默认 15"},
                "gembridge_hint": {"type": "boolean", "description": "是否在任务书里提示使用 GemBridge / MCP 读写本地文件"},
                "no_wait": {"type": "boolean", "description": "为 true 时投递后约 0.4s 立即返回 task_id（非阻塞并发模式）"},
                "dry_run": {"type": "boolean", "description": "为 true 时仅校验后台填词与发送按钮点亮，绝不点击发送"},
            },
            "required": ["dir", "brief_text"],
        },
    },
    {
        "name": "followup",
        "description": "在已有任务线程内继续追问并等待结果更新。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "已有任务的 task_id"},
                "text": {"type": "string", "description": "追问内容"},
                "timeout_min": {"type": "number", "description": "超时时间（分钟），默认 15"},
                "dry_run": {"type": "boolean", "description": "为 true 时不点击发送"},
            },
            "required": ["task_id", "text"],
        },
    },
    {
        "name": "status",
        "description": "查看 geminidock-win 当前在跑与最近的任务记录。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "all": {"type": "boolean", "description": "是否返回全部历史任务（默认最近 10 条）"},
            },
        },
    },
]


def run_cli(args: List[str], timeout_sec: float = 960.0) -> Tuple[int, str]:
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    cmd = [sys.executable, str(CLI_SCRIPT)] + args
    child_env = os.environ.copy()
    child_env["PYTHONUTF8"] = "1"
    child_env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_sec,
        creationflags=creationflags,
        env=child_env,
    )
    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    return proc.returncode, out or err or "{}"


def handle_tool_call(name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    if name == "check":
        code, out = run_cli(["check"], timeout_sec=45.0)
        return {"content": [{"type": "text", "text": out}], "isError": code != 0}

    if name == "status":
        cli_args = ["status"]
        if arguments.get("all"):
            cli_args.append("--all")
        code, out = run_cli(cli_args, timeout_sec=30.0)
        return {"content": [{"type": "text", "text": out}], "isError": code != 0}

    if name == "dispatch":
        target_dir = str(arguments.get("dir") or "").strip()
        brief_text = str(arguments.get("brief_text") or "").strip()
        if not target_dir or not brief_text:
            return {"content": [{"type": "text", "text": "Missing required arguments: dir, brief_text"}], "isError": True}

        mode = str(arguments.get("mode") or "file")
        timeout_min = float(arguments.get("timeout_min") or 15.0)

        with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".md", delete=False) as tf:
            tf.write(brief_text)
            brief_file = tf.name

        try:
            cli_args = [
                "dispatch",
                "--dir",
                target_dir,
                "--brief-file",
                brief_file,
                "--mode",
                mode,
                "--timeout",
                str(timeout_min),
            ]
            if arguments.get("gembridge_hint"):
                cli_args.append("--gembridge-hint")
            if arguments.get("no_wait"):
                cli_args.append("--no-wait")
            if arguments.get("dry_run"):
                cli_args.append("--dry-run")
            code, out = run_cli(cli_args, timeout_sec=max(60.0, timeout_min * 60.0 + 60.0))
        finally:
            try:
                os.unlink(brief_file)
            except OSError:
                pass
        return {"content": [{"type": "text", "text": out}], "isError": code != 0}

    if name == "followup":
        task_id = str(arguments.get("task_id") or "").strip()
        text = str(arguments.get("text") or "").strip()
        if not task_id or not text:
            return {"content": [{"type": "text", "text": "Missing required arguments: task_id, text"}], "isError": True}
        timeout_min = float(arguments.get("timeout_min") or 15.0)
        cli_args = ["followup", "--task-id", task_id, "--text", text, "--timeout", str(timeout_min)]
        if arguments.get("dry_run"):
            cli_args.append("--dry-run")
        code, out = run_cli(cli_args, timeout_sec=max(60.0, timeout_min * 60.0 + 60.0))
        return {"content": [{"type": "text", "text": out}], "isError": code != 0}

    return {"content": [{"type": "text", "text": f"Unknown tool: {name}"}], "isError": True}


def handle_message(msg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") or {}

    if method == "initialize":
        client_ver = params.get("protocolVersion") or PROTOCOL_VERSION
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": client_ver,
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
            },
        }
    if method == "notifications/initialized":
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        res = handle_tool_call(str(params.get("name") or ""), dict(params.get("arguments") or {}))
        return {"jsonrpc": "2.0", "id": msg_id, "result": res}
    if msg_id is None:
        return None
    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def read_framed_message(stream: Any) -> Tuple[Optional[Dict[str, Any]], bool]:
    """Read one JSON-RPC message; returns (message, used_content_length_framing)."""
    while True:
        line = stream.readline()
        if not line:
            return None, False
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith(b"{"):
            return json.loads(stripped.decode("utf-8")), False

        headers: Dict[str, str] = {}
        cur = line
        while cur and cur.strip():
            decoded = cur.decode("ascii", errors="ignore")
            if ":" in decoded:
                k, v = decoded.split(":", 1)
                headers[k.strip().lower()] = v.strip()
            cur = stream.readline()
        length = int(headers.get("content-length", "0"))
        if length <= 0:
            continue
        body = stream.read(length)
        return json.loads(body.decode("utf-8")), True


def write_framed_message(stream: Any, payload: Dict[str, Any], use_content_length: bool) -> None:
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if use_content_length:
        header = f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii")
        stream.write(header + raw)
    else:
        stream.write(raw + b"\n")
    stream.flush()


def main() -> int:
    stdin_buf = sys.stdin.buffer
    stdout_buf = sys.stdout.buffer
    while True:
        try:
            msg, framed = read_framed_message(stdin_buf)
        except Exception:
            break
        if msg is None:
            break
        resp = handle_message(msg)
        if resp is not None:
            write_framed_message(stdout_buf, resp, framed)
    return 0


if __name__ == "__main__":
    sys.exit(main())
