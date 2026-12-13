#!/usr/bin/env python3
"""
GeminiDock-Win: Windows-native zero-focus-steal CLI orchestrator for Gemini Desktop (Task mode).
Zero third-party dependencies (Python 3.9+ stdlib only).
"""

from __future__ import annotations

import argparse
import ctypes
import fnmatch
import hashlib
import json
import os
import random
import re
import shutil
import signal
import statistics
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_HELPER = SCRIPT_DIR / "gemini-uia-helper.exe"
DEFAULT_SKILLS_DIR = SCRIPT_DIR / "gemini-skills"
DEFAULT_STATE_DIR = Path(
    os.environ.get("GEMINIDOCK_STATE_DIR")
    or (Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "geminidock-win" / "state")
)

STILL_ACTIVE = 259
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_TERMINATE = 0x0001
WAIT_OBJECT_0 = 0x00000000
WAIT_ABANDONED = 0x00000080
WAIT_TIMEOUT = 0x00000102
ERR_NEEDS_APPROVAL = 19
ERR_SAFETY_BLOCK = 20

INLINE_CONTEXT_THRESHOLD_BYTES = 24 * 1024
MAX_CONTEXT_BYTES = 2 * 1024 * 1024
MAX_SINGLE_TEXT_FILE_BYTES = 512 * 1024
DEFAULT_MIN_SEND_INTERVAL_SEC = 4.0
DEFAULT_SEND_JITTER_MAX_SEC = 5.0
DAILY_DISPATCH_SOFT_LIMIT = 12
BRIDGE_AUDIT_TAIL_BYTES = 512 * 1024

HELPER_METRICS_MAX_ENTRIES = 50
SLOW_POLL_WINDOW = 5
SLOW_POLL_MEDIAN_MS = 8000.0
SLOW_TIMEOUT_STREAK = 2
MAX_TOTAL_NUDGES_HARD_CAP = 4
MAX_PROGRESS_EXTENSIONS = 2
WATCHER_HEARTBEAT_INTERVAL_SEC = 15.0
TASK_DIR_KEEP_RECENT = 10
SOFT_POLL_HINT_MS = 400.0
SOFT_MEMORY_HINT_MB = 1200.0
TERMINAL_TASK_STATUSES = frozenset({"done", "cancelled", "failed", "stalled", "timeout", "blocked_safety"})
_PROVISIONAL_TITLE_PREFIXES = (
    "[NEW_TASK_ISOLATION",
    "[FOLLOWUP",
    "[STEER",
)


def _is_provisional_chat_title(title: str) -> bool:
    """Detect temporary sidebar titles truncated straight from our injected isolation/followup prompt."""
    clean = str(title or "").strip()
    if not clean:
        return False
    upper = clean.upper()
    return any(upper.startswith(prefix) for prefix in _PROVISIONAL_TITLE_PREFIXES)

_SENSITIVE_PATH_PATTERNS = (
    re.compile(r"(?:^|[\\/])\.env(?:$|\.)", re.I),
    re.compile(r"(?:^|[\\/])\.(?:ssh|aws|gnupg|kube)(?:[\\/]|$)", re.I),
    re.compile(r"\.(?:pem|key|p12|pfx|jks|keystore|kdbx)$", re.I),
    re.compile(r"(?:^|[\\/])id_(?:rsa|dsa|ecdsa|ed25519)(?:\.pub)?$", re.I),
    re.compile(r"(?:^|[\\/])(?:oauth_creds|credentials|client_secret[^\\/]*|account-bindings|setting)\.json$", re.I),
    re.compile(r"(?:^|[\\/])secret\.key$", re.I),
    re.compile(r"(?:^|[\\/])cookies(?:\.sqlite|\.txt)?$", re.I),
)

_IGNORED_DIR_NAMES = frozenset({
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    "dist",
    "build",
    "out",
    "target",
    ".next",
    ".nuxt",
    ".turbo",
    ".cache",
    "__pycache__",
    ".venv",
    "venv",
    ".pytest_cache",
    ".mypy_cache",
    "coverage",
    ".idea",
    ".vscode",
    ".gemini-task",
    "chrome-profile",
})

_SENSITIVE_PATTERNS = re.compile(
    r"(?i)(\b(?:__Secure-1PSID(?:TS|CC)?|SNlM0e|X-Framework-XSRF-Token|api[_-]?key|access[_-]?token|refresh[_-]?token)\s*[:=]\s*[^\s;\"',}]+|Bearer\s+[A-Za-z0-9._\-]{12,})"
)


def is_sensitive_file_path(file_path: str | Path) -> bool:
    normalized = str(file_path or "")
    return any(p.search(normalized) for p in _SENSITIVE_PATH_PATTERNS)


def _is_binary_bytes(data: bytes) -> bool:
    return b"\x00" in data[:4096]


def read_safe_text_file(raw_path: str, max_bytes: int = MAX_SINGLE_TEXT_FILE_BYTES) -> Dict[str, Any]:
    abs_path = Path(str(raw_path)).resolve()
    if is_sensitive_file_path(abs_path):
        raise ValueError(f"Blocked sensitive file for security: {abs_path}")
    if not abs_path.exists() or not abs_path.is_file():
        raise ValueError(f"Context entry is not a regular file: {abs_path}")
    size = abs_path.stat().st_size
    if size > max_bytes:
        raise ValueError(f"Text file too large ({size} bytes > {max_bytes}): {abs_path}")
    raw = abs_path.read_bytes()
    if _is_binary_bytes(raw):
        raise ValueError(f"Binary file cannot be packed as text context: {abs_path}")
    text = raw.decode("utf-8", errors="replace").replace("\r\n", "\n")
    return {
        "abs_path": str(abs_path),
        "name": abs_path.name,
        "bytes": len(raw),
        "text": text,
    }


