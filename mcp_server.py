#!/usr/bin/env python3
"""
Minimal zero-dependency stdio MCP server for GeminiDock-Win (Python 3.9+).
Supports newline-delimited JSON-RPC (MCP standard stdio), Content-Length framing,
and asynchronous notifications/cancelled request abortion.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
CLI_SCRIPT = Path(os.environ.get("GEMINIDOCK_CLI_SCRIPT") or (SCRIPT_DIR / "geminidock_win.py"))
SERVER_INFO = {"name": "geminidock-win", "version": "2.2.0"}
PROTOCOL_VERSION = "2024-11-05"
ERR_NEEDS_APPROVAL = 19

_INFLIGHT_LOCK = threading.Lock()
_INFLIGHT_PROCS: Dict[Any, subprocess.Popen[str]] = {}
_CANCELLED_IDS: Set[Any] = set()
_WRITE_LOCK = threading.Lock()

TOOLS = [
    {
        "name": "check",
        "description": "只读检查 Windows 版 Gemini 桌面端窗口、虚拟桌面隔离状态、任务模式就绪度、Gemini.exe 内存占用、可用 gemini-skills 列表与本地护号冷却状态。",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "dispatch",
        "description": "在后台零抢焦状态下向 Windows Gemini 桌面端（强制任务模式）派发编码/评审任务。支持安全上下文打包（context_files / context_dirs / git_diff_cwd，硬拦截敏感密钥且 >24KiB 自动落盘 context.md）；推荐设 no_wait=true 走脱离式后台 Watcher 异步执行，再用 status(task_id, wait_seconds) 轮询。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "dir": {"type": "string", "description": "目标项目文件夹绝对路径"},
                "brief_text": {"type": "string", "description": "任务书正文内容"},
                "mode": {"type": "string", "enum": ["file", "ui"], "description": "回收模式：file 轮询 result.md（默认），ui 读取界面回复"},
                "timeout_min": {"type": "number", "description": "超时时间（分钟），默认 15"},
                "gembridge_hint": {"type": "boolean", "description": "是否在任务书里提示使用 GemBridge / MCP 读写本地文件"},
                "no_wait": {"type": "boolean", "description": "为 true 时提交并拉起独立后台 Watcher 立即返回 task_id（推荐用于长任务）"},
                "wait_seconds": {"type": "number", "minimum": 0, "maximum": 25, "description": "可选：搭配 no_wait=true 使用，启动后台 Watcher 后短暂等待 0~25s"},
                "context_files": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "可选：需打包的本地源码/文本文件绝对路径列表（硬拦截 .env/密钥/二进制；>24KiB 自动落盘 context.md）",
                },
                "context_dirs": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "可选：需打包目录树与源码的本地目录路径列表（自动跳过 .git/node_modules/软链/敏感文件）",
                },
                "git_diff_cwd": {"type": "string", "description": "可选：Git 仓库根目录路径，自动收集 git status 与 git diff（极适合代码评审）"},
                "git_diff_base": {"type": "string", "description": "可选：配合 git_diff_cwd 使用的基准引用（如 HEAD~1 / main，禁以 - 开头）"},
                "git_diff_staged": {"type": "boolean", "description": "可选：配合 git_diff_cwd 为 true 时收集 --staged diff"},
                "skill_profiles": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "可选：自动挂载本地 gemini-skills/*.md 护栏规则名（见 check 返回的 available_skills），0 主控 Token 消耗",
                },
                "allowed_files": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "可选：允许修改的相对路径或通配符白名单（如 src/auth.ts、tests/*.test.ts）；同时写入任务书并在交活后自动做机械 Diff 越权审计",
                },
                "allow_concurrent_same_dir": {
                    "type": "boolean",
                    "description": "可选：默认 false（同仓写码互斥防脏写）；仅在明确隔离不同文件或独立 worktree 时可设为 true",
                },
                "extend_on_progress": {
                    "type": "boolean",
                    "description": "可选：默认 false；设为 true 时若任务目录/result.md 持续有新产出，超时前最多自动延长至 2 倍",
                },
                "dry_run": {"type": "boolean", "description": "为 true 时仅校验后台填词与发送按钮点亮，绝不点击发送"},
            },
            "required": ["dir", "brief_text"],
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "followup",
        "description": "在已有任务线程内继续追问（默认自动校验并切回原会话防串台），支持 no_wait=true 异步监控。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "已有任务的 task_id"},
                "text": {"type": "string", "description": "追问内容"},
                "timeout_min": {"type": "number", "description": "超时时间（分钟），默认 15"},
                "no_wait": {"type": "boolean", "description": "为 true 时提交并启动独立后台 Watcher 异步返回"},
                "wait_seconds": {"type": "number", "minimum": 0, "maximum": 25, "description": "可选：搭配 no_wait=true 短等 0~25s"},
                "force_current_chat": {"type": "boolean", "description": "为 true 时跳过原会话标题校验，直接发往当前窗口"},
                "interrupt": {"type": "boolean", "description": "可选：默认 false；为 true 时先在后台点停止中断当前正在跑的生成，再立刻发出新的纠偏指令"},
                "dry_run": {"type": "boolean", "description": "为 true 时不点击发送"},
            },
            "required": ["task_id", "text"],
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "status",
        "description": "只读查询任务进度、结果正文与确认卡详情；传入 task_id 时支持 wait_seconds (0~25s) 短长轮询，不传则列出近期任务。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "可选：单个任务 ID；省略时列出近期任务"},
                "wait_seconds": {"type": "number", "minimum": 0, "maximum": 25, "description": "可选：查询单个 running 任务时短长轮询秒数（0~25）"},
                "max_chars": {"type": "integer", "minimum": 500, "maximum": 60000, "description": "可选：已完成任务返回结果的最大字符数（默认 16000）"},
                "all": {"type": "boolean", "description": "省略 task_id 时是否返回全部历史任务（默认最近 10 条）"},
            },
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "approve",
        "description": "响应处于 needs_approval 状态的 Gemini 操作确认卡。分级自主策略：当 approval.agent_can_decide=true（低风险，如本地 GemBridge 授权/白名单只读或单测）且操作符合当前任务目标时，主控 Agent 可自主决定按钮并带 user_confirmed=true, approved_by='agent', reason='...' 调用；若 risk_level='high'（破坏性删除/远端推送/凭证/账单），底层硬禁 Agent 自动放行，必须问人后带 approved_by='human' 调用（或由 Agent 直接点击拒绝/不允许）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "处于 needs_approval 状态的 task_id"},
                "button": {"type": "string", "description": "精确按钮名称（例如 允许 / 允许一次 / 始终允许 / 拒绝 / 不允许 / Allow once / Deny）"},
                "user_confirmed": {"type": "boolean", "description": "确认执行开关：低风险由 Agent 自主评估通过、或高风险经人工明确同意后设为 true"},
                "approved_by": {"type": "string", "enum": ["human", "agent"], "description": "审批决策方（默认 human；主控 Agent 自主决策低风险卡时传 agent，高危卡将被底层拦截）"},
                "reason": {"type": "string", "description": "可选：本次放行/拒绝的简短判断依据（记入审计记录）"},
                "no_wait": {"type": "boolean", "description": "为 true 时点击后拉起独立后台 Watcher 异步续跑（推荐）"},
                "wait_seconds": {"type": "number", "minimum": 0, "maximum": 25, "description": "可选：搭配 no_wait=true 短等 0~25s"},
                "timeout_min": {"type": "number", "description": "超时时间（分钟），默认 15"},
                "force_current_chat": {"type": "boolean", "description": "为 true 时跳过原会话标题校验"},
            },
            "required": ["task_id", "button", "user_confirmed"],
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
    {
        "name": "cancel",
        "description": "终止指定任务的后台 Watcher 进程，并在后台点击 Gemini 桌面端的停止按钮。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "要取消的 task_id"},
            },
            "required": ["task_id"],
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "list_chats",
        "description": "只读列出 Windows 版 Gemini 桌面端侧边栏可见的会话标题列表。",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "read_chat",
        "description": "只读读取 Gemini 桌面端当前（或按标题选中）会话的最新回复、忙碌态、安全态与确认卡状态。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "可选：侧边栏会话标题子串（传入时先在后台切到该会话再读取）"},
                "max_chars": {"type": "integer", "minimum": 500, "maximum": 60000, "description": "可选：最大返回字符数（默认 12000）"},
            },
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
]


def cancel_request(request_id: Any) -> bool:
    """Abort an in-flight CLI subprocess associated with a JSON-RPC requestId."""
    if request_id is None:
        return False
    proc: Optional[subprocess.Popen[str]] = None
    with _INFLIGHT_LOCK:
        _CANCELLED_IDS.add(request_id)
        proc = _INFLIGHT_PROCS.get(request_id)
    if proc is not None:
        try:
            proc.terminate()
            return True
        except OSError:
            return False
    return False


def run_cli(args: List[str], timeout_sec: float = 960.0, request_id: Any = None) -> Tuple[int, str]:
    if request_id is not None:
        with _INFLIGHT_LOCK:
            if request_id in _CANCELLED_IDS:
                _CANCELLED_IDS.discard(request_id)
                return 130, json.dumps({"ok": False, "code": 130, "error": "Request cancelled by client."}, ensure_ascii=False)

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    cmd = [sys.executable, str(CLI_SCRIPT)] + args
    child_env = os.environ.copy()
    child_env["PYTHONUTF8"] = "1"
    child_env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        close_fds=True,
        creationflags=creationflags,
        env=child_env,
    )

    if request_id is not None:
        with _INFLIGHT_LOCK:
            if request_id in _CANCELLED_IDS:
                _CANCELLED_IDS.discard(request_id)
                try:
                    proc.terminate()
                except OSError:
                    pass
                return 130, json.dumps({"ok": False, "code": 130, "error": "Request cancelled by client."}, ensure_ascii=False)
            _INFLIGHT_PROCS[request_id] = proc

    try:
        stdout_raw, stderr_raw = proc.communicate(timeout=timeout_sec)
        code = int(proc.returncode or 0)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except OSError:
            pass
        stdout_raw, stderr_raw = proc.communicate()
        return 124, json.dumps({"ok": False, "code": 124, "error": f"CLI timed out after {timeout_sec}s"}, ensure_ascii=False)
    finally:
        if request_id is not None:
            with _INFLIGHT_LOCK:
                _INFLIGHT_PROCS.pop(request_id, None)
                was_cancelled = request_id in _CANCELLED_IDS
                _CANCELLED_IDS.discard(request_id)
            if was_cancelled:
                return 130, json.dumps({"ok": False, "code": 130, "error": "Request cancelled by client."}, ensure_ascii=False)

    out = (stdout_raw or "").strip()
    err = (stderr_raw or "").strip()
    return code, out or err or "{}"


def _is_non_error_code(code: int) -> bool:
    # Exit code 19 (needs_approval) is an intentional state-machine pause, not a tool crash.
    return code in (0, ERR_NEEDS_APPROVAL)


def handle_tool_call(name: str, arguments: Dict[str, Any], request_id: Any = None) -> Dict[str, Any]:
    if name == "check":
        code, out = run_cli(["check"], timeout_sec=45.0, request_id=request_id)
        return {"content": [{"type": "text", "text": out}], "isError": code != 0}

    if name == "list_chats":
        code, out = run_cli(["list-chats"], timeout_sec=30.0, request_id=request_id)
        return {"content": [{"type": "text", "text": out}], "isError": code != 0}

    if name == "read_chat":
        cli_args = ["read-chat"]
        title = str(arguments.get("title") or "").strip()
        if title:
            cli_args.extend(["--title", title])
        if arguments.get("max_chars") is not None:
            cli_args.extend(["--max-chars", str(int(arguments["max_chars"]))])
        code, out = run_cli(cli_args, timeout_sec=45.0, request_id=request_id)
        return {"content": [{"type": "text", "text": out}], "isError": code != 0}

    if name == "status":
        cli_args = ["status"]
        task_id = str(arguments.get("task_id") or "").strip()
        wait_seconds = float(arguments.get("wait_seconds") or 0.0)
        if task_id:
            cli_args.extend(["--task-id", task_id])
        if wait_seconds > 0:
            cli_args.extend(["--wait-seconds", str(min(wait_seconds, 25.0))])
        if arguments.get("max_chars") is not None:
            cli_args.extend(["--max-chars", str(int(arguments["max_chars"]))])
        if arguments.get("all"):
            cli_args.append("--all")
        code, out = run_cli(cli_args, timeout_sec=max(30.0, min(wait_seconds, 25.0) + 20.0), request_id=request_id)
        return {"content": [{"type": "text", "text": out}], "isError": code != 0}

    if name == "dispatch":
        target_dir = str(arguments.get("dir") or "").strip()
        brief_text = str(arguments.get("brief_text") or "").strip()
        if not target_dir or not brief_text:
            return {"content": [{"type": "text", "text": "Missing required arguments: dir, brief_text"}], "isError": True}

        mode = str(arguments.get("mode") or "file")
        timeout_min = float(arguments.get("timeout_min") or 15.0)
        no_wait = bool(arguments.get("no_wait"))
        wait_seconds = float(arguments.get("wait_seconds") or 0.0)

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
            if no_wait:
                cli_args.append("--no-wait")
            if wait_seconds > 0:
                cli_args.extend(["--wait-seconds", str(min(wait_seconds, 25.0))])
            for cf in arguments.get("context_files") or []:
                s = str(cf or "").strip()
                if s:
                    cli_args.extend(["--context-file", s])
            for cd in arguments.get("context_dirs") or []:
                s = str(cd or "").strip()
                if s:
                    cli_args.extend(["--context-dir", s])
            git_cwd = str(arguments.get("git_diff_cwd") or "").strip()
            if git_cwd:
                cli_args.extend(["--git-diff-cwd", git_cwd])
            git_base = str(arguments.get("git_diff_base") or "").strip()
            if git_base:
                cli_args.extend(["--git-diff-base", git_base])
            if arguments.get("git_diff_staged"):
                cli_args.append("--git-diff-staged")
            for sp in arguments.get("skill_profiles") or []:
                s = str(sp or "").strip()
                if s:
                    cli_args.extend(["--skill-profile", s])
            for af in arguments.get("allowed_files") or []:
                s = str(af or "").strip()
                if s:
                    cli_args.extend(["--allowed-file", s])
            if arguments.get("allow_concurrent_same_dir"):
                cli_args.append("--allow-concurrent-same-dir")
            if arguments.get("extend_on_progress"):
                cli_args.append("--extend-on-progress")
            if arguments.get("dry_run"):
                cli_args.append("--dry-run")
            cli_timeout = max(60.0, min(wait_seconds, 25.0) + 60.0) if no_wait else max(60.0, timeout_min * 60.0 + 60.0)
            code, out = run_cli(cli_args, timeout_sec=cli_timeout, request_id=request_id)
        finally:
            try:
                os.unlink(brief_file)
            except OSError:
                pass
        return {"content": [{"type": "text", "text": out}], "isError": not _is_non_error_code(code)}

    if name == "followup":
        task_id = str(arguments.get("task_id") or "").strip()
        text = str(arguments.get("text") or "").strip()
        if not task_id or not text:
            return {"content": [{"type": "text", "text": "Missing required arguments: task_id, text"}], "isError": True}
        timeout_min = float(arguments.get("timeout_min") or 15.0)
        no_wait = bool(arguments.get("no_wait"))
        wait_seconds = float(arguments.get("wait_seconds") or 0.0)
        cli_args = ["followup", "--task-id", task_id, "--text", text, "--timeout", str(timeout_min)]
        if no_wait:
            cli_args.append("--no-wait")
        if wait_seconds > 0:
            cli_args.extend(["--wait-seconds", str(min(wait_seconds, 25.0))])
        if arguments.get("force_current_chat"):
            cli_args.append("--force-current-chat")
        if arguments.get("interrupt"):
            cli_args.append("--interrupt")
        if arguments.get("dry_run"):
            cli_args.append("--dry-run")
        cli_timeout = max(60.0, min(wait_seconds, 25.0) + 60.0) if no_wait else max(60.0, timeout_min * 60.0 + 60.0)
        code, out = run_cli(cli_args, timeout_sec=cli_timeout, request_id=request_id)
        return {"content": [{"type": "text", "text": out}], "isError": not _is_non_error_code(code)}

    if name == "approve":
        task_id = str(arguments.get("task_id") or "").strip()
        button = str(arguments.get("button") or "").strip()
        user_confirmed = arguments.get("user_confirmed") is True
        if not task_id or not button:
            return {"content": [{"type": "text", "text": "Missing required arguments: task_id, button"}], "isError": True}
        if not user_confirmed:
            msg = json.dumps(
                {
                    "ok": False,
                    "code": 2,
                    "error": "Safety gate blocked: user_confirmed must be explicitly true after presenting the confirmation card to the human user.",
                },
                ensure_ascii=False,
            )
            return {"content": [{"type": "text", "text": msg}], "isError": True}

        timeout_min = float(arguments.get("timeout_min") or 15.0)
        no_wait = bool(arguments.get("no_wait"))
        wait_seconds = float(arguments.get("wait_seconds") or 0.0)
        cli_args = [
            "approve",
            "--task-id",
            task_id,
            "--button",
            button,
            "--user-confirmed",
            "--timeout",
            str(timeout_min),
        ]
        approved_by = str(arguments.get("approved_by") or "human").strip().lower()
        if approved_by in ("human", "agent"):
            cli_args.extend(["--approved-by", approved_by])
        reason = str(arguments.get("reason") or "").strip()
        if reason:
            cli_args.extend(["--reason", reason])
        if no_wait:
            cli_args.append("--no-wait")
        if wait_seconds > 0:
            cli_args.extend(["--wait-seconds", str(min(wait_seconds, 25.0))])
        if arguments.get("force_current_chat"):
            cli_args.append("--force-current-chat")
        cli_timeout = max(60.0, min(wait_seconds, 25.0) + 60.0) if no_wait else max(60.0, timeout_min * 60.0 + 60.0)
        code, out = run_cli(cli_args, timeout_sec=cli_timeout, request_id=request_id)
        return {"content": [{"type": "text", "text": out}], "isError": not _is_non_error_code(code)}

    if name == "cancel":
        task_id = str(arguments.get("task_id") or "").strip()
        if not task_id:
            return {"content": [{"type": "text", "text": "Missing required argument: task_id"}], "isError": True}
        code, out = run_cli(["cancel", "--task-id", task_id], timeout_sec=30.0, request_id=request_id)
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
    if method == "notifications/cancelled":
        cancel_request(params.get("requestId"))
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        res = handle_tool_call(str(params.get("name") or ""), dict(params.get("arguments") or {}), request_id=msg_id)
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
    with _WRITE_LOCK:
        if use_content_length:
            header = f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii")
            stream.write(header + raw)
        else:
            stream.write(raw + b"\n")
        stream.flush()


def main() -> int:
    stdin_buf = sys.stdin.buffer
    stdout_buf = sys.stdout.buffer
    workers: List[threading.Thread] = []

    def _run_async(m: Dict[str, Any], use_cl: bool) -> None:
        resp = handle_message(m)
        if resp is not None:
            try:
                write_framed_message(stdout_buf, resp, use_cl)
            except OSError:
                pass

    while True:
        try:
            msg, framed = read_framed_message(stdin_buf)
        except Exception:
            break
        if msg is None:
            break
        if msg.get("method") == "tools/call":
            t = threading.Thread(target=_run_async, args=(msg, framed), daemon=True)
            t.start()
            workers = [w for w in workers if w.is_alive()]
            workers.append(t)
        else:
            resp = handle_message(msg)
            if resp is not None:
                write_framed_message(stdout_buf, resp, framed)

    for w in workers:
        w.join(timeout=5.0)
    return 0


if __name__ == "__main__":
    sys.exit(main())