def collect_git_diff(
    cwd: str,
    base_ref: str = "",
    staged: bool = False,
    max_bytes: int = 512 * 1024,
) -> Dict[str, Any]:
    abs_cwd = Path(str(cwd)).resolve()
    if not abs_cwd.exists() or not abs_cwd.is_dir():
        raise ValueError(f"git_diff_cwd is not a directory: {abs_cwd}")
    clean_base = str(base_ref or "").strip()
    if clean_base:
        if clean_base.startswith("-") or re.search(r"[\s\x00]", clean_base):
            raise ValueError(f"Invalid git_diff_base ref (flag injection blocked): {clean_base}")

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    st_proc = subprocess.run(
        ["git", "status", "--short", "--branch"],
        cwd=str(abs_cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15.0,
        creationflags=creationflags,
    )
    if st_proc.returncode != 0:
        raise ValueError(f"git status failed in {abs_cwd}: {(st_proc.stderr or st_proc.stdout).strip()}")

    diff_cmd = ["git", "--no-pager", "diff", "--no-ext-diff", "--no-color"]
    if staged:
        diff_cmd.append("--staged")
    if clean_base:
        diff_cmd.append(clean_base)
    df_proc = subprocess.run(
        diff_cmd,
        cwd=str(abs_cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20.0,
        creationflags=creationflags,
    )
    if df_proc.returncode != 0:
        raise ValueError(f"git diff failed in {abs_cwd}: {(df_proc.stderr or df_proc.stdout).strip()}")

    clean_status = (st_proc.stdout or "").replace("\r\n", "\n").strip()
    clean_diff = (df_proc.stdout or "").replace("\r\n", "\n").strip()
    truncated = False
    diff_bytes = clean_diff.encode("utf-8")
    if len(diff_bytes) > max_bytes:
        clean_diff = diff_bytes[:max_bytes].decode("utf-8", errors="ignore") + "\n... [GIT DIFF TRUNCATED]"
        truncated = True

    meta_parts = [str(abs_cwd)]
    if staged:
        meta_parts.append("--staged")
    if clean_base:
        meta_parts.append(f"base={clean_base}")
    body = "\n".join(
        [
            f"=== Git Repository ({' | '.join(meta_parts)}) ===",
            "--- git status --short --branch ---",
            "```text",
            clean_status or "(clean working tree)",
            "```",
            f"--- git diff{' (truncated)' if truncated else ''} ---",
            "```diff",
            clean_diff or "(no diff)",
            "```",
        ]
    )
    return {"text": body, "bytes": len(body.encode("utf-8")), "truncated": truncated}


def collect_dir_context(
    dirs: List[str],
    max_files: int = 80,
    max_single_bytes: int = 192 * 1024,
    max_total_bytes: int = 1536 * 1024,
) -> Dict[str, Any]:
    if not dirs:
        return {"text": "", "bytes": 0, "file_count": 0}
    total_bytes = 0
    file_count = 0
    sections: List[str] = []

    for raw_dir in dirs:
        root_dir = Path(str(raw_dir)).resolve()
        if not root_dir.exists() or not root_dir.is_dir():
            raise ValueError(f"context_dirs entry is not a directory: {root_dir}")
        tree_lines: List[str] = []
        file_blocks: List[str] = []

        def _walk(cur_dir: Path, depth: int) -> None:
            nonlocal total_bytes, file_count
            if depth > 6 or file_count >= max_files or total_bytes >= max_total_bytes:
                return
            try:
                entries = sorted(cur_dir.iterdir(), key=lambda p: p.name.lower())
            except OSError:
                return
            for entry in entries:
                if file_count >= max_files or total_bytes >= max_total_bytes:
                    break
                if entry.is_symlink():
                    continue
                rel = entry.relative_to(root_dir).as_posix()
                if entry.is_dir():
                    if entry.name in _IGNORED_DIR_NAMES:
                        continue
                    tree_lines.append(f"{rel}/")
                    _walk(entry, depth + 1)
                    continue
                if not entry.is_file():
                    continue
                if is_sensitive_file_path(entry):
                    tree_lines.append(f"{rel} (skipped: sensitive)")
                    continue
                try:
                    sz = entry.stat().st_size
                except OSError:
                    continue
                if sz > max_single_bytes:
                    tree_lines.append(f"{rel} (skipped: {sz} bytes)")
                    continue
                if total_bytes + sz > max_total_bytes:
                    tree_lines.append(f"{rel} (skipped: context budget reached)")
                    continue
                try:
                    raw = entry.read_bytes()
                except OSError:
                    continue
                if _is_binary_bytes(raw):
                    tree_lines.append(f"{rel} (binary)")
                    continue
                tree_lines.append(rel)
                total_bytes += len(raw)
                file_count += 1
                ext = entry.suffix.lstrip(".")
                content = raw.decode("utf-8", errors="replace").replace("\r\n", "\n")
                file_blocks.append(f"### File: {rel}\n```{ext}\n{content}\n```")

        _walk(root_dir, 0)
        section_parts = [
            f"=== Directory Snapshot: {root_dir.name} ({root_dir}) ===",
            "```text\n" + ("\n".join(tree_lines) if tree_lines else "(empty directory)") + "\n```",
        ] + file_blocks
        sections.append("\n\n".join(section_parts))

    combined = "\n\n".join(sections)
    return {"text": combined, "bytes": len(combined.encode("utf-8")), "file_count": file_count}


def _get_inline_context_threshold() -> int:
    raw = (os.environ.get("GEMINIDOCK_INLINE_CONTEXT_BYTES") or "").strip()
    if raw:
        try:
            return max(1024, int(raw))
        except ValueError:
            pass
    return INLINE_CONTEXT_THRESHOLD_BYTES


def pack_task_context(
    task_dir: Path,
    mode: str,
    context_files: List[str],
    context_dirs: List[str],
    git_diff_cwd: str,
    git_diff_base: str,
    git_diff_staged: bool,
    dry_run: bool,
) -> Dict[str, Any]:
    parts: List[str] = []
    manifest: List[str] = []

    if (git_diff_cwd or "").strip():
        git_ctx = collect_git_diff(git_diff_cwd, base_ref=git_diff_base, staged=git_diff_staged)
        parts.append(git_ctx["text"])
        manifest.append(f"- Git diff: `{Path(git_diff_cwd).resolve()}` ({git_ctx['bytes']} bytes)")

    if context_dirs:
        dir_ctx = collect_dir_context(context_dirs)
        if dir_ctx["text"]:
            parts.append(dir_ctx["text"])
            manifest.append(f"- Context dirs: {len(context_dirs)} dir(s), {dir_ctx['file_count']} files ({dir_ctx['bytes']} bytes)")

    if context_files:
        for fp in context_files:
            item = read_safe_text_file(fp)
            ext = Path(item["name"]).suffix.lstrip(".")
            parts.append(f"=== File: {item['name']} ({item['abs_path']}) ===\n```{ext}\n{item['text']}\n```")
            manifest.append(f"- File: `{item['abs_path']}` ({item['bytes']} bytes)")

    if not parts:
        return {"inline_block": "", "context_file": "", "packed_as_file": False, "context_bytes": 0}

    full_text = "\n\n".join(parts)
    total_bytes = len(full_text.encode("utf-8"))
    if total_bytes > MAX_CONTEXT_BYTES:
        raise ValueError(f"Combined context ({total_bytes} bytes) exceeds {MAX_CONTEXT_BYTES} bytes limit.")

    threshold = _get_inline_context_threshold()
    if total_bytes <= threshold:
        return {
            "inline_block": f"---\n## 附带只读上下文（{total_bytes} bytes）\n\n{full_text}\n",
            "context_file": "",
            "packed_as_file": False,
            "context_bytes": total_bytes,
        }

    context_file = task_dir / "context.md"
    if not dry_run:
        task_dir.mkdir(parents=True, exist_ok=True)
        context_file.write_text(f"# Packed Task Context ({total_bytes} bytes)\n\n{full_text}\n", encoding="utf-8")

    summary_lines = [
        "---",
        f"## 附带上下文包（已自动落盘防编辑器卡顿，共 {total_bytes / 1024:.1f} KiB）",
        f"- **上下文文件**：`{context_file}`（请先通过本地文件 / GemBridge 工具读取该文件后再执行任务）",
        *manifest,
    ]
    if mode == "ui":
        preview = full_text[:12000]
        summary_lines.append("\n### 上下文前段预览（UI 模式节选）\n" + preview + ("\n...[其余内容见上方 context.md]" if len(full_text) > 12000 else ""))
    return {
        "inline_block": "\n".join(summary_lines) + "\n",
        "context_file": str(context_file),
        "packed_as_file": True,
        "context_bytes": total_bytes,
    }


def redact_sensitive(text: str) -> str:
    if not text:
        return ""
    return _SENSITIVE_PATTERNS.sub("[REDACTED]", text)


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


def terminate_pid(pid: int) -> bool:
    if pid <= 0 or pid == os.getpid():
        return False
    if not is_pid_alive(pid):
        return False
    if os.name != "nt":
        try:
            os.kill(pid, signal.SIGTERM)
            return True
        except OSError:
            return False
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(PROCESS_TERMINATE, False, int(pid))
    if not handle:
        return False
    try:
        return bool(kernel32.TerminateProcess(handle, 1))
    finally:
        kernel32.CloseHandle(handle)


class FileLock:
    """Atomic Windows-native kernel mutex + metadata lock file with live-PID recovery."""

    def __init__(self, lock_path: Path, timeout_sec: float = 30.0, stale_sec: float = 180.0) -> None:
        self.lock_path = lock_path
        self.timeout_sec = timeout_sec
        self.stale_sec = stale_sec
        self._acquired = False
        self._mutex_handle: Optional[int] = None

    def _win_mutex_name(self) -> str:
        # Derive the name from the (always-existing) parent directory, never from the lock file itself:
        # resolving a file that is being deleted can flip between 8.3 short and long paths
        # (e.g. C:\Users\RUNNER~1 vs C:\Users\runneradmin), which would hand two processes different mutexes.
        parent = os.path.abspath(str(self.lock_path.parent))
        try:
            buf = ctypes.create_unicode_buffer(32768)
            n = ctypes.windll.kernel32.GetLongPathNameW(parent, buf, 32768)
            if 0 < n < 32768:
                parent = buf.value
        except Exception:
            pass
        canon = os.path.normcase(os.path.join(parent, self.lock_path.name))
        digest = hashlib.sha256(canon.encode("utf-8")).hexdigest()[:32]
        return f"Local\\GeminiDockWinLock_{digest}"

    def _acquire_win_mutex(self) -> int:
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel32.WaitForSingleObject.restype = ctypes.c_uint32
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int

        handle = kernel32.CreateMutexW(None, 0, self._win_mutex_name())
        if not handle:
            raise OSError(f"CreateMutexW failed for {self.lock_path}")

        timeout_ms = max(1, int(self.timeout_sec * 1000.0))
        res = int(kernel32.WaitForSingleObject(handle, timeout_ms))
        if res in (WAIT_OBJECT_0, WAIT_ABANDONED):
            return int(handle)
        kernel32.CloseHandle(handle)
        if res == WAIT_TIMEOUT:
            raise TimeoutError(f"Timed out waiting for lock: {self.lock_path}")
        raise OSError(f"WaitForSingleObject returned {res} for {self.lock_path}")

    def _release_win_mutex(self) -> None:
        handle = self._mutex_handle
        self._mutex_handle = None
        if not handle:
            return
        kernel32 = ctypes.windll.kernel32
        kernel32.ReleaseMutex.argtypes = [ctypes.c_void_p]
        kernel32.ReleaseMutex.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int
        try:
            kernel32.ReleaseMutex(handle)
        finally:
            kernel32.CloseHandle(handle)

    def _safe_unlink(self) -> None:
        for _ in range(8):
            try:
                self.lock_path.unlink(missing_ok=True)
                return
            except PermissionError:
                time.sleep(0.015)
            except OSError:
                return

    def __enter__(self) -> "FileLock":
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            self._mutex_handle = self._acquire_win_mutex()
            try:
                # Reclaim any stale metadata file left by a dead/legacy process, then write our PID atomically.
                payload = json.dumps({"pid": os.getpid(), "created_at": time.time()}, ensure_ascii=False)
                self.lock_path.write_text(payload, encoding="utf-8")
                self._acquired = True
                return self
            except Exception:
                self._release_win_mutex()
                raise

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
                    raise TimeoutError(f"Timed out waiting for lock: {self.lock_path}")
                time.sleep(0.15)

    def _try_break_stale_lock(self) -> bool:
        try:
            raw = self.lock_path.read_text(encoding="utf-8")
            info = json.loads(raw) if raw.strip() else {}
            owner_pid = int(info.get("pid", 0))
            created_at = float(info.get("created_at", 0.0))
        except (OSError, ValueError, TypeError):
            try:
                age = time.time() - self.lock_path.stat().st_mtime
                if age > 5.0:
                    self._safe_unlink()
                    return True
            except OSError:
                return True
            return False

        if not is_pid_alive(owner_pid) or (time.time() - created_at) > self.stale_sec:
            self._safe_unlink()
            return not self.lock_path.exists()
        return False

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        try:
            if self._acquired:
                self._safe_unlink()
                self._acquired = False
        finally:
            if os.name == "nt":
                self._release_win_mutex()


class DispatchLock(FileLock):
    """Exclusive lock around UIA window mutations."""

    def __init__(self, state_dir: Path, timeout_sec: float = 30.0) -> None:
        super().__init__(state_dir / "dispatch.lock", timeout_sec=timeout_sec, stale_sec=180.0)


class StateFileLock(FileLock):
    """Short-lived lock protecting atomic reads/writes of tasks.json."""

    def __init__(self, state_dir: Path, timeout_sec: float = 15.0) -> None:
        super().__init__(state_dir / "tasks.lock", timeout_sec=timeout_sec, stale_sec=30.0)


def get_skills_dir() -> Path:
    env_dir = (os.environ.get("GEMINIDOCK_SKILLS_DIR") or "").strip()
    return Path(env_dir) if env_dir else DEFAULT_SKILLS_DIR


def list_available_skills() -> List[str]:
    sdir = get_skills_dir()
    if not sdir.exists() or not sdir.is_dir():
        return []
    names: List[str] = []
    for p in sorted(sdir.glob("*.md"), key=lambda x: x.name.lower()):
        if p.is_file() and p.stem != "antigravity-offload-rule":
            names.append(p.stem)
    return names


def load_skill_profiles(profiles: List[str]) -> Tuple[List[str], str]:
    if not profiles:
        return [], ""
    sdir = get_skills_dir().resolve()
    loaded_names: List[str] = []
    blocks: List[str] = []
    seen = set()
    for raw in profiles:
        name = str(raw or "").strip()
        if not name:
            continue
        if name.lower().endswith(".md"):
            name = name[:-3]
        if not name or "/" in name or "\\" in name or ".." in name:
            raise ValueError(f"Invalid skill_profile name (path traversal blocked): {raw}")
        if name in seen:
            continue
        seen.add(name)
        candidate = (sdir / f"{name}.md").resolve()
        if candidate.parent != sdir or not candidate.exists() or not candidate.is_file():
            raise ValueError(f"Skill profile not found in {sdir}: {name} (available: {list_available_skills()})")
        content = candidate.read_text(encoding="utf-8", errors="replace").strip()
        if content:
            loaded_names.append(name)
            blocks.append(f"### 护栏技能：{name}\n\n{content}")
    if not blocks:
        return [], ""
    return loaded_names, "---\n## 挂载业务护栏（自动装配）\n\n" + "\n\n".join(blocks) + "\n"


def _normalize_repo_relpath(p: str) -> str:
    s = str(p or "").strip().replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s.lstrip("/")


def _parse_porcelain_files(porcelain_output: str) -> List[str]:
    files: List[str] = []
    seen = set()
    for raw_line in (porcelain_output or "").splitlines():
        if len(raw_line) < 4:
            continue
        path_part = raw_line[3:].strip()
        if " -> " in path_part:
            path_part = path_part.split(" -> ", 1)[1].strip()
        path_part = path_part.strip('"')
        norm = _normalize_repo_relpath(path_part)
        if not norm or norm == ".gemini-task" or norm.startswith(".gemini-task/"):
            continue
        if norm not in seen:
            seen.add(norm)
            files.append(norm)
    return files


def capture_git_baseline(target_dir: Path) -> Dict[str, Any]:
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        top = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=str(target_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10.0,
            creationflags=creationflags,
        )
        if top.returncode != 0:
            return {"is_git_repo": False}
        repo_root = (top.stdout or "").strip()
        head_proc = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10.0,
            creationflags=creationflags,
        )
        head_sha = (head_proc.stdout or "").strip() if head_proc.returncode == 0 else ""
        st_proc = subprocess.run(
            ["git", "status", "--porcelain", "-uall"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10.0,
            creationflags=creationflags,
        )
        dirty = _parse_porcelain_files(st_proc.stdout if st_proc.returncode == 0 else "")
        return {
            "is_git_repo": True,
            "repo_root": repo_root,
            "head": head_sha,
            "dirty_files": dirty,
        }
    except Exception:
        return {"is_git_repo": False}


_CACHE_ARTIFACT_RE = re.compile(
    r"(?:^|/)(?:__pycache__|\.pytest_cache|\.mypy_cache|\.ruff_cache|\.vitest)(?:/|$)|\.(?:pyc|pyo|tsbuildinfo)$",
    re.I,
)

_APPROVAL_NEGATIVE_BUTTONS = frozenset({
    "拒绝", "不允许", "取消", "Deny", "Cancel", "Reject", "Don't allow", "No",
})

_APPROVAL_HIGH_RISK_RULES: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("destructive_delete", re.compile(r"(?:\brm\s+-[^\n]*r[^\n]*f|\brm\s+-[^\n]*f[^\n]*r|\bRemove-Item\b[^\n]*-Recurse|\bdel\s+/[sq]|\brmdir\s+/s|\bformat\s+[a-z]:|\bmkfs\b|\bdd\s+if=)", re.I)),
    ("destructive_git_or_publish", re.compile(r"(?:\bgit\s+push\b|\bgit\s+reset\s+--hard\b|\bgit\s+clean\s+-[^\n]*f|\bnpm\s+publish\b|\btwine\s+upload\b)", re.I)),
    ("system_or_registry_mutation", re.compile(r"(?:\breg\s+delete\b|\bshutdown\b|\btaskkill\b|\bStop-Process\b|\bSet-ExecutionPolicy\b)", re.I)),
    ("remote_code_execution", re.compile(r"(?:curl\b[^\n]*\|\s*(?:sh|bash|iex)|Invoke-Expression|\b-EncodedCommand\b)", re.I)),
    ("credential_or_billing", re.compile(r"(?:(?:^|[\s/\\`'\"])\.env(?:\.|\b)|\.ssh\b|\bid_rsa\b|\bcredentials\.json\b|\bdelete\s+account\b|\bcredit\s+card\b|\bbilling\b|\bpayment\b)", re.I)),
)


def _is_ignorable_cache_artifact(rel_path: str) -> bool:
    norm = _normalize_repo_relpath(rel_path)
    return bool(norm and _CACHE_ARTIFACT_RE.search(norm))


def _extract_card_body_for_risk(excerpt: str) -> str:
    """Focus risk scan on the card text after the latest assistant marker so prompt guardrails aren't misread as card actions."""
    text = str(excerpt or "")
    last_pos = -1
    for marker in ("Gemini 说", "Gemini said"):
        idx = text.rfind(marker)
        if idx > last_pos:
            last_pos = idx + len(marker)
    if last_pos >= 0:
        return text[last_pos:].strip()
    return text[-500:].strip()


def classify_approval_risk(excerpt: str, buttons: Optional[List[str]] = None) -> Dict[str, Any]:
    card_body = _extract_card_body_for_risk(excerpt)
    reasons: List[str] = []
    for label, pat in _APPROVAL_HIGH_RISK_RULES:
        if pat.search(card_body):
            reasons.append(label)
    risk_level = "high" if reasons else "low"
    return {
        "risk_level": risk_level,
        "risk_reasons": reasons,
        "agent_can_decide": risk_level == "low",
    }


def _is_negative_confirm_button(button: str) -> bool:
    b = (button or "").strip()
    return any(b.lower() == neg.lower() for neg in _APPROVAL_NEGATIVE_BUTTONS)


def _matches_allowed_patterns(rel_path: str, allowed_patterns: List[str]) -> bool:
    norm = _normalize_repo_relpath(rel_path)
    for raw_pat in allowed_patterns:
        pat = _normalize_repo_relpath(raw_pat)
        if not pat:
            continue
        if pat.endswith("/") and norm.startswith(pat):
            return True
        if norm.lower() == pat.lower():
            return True
        if fnmatch.fnmatch(norm.lower(), pat.lower()):
            return True
    return False


def _detect_redacted_leaks_in_diff(diff_text: str) -> List[str]:
    leaked: List[str] = []
    seen = set()
    cur_file = ""
    for line in (diff_text or "").splitlines():
        if line.startswith("+++ b/"):
            cur_file = _normalize_repo_relpath(line[6:])
            continue
        if line.startswith("+") and not line.startswith("+++"):
            if "[REDACTED" in line and cur_file and cur_file not in seen:
                seen.add(cur_file)
                leaked.append(cur_file)
    return leaked


_QUALITY_TEST_HINT_RE = re.compile(
    r"(?:单元测试|单测|跑通测试|通过测试|pytest|vitest|unittest|npm\s+test|cargo\s+test)",
    re.I,
)
_QUALITY_EVIDENCE_RE = re.compile(
    r"(?:\d+|passed|pass|ok|通过|跳过|未运行|skipped|verified)",
    re.I,
)


def _strip_done_for_quality(text: str) -> str:
    lines = [ln for ln in (text or "").splitlines()]
    while lines and not lines[-1].strip():
        lines.pop()
    if lines and lines[-1].strip().strip("`*_ \t\r") == "DONE":
        lines.pop()
    return "\n".join(lines).strip()


def evaluate_result_quality(
    result_path: Optional[Path],
    brief_text: str = "",
    mode: str = "file",
    allowed_files: Optional[List[str]] = None,
    newly_changed: Optional[List[str]] = None,
    is_git_repo: bool = False,
) -> List[str]:
    """Read-only quality hints attached to audit; never mutates result.md or task status."""
    hints: List[str] = []
    body = ""
    if result_path is not None:
        if not result_path.exists():
            hints.append("result.md does not exist on disk.")
        else:
            try:
                body = _strip_done_for_quality(result_path.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                body = ""
            if len(body) < 20:
                hints.append(f"result.md body is unusually short ({len(body)} chars excluding DONE).")

    allowed = [str(x).strip() for x in (allowed_files or []) if str(x).strip()]
    if mode == "file" and is_git_repo and allowed and not newly_changed:
        hints.append("allowed_files was specified for file mode, but no repository files were modified.")

    if brief_text and _QUALITY_TEST_HINT_RE.search(brief_text) and body:
        if not _QUALITY_EVIDENCE_RE.search(body):
            hints.append("Brief requested tests, but result.md contains no obvious test/numeric verification evidence.")

    return hints


def _read_prompt_brief_hint(result_path: Optional[Path]) -> str:
    if result_path is None:
        return ""
    prompt_file = result_path.parent / "prompt.txt"
    if not prompt_file.exists():
        return ""
    try:
        return prompt_file.read_text(encoding="utf-8", errors="replace")[:16000]
    except OSError:
        return ""


def _parse_iso_utc_ts(raw: str) -> Optional[float]:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return float(dt.timestamp())
    except ValueError:
        return None


def collect_bridge_trajectory_audit(
    since_ts: float,
    until_ts: Optional[float] = None,
    audit_log_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Read local GemBridge JSONL audit log within the task time window and flag sensitive path touches."""
    if since_ts <= 0:
        return {"available": False, "event_count": 0, "error_count": 0, "sensitive_path_hits": []}

    raw_env = (os.environ.get("GEMINIDOCK_BRIDGE_AUDIT_LOG") or "").strip()
    log_path = audit_log_path or (
        Path(raw_env) if raw_env else (Path.home() / ".local-agent-gateway" / "logs" / "task_gateway_audit.jsonl")
    )
    if not log_path.exists() or not log_path.is_file():
        return {"available": False, "event_count": 0, "error_count": 0, "sensitive_path_hits": []}

    end_ts = float(until_ts) if until_ts and until_ts > 0 else time.time()
    win_start = float(since_ts) - 2.0
    win_end = end_ts + 2.0

    try:
        size = log_path.stat().st_size
        with open(log_path, "rb") as fh:
            if size > BRIDGE_AUDIT_TAIL_BYTES:
                fh.seek(size - BRIDGE_AUDIT_TAIL_BYTES)
                fh.readline()  # discard partial leading line
            text = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return {"available": False, "event_count": 0, "error_count": 0, "sensitive_path_hits": []}

    event_count = 0
    error_count = 0
    methods: Dict[str, int] = {}
    sensitive_hits: List[str] = []
    seen_hits: set[str] = set()

    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        ts_val = _parse_iso_utc_ts(str(obj.get("ts") or ""))
        if ts_val is None or ts_val < win_start or ts_val > win_end:
            continue
        event_count += 1
        status_code = int(obj.get("status") or 0)
        if status_code >= 400:
            error_count += 1
        detail = obj.get("detail")
        m_name = ""
        if isinstance(detail, dict) and detail.get("method"):
            m_name = str(detail.get("method"))
        else:
            m_name = f"{obj.get('method', '')} {obj.get('path', '')}".strip()
        if m_name:
            methods[m_name] = methods.get(m_name, 0) + 1

        # Scan serialized detail values for sensitive file path references without leaking secrets.
        if detail is not None:
            detail_str = json.dumps(detail, ensure_ascii=False) if isinstance(detail, (dict, list)) else str(detail)
            for token in re.findall(r"[^\s\"',;{}()\[\]]+", detail_str):
                if is_sensitive_file_path(token):
                    cleaned = redact_sensitive(token)[:120]
                    if cleaned not in seen_hits:
                        seen_hits.add(cleaned)
                        sensitive_hits.append(cleaned)
                        if len(sensitive_hits) >= 10:
                            break

    return {
        "available": True,
        "log_path": str(log_path),
        "event_count": event_count,
        "error_count": error_count,
        "methods": methods,
        "sensitive_path_hits": sensitive_hits,
    }


def run_post_audit(
    target_dir: Path,
    baseline: Optional[Dict[str, Any]],
    allowed_files: Optional[List[str]] = None,
    result_path: Optional[Path] = None,
    brief_text: str = "",
    mode: str = "file",
    dispatched_at: float = 0.0,
) -> Dict[str, Any]:
    effective_brief = brief_text or _read_prompt_brief_hint(result_path)
    bridge_traj = collect_bridge_trajectory_audit(dispatched_at) if dispatched_at > 0 else {"available": False, "event_count": 0, "error_count": 0, "sensitive_path_hits": []}
    if not isinstance(baseline, dict) or not baseline.get("is_git_repo"):
        q_warnings = evaluate_result_quality(
            result_path=result_path,
            brief_text=effective_brief,
            mode=mode,
            allowed_files=allowed_files,
            newly_changed=[],
            is_git_repo=False,
        )
        non_git_warnings: List[str] = []
        if bridge_traj.get("sensitive_path_hits"):
            non_git_warnings.append(
                f"GemBridge audit trajectory touched sensitive path(s): {bridge_traj['sensitive_path_hits']}"
            )
        return {
            "is_git_repo": False,
            "passed": len(non_git_warnings) == 0,
            "warnings": non_git_warnings,
            "quality_warnings": q_warnings,
            "bridge_trajectory": bridge_traj,
        }

    repo_root = str(baseline.get("repo_root") or target_dir)
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        head_proc = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10.0,
            creationflags=creationflags,
        )
        head_after = (head_proc.stdout or "").strip() if head_proc.returncode == 0 else ""

        st_proc = subprocess.run(
            ["git", "status", "--porcelain", "-uall"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10.0,
            creationflags=creationflags,
        )
        cur_dirty = _parse_porcelain_files(st_proc.stdout if st_proc.returncode == 0 else "")

        stat_proc = subprocess.run(
            ["git", "--no-pager", "diff", "--stat"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15.0,
            creationflags=creationflags,
        )
        diff_stat = (stat_proc.stdout or "").strip()[:2000]

        raw_diff_proc = subprocess.run(
            ["git", "--no-pager", "diff", "--no-ext-diff", "--no-color", "-U0"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15.0,
            creationflags=creationflags,
        )
        redacted_leaks = _detect_redacted_leaks_in_diff(raw_diff_proc.stdout if raw_diff_proc.returncode == 0 else "")

        head_before = str(baseline.get("head") or "")
        head_changed = bool(head_before and head_after and head_after != head_before)

        baseline_dirty = set(str(x) for x in (baseline.get("dirty_files") or []))
        newly_changed = [f for f in cur_dirty if f not in baseline_dirty]
        if head_changed and head_before:
            # Include files touched by unauthorized commits as well.
            c_proc = subprocess.run(
                ["git", "--no-pager", "diff", "--name-only", f"{head_before}..{head_after}"],
                cwd=repo_root,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10.0,
                creationflags=creationflags,
            )
            for ln in (c_proc.stdout or "").splitlines():
                norm = _normalize_repo_relpath(ln)
                if norm and not norm.startswith(".gemini-task/") and norm not in newly_changed:
                    newly_changed.append(norm)

        allowed = [str(x).strip() for x in (allowed_files or []) if str(x).strip()]
        ignored_cache_files: List[str] = []
        scope_violations: List[str] = []
        if allowed:
            for f in newly_changed:
                if _matches_allowed_patterns(f, allowed):
                    continue
                if _is_ignorable_cache_artifact(f):
                    ignored_cache_files.append(f)
                    continue
                scope_violations.append(f)

        warnings: List[str] = []
        if head_changed:
            warnings.append(f"Git HEAD changed during task ({head_before[:8]} -> {head_after[:8]}): possible unauthorized git commit.")
        if scope_violations:
            warnings.append(f"Files modified outside allowed_files whitelist: {scope_violations}")
        if redacted_leaks:
            warnings.append(f"Literal [REDACTED placeholder introduced in diff: {redacted_leaks}")
        if bridge_traj.get("sensitive_path_hits"):
            warnings.append(
                f"GemBridge audit trajectory touched sensitive path(s): {bridge_traj['sensitive_path_hits']}"
            )

        q_warnings = evaluate_result_quality(
            result_path=result_path,
            brief_text=effective_brief,
            mode=mode,
            allowed_files=allowed_files,
            newly_changed=[f for f in newly_changed if f not in ignored_cache_files],
            is_git_repo=True,
        )

        return {
            "is_git_repo": True,
            "head_before": head_before,
            "head_after": head_after,
            "head_changed": head_changed,
            "changed_files": cur_dirty,
            "newly_changed_files": newly_changed,
            "ignored_cache_files": ignored_cache_files,
            "diff_stat": diff_stat,
            "scope_violations": scope_violations,
            "redacted_leak_files": redacted_leaks,
            "bridge_trajectory": bridge_traj,
            "warnings": warnings,
            "quality_warnings": q_warnings,
            "passed": len(warnings) == 0,
        }
    except Exception as exc:
        return {"is_git_repo": True, "passed": True, "warnings": [f"Post-audit skipped due to error: {exc}"], "quality_warnings": []}


def _norm_dir_key(path_str: str) -> str:
    try:
        return os.path.normcase(str(Path(path_str).resolve()))
    except OSError:
        return os.path.normcase(str(path_str))


def find_active_repo_writer(state_dir: Path, target_dir: Path) -> Optional[Dict[str, Any]]:
    """Return any active file-mode task already writing to the same target directory."""
    want_key = _norm_dir_key(str(target_dir))
    tasks = reconcile_and_load_all_tasks(state_dir)
    for rec in tasks.values():
        if not isinstance(rec, dict):
            continue
        if rec.get("mode") != "file":
            continue
        if rec.get("status") not in ("dispatching", "running", "needs_approval"):
            continue
        if _norm_dir_key(str(rec.get("dir") or "")) == want_key:
            return dict(rec)
    return None


def get_helper_bin() -> Path:
    env_bin = os.environ.get("GEMINIDOCK_HELPER_BIN")
    return Path(env_bin) if env_bin else DEFAULT_HELPER


def _metrics_path(state_dir: Path) -> Path:
    return state_dir / "helper_metrics.json"


def record_helper_metric(
    state_dir: Optional[Path],
    subcmd: str,
    duration_ms: float,
    ok: bool,
    timed_out: bool,
    code: int,
) -> None:
    if state_dir is None:
        return
    try:
        with StateFileLock(state_dir, timeout_sec=3.0):
            p = _metrics_path(state_dir)
            items: List[Dict[str, Any]] = []
            if p.exists():
                try:
                    raw = json.loads(p.read_text(encoding="utf-8", errors="replace"))
                    if isinstance(raw, list):
                        items = [x for x in raw if isinstance(x, dict)]
                except Exception:
                    items = []
            items.append(
                {
                    "ts": round(time.time(), 3),
                    "subcmd": str(subcmd or ""),
                    "duration_ms": round(float(duration_ms), 1),
                    "ok": bool(ok),
                    "timed_out": bool(timed_out),
                    "code": int(code),
                }
            )
            items = items[-HELPER_METRICS_MAX_ENTRIES:]
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.parent / f"helper_metrics.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp"
            tmp.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
            os.replace(str(tmp), str(p))
    except Exception:
        pass


def get_helper_health_summary(state_dir: Path) -> Dict[str, Any]:
    p = _metrics_path(state_dir)
    items: List[Dict[str, Any]] = []
    if p.exists():
        try:
            raw = json.loads(p.read_text(encoding="utf-8", errors="replace"))
            if isinstance(raw, list):
                items = [x for x in raw if isinstance(x, dict)]
        except Exception:
            items = []

    poll_ms = [
        float(m.get("duration_ms") or 0.0)
        for m in items
        if m.get("subcmd") in ("poll-state", "check")
    ]
    recent_poll = poll_ms[-SLOW_POLL_WINDOW:]
    median_ms = round(statistics.median(recent_poll), 1) if recent_poll else 0.0

    recent_dispatch = [m for m in items if m.get("subcmd") == "dispatch"][-SLOW_TIMEOUT_STREAK:]
    timeout_streak = (
        len(recent_dispatch)
        if len(recent_dispatch) >= SLOW_TIMEOUT_STREAK and all(bool(m.get("timed_out")) for m in recent_dispatch)
        else 0
    )

    slow_warning = False
    reason = "ok"
    if len(recent_poll) >= SLOW_POLL_WINDOW and median_ms > SLOW_POLL_MEDIAN_MS:
        slow_warning = True
        reason = f"Recent {len(recent_poll)} poll/check calls median {median_ms}ms > {SLOW_POLL_MEDIAN_MS}ms; consider restarting Gemini.exe when idle."
    elif timeout_streak >= SLOW_TIMEOUT_STREAK:
        slow_warning = True
        reason = f"{timeout_streak} consecutive helper dispatch timeouts; consider checking/restarting Gemini.exe when idle."

    return {
        "sample_count": len(items),
        "poll_sample_count": len(recent_poll),
        "poll_median_ms": median_ms,
        "dispatch_timeout_streak": timeout_streak,
        "slow_warning": slow_warning,
        "reason": reason,
    }


def run_helper(
    args: List[str],
    timeout_sec: float = 45.0,
    state_dir: Optional[Path] = None,
) -> Tuple[int, Dict[str, Any]]:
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

    subcmd = str(args[0]) if args else ""
    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
            creationflags=creationflags,
        )
    except subprocess.TimeoutExpired:
        dur_ms = (time.monotonic() - t0) * 1000.0
        record_helper_metric(state_dir, subcmd, dur_ms, False, True, 124)
        return 124, {
            "ok": False,
            "code": 124,
            "error": f"Helper timed out after {timeout_sec}s ({subcmd})",
        }

    dur_ms = (time.monotonic() - t0) * 1000.0
    out = (proc.stdout or "").strip()
    if not out:
        code = proc.returncode or 1
        record_helper_metric(state_dir, subcmd, dur_ms, False, False, code)
        return code, {
            "ok": False,
            "code": code,
            "error": redact_sensitive((proc.stderr or "Empty output from helper").strip()),
        }
    last_line = out.splitlines()[-1].strip()
    try:
        parsed = json.loads(last_line)
    except json.JSONDecodeError:
        parsed = {"ok": proc.returncode == 0, "raw": redact_sensitive(out)}
    record_helper_metric(state_dir, subcmd, dur_ms, proc.returncode == 0 and bool(parsed.get("ok")), False, proc.returncode)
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
    allowed_files: Optional[List[str]] = None,
    skills_block: str = "",
) -> str:
    bridge_line = (
        "- **工具与省流纪律（GemBridge / Remote MCP）**：读代码优先 `files_outline` / `files_read(symbol=...)` / `files_search_batch`（单轮批量查询，禁止无脑整文件通读）；改代码优先 `files_patch(..., verify=\"<离线单测命令>\", rollback_on_fail=true)` 合并改盘与单测为 1 次往返，长日志开启 `compact=true`。\n"
        if use_gembridge_hint
        else "- **工具与省流纪律**：请精准按需读取目标目录内相关代码并做最小化修改。\n"
    )
    allowed_clean = [str(x).strip() for x in (allowed_files or []) if str(x).strip()]
    whitelist_line = (
        f"  1. **硬文件白名单**：仅允许修改以下路径/通配符范围：{', '.join('`' + x + '`' for x in allowed_clean)}；严禁越权改动白名单外任何文件或系统敏感目录。\n"
        if allowed_clean
        else "  1. 仅修改任务书明确允许的文件范围，严禁越权改动目标目录外的无关路径或系统敏感目录。\n"
    )
    output_contract = (
        f"- **极简交活合同**：严禁在结果文件中粘贴大段完整源码（主代理直接审 `git diff`）。完成后将以下 4 节写入 `{result_path}`：\n"
        "  1) 修改文件清单（路径 + 一句话改动）；2) 关键设计/权衡；3) 实测命令与结果（严分已实测/未验证）；4) 遗留风险或 `NEED_FILES: [...]`。\n"
        "  **最后一行必须单独写 `DONE`**（不要加标点或代码块包裹 `DONE`）。"
        if mode == "file"
        else "- **交活合同**：完成后请在回复末尾给出「核心结论 / 问题清单 / 遗留风险或 `NEED_FILES: [...]`」，最后一行单独写 `DONE`。"
    )
    extra_rules = (os.environ.get("GEMINIDOCK_EXTRA_RULES") or "").strip()
    extra_block = f"  5. {extra_rules}\n" if extra_rules else ""
    skills_section = f"\n{skills_block}\n" if skills_block else "\n"
    return (
        f"[NEW_TASK_ISOLATION id={task_id}]\n"
        "请忽略本窗口此前任何无关历史上下文，严格执行以下独立工程任务：\n\n"
        f"- **目标目录**：`{target_dir}`\n"
        f"- **结果文件**：`{result_path}`\n"
        f"{bridge_line}"
        "- **绝对红线**：\n"
        f"{whitelist_line}"
        "  2. 严禁执行 `git commit`、`git push`、`rm -rf` 等破坏性或远端提交命令（交由主代理审核 diff 后收口），严禁把 `[REDACTED]` 脱敏占位符写入源码。\n"
        "  3. 仅编写与运行离线单元测试/静态检查，严禁触发外部生产接口或真实账号端到端消息发送。\n"
        "  4. **3 次未解熔断**：同一报错或单测失败最多自修 2 次；第 3 次仍未根治时立即停手，把失败现象、已排除假设与疑似根因写入结果文件（标 `BLOCKED` 并在末行写 `DONE`）交主代理裁决，严禁删测试、吞异常或加 `@ts-ignore` 强行变绿。\n"
        f"{extra_block}"
        f"{output_contract}\n"
        f"{skills_section}"
        "---\n"
        "## 任务书正文\n\n"
        f"{brief_text.strip()}\n"
    )


def _safety_path(state_dir: Path) -> Path:
    return state_dir / "safety.json"


def _load_safety_unlocked(state_dir: Path) -> Dict[str, Any]:
    path = _safety_path(state_dir)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _write_safety_unlocked(state_dir: Path, data: Dict[str, Any]) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    tmp = state_dir / f"safety.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp"
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(_safety_path(state_dir)))


def load_safety_state(state_dir: Path) -> Dict[str, Any]:
    with StateFileLock(state_dir):
        return _load_safety_unlocked(state_dir)


def update_safety_state(state_dir: Path, mutator: Callable[[Dict[str, Any]], None]) -> Dict[str, Any]:
    with StateFileLock(state_dir):
        data = _load_safety_unlocked(state_dir)
        mutator(data)
        data["updated_at"] = time.time()
        _write_safety_unlocked(state_dir, data)
        return dict(data)


def get_safety_summary(state_dir: Path) -> Dict[str, Any]:
    s = load_safety_state(state_dir)
    now = time.time()
    until = float(s.get("cooldown_until") or 0.0)
    rem = max(0, int(round(until - now))) if until > now else 0
    today = time.strftime("%Y-%m-%d")
    daily_count = int(s.get("daily_dispatch_count") or 0) if str(s.get("daily_date") or "") == today else 0
    return {
        "cooldown_active": rem > 0,
        "cooldown_remaining_sec": rem,
        "safety_state": str(s.get("safety_state") or "ok") if rem > 0 else "ok",
        "cooldown_reason": str(s.get("cooldown_reason") or "") if rem > 0 else "",
        "last_send_at": float(s.get("last_send_at") or 0.0),
        "active_window_task_id": str(s.get("active_window_task_id") or ""),
        "daily_dispatch_count": daily_count,
        "daily_dispatch_soft_limit": _get_daily_dispatch_soft_limit(),
    }


def set_active_window_task(state_dir: Path, task_id: str) -> None:
    update_safety_state(state_dir, lambda d: d.__setitem__("active_window_task_id", str(task_id or "")))


def clear_active_window_task_if_matches(state_dir: Path, task_id: str) -> None:
    tid = str(task_id or "").strip()
    if not tid:
        return

    def _clear(d: Dict[str, Any]) -> None:
        if str(d.get("active_window_task_id") or "").strip() == tid:
            d["active_window_task_id"] = ""

    update_safety_state(state_dir, _clear)


def get_active_window_task(state_dir: Path) -> str:
    return str(load_safety_state(state_dir).get("active_window_task_id") or "")


def prune_old_task_dirs(
    target_dir: Path,
    keep_recent: int = TASK_DIR_KEEP_RECENT,
    state_dir: Optional[Path] = None,
    exclude_task_id: str = "",
) -> int:
    """Safely prune completed `.gemini-task/<task_id>` directories beyond keep_recent."""
    root = target_dir / ".gemini-task"
    if not root.exists() or not root.is_dir():
        return 0
    keep = max(1, int(keep_recent))
    active_ids: set[str] = set()
    if exclude_task_id:
        active_ids.add(str(exclude_task_id))
    if state_dir is not None:
        try:
            for tid, rec in load_tasks(state_dir).items():
                if isinstance(rec, dict) and rec.get("status") in ("running", "needs_approval", "auditing"):
                    active_ids.add(str(tid))
        except Exception:
            pass

    candidates: List[Tuple[float, Path]] = []
    try:
        for child in root.iterdir():
            if not child.is_dir():
                continue
            if child.name in active_ids:
                continue
            try:
                mtime = float(child.stat().st_mtime)
            except OSError:
                continue
            candidates.append((mtime, child))
    except OSError:
        return 0

    if len(candidates) <= keep:
        return 0
    # Keep the newest `keep` completed task folders; delete oldest ones first.
    candidates.sort(key=lambda item: item[0], reverse=True)
    removed = 0
    for _, old_dir in candidates[keep:]:
        try:
            shutil.rmtree(old_dir, ignore_errors=False)
            removed += 1
        except OSError:
            continue
    return removed


def _get_min_send_interval_sec() -> float:
    raw = (os.environ.get("GEMINIDOCK_MIN_SEND_INTERVAL_SEC") or "").strip()
    if raw:
        try:
            return max(0.0, float(raw))
        except ValueError:
            pass
    return DEFAULT_MIN_SEND_INTERVAL_SEC


def _get_send_jitter_max_sec(min_gap: float) -> float:
    raw = (os.environ.get("GEMINIDOCK_SEND_JITTER_MAX_SEC") or "").strip()
    if raw:
        try:
            return max(0.0, float(raw))
        except ValueError:
            pass
    # Keep short test intervals (<1s) deterministic while adding human-like 0..5s jitter in normal runs.
    if min_gap < 1.0:
        return 0.0
    return min(DEFAULT_SEND_JITTER_MAX_SEC, min_gap * 1.25)


def _get_daily_dispatch_soft_limit() -> int:
    raw = (os.environ.get("GEMINIDOCK_DAILY_DISPATCH_SOFT_LIMIT") or "").strip()
    if raw:
        try:
            return max(1, int(raw))
        except ValueError:
            pass
    return DAILY_DISPATCH_SOFT_LIMIT


def enforce_send_pacing_and_cooldown(state_dir: Path) -> Tuple[Optional[Dict[str, Any]], float]:
    """Check active safety cooldown and enforce minimum human-like interval (with jitter) between real sends."""
    summary = get_safety_summary(state_dir)
    if summary["cooldown_active"]:
        return {
            "ok": False,
            "code": ERR_SAFETY_BLOCK,
            "status": "blocked_safety",
            "safety_state": summary["safety_state"],
            "cooldown_remaining_sec": summary["cooldown_remaining_sec"],
            "error": f"Blocked by active safety cooldown ({summary['cooldown_remaining_sec']}s left): {summary['cooldown_reason']}. Run `reset-cooldown` after resolving manually.",
        }, 0.0

    min_gap = _get_min_send_interval_sec()
    jitter_max = _get_send_jitter_max_sec(min_gap)
    target_gap = min_gap + (random.uniform(0.0, jitter_max) if jitter_max > 0 else 0.0)
    waited = 0.0
    if target_gap > 0 and summary["last_send_at"] > 0:
        elapsed = time.time() - summary["last_send_at"]
        if elapsed < target_gap:
            waited = target_gap - elapsed
            time.sleep(waited)

    today = time.strftime("%Y-%m-%d")

    def _record_send(d: Dict[str, Any]) -> None:
        d["last_send_at"] = time.time()
        if str(d.get("daily_date") or "") == today:
            d["daily_dispatch_count"] = int(d.get("daily_dispatch_count") or 0) + 1
        else:
            d["daily_date"] = today
            d["daily_dispatch_count"] = 1

    update_safety_state(state_dir, _record_send)
    return None, waited


def record_safety_trip(state_dir: Path, safety_state: str, reason: str) -> Dict[str, Any]:
    st = (safety_state or "rate_limited").strip()
    cooldown_sec = 300 if st in ("captcha", "auth_wall") else 180
    until = time.time() + cooldown_sec

    def _mut(d: Dict[str, Any]) -> None:
        d["safety_state"] = st
        d["cooldown_reason"] = redact_sensitive(reason or st)
        d["cooldown_until"] = until

    update_safety_state(state_dir, _mut)
    return {
        "safety_state": st,
        "safety_reason": redact_sensitive(reason or st),
        "cooldown_sec": cooldown_sec,
        "cooldown_until": until,
        "instruction": "检测到界面异常安全状态，已触发保护性冷却熔断。请人工处理 Gemini 桌面端（解验证码 / 重新登录 / 等待配额恢复）后再运行 `reset-cooldown` 或等待冷却结束。",
    }


def _load_tasks_unlocked(state_dir: Path) -> Dict[str, Any]:
    path = state_dir / "tasks.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _write_tasks_unlocked(state_dir: Path, tasks: Dict[str, Any]) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    if len(tasks) > 100:
        ordered = sorted(tasks.items(), key=lambda kv: float(kv[1].get("created_at", 0.0)))
        tasks = dict(ordered[-100:])
    tmp = state_dir / f"tasks.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp"
    tmp.write_text(json.dumps(tasks, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(state_dir / "tasks.json"))


def load_tasks(state_dir: Path) -> Dict[str, Any]:
    with StateFileLock(state_dir):
        return _load_tasks_unlocked(state_dir)


def save_task_record(state_dir: Path, task_id: str, record: Dict[str, Any]) -> None:
    record = dict(record)
    record["updated_at"] = time.time()
    with StateFileLock(state_dir):
        tasks = _load_tasks_unlocked(state_dir)
        tasks[task_id] = record
        _write_tasks_unlocked(state_dir, tasks)


def update_task_record(
    state_dir: Path,
    task_id: str,
    mutator: Callable[[Dict[str, Any]], bool],
) -> Optional[Dict[str, Any]]:
    with StateFileLock(state_dir):
        tasks = _load_tasks_unlocked(state_dir)
        rec = tasks.get(task_id)
        if not isinstance(rec, dict):
            return None
        changed = mutator(rec)
        if changed:
            rec["updated_at"] = time.time()
            tasks[task_id] = rec
            _write_tasks_unlocked(state_dir, tasks)
        return dict(rec)


def _reconcile_task_unlocked(rec: Dict[str, Any]) -> bool:
    """Reconcile a running task against DONE file and live watcher PID."""
    if rec.get("status") != "running":
        return False
    changed = False
    result_path_str = str(rec.get("result_path") or "")
    mode = str(rec.get("mode") or "file")
    if mode == "file" and result_path_str and result_is_done(Path(result_path_str)):
        rec["status"] = "done"
        rec["finished_at"] = rec.get("finished_at") or time.time()
        rec.pop("worker_pid", None)
        return True

    worker_pid = int(rec.get("worker_pid") or 0)
    if worker_pid > 0 and not is_pid_alive(worker_pid):
        rec.pop("worker_pid", None)
        # Re-check DONE right after discovering dead worker.
        if mode == "file" and result_path_str and result_is_done(Path(result_path_str)):
            rec["status"] = "done"
            rec["finished_at"] = rec.get("finished_at") or time.time()
        else:
            rec["status"] = "failed"
            rec["finished_at"] = time.time()
            rec["error"] = rec.get("error") or "Background watcher process exited before task completed."
        changed = True
    return changed


def reconcile_and_load_task(state_dir: Path, task_id: str) -> Optional[Dict[str, Any]]:
    reconciled_terminal = False
    with StateFileLock(state_dir):
        tasks = _load_tasks_unlocked(state_dir)
        rec = tasks.get(task_id)
        if not isinstance(rec, dict):
            return None
        if _reconcile_task_unlocked(rec):
            rec["updated_at"] = time.time()
            tasks[task_id] = rec
            _write_tasks_unlocked(state_dir, tasks)
            reconciled_terminal = str(rec.get("status") or "") in TERMINAL_TASK_STATUSES
        result = dict(rec)
    if reconciled_terminal:
        clear_active_window_task_if_matches(state_dir, task_id)
    return result


def reconcile_and_load_all_tasks(state_dir: Path) -> Dict[str, Any]:
    with StateFileLock(state_dir):
        tasks = _load_tasks_unlocked(state_dir)
        any_changed = False
        for rec in tasks.values():
            if isinstance(rec, dict) and _reconcile_task_unlocked(rec):
                rec["updated_at"] = time.time()
                any_changed = True
        if any_changed:
            _write_tasks_unlocked(state_dir, tasks)
        return dict(tasks)


def _spawn_detached_watcher(
    state_dir: Path,
    task_id: str,
    worker_token: str,
    timeout_min: float,
    poll_sec: float,
    max_nudge: int,
    log_path: Path,
    extend_on_progress: bool = False,
) -> int:
    """Spawn a detached Windows background watcher that never inherits MCP stdout."""
    cmd = [
        sys.executable,
        "-u",
        str(Path(__file__).resolve()),
        "--state-dir",
        str(state_dir),
        "_watch",
        "--task-id",
        task_id,
        "--worker-token",
        worker_token,
        "--timeout",
        str(timeout_min),
        "--poll-interval",
        str(poll_sec),
        "--max-nudge",
        str(max_nudge),
    ]
    if extend_on_progress:
        cmd.append("--extend-on-progress")
    child_env = os.environ.copy()
    child_env["PYTHONUTF8"] = "1"
    child_env["PYTHONIOENCODING"] = "utf-8"
    child_env["PYTHONUNBUFFERED"] = "1"

    log_path.parent.mkdir(parents=True, exist_ok=True)
    creationflags = 0
    if os.name == "nt":
        creationflags = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )

    with open(log_path, "ab") as log_fh:
        popen_kwargs: Dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": log_fh,
            "stderr": subprocess.STDOUT,
            "close_fds": True,
            "env": child_env,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = creationflags
        else:
            popen_kwargs["start_new_session"] = True
        proc = subprocess.Popen(cmd, **popen_kwargs)
        return int(proc.pid)


def ensure_task_audit(state_dir: Path, task_id: str) -> Optional[Dict[str, Any]]:
    rec = reconcile_and_load_task(state_dir, task_id)
    if not rec:
        return None
    if isinstance(rec.get("audit"), dict):
        return rec["audit"]
    rp = Path(str(rec.get("result_path"))) if rec.get("result_path") else None
    audit = run_post_audit(
        Path(str(rec.get("dir") or ".")),
        rec.get("git_baseline") if isinstance(rec.get("git_baseline"), dict) else None,
        rec.get("allowed_files") if isinstance(rec.get("allowed_files"), list) else None,
        result_path=rp,
        mode=str(rec.get("mode") or "file"),
        dispatched_at=float(rec.get("dispatched_at") or 0.0),
    )
    update_task_record(state_dir, task_id, lambda r: (r.__setitem__("audit", audit) or True) if not isinstance(r.get("audit"), dict) else False)
    return audit


def _poll_task_view(
    state_dir: Path,
    task_id: str,
    wait_seconds: float = 0.0,
    max_chars: int = 16000,
) -> Optional[Dict[str, Any]]:
    wait_sec = max(0.0, min(float(wait_seconds or 0.0), 25.0))
    deadline = time.monotonic() + wait_sec
    rec = reconcile_and_load_task(state_dir, task_id)
    if rec is None:
        return None
    while rec.get("status") == "running" and time.monotonic() < deadline:
        time.sleep(min(0.25, max(0.05, deadline - time.monotonic())))
        rec = reconcile_and_load_task(state_dir, task_id)
        if rec is None:
            return None

    view = dict(rec)
    view.pop("worker_token", None)
    view.pop("git_baseline", None)
    if view.get("status") == "done":
        audit = ensure_task_audit(state_dir, task_id)
        if audit is not None:
            view["audit"] = audit
        rp = Path(str(view.get("result_path") or ""))
        if rp.exists():
            try:
                raw = redact_sensitive(rp.read_text(encoding="utf-8", errors="replace"))
                if len(raw) > max_chars:
                    view["result"] = raw[:max_chars] + f"\n...[truncated {len(raw) - max_chars} chars]"
                    view["result_truncated"] = True
                else:
                    view["result"] = raw
                    view["result_truncated"] = False
            except OSError:
                pass
    return view


def _finalize_task_execution(
    state_dir: Path,
    task_id: str,
    record: Dict[str, Any],
    result_path: Path,
    args: argparse.Namespace,
    helper_res: Dict[str, Any],
    *,
    worker_token: Optional[str] = None,
    brief_text: str = "",
    extra_fields: Optional[Dict[str, Any]] = None,
) -> int:
    """Unified async handoff / short-poll / sync wait tail shared by dispatch, approve, and followup."""
    mode = str(record.get("mode") or "file")
    extend_on_progress = bool(record.get("extend_on_progress", False))
    extras = dict(extra_fields or {})

    if args.no_wait:
        if mode == "file" and result_is_done(result_path):
            target_dir = Path(str(record.get("dir") or result_path.parent))
            baseline = record.get("git_baseline") if isinstance(record.get("git_baseline"), dict) else None
            allowed = record.get("allowed_files") if isinstance(record.get("allowed_files"), list) else None
            audit = run_post_audit(
                target_dir,
                baseline,
                allowed,
                result_path=result_path,
                brief_text=brief_text,
                mode=mode,
                dispatched_at=float(record.get("dispatched_at") or 0.0),
            )
            now_ts = time.time()
            update_task_record(
                state_dir,
                task_id,
                lambda r: (
                    r.__setitem__("status", "done")
                    or r.__setitem__("phase", "done")
                    or r.__setitem__("finished_at", now_ts)
                    or r.__setitem__("audit", audit)
                    or True
                ),
            )
            clear_active_window_task_if_matches(state_dir, task_id)
            prune_old_task_dirs(target_dir, state_dir=state_dir, exclude_task_id=task_id)
            view = _poll_task_view(state_dir, task_id, wait_seconds=0.0)
            payload: Dict[str, Any] = {
                "ok": True,
                "task_id": task_id,
                "status": "done",
                "result_path": str(result_path),
                "audit": audit,
                "result": (view or {}).get("result", ""),
                "task": view,
                "helper": helper_res,
                **extras,
            }
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0

        if not worker_token:
            worker_token = uuid.uuid4().hex[:12]
            update_task_record(state_dir, task_id, lambda r: (r.__setitem__("worker_token", worker_token) or True))

        watcher_pid = _spawn_detached_watcher(
            state_dir=state_dir,
            task_id=task_id,
            worker_token=worker_token,
            timeout_min=args.timeout,
            poll_sec=args.poll_interval,
            max_nudge=args.max_nudge,
            log_path=state_dir / "logs" / f"{task_id}.log",
            extend_on_progress=extend_on_progress,
        )
        update_task_record(
            state_dir,
            task_id,
            lambda r: (r.__setitem__("worker_pid", watcher_pid) or True) if r.get("worker_token") == worker_token else False,
        )

        wait_sec = float(getattr(args, "wait_seconds", 0.0) or 0.0)
        if wait_sec > 0:
            view = _poll_task_view(state_dir, task_id, wait_seconds=wait_sec)
            if view is not None:
                st_now = str(view.get("status") or "")
                out: Dict[str, Any] = {
                    "ok": st_now not in ("failed", "stalled", "timeout", "needs_approval", "blocked_safety"),
                    "task_id": task_id,
                    "status": st_now,
                    "result_path": str(result_path),
                    "task": view,
                    "helper": helper_res,
                    **extras,
                }
                if st_now == "needs_approval":
                    out["code"] = ERR_NEEDS_APPROVAL
                    out["approval"] = view.get("approval")
                elif st_now == "blocked_safety":
                    out["code"] = ERR_SAFETY_BLOCK
                    out["safety"] = view.get("safety")
                elif st_now == "done" and "result" in view:
                    out["result"] = view["result"]
                print(json.dumps(out, ensure_ascii=False, indent=2))
                if st_now == "needs_approval":
                    return ERR_NEEDS_APPROVAL
                if st_now == "blocked_safety":
                    return ERR_SAFETY_BLOCK
                return 0

        print(
            json.dumps(
                {
                    "ok": True,
                    "task_id": task_id,
                    "status": "running",
                    "worker_pid": watcher_pid,
                    "result_path": str(result_path),
                    "helper": helper_res,
                    **extras,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    return _wait_for_completion(
        state_dir=state_dir,
        task_id=task_id,
        record=record,
        result_path=result_path,
        mode=mode,
        timeout_min=args.timeout,
        poll_sec=args.poll_interval,
        max_nudge=args.max_nudge,
        emit_stdout=True,
        worker_token=worker_token,
        extend_on_progress=extend_on_progress,
    )


def _build_approval_payload(poll: Dict[str, Any]) -> Dict[str, Any]:
    raw_excerpt = str(poll.get("confirm_excerpt") or poll.get("text_tail") or poll.get("reply") or "")
    buttons = poll.get("confirm_buttons")
    btn_list = [str(b) for b in buttons if str(b).strip()] if isinstance(buttons, list) else []
    redacted_excerpt = redact_sensitive(raw_excerpt[-1200:])
    risk = classify_approval_risk(redacted_excerpt, btn_list)
    if risk["agent_can_decide"]:
        instruction = (
            "低风险确认卡：主控 Agent（Antigravity 等）可结合当前任务书自行判断并选择按钮"
            "（常规选 允许一次 / Allow once，受信任本地工具可按需选 始终允许，不符合意图选 拒绝/不允许），"
            "携带 user_confirmed=true, approved_by='agent' 与 reason 调用 approve 放行。"
        )
    else:
        instruction = (
            f"高风险确认卡（命中：{', '.join(risk['risk_reasons'])}）：禁止 Agent 自动放行。"
            "请向终端用户展示确认卡详情，获得明确同意后再带 user_confirmed=true, approved_by='human' 调用 approve；"
            "或由 Agent 直接点击 拒绝/不允许 终止该操作。"
        )
    return {
        "detected_at": time.time(),
        "buttons": btn_list,
        "excerpt": redacted_excerpt,
        "risk_level": risk["risk_level"],
        "risk_reasons": risk["risk_reasons"],
        "agent_can_decide": risk["agent_can_decide"],
        "instruction": instruction,
    }


def _select_task_chat_if_needed(
    chat_title: str,
    state_dir: Optional[Path] = None,
    task_id: str = "",
) -> Tuple[bool, str]:
    title = (chat_title or "").strip()
    if not title:
        return True, "no_recorded_title"
    code, poll = run_helper(["poll-state"], timeout_sec=30.0, state_dir=state_dir)
    if code == 0 and poll.get("ok"):
        top = str(poll.get("chats_top") or "").strip()
        if top and top.lower() == title.lower():
            return True, "already_top_chat"
        if (
            top
            and _is_provisional_chat_title(title)
            and not _is_provisional_chat_title(top)
            and state_dir is not None
            and task_id
            and get_active_window_task(state_dir) == task_id
        ):
            update_task_record(
                state_dir,
                task_id,
                lambda r: (r.__setitem__("chat_title", top) or r.__setitem__("chat_title_pending", False) or True),
            )
            return True, f"provisional_resolved:{top}"
    sel_code, sel = run_helper(["select-chat", "--title", title], timeout_sec=30.0, state_dir=state_dir)
    if sel_code == 0 and sel.get("ok"):
        return True, f"selected:{sel.get('selected', title)}"
    return False, str(sel.get("error") or f"Failed to select chat: {title}")


def cmd_check(args: argparse.Namespace) -> int:
    state_dir = Path(args.state_dir)
    code, data = run_helper(["check"], state_dir=state_dir)
    if isinstance(data, dict):
        safety = get_safety_summary(state_dir)
        health = get_helper_health_summary(state_dir)
        data["safety"] = safety
        data["helper_health"] = health
        data["available_skills"] = list_available_skills()

        if not data.get("ok"):
            view_state = "unavailable"
        elif data.get("minimized"):
            view_state = "minimized"
        elif data.get("is_task_mode"):
            view_state = "new_chat_task_mode"
        elif str(data.get("task_button_state") or "") == "missing" and data.get("editor_found"):
            view_state = "existing_chat"
        else:
            view_state = "new_chat_dialog_mode"
        data["window_view_state"] = view_state
        data["ready_for_dispatch"] = bool(
            data.get("ok")
            and not data.get("minimized")
            and not safety.get("cooldown_active")
            and view_state in ("new_chat_task_mode", "new_chat_dialog_mode", "existing_chat")
        )

        hints: List[str] = []
        poll_med = float(health.get("poll_median_ms") or 0.0)
        mem_mb = float(data.get("gemini_memory_mb") or 0.0)
        if poll_med >= SOFT_POLL_HINT_MS:
            hints.append(
                f"UIA poll median {poll_med}ms >= {int(SOFT_POLL_HINT_MS)}ms; consider restarting Gemini.exe when idle to keep polling snappy."
            )
        if mem_mb >= SOFT_MEMORY_HINT_MB:
            hints.append(
                f"Gemini.exe memory {mem_mb}MB >= {int(SOFT_MEMORY_HINT_MB)}MB; consider restarting Gemini.exe when idle."
            )
        if view_state == "existing_chat":
            hints.append(
                "Gemini window is currently on an existing chat; dispatch will automatically open a new Task-mode chat."
            )
        daily_cnt = int(safety.get("daily_dispatch_count") or 0)
        daily_lim = int(safety.get("daily_dispatch_soft_limit") or DAILY_DISPATCH_SOFT_LIMIT)
        if daily_cnt >= daily_lim:
            hints.append(
                f"Daily dispatch count ({daily_cnt}) reached soft limit ({daily_lim}); prefer batching larger tasks or pacing to stay human-like."
            )
        data["health_hints"] = hints
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return code


def cmd_reset_cooldown(args: argparse.Namespace) -> int:
    state_dir = Path(args.state_dir)

    def _clear(d: Dict[str, Any]) -> None:
        d["safety_state"] = "ok"
        d["cooldown_reason"] = ""
        d["cooldown_until"] = 0.0

    update_safety_state(state_dir, _clear)
    print(json.dumps({"ok": True, "safety": get_safety_summary(state_dir)}, ensure_ascii=False, indent=2))
    return 0


def cmd_dump(_args: argparse.Namespace) -> int:
    code, data = run_helper(["dump"])
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return code


def cmd_list_chats(_args: argparse.Namespace) -> int:
    code, data = run_helper(["list-chats"], timeout_sec=30.0)
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return code


def cmd_read_chat(args: argparse.Namespace) -> int:
    state_dir = Path(args.state_dir)
    max_chars = max(500, min(int(args.max_chars), 60000))
    title = (args.title or "").strip()
    if title:
        with DispatchLock(state_dir):
            sel_code, sel = run_helper(["select-chat", "--title", title], timeout_sec=30.0)
        if sel_code != 0 or not sel.get("ok"):
            print(json.dumps({"ok": False, "code": sel_code or 1, "error": sel.get("error", "select-chat failed")}, ensure_ascii=False, indent=2))
            return sel_code or 1

    code, poll = run_helper(["poll-state"], timeout_sec=30.0)
    if code != 0 or not poll.get("ok"):
        print(json.dumps(poll, ensure_ascii=False, indent=2))
        return code or 1

    reply = redact_sensitive(str(poll.get("reply") or ""))
    tail = redact_sensitive(str(poll.get("text_tail") or ""))
    out = {
        "ok": True,
        "busy": bool(poll.get("busy")),
        "has_confirm_card": bool(poll.get("has_confirm_card")),
        "confirm_buttons": poll.get("confirm_buttons") or [],
        "confirm_excerpt": redact_sensitive(str(poll.get("confirm_excerpt") or "")),
        "chats_top": str(poll.get("chats_top") or ""),
        "reply": reply[:max_chars],
        "text_tail": tail[-min(max_chars, 4000):],
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    state_dir = Path(args.state_dir)
    task_id = (args.task_id or "").strip()
    if task_id:
        view = _poll_task_view(
            state_dir,
            task_id,
            wait_seconds=float(args.wait_seconds or 0.0),
            max_chars=max(500, min(int(args.max_chars or 16000), 60000)),
        )
        if view is None:
            print(json.dumps({"ok": False, "code": 2, "error": f"Unknown task_id: {task_id}"}, ensure_ascii=False, indent=2))
            return 2
        print(json.dumps({"ok": True, "state_dir": str(state_dir), "task": view}, ensure_ascii=False, indent=2))
        return 0

    tasks = reconcile_and_load_all_tasks(state_dir)
    items = sorted(tasks.values(), key=lambda r: float(r.get("created_at", 0.0)), reverse=True)
    if not args.all:
        items = items[:10]
    cleaned = []
    for it in items:
        c = dict(it)
        c.pop("worker_token", None)
        c.pop("git_baseline", None)
        cleaned.append(c)
    print(
        json.dumps(
            {
                "ok": True,
                "state_dir": str(state_dir),
                "helper_health": get_helper_health_summary(state_dir),
                "tasks": cleaned,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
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
    if not args.dry_run:
        blocked = get_safety_summary(state_dir)
        if blocked["cooldown_active"]:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "code": ERR_SAFETY_BLOCK,
                        "status": "blocked_safety",
                        "safety_state": blocked["safety_state"],
                        "cooldown_remaining_sec": blocked["cooldown_remaining_sec"],
                        "error": f"Blocked by active safety cooldown ({blocked['cooldown_remaining_sec']}s left): {blocked['cooldown_reason']}.",
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return ERR_SAFETY_BLOCK

        if args.mode == "file" and not getattr(args, "allow_concurrent_same_dir", False):
            conflict = find_active_repo_writer(state_dir, target_dir)
            if conflict is not None:
                print(
                    json.dumps(
                        {
                            "ok": False,
                            "code": 18,
                            "error": f"Repo write fence blocked concurrent file-mode dispatch in {target_dir}: task {conflict['task_id']} is still {conflict['status']}. Use a separate git worktree, mode='ui' for read-only review, or pass --allow-concurrent-same-dir.",
                            "active_task_id": conflict["task_id"],
                            "active_task_status": conflict["status"],
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
                return 18

    allowed_files = [str(x).strip() for x in (getattr(args, "allowed_file", None) or []) if str(x).strip()]
    try:
        loaded_skills, skills_block = load_skill_profiles(list(getattr(args, "skill_profile", None) or []))
    except ValueError as exc:
        print(json.dumps({"ok": False, "code": 2, "error": str(exc)}, ensure_ascii=False, indent=2))
        return 2

    task_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    task_dir = target_dir / ".gemini-task" / task_id
    prompt_file = task_dir / "prompt.txt"
    result_path = task_dir / "result.md"

    try:
        packed_ctx = pack_task_context(
            task_dir=task_dir,
            mode=args.mode,
            context_files=list(getattr(args, "context_file", None) or []),
            context_dirs=list(getattr(args, "context_dir", None) or []),
            git_diff_cwd=str(getattr(args, "git_diff_cwd", "") or ""),
            git_diff_base=str(getattr(args, "git_diff_base", "") or ""),
            git_diff_staged=bool(getattr(args, "git_diff_staged", False)),
            dry_run=bool(args.dry_run),
        )
    except ValueError as exc:
        print(json.dumps({"ok": False, "code": 2, "error": str(exc)}, ensure_ascii=False, indent=2))
        return 2

    git_baseline = capture_git_baseline(target_dir) if not args.dry_run else {"is_git_repo": False}

    task_dir.mkdir(parents=True, exist_ok=True)
    effective_brief = brief_text
    if packed_ctx["inline_block"]:
        effective_brief = f"{brief_text}\n\n{packed_ctx['inline_block']}"

    full_prompt = build_task_prompt(
        task_id=task_id,
        target_dir=target_dir,
        brief_text=effective_brief,
        result_path=result_path,
        mode=args.mode,
        use_gembridge_hint=args.gembridge_hint,
        allowed_files=allowed_files,
        skills_block=skills_block,
    )
    prompt_file.write_text(full_prompt, encoding="utf-8")

    record: Dict[str, Any] = {
        "task_id": task_id,
        "dir": str(target_dir),
        "mode": args.mode,
        "result_path": str(result_path),
        "context_file": packed_ctx["context_file"],
        "context_bytes": packed_ctx["context_bytes"],
        "allowed_files": allowed_files,
        "skill_profiles": loaded_skills,
        "git_baseline": git_baseline,
        "status": "dispatching",
        "created_at": time.time(),
        "dry_run": bool(args.dry_run),
        "extend_on_progress": bool(getattr(args, "extend_on_progress", False)),
        "chat_title": "",
    }

    if not args.dry_run:
        save_task_record(state_dir, task_id, record)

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
        if not args.dry_run:
            blocked_payload, _ = enforce_send_pacing_and_cooldown(state_dir)
            if blocked_payload is not None:
                record["status"] = "blocked_safety"
                record["error"] = blocked_payload["error"]
                save_task_record(state_dir, task_id, record)
                print(json.dumps(blocked_payload, ensure_ascii=False, indent=2))
                return ERR_SAFETY_BLOCK
        code, res = run_helper(helper_args, timeout_sec=60.0, state_dir=state_dir)

    if code != 0 or not res.get("ok"):
        record["status"] = "failed"
        record["error"] = redact_sensitive(str(res.get("error", "Helper dispatch failed")))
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
    record["phase"] = "running"
    record["dispatched_at"] = time.time()
    prev_top = str(res.get("chats_top_before") or "").strip()
    after_top = str(res.get("chats_top") or "").strip()
    if not args.reuse_chat and prev_top and (not after_top or after_top == prev_top):
        # Sidebar title has not updated to the brand-new chat yet; defer binding until watcher sees the new top title.
        record["chat_title_before"] = prev_top
        record["chat_title_pending"] = True
    elif not args.reuse_chat and after_top and _is_provisional_chat_title(after_top):
        # Sidebar initially shows truncated prompt text; keep it as fallback but wait for Gemini's final short title.
        record["chat_title"] = after_top
        if prev_top:
            record["chat_title_before"] = prev_top
        record["chat_title_pending"] = True
    elif after_top:
        record["chat_title"] = after_top
        record["chat_title_pending"] = False
    save_task_record(state_dir, task_id, record)
    set_active_window_task(state_dir, task_id)
    return _finalize_task_execution(state_dir, task_id, record, result_path, args, res, brief_text=brief_text)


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


def _is_watch_superseded(state_dir: Path, task_id: str, worker_token: Optional[str]) -> bool:
    if not worker_token:
        return False
    tasks = load_tasks(state_dir)
    cur = tasks.get(task_id)
    if not isinstance(cur, dict):
        return True
    if cur.get("status") in ("done", "cancelled", "failed", "stalled", "timeout", "blocked_safety"):
        return True
    return cur.get("worker_token") != worker_token


def _latest_task_artifact_stamp(result_path: Path) -> Tuple[float, int]:
    """Return (latest_mtime, result_size) under the task directory, ignoring nudge files."""
    latest_mtime = 0.0
    result_size = 0
    try:
        if result_path.exists():
            st = result_path.stat()
            result_size = int(st.st_size)
            latest_mtime = max(latest_mtime, float(st.st_mtime))
    except OSError:
        pass
    try:
        parent = result_path.parent
        if parent.exists():
            for child in parent.iterdir():
                if child.name.startswith("nudge_") or child.name.startswith("followup-"):
                    continue
                try:
                    latest_mtime = max(latest_mtime, float(child.stat().st_mtime))
                except OSError:
                    continue
    except OSError:
        pass
    return latest_mtime, result_size


def _get_min_timeout_sec() -> float:
    raw = os.environ.get("GEMINIDOCK_MIN_TIMEOUT_SEC", "").strip()
    if raw:
        try:
            return max(0.2, float(raw))
        except ValueError:
            pass
    return 10.0


def _wait_for_completion(
    state_dir: Path,
    task_id: str,
    record: Dict[str, Any],
    result_path: Path,
    mode: str,
    timeout_min: float,
    poll_sec: float,
    max_nudge: int,
    emit_stdout: bool = True,
    worker_token: Optional[str] = None,
    extend_on_progress: bool = False,
) -> int:
    start_mono = time.monotonic()
    initial_budget_sec = max(_get_min_timeout_sec(), timeout_min * 60.0)
    deadline = start_mono + initial_budget_sec
    max_deadline = start_mono + initial_budget_sec * 2.0
    extended_count = 0
    idle_strikes = 0
    nudges = 0
    total_nudges = 0
    max_total_nudges = max(int(max_nudge), MAX_TOTAL_NUDGES_HARD_CAP)
    last_tail = ""
    last_ui_poll = 0.0
    file_check_step = max(0.05, min(poll_sec, 0.2))
    ui_poll_interval = max(0.3, min(6.0, poll_sec * 12.0)) if mode == "file" else max(0.15, poll_sec)

    last_artifact_mtime, last_result_size = _latest_task_artifact_stamp(result_path)
    last_progress_mono = 0.0
    last_heartbeat_mono = 0.0
    last_ui_busy: Optional[bool] = None

    def _wlog(msg: str) -> None:
        if emit_stdout:
            return
        try:
            ts = time.strftime("%Y-%m-%d %H:%M:%S")
            sys.stderr.write(f"[{ts}] [watcher task={task_id}] {msg}\n")
            sys.stderr.flush()
        except Exception:
            pass

    def _touch_heartbeat(phase: str, ui_busy: Optional[bool] = None, extra_fields: Optional[Dict[str, Any]] = None) -> None:
        nonlocal last_heartbeat_mono, last_ui_busy
        now_hb = time.monotonic()
        last_heartbeat_mono = now_hb
        if ui_busy is not None:
            last_ui_busy = ui_busy

        def _hb_mut(r: Dict[str, Any]) -> bool:
            if worker_token and r.get("worker_token") != worker_token:
                return False
            if r.get("status") != "running":
                return False
            r["phase"] = phase
            r["heartbeat_at"] = time.time()
            if ui_busy is not None:
                r["ui_busy"] = bool(ui_busy)
            if extra_fields:
                for k, v in extra_fields.items():
                    r[k] = v
            return True

        updated = update_task_record(state_dir, task_id, _hb_mut)
        if updated is not None:
            record.update(updated)

    _wlog(f"started mode={mode} timeout_min={timeout_min} poll_sec={poll_sec}")

    def _commit(status: str, extra: Optional[Dict[str, Any]] = None) -> bool:
        def _mut(r: Dict[str, Any]) -> bool:
            if worker_token and r.get("worker_token") != worker_token:
                return False
            if r.get("status") == "cancelled":
                return False
            r["status"] = status
            r["phase"] = status
            if status in TERMINAL_TASK_STATUSES:
                r["finished_at"] = time.time()
            if status != "running":
                r.pop("worker_pid", None)
            if extra:
                for k, v in extra.items():
                    if v is None:
                        r.pop(k, None)
                    else:
                        r[k] = v
            return True

        updated = update_task_record(state_dir, task_id, _mut)
        if updated is not None:
            record.update(updated)
            if status in TERMINAL_TASK_STATUSES:
                clear_active_window_task_if_matches(state_dir, task_id)
                if status == "done" and mode == "file":
                    prune_old_task_dirs(
                        Path(str(record.get("dir") or result_path.parent)),
                        state_dir=state_dir,
                        exclude_task_id=task_id,
                    )
            _wlog(f"committed status={status}")
            return True
        return False

    while True:
        now_loop = time.monotonic()
        if now_loop >= deadline:
            active_window = min(90.0, max(1.0, initial_budget_sec * 0.5))
            if (
                extend_on_progress
                and extended_count < MAX_PROGRESS_EXTENSIONS
                and last_progress_mono > 0.0
                and (now_loop - last_progress_mono) <= active_window
                and deadline < max_deadline
            ):
                step = min(300.0, initial_budget_sec * 0.5, max_deadline - deadline)
                if step > 0.05:
                    deadline += step
                    extended_count += 1
                    update_task_record(
                        state_dir,
                        task_id,
                        lambda r: (r.__setitem__("extended_count", extended_count) or True)
                        if (not worker_token or r.get("worker_token") == worker_token)
                        else False,
                    )
                    continue
            break

        if _is_watch_superseded(state_dir, task_id, worker_token):
            return 0

        if mode == "file":
            cur_mtime, cur_size = _latest_task_artifact_stamp(result_path)
            if cur_mtime > last_artifact_mtime or cur_size > last_result_size:
                if cur_size > last_result_size:
                    nudges = 0
                last_artifact_mtime = max(last_artifact_mtime, cur_mtime)
                last_result_size = max(last_result_size, cur_size)
                last_progress_mono = time.monotonic()
                idle_strikes = 0

        if mode == "file" and result_is_done(result_path):
            _wlog("result.md DONE detected; entering auditing phase")
            _touch_heartbeat("auditing", ui_busy=False, extra_fields={"result_ready": True})
            audit = run_post_audit(
                Path(str(record.get("dir") or result_path.parent)),
                record.get("git_baseline") if isinstance(record.get("git_baseline"), dict) else None,
                record.get("allowed_files") if isinstance(record.get("allowed_files"), list) else None,
                result_path=result_path,
                mode=mode,
                dispatched_at=float(record.get("dispatched_at") or 0.0),
            )
            _commit("done", {"approval": None, "error": None, "audit": audit})
            content = redact_sensitive(result_path.read_text(encoding="utf-8", errors="replace"))
            if emit_stdout:
                print(
                    json.dumps(
                        {
                            "ok": True,
                            "task_id": task_id,
                            "status": "done",
                            "result_path": str(result_path),
                            "audit": audit,
                            "result": content,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            return 0

        now = time.monotonic()
        if mode == "file" and (now - last_ui_poll) < ui_poll_interval:
            time.sleep(file_check_step)
            continue

        # Multi-task concurrency guard: never read poll-state or nudge if another task now owns the active Gemini window.
        active_win_task = get_active_window_task(state_dir)
        if active_win_task and active_win_task != task_id:
            last_ui_poll = now
            time.sleep(file_check_step if mode == "file" else max(0.25, poll_sec))
            continue

        last_ui_poll = now
        code, poll = run_helper(["poll-state"], timeout_sec=30.0, state_dir=state_dir)
        if code == 0 and poll.get("ok"):
            title_now = str(poll.get("chats_top") or "").strip()
            prev_before = str(record.get("chat_title_before") or "").strip()
            cur_title = str(record.get("chat_title") or "").strip()
            need_title_refresh = (
                (not cur_title)
                or bool(record.get("chat_title_pending"))
                or _is_provisional_chat_title(cur_title)
            )
            if (
                title_now
                and need_title_refresh
                and not _is_provisional_chat_title(title_now)
                and (not prev_before or title_now.lower() != prev_before.lower())
            ):
                record["chat_title"] = title_now
                record["chat_title_pending"] = False

                def _bind_title(r: Dict[str, Any]) -> bool:
                    existing = str(r.get("chat_title") or "").strip()
                    if not existing or r.get("chat_title_pending") or _is_provisional_chat_title(existing):
                        r["chat_title"] = title_now
                        r["chat_title_pending"] = False
                        return True
                    return False

                update_task_record(state_dir, task_id, _bind_title)
                _wlog(f"bound final chat_title={title_now!r}")

            safety_st = str(poll.get("safety_state") or "ok").strip()
            if safety_st and safety_st != "ok":
                trip = record_safety_trip(state_dir, safety_st, str(poll.get("safety_reason") or safety_st))
                _commit("blocked_safety", {"safety": trip, "error": trip["safety_reason"]})
                if emit_stdout:
                    print(
                        json.dumps(
                            {
                                "ok": False,
                                "code": ERR_SAFETY_BLOCK,
                                "task_id": task_id,
                                "status": "blocked_safety",
                                "result_path": str(result_path),
                                "safety": trip,
                            },
                            ensure_ascii=False,
                            indent=2,
                        )
                    )
                return ERR_SAFETY_BLOCK

            if bool(poll.get("has_confirm_card")):
                approval = _build_approval_payload(poll)
                _commit("needs_approval", {"approval": approval, "error": None})
                if emit_stdout:
                    print(
                        json.dumps(
                            {
                                "ok": False,
                                "code": ERR_NEEDS_APPROVAL,
                                "task_id": task_id,
                                "status": "needs_approval",
                                "result_path": str(result_path),
                                "approval": approval,
                            },
                            ensure_ascii=False,
                            indent=2,
                        )
                    )
                return ERR_NEEDS_APPROVAL

            busy = bool(poll.get("busy"))
            if last_ui_busy is None or busy != last_ui_busy or (time.monotonic() - last_heartbeat_mono) >= WATCHER_HEARTBEAT_INTERVAL_SEC:
                _touch_heartbeat("running", ui_busy=busy)
                _wlog(f"heartbeat phase=running ui_busy={busy}")
            last_tail = redact_sensitive(str(poll.get("reply") or poll.get("text_tail") or ""))
            if busy:
                idle_strikes = 0
            else:
                idle_strikes += 1
                if mode == "ui" and idle_strikes >= 2 and last_tail.strip():
                    result_path.write_text(last_tail.strip() + "\nDONE\n", encoding="utf-8")
                    audit = run_post_audit(
                        Path(str(record.get("dir") or result_path.parent)),
                        record.get("git_baseline") if isinstance(record.get("git_baseline"), dict) else None,
                        record.get("allowed_files") if isinstance(record.get("allowed_files"), list) else None,
                        result_path=result_path,
                        mode=mode,
                    )
                    _commit("done", {"approval": None, "error": None, "audit": audit})
                    if emit_stdout:
                        print(
                            json.dumps(
                                {
                                    "ok": True,
                                    "task_id": task_id,
                                    "status": "done",
                                    "result_path": str(result_path),
                                    "audit": audit,
                                    "result": last_tail.strip(),
                                },
                                ensure_ascii=False,
                                indent=2,
                            )
                        )
                    return 0

                if mode == "file" and idle_strikes >= 3:
                    # File progress guard: defer stalled/nudge if artifacts were written very recently.
                    progress_grace = max(1.5, ui_poll_interval * 2.0)
                    if last_progress_mono > 0.0 and (time.monotonic() - last_progress_mono) < progress_grace:
                        idle_strikes = 1
                    elif nudges < max_nudge and total_nudges < max_total_nudges:
                        with DispatchLock(state_dir):
                            # Double-check ownership, completion, and safety cooldown inside lock to prevent crosstalk.
                            cur_owner = get_active_window_task(state_dir)
                            if (cur_owner and cur_owner != task_id) or result_is_done(result_path):
                                idle_strikes = 0
                            else:
                                blocked_payload, _ = enforce_send_pacing_and_cooldown(state_dir)
                                if blocked_payload is not None:
                                    _commit("blocked_safety", {"safety": blocked_payload.get("safety"), "error": blocked_payload.get("error")})
                                    if emit_stdout:
                                        print(json.dumps(blocked_payload, ensure_ascii=False, indent=2))
                                    return ERR_SAFETY_BLOCK
                                nudges += 1
                                total_nudges += 1
                                idle_strikes = 0
                                nudge_file = result_path.parent / f"nudge_{total_nudges}.txt"
                                nudge_file.write_text(
                                    f"请继续完成任务并把最终结果写入 `{result_path}`，最后一行单独写 `DONE`。",
                                    encoding="utf-8",
                                )
                                run_helper(
                                    ["dispatch", "--prompt-file", str(nudge_file), "--no-new-chat", "--no-require-task-mode"],
                                    state_dir=state_dir,
                                )
                    else:
                        _commit("stalled", {"error": "Generation stopped before DONE appeared in result.md"})
                        if emit_stdout:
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

    # Safe stop on timeout: only click Stop if this task still owns the active Gemini window.
    stopped_on_timeout = False
    try:
        with DispatchLock(state_dir, timeout_sec=10.0):
            cur_owner = get_active_window_task(state_dir)
            if not cur_owner or cur_owner == task_id:
                sc, sres = run_helper(["stop"], timeout_sec=15.0, state_dir=state_dir)
                stopped_on_timeout = sc == 0 and bool(sres.get("ok"))
    except Exception:
        stopped_on_timeout = False

    _commit(
        "timeout",
        {
            "error": f"Timed out after {timeout_min} min waiting for completion.",
            "stopped_on_timeout": stopped_on_timeout,
            "extended_count": extended_count,
        },
    )
    if emit_stdout:
        print(
            json.dumps(
                {
                    "ok": False,
                    "code": 124,
                    "task_id": task_id,
                    "error": f"Timed out after {timeout_min} min waiting for completion.",
                    "stopped_on_timeout": stopped_on_timeout,
                    "extended_count": extended_count,
                    "result_path": str(result_path),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    return 124


def cmd_watch(args: argparse.Namespace) -> int:
    state_dir = Path(args.state_dir)
    rec = reconcile_and_load_task(state_dir, args.task_id)
    if rec is None:
        return 2
    if rec.get("worker_token") != args.worker_token:
        return 0
    return _wait_for_completion(
        state_dir=state_dir,
        task_id=args.task_id,
        record=rec,
        result_path=Path(rec["result_path"]),
        mode=str(rec.get("mode", "file")),
        timeout_min=args.timeout,
        poll_sec=args.poll_interval,
        max_nudge=args.max_nudge,
        emit_stdout=False,
        worker_token=args.worker_token,
        extend_on_progress=bool(getattr(args, "extend_on_progress", False)),
    )


def cmd_approve(args: argparse.Namespace) -> int:
    if not args.user_confirmed:
        print(
            json.dumps(
                {
                    "ok": False,
                    "code": 2,
                    "error": "Safety gate blocked: --user-confirmed is required. You must show the confirmation card to the human user and obtain explicit approval first.",
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 2

    state_dir = Path(args.state_dir)
    rec = reconcile_and_load_task(state_dir, args.task_id)
    if not rec:
        print(json.dumps({"ok": False, "code": 2, "error": f"Unknown task_id: {args.task_id}"}, ensure_ascii=False))
        return 2

    if rec.get("status") != "needs_approval":
        print(
            json.dumps(
                {
                    "ok": False,
                    "code": 2,
                    "task_id": args.task_id,
                    "status": rec.get("status"),
                    "error": f"Task is not awaiting approval (current status: {rec.get('status')}).",
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 2

    button = (args.button or "").strip()
    if not button:
        print(json.dumps({"ok": False, "code": 2, "error": "Missing --button"}, ensure_ascii=False))
        return 2

    approval = rec.get("approval") if isinstance(rec.get("approval"), dict) else {}
    known_buttons = [str(b).strip() for b in (approval.get("buttons") or []) if str(b).strip()]
    if known_buttons and not any(b.lower() == button.lower() for b in known_buttons):
        print(
            json.dumps(
                {
                    "ok": False,
                    "code": 2,
                    "task_id": args.task_id,
                    "error": f"Button '{button}' is not among detected confirmation buttons: {known_buttons}",
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 2

    approved_by = str(getattr(args, "approved_by", "human") or "human").strip().lower()
    approval_reason = str(getattr(args, "reason", "") or "").strip()[:300]
    risk_level = str(approval.get("risk_level") or "").strip().lower()
    risk_reasons = approval.get("risk_reasons") if isinstance(approval.get("risk_reasons"), list) else []
    if not risk_level and approval.get("excerpt"):
        re_eval = classify_approval_risk(str(approval.get("excerpt") or ""), known_buttons)
        risk_level = re_eval["risk_level"]
        risk_reasons = re_eval["risk_reasons"]
    if approved_by == "agent" and risk_level == "high" and not _is_negative_confirm_button(button):
        print(
            json.dumps(
                {
                    "ok": False,
                    "code": 2,
                    "task_id": args.task_id,
                    "risk_level": "high",
                    "risk_reasons": risk_reasons,
                    "error": f"High-risk confirmation card ({', '.join(risk_reasons)}) cannot be auto-approved by agent. Present the card to the human user and retry with approved_by='human', or reject it.",
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 2

    with DispatchLock(state_dir):
        if rec.get("chat_title") and not args.force_current_chat:
            ok_sel, sel_detail = _select_task_chat_if_needed(
                str(rec.get("chat_title") or ""), state_dir=state_dir, task_id=args.task_id
            )
            if not ok_sel:
                print(json.dumps({"ok": False, "code": 14, "task_id": args.task_id, "error": f"Refused to click confirm on wrong chat: {sel_detail}"}, ensure_ascii=False, indent=2))
                return 14
        code, res = run_helper(["click-confirm", "--button", button], timeout_sec=30.0, state_dir=state_dir)

    if code != 0 or not res.get("ok"):
        print(json.dumps({"ok": False, "code": code or 1, "task_id": args.task_id, "helper": res}, ensure_ascii=False, indent=2))
        return code or 1

    result_path = Path(rec["result_path"])
    worker_token = uuid.uuid4().hex[:12]

    def _resume_mut(r: Dict[str, Any]) -> bool:
        r["status"] = "running"
        r["worker_token"] = worker_token
        r["last_approval_action"] = {
            "button": button,
            "approved_by": approved_by,
            "reason": approval_reason,
            "risk_level": risk_level or "low",
            "approved_at": time.time(),
        }
        r.pop("approval", None)
        r.pop("error", None)
        r.pop("audit", None)
        return True

    updated = update_task_record(state_dir, args.task_id, _resume_mut) or rec
    set_active_window_task(state_dir, args.task_id)
    return _finalize_task_execution(state_dir, args.task_id, updated, result_path, args, res, worker_token=worker_token)


def cmd_cancel(args: argparse.Namespace) -> int:
    state_dir = Path(args.state_dir)
    rec = reconcile_and_load_task(state_dir, args.task_id)
    if not rec:
        print(json.dumps({"ok": False, "code": 2, "error": f"Unknown task_id: {args.task_id}"}, ensure_ascii=False))
        return 2

    rp_str = str(rec.get("result_path") or "")
    mode = str(rec.get("mode") or "file")
    if rec.get("status") == "done" or (mode == "file" and rp_str and result_is_done(Path(rp_str))):
        audit = ensure_task_audit(state_dir, args.task_id)
        clear_active_window_task_if_matches(state_dir, args.task_id)
        print(
            json.dumps(
                {
                    "ok": True,
                    "task_id": args.task_id,
                    "status": "done",
                    "already_done": True,
                    "worker_killed": False,
                    "audit": audit,
                    "stop_helper": {"ok": True, "skipped": True, "reason": "already_done"},
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    old_pid = int(rec.get("worker_pid") or 0)
    worker_killed = terminate_pid(old_pid) if old_pid > 0 else False

    def _cancel_mut(r: Dict[str, Any]) -> bool:
        if r.get("status") == "done":
            return False
        r["status"] = "cancelled"
        r["phase"] = "cancelled"
        r["finished_at"] = time.time()
        r.pop("worker_pid", None)
        r.pop("approval", None)
        return True

    updated = update_task_record(state_dir, args.task_id, _cancel_mut)
    clear_active_window_task_if_matches(state_dir, args.task_id)
    if updated and updated.get("status") == "done":
        audit = ensure_task_audit(state_dir, args.task_id)
        print(
            json.dumps(
                {
                    "ok": True,
                    "task_id": args.task_id,
                    "status": "done",
                    "already_done": True,
                    "worker_killed": worker_killed,
                    "audit": audit,
                    "stop_helper": {"ok": True, "skipped": True, "reason": "already_done"},
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    stop_res: Dict[str, Any] = {"ok": False, "skipped": True}
    try:
        with DispatchLock(state_dir, timeout_sec=10.0):
            _, stop_res = run_helper(["stop"], timeout_sec=15.0, state_dir=state_dir)
    except Exception as exc:
        stop_res = {"ok": False, "error": str(exc)}

    print(
        json.dumps(
            {
                "ok": True,
                "task_id": args.task_id,
                "status": "cancelled",
                "worker_killed": worker_killed,
                "stop_helper": stop_res,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def cmd_followup(args: argparse.Namespace) -> int:
    state_dir = Path(args.state_dir)
    rec = reconcile_and_load_task(state_dir, args.task_id)
    if not rec:
        print(json.dumps({"ok": False, "code": 2, "error": f"Unknown task_id: {args.task_id}"}, ensure_ascii=False))
        return 2

    interrupt = bool(getattr(args, "interrupt", False))
    if rec.get("status") == "running" and not interrupt:
        print(json.dumps({"ok": False, "code": 18, "task_id": args.task_id, "error": "Task is currently running. Wait for completion, call cancel first, or pass --interrupt to steer."}, ensure_ascii=False, indent=2))
        return 18

    interrupted_prev = False
    if interrupt and not args.dry_run:
        prev_pid = int(rec.get("worker_pid") or 0)
        if prev_pid > 0 and is_pid_alive(prev_pid):
            terminate_pid(prev_pid)
        # Invalidate any running watcher immediately before stopping Gemini.
        pre_token = uuid.uuid4().hex[:12]
        update_task_record(state_dir, args.task_id, lambda r: (r.__setitem__("worker_token", pre_token) or r.pop("worker_pid", None) or True))

    result_path = Path(rec["result_path"])
    followup_file = result_path.parent / f"followup-{int(time.time())}.txt"
    followup_file.parent.mkdir(parents=True, exist_ok=True)
    header_tag = "STEER / INTERRUPT" if interrupt else "FOLLOWUP"
    prompt = (
        f"[{header_tag} task_id={args.task_id}]\n"
        f"{args.text.strip()}\n\n"
        f"完成后请更新 `{result_path}` 并在最后一行单独写 `DONE`。"
    )
    followup_file.write_text(prompt, encoding="utf-8")

    if not args.dry_run and result_path.exists():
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

    chat_switch_detail = "skipped"
    with DispatchLock(state_dir):
        if not args.dry_run:
            blocked_payload, _ = enforce_send_pacing_and_cooldown(state_dir)
            if blocked_payload is not None:
                print(json.dumps(blocked_payload, ensure_ascii=False, indent=2))
                return ERR_SAFETY_BLOCK
        if rec.get("chat_title") and not args.force_current_chat:
            ok_sel, chat_switch_detail = _select_task_chat_if_needed(
                str(rec.get("chat_title") or ""), state_dir=state_dir, task_id=args.task_id
            )
            if not ok_sel:
                print(
                    json.dumps(
                        {
                            "ok": False,
                            "code": 14,
                            "task_id": args.task_id,
                            "error": f"Refused to send followup to wrong chat ({chat_switch_detail}). Pass --force-current-chat to override.",
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
                return 14
        if interrupt and not args.dry_run:
            sc, sres = run_helper(["stop"], timeout_sec=20.0, state_dir=state_dir)
            interrupted_prev = sc == 0 and bool(sres.get("ok"))
            stop_wait_deadline = time.monotonic() + 5.0
            while time.monotonic() < stop_wait_deadline:
                pc, pdata = run_helper(["poll-state"], timeout_sec=10.0, state_dir=state_dir)
                if pc == 0 and pdata.get("ok") and not bool(pdata.get("busy")):
                    break
                time.sleep(0.35)
        code, res = run_helper(helper_args, timeout_sec=60.0, state_dir=state_dir)

    if code != 0 or not res.get("ok"):
        print(json.dumps({"ok": False, "code": code, "task_id": args.task_id, "interrupted": interrupted_prev, "helper": res}, ensure_ascii=False, indent=2))
        return code or 1

    if args.dry_run:
        followup_file.unlink(missing_ok=True)
        print(json.dumps({"ok": True, "dry_run": True, "task_id": args.task_id, "interrupt": interrupt, "chat_switch": chat_switch_detail, "helper": res}, ensure_ascii=False, indent=2))
        return 0

    worker_token = uuid.uuid4().hex[:12]

    def _fu_mut(r: Dict[str, Any]) -> bool:
        r["status"] = "running"
        r["worker_token"] = worker_token
        r.pop("approval", None)
        r.pop("error", None)
        r.pop("audit", None)
        if interrupt:
            r["steered_count"] = int(r.get("steered_count") or 0) + 1
        if not r.get("chat_title") and str(res.get("chats_top") or "").strip():
            r["chat_title"] = str(res["chats_top"]).strip()
        return True

    updated = update_task_record(state_dir, args.task_id, _fu_mut) or rec
    set_active_window_task(state_dir, args.task_id)
    return _finalize_task_execution(
        state_dir,
        args.task_id,
        updated,
        result_path,
        args,
        res,
        worker_token=worker_token,
        extra_fields={"chat_switch": chat_switch_detail},
    )


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="geminidock-win", description="Windows zero-focus-steal orchestrator for Gemini Desktop (Task mode).")
    p.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR), help="State directory for dispatch.lock and tasks.json")
    sub = p.add_subparsers(dest="command", required=True)

    sp_check = sub.add_parser("check", help="Check Gemini.exe window, virtual desktop, and Task mode state.")
    sp_check.set_defaults(func=cmd_check)

    sp_dump = sub.add_parser("dump", help="Dump visible UIA buttons for diagnostics.")
    sp_dump.set_defaults(func=cmd_dump)

    sp_reset = sub.add_parser("reset-cooldown", help="Clear active safety cooldown after resolving captcha/auth/rate-limit manually.")
    sp_reset.set_defaults(func=cmd_reset_cooldown)

    sp_list = sub.add_parser("list-chats", help="List visible sidebar chat titles in Gemini Desktop.")
    sp_list.set_defaults(func=cmd_list_chats)

    sp_read = sub.add_parser("read-chat", help="Read latest reply and confirmation card state from current or selected chat.")
    sp_read.add_argument("--title", default="", help="Optional sidebar chat title substring to select before reading")
    sp_read.add_argument("--max-chars", type=int, default=12000, help="Max reply characters to return")
    sp_read.set_defaults(func=cmd_read_chat)

    sp_status = sub.add_parser("status", help="Show recent/all tracked tasks or poll a specific task_id.")
    sp_status.add_argument("--task-id", default="", help="Query a single task_id with result and approval details")
    sp_status.add_argument("--wait-seconds", type=float, default=0.0, help="Short long-poll seconds (0..25) when querying a running task_id")
    sp_status.add_argument("--max-chars", type=int, default=16000, help="Max result characters returned for completed task")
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
    sp_disp.add_argument("--no-wait", action="store_true", help="Spawn detached background watcher and return immediately")
    sp_disp.add_argument("--wait-seconds", type=float, default=0.0, help="Optional short wait (0..25s) after spawning background watcher")
    sp_disp.add_argument("--context-file", action="append", default=[], help="Repeatable local text/code file path to pack safely (blocks secrets)")
    sp_disp.add_argument("--context-dir", action="append", default=[], help="Repeatable local directory path to snapshot safely")
    sp_disp.add_argument("--git-diff-cwd", default="", help="Optional Git repository directory to pack git status + git diff")
    sp_disp.add_argument("--git-diff-base", default="", help="Optional Git base ref (e.g. HEAD~1 or main) when --git-diff-cwd is set")
    sp_disp.add_argument("--git-diff-staged", action="store_true", help="Collect --staged diff when --git-diff-cwd is set")
    sp_disp.add_argument("--skill-profile", action="append", default=[], help="Repeatable gemini-skills profile name to auto-mount into task prompt")
    sp_disp.add_argument("--allowed-file", action="append", default=[], help="Repeatable relative path or glob whitelist for prompt fence and post-run audit")
    sp_disp.add_argument("--allow-concurrent-same-dir", action="store_true", help="Override default repo write fence allowing concurrent file-mode tasks in same dir")
    sp_disp.add_argument("--extend-on-progress", action="store_true", help="Allow bounded timeout extension (up to 2x) if task artifacts keep growing")
    sp_disp.add_argument("--dry-run", action="store_true", help="Verify background SetValue + Send button ready without clicking Send")
    sp_disp.set_defaults(func=cmd_dispatch)

    sp_fu = sub.add_parser("followup", help="Send a follow-up prompt in the tracked task thread.")
    sp_fu.add_argument("--task-id", required=True, help="Existing task_id")
    sp_fu.add_argument("--text", required=True, help="Follow-up instruction")
    sp_fu.add_argument("--timeout", type=float, default=15.0, help="Timeout in minutes")
    sp_fu.add_argument("--poll-interval", type=float, default=0.18, help="Polling interval in seconds")
    sp_fu.add_argument("--max-nudge", type=int, default=1, help="Auto-nudge count")
    sp_fu.add_argument("--no-wait", action="store_true", help="Spawn detached background watcher after submitting followup")
    sp_fu.add_argument("--wait-seconds", type=float, default=0.0, help="Optional short wait (0..25s) when --no-wait is set")
    sp_fu.add_argument("--force-current-chat", action="store_true", help="Skip chat_title verification and send to current open chat")
    sp_fu.add_argument("--interrupt", action="store_true", help="Stop an actively running task in this thread before sending the new steering instruction")
    sp_fu.add_argument("--dry-run", action="store_true", help="Verify without clicking Send")
    sp_fu.set_defaults(func=cmd_followup)

    sp_app = sub.add_parser("approve", help="Respond to a needs_approval confirmation card (low-risk cards may be decided by agent; high-risk cards require human approval).")
    sp_app.add_argument("--task-id", required=True, help="Task awaiting approval")
    sp_app.add_argument("--button", required=True, help="Exact confirmation button name (e.g. 允许 / 允许一次 / 始终允许 / 拒绝 / Allow once / Deny)")
    sp_app.add_argument("--user-confirmed", action="store_true", help="Mandatory safety confirmation flag")
    sp_app.add_argument("--approved-by", choices=["human", "agent"], default="human", help="Decision maker for audit trail (agent cannot approve high-risk cards)")
    sp_app.add_argument("--reason", default="", help="Optional brief audit reason for the approval decision")
    sp_app.add_argument("--timeout", type=float, default=15.0, help="Timeout in minutes")
    sp_app.add_argument("--poll-interval", type=float, default=0.18, help="Polling interval in seconds")
    sp_app.add_argument("--max-nudge", type=int, default=1, help="Auto-nudge count")
    sp_app.add_argument("--no-wait", action="store_true", help="Resume watching asynchronously")
    sp_app.add_argument("--wait-seconds", type=float, default=0.0, help="Optional short wait (0..25s) when --no-wait is set")
    sp_app.add_argument("--force-current-chat", action="store_true", help="Skip chat_title verification before clicking confirm")
    sp_app.set_defaults(func=cmd_approve)

    sp_cancel = sub.add_parser("cancel", help="Cancel a running task, terminate its background watcher, and click Stop in Gemini.")
    sp_cancel.add_argument("--task-id", required=True, help="Task ID to cancel")
    sp_cancel.set_defaults(func=cmd_cancel)

    sp_watch = sub.add_parser("_watch", help=argparse.SUPPRESS)
    sp_watch.add_argument("--task-id", required=True)
    sp_watch.add_argument("--worker-token", required=True)
    sp_watch.add_argument("--timeout", type=float, default=15.0)
    sp_watch.add_argument("--poll-interval", type=float, default=0.18)
    sp_watch.add_argument("--max-nudge", type=int, default=1)
    sp_watch.add_argument("--extend-on-progress", action="store_true")
    sp_watch.set_defaults(func=cmd_watch)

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
