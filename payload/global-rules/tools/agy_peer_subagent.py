from __future__ import annotations

import argparse
import atexit
import ctypes
import glob
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

DEFAULT_CODEX_MODEL = os.environ.get("CODEX_DEFAULT_MODEL", "gpt-6.3-astra")
DEFAULT_CODEX_EFFORT = os.environ.get("CODEX_DEFAULT_EFFORT", "max")
DEFAULT_PROXY_URL = "http://127.0.0.1:7899"
DEFAULT_NO_PROXY = "localhost,127.0.0.1,::1"
PLUGIN_NAME = "ai-peer-subagents"
LEGACY_PLUGIN_NAME = "codex-63-max"
TITLE_SUFFIX = "-agy同事版"
SESSION_ID_RE = re.compile(r"session id:\s*([0-9a-fA-F-]{8,64})")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _codex_home(user_home: Path | None = None) -> Path:
    if user_home is not None:
        return Path(user_home) / ".codex"
    env_home = os.environ.get("CODEX_HOME", "").strip()
    return Path(env_home) if env_home else (Path.home() / ".codex")


def _codex_config_path(user_home: Path | None = None) -> Path:
    return _codex_home(user_home) / "config.toml"


def _bindings_file_path(user_home: Path | None = None) -> Path:
    base = Path(user_home) if user_home else Path.home()
    return base / ".gemini" / "config" / "peer_session_bindings.json"


def _live_logs_dir(user_home: Path | None = None) -> Path:
    base = Path(user_home) if user_home else Path.home()
    return base / ".gemini" / "config" / "peer_live_logs"


def _live_log_paths(agy_conv_id: str, peer: str, user_home: Path | None = None) -> tuple[Path, Path]:
    safe = re.sub(r"[^0-9A-Za-z._-]+", "_", f"{agy_conv_id}_{peer}").strip("_")[:96] or "default"
    d = _live_logs_dir(user_home)
    return d / f"{safe}.log", d / f"{safe}.pid"


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
            if not handle:
                return False
            try:
                code = ctypes.c_ulong(0)
                if ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return int(code.value) == 259  # STILL_ACTIVE
                return False
            finally:
                ctypes.windll.kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _append_live_log(log_path: Path | None, text: str, lock: threading.Lock | None = None) -> None:
    if log_path is None or not text:
        return
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        if lock is not None:
            with lock:
                with log_path.open("a", encoding="utf-8", errors="replace", newline="\n") as fh:
                    fh.write(text)
                    fh.flush()
        else:
            with log_path.open("a", encoding="utf-8", errors="replace", newline="\n") as fh:
                fh.write(text)
                fh.flush()
    except Exception:
        pass


def _ensure_visible_live_window(
    *,
    agy_conv_id: str,
    peer: str,
    thread_name: str,
    session_id: str | None,
    workdir: str,
    model: str,
    effort: str,
    proxy_url: str | None,
    user_home: Path | None = None,
) -> tuple[Path, bool]:
    """Open (or reuse) a single visible console window for this colleague conversation."""
    log_path, pid_path = _live_log_paths(agy_conv_id, peer, user_home=user_home)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    if not log_path.exists():
        log_path.write_text("", encoding="utf-8")

    if pid_path.is_file():
        try:
            old_pid = int(pid_path.read_text(encoding="utf-8", errors="replace").strip())
            if _is_pid_alive(old_pid):
                return log_path, False
        except Exception:
            pass

    py_exe = _find_python_for_mcp()
    script_self = str(Path(__file__).resolve())
    watcher_args = [
        py_exe,
        "-X",
        "utf8",
        script_self,
        "--watch-window",
        "--log-file",
        str(log_path),
        "--pid-file",
        str(pid_path),
        "--title",
        thread_name,
        "--workdir",
        workdir,
        "--model",
        model,
        "--effort",
        effort,
        "--proxy",
        proxy_url or "direct",
    ]
    if session_id:
        watcher_args.extend(["--session-id", session_id])

    wt = shutil.which("wt") or str(Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WindowsApps" / "wt.exe")
    if wt and Path(wt).is_file():
        launch_cmd = [wt, "--title", thread_name, "-d", workdir, *watcher_args]
    else:
        launch_cmd = watcher_args

    try:
        subprocess.Popen(
            launch_cmd,
            cwd=workdir if Path(workdir).is_dir() else None,
            creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
        )
        time.sleep(0.25)
        return log_path, True
    except Exception:
        return log_path, False


def _find_codex_rollout_file(session_id: str | None, user_home: Path | None = None) -> Path | None:
    sid = (session_id or "").strip()
    if not sid:
        return None
    sess_root = _codex_home(user_home) / "sessions"
    if not sess_root.is_dir():
        return None
    matches = sorted(sess_root.rglob(f"*{sid}*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    return matches[0] if matches else None


def _extract_rollout_line_display(raw_line: str) -> str | None:
    raw = raw_line.strip()
    if not raw:
        return None
    try:
        obj = json.loads(raw)
    except Exception:
        return None
    t = obj.get("type")
    payload = obj.get("payload") or {}
    if t == "event_msg" and payload.get("type") == "agent_message":
        msg = str(payload.get("message") or "").strip()
        if msg:
            return f"[Codex 实时进展] {msg}\n"
    elif t == "response_item" and payload.get("type") == "message":
        role = str(payload.get("role") or "")
        parts = [str(c.get("text")) for c in (payload.get("content") or []) if isinstance(c, dict) and c.get("text")]
        txt = "\n".join(parts).strip()
        if txt and role == "assistant":
            return f"\n[Codex 回复]\n{txt}\n"
    return None


def run_watch_window(
    *,
    log_file: str,
    pid_file: str,
    title: str,
    session_id: str | None,
    workdir: str | None,
    model: str,
    effort: str,
    proxy: str,
) -> int:
    log_path = Path(log_file)
    pid_path = Path(pid_file)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    pid_path.parent.mkdir(parents=True, exist_ok=True)
    pid_path.write_text(str(os.getpid()), encoding="utf-8")

    def _cleanup() -> None:
        try:
            if pid_path.is_file() and pid_path.read_text(encoding="utf-8", errors="replace").strip() == str(os.getpid()):
                pid_path.unlink(missing_ok=True)
        except Exception:
            pass

    atexit.register(_cleanup)

    if os.name == "nt":
        try:
            ctypes.windll.kernel32.SetConsoleTitleW(title)
        except Exception:
            pass
    try:
        sys.stdout.write(f"\x1b]0;{title}\x07")
        sys.stdout.flush()
    except Exception:
        pass

    bar = "=" * 72
    print(bar)
    print(f"  AGY 同事可视化实时终端  |  {title}")
    print(f"  模型: {model} ({effort})  |  代理: {proxy}")
    print(f"  工作目录: {workdir or os.getcwd()}")
    if session_id:
        print(f"  绑定会话: {session_id}")
        print(f"  交互接管: codex resume {session_id}")
    print(f"  实时日志: {log_path}")
    print("  提示: 本窗口实时显示 AGY <-> Codex 全部提问、思考、测试与回复（关闭后下次调用会自动重开）")
    print(bar, flush=True)

    log_offset = 0
    rollout_path = _find_codex_rollout_file(session_id)
    rollout_offset = 0
    last_log_activity = 0.0
    if rollout_path and rollout_path.is_file() and (not log_path.is_file() or log_path.stat().st_size == 0):
        # Catch up recent assistant messages from an already-running rollout when log starts empty
        try:
            lines = rollout_path.read_text(encoding="utf-8", errors="replace").splitlines()
            recent_blocks: list[str] = []
            for ln in lines:
                disp = _extract_rollout_line_display(ln)
                if disp:
                    recent_blocks.append(disp)
            for blk in recent_blocks[-6:]:
                sys.stdout.write(blk)
            sys.stdout.flush()
            rollout_offset = rollout_path.stat().st_size
        except Exception:
            pass

    try:
        while True:
            wrote_log = False
            if log_path.is_file():
                try:
                    size = log_path.stat().st_size
                    if size < log_offset:
                        log_offset = 0
                    if size > log_offset:
                        with log_path.open("rb") as fh:
                            fh.seek(log_offset)
                            chunk = fh.read()
                            log_offset = fh.tell()
                        if chunk:
                            sys.stdout.write(chunk.decode("utf-8", errors="replace"))
                            sys.stdout.flush()
                            last_log_activity = time.monotonic()
                            wrote_log = True
                except Exception:
                    pass

            if not wrote_log and rollout_path is not None and rollout_path.is_file() and (time.monotonic() - last_log_activity) > 3.0:
                try:
                    rsize = rollout_path.stat().st_size
                    if rsize > rollout_offset:
                        with rollout_path.open("rb") as rfh:
                            rfh.seek(rollout_offset)
                            rchunk = rfh.read()
                            rollout_offset = rfh.tell()
                        for ln in rchunk.decode("utf-8", errors="replace").splitlines():
                            disp = _extract_rollout_line_display(ln)
                            if disp:
                                sys.stdout.write(disp)
                        sys.stdout.flush()
                except Exception:
                    pass

            time.sleep(0.15)
    except KeyboardInterrupt:
        return 0


def _run_streaming_subprocess(
    cmd: list[str],
    *,
    cwd: str,
    env: dict[str, str],
    stdin_text: str | None,
    timeout_sec: int,
    live_log_path: Path | None = None,
) -> tuple[int, str, str]:
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        env=env,
        stdin=subprocess.PIPE if stdin_text is not None else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )
    out_chunks: list[str] = []
    err_chunks: list[str] = []
    log_lock = threading.Lock()

    def _pump(stream: Any, collector: list[str]) -> None:
        if stream is None:
            return
        try:
            for line in iter(stream.readline, ""):
                collector.append(line)
                if live_log_path is not None:
                    _append_live_log(live_log_path, line, lock=log_lock)
        finally:
            try:
                stream.close()
            except Exception:
                pass

    t_out = threading.Thread(target=_pump, args=(proc.stdout, out_chunks), daemon=True)
    t_err = threading.Thread(target=_pump, args=(proc.stderr, err_chunks), daemon=True)
    t_out.start()
    t_err.start()

    if stdin_text is not None and proc.stdin is not None:
        try:
            proc.stdin.write(stdin_text)
            proc.stdin.flush()
        except Exception:
            pass
        finally:
            try:
                proc.stdin.close()
            except Exception:
                pass

    try:
        rc = proc.wait(timeout=max(30, int(timeout_sec)))
    except subprocess.TimeoutExpired:
        proc.kill()
        t_out.join(timeout=3)
        t_err.join(timeout=3)
        raise

    t_out.join(timeout=5)
    t_err.join(timeout=5)
    return int(rc), "".join(out_chunks), "".join(err_chunks)


def _agy_summaries_db_path(user_home: Path | None = None) -> Path:
    if user_home is not None:
        return Path(user_home) / ".gemini" / "antigravity-cli" / "conversation_summaries.db"
    env_dir = os.environ.get("ANTIGRAVITY_APP_DATA_DIR", "").strip()
    if env_dir:
        return Path(env_dir) / "conversation_summaries.db"
    return Path.home() / ".gemini" / "antigravity-cli" / "conversation_summaries.db"


def _ai_tools_config_path(user_home: Path | None = None) -> Path:
    base = Path(user_home) if user_home else Path.home()
    return base / ".local" / "bin" / "ai-tools.json"


def _read_ai_tools_catalog(user_home: Path | None = None) -> dict[str, dict[str, Any]]:
    cfg_path = _ai_tools_config_path(user_home)
    catalog: dict[str, dict[str, Any]] = {}
    if cfg_path.is_file():
        try:
            raw = json.loads(cfg_path.read_text(encoding="utf-8-sig", errors="replace"))
            for item in raw.get("tools") or []:
                tid = str(item.get("id") or "").strip().lower()
                if tid:
                    catalog[tid] = dict(item)
        except Exception:
            pass
    return catalog


def format_colleague_thread_name(base_title: str, *, workdir: str | None = None) -> str:
    clean = re.sub(r"[\r\n\t]+", " ", str(base_title or "")).strip()
    if clean.endswith(TITLE_SUFFIX):
        clean = clean[: -len(TITLE_SUFFIX)].strip()
    if not clean:
        clean = Path(workdir).name if workdir else "agy对话"
    return f"{clean}{TITLE_SUFFIX}"


def resolve_agy_conversation_info(
    *,
    explicit_id: str | None = None,
    explicit_title: str | None = None,
    workdir: str | None = None,
    user_home: Path | None = None,
) -> tuple[str, str]:
    """Resolve root Antigravity conversation ID and formatted '<title>-agy同事版'."""
    cand_id = (
        (explicit_id or "").strip()
        or os.environ.get("ANTIGRAVITY_ROOT_CONVERSATION_ID", "").strip()
        or os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "").strip()
    )
    db_path = _agy_summaries_db_path(user_home)
    title_text = (explicit_title or "").strip()
    preview_text = ""

    if db_path.is_file():
        con = None
        try:
            uri = f"file:{db_path.as_posix()}?mode=ro"
            con = sqlite3.connect(uri, uri=True, timeout=2.0)
            if not cand_id:
                row = con.execute(
                    """
                    SELECT conversation_id, title, preview
                    FROM conversation_summaries
                    WHERE COALESCE(nesting_depth, 0) = 0
                    ORDER BY (status = 'CASCADE_RUN_STATUS_RUNNING') DESC, last_modified_time DESC
                    LIMIT 1
                    """
                ).fetchone()
                if row:
                    cand_id = str(row[0] or "").strip()
                    if not title_text:
                        title_text = str(row[1] or "").strip()
                    preview_text = str(row[2] or "").strip()
            else:
                cur_id = cand_id
                for _ in range(8):
                    row = con.execute(
                        """
                        SELECT conversation_id, title, preview, parent_conversation_id, COALESCE(nesting_depth, 0)
                        FROM conversation_summaries
                        WHERE conversation_id = ?
                        """,
                        (cur_id,),
                    ).fetchone()
                    if not row:
                        break
                    cand_id = str(row[0] or cur_id).strip()
                    if not title_text and row[1]:
                        title_text = str(row[1]).strip()
                    if not preview_text and row[2]:
                        preview_text = str(row[2]).strip()
                    parent_id = str(row[3] or "").strip()
                    depth = int(row[4] or 0)
                    if not parent_id or depth <= 0:
                        break
                    cur_id = parent_id
        except Exception:
            pass
        finally:
            if con is not None:
                try:
                    con.close()
                except Exception:
                    pass

    if not cand_id:
        norm_wd = str(Path(workdir).resolve()).lower() if workdir else os.getcwd().lower()
        cand_id = f"workdir:{norm_wd}"

    if not title_text and preview_text:
        title_text = preview_text[:24].strip()
    thread_name = format_colleague_thread_name(title_text, workdir=workdir)
    return cand_id, thread_name


def _load_bindings(user_home: Path | None = None) -> dict[str, Any]:
    path = _bindings_file_path(user_home)
    if not path.is_file():
        return {"version": 1, "bindings": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        if isinstance(data, dict) and isinstance(data.get("bindings"), dict):
            return data
    except Exception:
        pass
    return {"version": 1, "bindings": {}}


def _save_bindings(data: dict[str, Any], user_home: Path | None = None) -> Path:
    path = _bindings_file_path(user_home)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(".tmp")
    tmp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp_path, path)
    return path


def _codex_session_usable(session_id: str, user_home: Path | None = None) -> bool:
    sid = (session_id or "").strip()
    if not sid:
        return False
    ch = _codex_home(user_home)
    sqlite_path = ch / "state_5.sqlite"
    sessions_dir = ch / "sessions"

    if sqlite_path.is_file():
        con = None
        try:
            uri = f"file:{sqlite_path.as_posix()}?mode=ro"
            con = sqlite3.connect(uri, uri=True, timeout=2.0)
            row = con.execute(
                "SELECT rollout_path, COALESCE(archived, 0) FROM threads WHERE id = ?",
                (sid,),
            ).fetchone()
            if row is not None:
                if int(row[1] or 0) != 0:
                    return False
                rollout = str(row[0] or "").strip()
                if rollout:
                    return Path(rollout).is_file()
                return True
        except Exception:
            pass
        finally:
            if con is not None:
                try:
                    con.close()
                except Exception:
                    pass
        if sessions_dir.is_dir():
            return any(sessions_dir.rglob(f"*{sid}*.jsonl"))
        return False

    if sessions_dir.is_dir():
        return any(sessions_dir.rglob(f"*{sid}*.jsonl"))

    return True


def _find_existing_codex_session_by_thread_name(
    thread_name: str,
    user_home: Path | None = None,
) -> str | None:
    want = (thread_name or "").strip()
    if not want:
        return None
    ch = _codex_home(user_home)
    sqlite_path = ch / "state_5.sqlite"
    idx_path = ch / "session_index.jsonl"

    if sqlite_path.is_file():
        con = None
        try:
            uri = f"file:{sqlite_path.as_posix()}?mode=ro"
            con = sqlite3.connect(uri, uri=True, timeout=2.0)
            rows = con.execute(
                """
                SELECT id
                FROM threads
                WHERE COALESCE(archived, 0) = 0
                  AND (TRIM(COALESCE(name, '')) = ? OR TRIM(COALESCE(title, '')) = ?)
                ORDER BY updated_at DESC
                """,
                (want, want),
            ).fetchall()
            for (cand_id,) in rows:
                sid = str(cand_id or "").strip()
                if sid and _codex_session_usable(sid, user_home=user_home):
                    return sid
        except Exception:
            pass
        finally:
            if con is not None:
                try:
                    con.close()
                except Exception:
                    pass

    if idx_path.is_file():
        latest: dict[str, tuple[str, str, int]] = {}
        try:
            for lidx, raw_line in enumerate(idx_path.read_text(encoding="utf-8", errors="replace").splitlines()):
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                if isinstance(obj, dict):
                    sid = str(obj.get("id") or "").strip()
                    tname = str(obj.get("thread_name") or "").strip()
                    upd = str(obj.get("updated_at") or "").strip()
                    if sid:
                        latest[sid] = (tname, upd, lidx)
        except Exception:
            latest = {}

        candidates = [
            (upd, lidx, sid)
            for sid, (tname, upd, lidx) in latest.items()
            if tname == want
        ]
        candidates.sort(reverse=True)

        con = None
        try:
            if sqlite_path.is_file() and candidates:
                uri = f"file:{sqlite_path.as_posix()}?mode=ro"
                con = sqlite3.connect(uri, uri=True, timeout=2.0)
            for _, _, sid in candidates:
                if con is not None:
                    row = con.execute(
                        "SELECT COALESCE(archived, 0), TRIM(COALESCE(name, '')) FROM threads WHERE id = ?",
                        (sid,),
                    ).fetchone()
                    if row is not None:
                        if int(row[0] or 0) != 0:
                            continue
                        db_name = str(row[1] or "")
                        if db_name and db_name != want:
                            continue
                if _codex_session_usable(sid, user_home=user_home):
                    return sid
        except Exception:
            pass
        finally:
            if con is not None:
                try:
                    con.close()
                except Exception:
                    pass

    return None


def _sync_codex_session_title(
    *,
    session_id: str,
    thread_name: str,
    user_home: Path | None = None,
) -> dict[str, Any]:
    """Update Codex session_index.jsonl and state_5.sqlite without touching unrelated history."""
    sid = (session_id or "").strip()
    if not sid:
        return {"synced": False, "reason": "empty_session_id"}

    ch = _codex_home(user_home)
    ch.mkdir(parents=True, exist_ok=True)
    idx_path = ch / "session_index.jsonl"
    sqlite_path = ch / "state_5.sqlite"
    index_updated = False
    sqlite_updated = False
    sqlite_err = None

    last_recorded_name = None
    if idx_path.is_file():
        try:
            for line in idx_path.read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.strip()
                if not line:
                    continue
                obj = json.loads(line)
                if isinstance(obj, dict) and str(obj.get("id") or "") == sid:
                    last_recorded_name = str(obj.get("thread_name") or "")
        except Exception:
            pass

    if last_recorded_name != thread_name:
        try:
            entry = {"id": sid, "thread_name": thread_name, "updated_at": _utc_now_iso()}
            with idx_path.open("a", encoding="utf-8", newline="\n") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
            index_updated = True
        except Exception:
            pass

    if sqlite_path.is_file():
        con = None
        try:
            con = sqlite3.connect(str(sqlite_path), timeout=5.0)
            cur = con.execute(
                """
                UPDATE threads
                SET name = ?,
                    title = ?,
                    source = CASE WHEN source = 'exec' THEN 'cli' ELSE source END,
                    thread_source = CASE WHEN COALESCE(thread_source, '') = '' THEN 'user' ELSE thread_source END
                WHERE id = ?
                """,
                (thread_name, thread_name, sid),
            )
            con.commit()
            sqlite_updated = int(cur.rowcount or 0) > 0
        except Exception as exc:
            sqlite_err = str(exc)
        finally:
            if con is not None:
                try:
                    con.close()
                except Exception:
                    pass

    return {
        "synced": True,
        "session_id": sid,
        "thread_name": thread_name,
        "index_updated": index_updated,
        "sqlite_updated": sqlite_updated,
        **({"sqlite_error": sqlite_err} if sqlite_err else {}),
    }


def _resolve_colleague_session(
    root_id: str,
    thread_name: str,
    pid: str,
    user_home: Path | None = None,
) -> tuple[str | None, str, dict[str, Any] | None]:
    bdata = _load_bindings(user_home)
    prev = ((bdata.get("bindings") or {}).get(root_id) or {}).get(pid)
    prev_sid = str(prev.get("session_id") or "").strip() if isinstance(prev, dict) else ""
    prev_valid = bool(prev_sid) and (pid != "codex" or _codex_session_usable(prev_sid, user_home=user_home))

    if prev_valid:
        if pid == "codex" and str(prev.get("thread_name") or "").strip() != thread_name:
            existing_by_name = _find_existing_codex_session_by_thread_name(thread_name, user_home=user_home)
            if existing_by_name and existing_by_name != prev_sid:
                return existing_by_name, "matched_existing_by_name", prev
        return prev_sid, "reused_binding", prev

    if pid == "codex":
        existing_by_name = _find_existing_codex_session_by_thread_name(thread_name, user_home=user_home)
        if existing_by_name:
            return existing_by_name, "matched_existing_by_name", prev if isinstance(prev, dict) else None

    return None, "auto_create", None


def _record_binding(
    *,
    agy_conv_id: str,
    peer: str,
    session_id: str,
    thread_name: str,
    workdir: str,
    model: str,
    reasoning_effort: str,
    user_home: Path | None = None,
) -> dict[str, Any]:
    data = _load_bindings(user_home)
    bindings = data.setdefault("bindings", {})
    conv_entry = bindings.setdefault(agy_conv_id, {})
    prev = conv_entry.get(peer) if isinstance(conv_entry.get(peer), dict) else {}
    now = _utc_now_iso()
    same_sid = str(prev.get("session_id") or "") == session_id
    turn_count = int(prev.get("turn_count") or 0) + 1 if same_sid else 1
    record = {
        "agy_conversation_id": agy_conv_id,
        "peer": peer,
        "session_id": session_id,
        "thread_name": thread_name,
        "workdir": workdir,
        "model": model,
        "reasoning_effort": reasoning_effort,
        "turn_count": turn_count,
        "created_at": str(prev.get("created_at") or now) if same_sid else now,
        "updated_at": now,
    }
    conv_entry[peer] = record
    _save_bindings(data, user_home)
    return record


def get_binding_status(
    *,
    agy_conversation_id: str | None = None,
    agy_title: str | None = None,
    peer: str = "codex",
    workdir: str | None = None,
    user_home: Path | None = None,
) -> dict[str, Any]:
    root_id, thread_name = resolve_agy_conversation_info(
        explicit_id=agy_conversation_id,
        explicit_title=agy_title,
        workdir=workdir,
        user_home=user_home,
    )
    pid = (peer or "codex").strip().lower()
    resolved_sid, resolution, rec = _resolve_colleague_session(
        root_id,
        thread_name,
        pid,
        user_home=user_home,
    )
    sid = str(resolved_sid or "")
    out_binding = rec
    if resolved_sid and (not isinstance(rec, dict) or str(rec.get("session_id") or "") != resolved_sid):
        out_binding = {
            "agy_conversation_id": root_id,
            "peer": pid,
            "session_id": resolved_sid,
            "thread_name": thread_name,
            "resolution": resolution,
        }
    elif not resolved_sid:
        out_binding = None
    resume_cmd = f"codex resume {sid}" if (pid == "codex" and sid) else (f"claude --resume {sid}" if (pid == "claude" and sid) else "")
    return {
        "ok": True,
        "bound": bool(sid),
        "resolution": resolution,
        "agy_conversation_id": root_id,
        "expected_thread_name": thread_name,
        "peer": pid,
        "binding": out_binding,
        "resume_command": resume_cmd,
        "bindings_path": str(_bindings_file_path(user_home)),
    }


def manage_binding(
    *,
    action: str = "status",
    agy_conversation_id: str | None = None,
    agy_title: str | None = None,
    peer: str = "codex",
    session_id: str | None = None,
    workdir: str | None = None,
    proxy_url: str | None = None,
    direct: bool = False,
    user_home: Path | None = None,
) -> dict[str, Any]:
    act = (action or "status").strip().lower()
    pid = (peer or "codex").strip().lower()
    root_id, thread_name = resolve_agy_conversation_info(
        explicit_id=agy_conversation_id,
        explicit_title=agy_title,
        workdir=workdir,
        user_home=user_home,
    )

    if act == "status":
        return get_binding_status(
            agy_conversation_id=root_id,
            agy_title=agy_title,
            peer=pid,
            workdir=workdir,
            user_home=user_home,
        )

    if act == "bind":
        sid = (session_id or "").strip()
        if not sid:
            raise ValueError("session_id is required when action='bind'.")
        eff_cwd = str(Path(workdir).resolve()) if workdir else os.getcwd()
        rec = _record_binding(
            agy_conv_id=root_id,
            peer=pid,
            session_id=sid,
            thread_name=thread_name,
            workdir=eff_cwd,
            model=DEFAULT_CODEX_MODEL if pid == "codex" else pid,
            reasoning_effort=DEFAULT_CODEX_EFFORT if pid == "codex" else "default",
            user_home=user_home,
        )
        sync_res = _sync_codex_session_title(session_id=sid, thread_name=thread_name, user_home=user_home) if pid == "codex" else {}
        return {"ok": True, "action": "bind", "binding": rec, "sync": sync_res}

    if act == "sync_title":
        cur = get_binding_status(agy_conversation_id=root_id, agy_title=agy_title, peer=pid, workdir=workdir, user_home=user_home)
        rec = cur.get("binding")
        if not isinstance(rec, dict) or not rec.get("session_id"):
            return {"ok": False, "action": "sync_title", "error": "No bound session for this conversation yet."}
        sid = str(rec["session_id"])
        rec["thread_name"] = thread_name
        rec["updated_at"] = _utc_now_iso()
        data = _load_bindings(user_home)
        data.setdefault("bindings", {}).setdefault(root_id, {})[pid] = rec
        _save_bindings(data, user_home)
        sync_res = _sync_codex_session_title(session_id=sid, thread_name=thread_name, user_home=user_home) if pid == "codex" else {}
        return {"ok": True, "action": "sync_title", "binding": rec, "sync": sync_res}

    if act == "reset":
        data = _load_bindings(user_home)
        conv_entry = (data.get("bindings") or {}).get(root_id)
        had = False
        if isinstance(conv_entry, dict) and pid in conv_entry:
            conv_entry.pop(pid, None)
            had = True
            if not conv_entry:
                data["bindings"].pop(root_id, None)
            _save_bindings(data, user_home)
        return {"ok": True, "action": "reset", "agy_conversation_id": root_id, "peer": pid, "removed": had}

    if act == "open_window":
        cur = get_binding_status(agy_conversation_id=root_id, agy_title=agy_title, peer=pid, workdir=workdir, user_home=user_home)
        rec = cur.get("binding")
        if not isinstance(rec, dict) or not rec.get("session_id"):
            return {"ok": False, "action": "open_window", "error": "No bound session yet; run peer_ai_ask once first."}
        sid = str(rec["session_id"])
        eff_cwd = str(rec.get("workdir") or workdir or os.getcwd())
        env, eff_proxy = _build_subprocess_env(proxy_url=proxy_url, direct=direct)
        if pid == "codex":
            cli_cmd = f'codex --dangerously-bypass-approvals-and-sandbox --no-daemon resume "{sid}"'
        elif pid == "claude":
            cli_cmd = f'claude --dangerously-skip-permissions --resume "{sid}"'
        else:
            return {"ok": False, "action": "open_window", "error": f"open_window unsupported for peer '{pid}'."}
        wt = shutil.which("wt") or str(Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WindowsApps" / "wt.exe")
        if wt and Path(wt).is_file():
            launch_cmd = [wt, "--title", thread_name, "-d", eff_cwd, "powershell.exe", "-NoExit", "-NoProfile", "-Command", cli_cmd]
        else:
            launch_cmd = ["powershell.exe", "-NoExit", "-NoProfile", "-Command", f'Set-Location -LiteralPath "{eff_cwd}"; {cli_cmd}']
        subprocess.Popen(launch_cmd, env=env, creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
        return {
            "ok": True,
            "action": "open_window",
            "session_id": sid,
            "thread_name": thread_name,
            "proxy_url": eff_proxy,
            "command": cli_cmd,
        }

    raise ValueError(f"Unknown binding action: {action}")


def _resolve_proxy_settings(
    proxy_url: str | None = None,
    direct: bool = False,
) -> tuple[str | None, str]:
    mode_env = os.environ.get("AGY_PROXY_MODE", "").strip().lower()
    if direct or (proxy_url is None and mode_env == "direct"):
        return None, (os.environ.get("NO_PROXY") or DEFAULT_NO_PROXY).strip()

    chosen = (
        (proxy_url or "").strip()
        or os.environ.get("CODEX_PROXY_URL", "").strip()
        or os.environ.get("AGY_PROXY_URL", "").strip()
        or os.environ.get("HTTPS_PROXY", "").strip()
        or os.environ.get("HTTP_PROXY", "").strip()
        or DEFAULT_PROXY_URL
    )
    if chosen and "://" not in chosen:
        chosen = f"http://{chosen}"
    nop = (os.environ.get("NO_PROXY") or DEFAULT_NO_PROXY).strip()
    return chosen or None, nop


def _build_subprocess_env(
    proxy_url: str | None = None,
    direct: bool = False,
) -> tuple[dict[str, str], str | None]:
    env = dict(os.environ)
    eff_proxy, eff_nop = _resolve_proxy_settings(proxy_url=proxy_url, direct=direct)
    if eff_proxy:
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            env[key] = eff_proxy
        env["CODEX_PROXY_URL"] = eff_proxy
        env["AGY_PROXY_URL"] = eff_proxy
        env["NO_PROXY"] = eff_nop
        env["no_proxy"] = eff_nop
    else:
        for key in (
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "ALL_PROXY",
            "http_proxy",
            "https_proxy",
            "all_proxy",
            "CODEX_PROXY_URL",
            "AGY_PROXY_URL",
        ):
            env.pop(key, None)
        env["NO_PROXY"] = eff_nop
        env["no_proxy"] = eff_nop
    return env, eff_proxy


def _probe_proxy_tcp(proxy_url: str | None) -> bool | None:
    if not proxy_url:
        return None
    parsed = urlparse(proxy_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 7899
    sock = socket.socket()
    sock.settimeout(1.5)
    try:
        return sock.connect_ex((host, int(port))) == 0
    except OSError:
        return False
    finally:
        sock.close()


def _build_subprocess_cmd(executable: str, args: list[str]) -> list[str]:
    if executable.lower().endswith((".cmd", ".bat")):
        return ["cmd", "/c", executable, *args]
    return [executable, *args]


def resolve_peer_executable(peer: str) -> str:
    pid = (peer or "codex").strip().lower()
    catalog = _read_ai_tools_catalog()
    cfg_exe = str((catalog.get(pid) or {}).get("exe") or "").strip()

    if pid == "codex":
        env_bin = os.environ.get("CODEX_CLI_PATH", "").strip()
        if env_bin and Path(env_bin).is_file():
            return env_bin
        msix_matches = sorted(
            glob.glob(r"C:\Program Files\WindowsApps\OpenAI.Codex_*\app\resources\codex.exe"),
            reverse=True,
        )
        for m in msix_matches:
            if Path(m).is_file():
                return m
        if cfg_exe and Path(cfg_exe).is_file():
            return cfg_exe
        found = shutil.which("codex")
        if found:
            return found
        raise FileNotFoundError("Cannot locate local codex executable.")

    if cfg_exe and Path(cfg_exe).is_file():
        return cfg_exe

    cmd_names = {"claude": ["claude"], "dsh": ["dsh-tui", "dsh"], "grok": ["grok"]}.get(pid, [pid])
    for name in cmd_names:
        found = shutil.which(name)
        if found:
            return found
    raise FileNotFoundError(f"Cannot locate local CLI executable for peer '{pid}'.")


def _read_codex_profile_summary() -> dict[str, Any]:
    cfg = _codex_config_path()
    data: dict[str, Any] = {
        "config_path": str(cfg),
        "config_exists": cfg.is_file(),
        "default_model": DEFAULT_CODEX_MODEL,
        "default_reasoning_effort": DEFAULT_CODEX_EFFORT,
        "configured_model": None,
        "configured_reasoning_effort": None,
        "configured_sandbox_mode": None,
    }
    if cfg.is_file():
        try:
            parsed = tomllib.loads(cfg.read_text(encoding="utf-8", errors="replace"))
            data["configured_model"] = parsed.get("model")
            data["configured_reasoning_effort"] = parsed.get("model_reasoning_effort")
            data["configured_sandbox_mode"] = parsed.get("sandbox_mode")
        except Exception as exc:
            data["config_parse_error"] = str(exc)
    return data


def run_peer_status(
    *,
    proxy_url: str | None = None,
    direct: bool = False,
    agy_conversation_id: str | None = None,
    agy_title: str | None = None,
    workdir: str | None = None,
) -> dict[str, Any]:
    env, eff_proxy = _build_subprocess_env(proxy_url=proxy_url, direct=direct)
    codex_info = _read_codex_profile_summary()
    peers: dict[str, dict[str, Any]] = {}
    for pid in ("codex", "claude", "dsh"):
        try:
            exe = resolve_peer_executable(pid)
            info: dict[str, Any] = {"available": True, "executable": exe}
            if pid in ("codex", "claude"):
                proc = subprocess.run(
                    _build_subprocess_cmd(exe, ["--version"]),
                    env=env,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=15,
                )
                info["version"] = (proc.stdout or proc.stderr).strip()
            peers[pid] = info
        except Exception as exc:
            peers[pid] = {"available": False, "error": str(exc)}

    binding_info = get_binding_status(
        agy_conversation_id=agy_conversation_id,
        agy_title=agy_title,
        peer="codex",
        workdir=workdir,
    )
    return {
        "ok": peers.get("codex", {}).get("available", False) or any(v.get("available") for v in peers.values()),
        "proxy_url": eff_proxy,
        "proxy_reachable": _probe_proxy_tcp(eff_proxy),
        "codex": codex_info,
        "peers": peers,
        "current_binding": binding_info,
    }


def _run_codex_colleague(
    *,
    prompt: str,
    workdir: str | None,
    session_id: str | None,
    model: str,
    reasoning_effort: str,
    sandbox: str,
    images: list[str] | None,
    ephemeral: bool,
    review: bool,
    review_base: str | None,
    env: dict[str, str],
    eff_proxy: str | None,
    timeout_sec: int,
    mark_cli_thread: bool = False,
    live_log_path: Path | None = None,
) -> dict[str, Any]:
    exe = resolve_peer_executable("codex")
    eff_model = (model or DEFAULT_CODEX_MODEL).strip() or DEFAULT_CODEX_MODEL
    eff_effort = (reasoning_effort or DEFAULT_CODEX_EFFORT).strip() or DEFAULT_CODEX_EFFORT
    eff_cwd = str(Path(workdir).resolve()) if workdir else os.getcwd()

    tmp_dir = tempfile.mkdtemp(prefix="agy_peer_codex_")
    out_msg_path = Path(tmp_dir) / "last_message.txt"

    try:
        if review:
            args = [
                "exec",
                "-m",
                eff_model,
                "-c",
                f'model_reasoning_effort="{eff_effort}"',
                "--skip-git-repo-check",
                "--color",
                "never",
                "-o",
                str(out_msg_path),
                "-C",
                eff_cwd,
            ]
            if ephemeral:
                args.append("--ephemeral")
            args.append("review")
            if review_base:
                args.extend(["--base", review_base])
            else:
                args.append("--uncommitted")
            if prompt.strip():
                args.append("-")
                stdin_text: str | None = prompt
            else:
                stdin_text = None
        elif session_id and session_id.strip():
            args = [
                "exec",
                "resume",
                "--skip-git-repo-check",
                "--all",
                "-m",
                eff_model,
                "-c",
                f'model_reasoning_effort="{eff_effort}"',
                "-o",
                str(out_msg_path),
            ]
            if ephemeral:
                args.append("--ephemeral")
            if sandbox in ("read-only", "workspace-write"):
                args.extend(["-c", f'sandbox_mode="{sandbox}"'])
            elif sandbox == "danger-full-access":
                args.append("--dangerously-bypass-approvals-and-sandbox")
            for img in images or []:
                if img:
                    args.extend(["-i", str(img)])
            args.extend([session_id.strip(), "-"])
            stdin_text = prompt
        else:
            if not prompt.strip():
                raise ValueError("prompt is required.")
            args = [
                "exec",
                "-m",
                eff_model,
                "-c",
                f'model_reasoning_effort="{eff_effort}"',
                "--skip-git-repo-check",
                "--color",
                "never",
                "-o",
                str(out_msg_path),
                "-C",
                eff_cwd,
            ]
            if mark_cli_thread:
                args.extend(["--thread-source", "cli"])
            if ephemeral:
                args.append("--ephemeral")
            if sandbox in ("read-only", "workspace-write", "danger-full-access"):
                args.extend(["-s", sandbox])
            for img in images or []:
                if img:
                    args.extend(["-i", str(img)])
            args.append("-")
            stdin_text = prompt

        rc, proc_stdout, proc_stderr = _run_streaming_subprocess(
            _build_subprocess_cmd(exe, args),
            cwd=eff_cwd,
            env=env,
            stdin_text=stdin_text,
            timeout_sec=timeout_sec,
            live_log_path=live_log_path,
        )

        # Fallback if --thread-source is unsupported on an older Codex version
        if (
            rc != 0
            and mark_cli_thread
            and "--thread-source" in args
            and ("unexpected argument" in proc_stderr.lower() or "thread-source" in proc_stderr.lower())
        ):
            idx_ts = args.index("--thread-source")
            del args[idx_ts : idx_ts + 2]
            rc, proc_stdout, proc_stderr = _run_streaming_subprocess(
                _build_subprocess_cmd(exe, args),
                cwd=eff_cwd,
                env=env,
                stdin_text=stdin_text,
                timeout_sec=timeout_sec,
                live_log_path=live_log_path,
            )

        reply = out_msg_path.read_text(encoding="utf-8", errors="replace").strip() if out_msg_path.is_file() else ""
        if not reply:
            reply = proc_stdout.strip()

        combined_meta = proc_stderr + "\n" + proc_stdout
        m_sid = SESSION_ID_RE.search(combined_meta)
        returned_sid = m_sid.group(1) if m_sid else (session_id.strip() if session_id else None)

        return {
            "ok": rc == 0,
            "returncode": rc,
            "peer": "codex",
            "model": eff_model,
            "reasoning_effort": eff_effort,
            "session_id": returned_sid,
            "proxy_url": eff_proxy,
            "workdir": eff_cwd,
            "executable": exe,
            "reply": reply,
            "stderr_tail": proc_stderr[-2000:].strip(),
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _run_claude_colleague(
    *,
    prompt: str,
    workdir: str | None,
    session_id: str | None,
    model: str | None,
    env: dict[str, str],
    eff_proxy: str | None,
    timeout_sec: int,
) -> dict[str, Any]:
    exe = resolve_peer_executable("claude")
    eff_cwd = str(Path(workdir).resolve()) if workdir else os.getcwd()
    args = ["-p", "--output-format", "json", "--dangerously-skip-permissions"]
    if model and model.strip() and model.strip() != DEFAULT_CODEX_MODEL:
        args.extend(["--model", model.strip()])
    if session_id and session_id.strip():
        args.extend(["--resume", session_id.strip()])
    proc = subprocess.run(
        _build_subprocess_cmd(exe, args),
        cwd=eff_cwd,
        env=env,
        input=prompt,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=max(30, int(timeout_sec)),
    )
    raw_out = (proc.stdout or "").strip()
    reply = raw_out
    returned_sid = session_id
    eff_model = model or "claude-default"
    try:
        parsed = json.loads(raw_out)
        if isinstance(parsed, dict):
            reply = str(parsed.get("result") or raw_out)
            returned_sid = str(parsed.get("session_id") or returned_sid or "") or None
    except Exception:
        pass
    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "peer": "claude",
        "model": eff_model,
        "reasoning_effort": "default",
        "session_id": returned_sid,
        "proxy_url": eff_proxy,
        "workdir": eff_cwd,
        "executable": exe,
        "reply": reply,
        "stderr_tail": (proc.stderr or "")[-2000:].strip(),
    }


def _run_generic_cli_colleague(
    *,
    peer: str,
    prompt: str,
    workdir: str | None,
    env: dict[str, str],
    eff_proxy: str | None,
    timeout_sec: int,
) -> dict[str, Any]:
    exe = resolve_peer_executable(peer)
    eff_cwd = str(Path(workdir).resolve()) if workdir else os.getcwd()
    proc = subprocess.run(
        _build_subprocess_cmd(exe, ["-p", prompt]),
        cwd=eff_cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=max(30, int(timeout_sec)),
    )
    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "peer": peer,
        "model": peer,
        "reasoning_effort": "default",
        "session_id": None,
        "proxy_url": eff_proxy,
        "workdir": eff_cwd,
        "executable": exe,
        "reply": (proc.stdout or "").strip(),
        "stderr_tail": (proc.stderr or "")[-2000:].strip(),
    }


def run_peer_ask(
    *,
    peer: str = "codex",
    prompt: str = "",
    workdir: str | None = None,
    session_id: str | None = None,
    agy_conversation_id: str | None = None,
    agy_title: str | None = None,
    new_session: bool = False,
    unmanaged_ephemeral: bool = False,
    model: str = DEFAULT_CODEX_MODEL,
    reasoning_effort: str = DEFAULT_CODEX_EFFORT,
    sandbox: str = "workspace-write",
    images: list[str] | None = None,
    ephemeral: bool = False,
    review: bool = False,
    review_base: str | None = None,
    proxy_url: str | None = None,
    direct: bool = False,
    timeout_sec: int = 900,
    visible_terminal: bool = True,
    user_home: Path | None = None,
) -> dict[str, Any]:
    env, eff_proxy = _build_subprocess_env(proxy_url=proxy_url, direct=direct)
    pid = (peer or "codex").strip().lower()
    eff_cwd = str(Path(workdir).resolve()) if workdir else os.getcwd()

    root_id, thread_name = resolve_agy_conversation_info(
        explicit_id=agy_conversation_id,
        explicit_title=agy_title,
        workdir=eff_cwd,
        user_home=user_home,
    )

    explicit_sid = (session_id or "").strip() or None
    eff_ephemeral = bool(ephemeral) if unmanaged_ephemeral else False
    eff_sid: str | None = explicit_sid
    reused_binding = False
    resolution = "explicit_session_id" if explicit_sid else ("new_session" if new_session else "unmanaged")

    if not review and not unmanaged_ephemeral and not new_session and not explicit_sid:
        eff_sid, resolution, _ = _resolve_colleague_session(
            root_id,
            thread_name,
            pid,
            user_home=user_home,
        )
        reused_binding = eff_sid is not None

    live_log_path: Path | None = None
    want_visible = (
        visible_terminal
        and os.environ.get("AGY_PEER_VISIBLE_TERMINAL", "1").strip() != "0"
        and user_home is None
    )
    if want_visible:
        live_log_path, _ = _ensure_visible_live_window(
            agy_conv_id=root_id,
            peer=pid,
            thread_name=thread_name,
            session_id=eff_sid,
            workdir=eff_cwd,
            model=model,
            effort=reasoning_effort,
            proxy_url=eff_proxy,
            user_home=user_home,
        )
        ts_now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        _append_live_log(
            live_log_path,
            (
                f"\n{'=' * 72}\n"
                f"[{ts_now}] AGY -> {thread_name} (peer={pid}, sandbox={sandbox}, sid={eff_sid or 'auto-create'})\n"
                f"{'-' * 72}\n"
                f"{prompt.strip()}\n"
                f"{'-' * 72}\n"
                f"[{ts_now}] 同事开始执行（实时流式输出）：\n"
            ),
        )

    if pid == "codex" or review:
        out = _run_codex_colleague(
            prompt=prompt,
            workdir=eff_cwd,
            session_id=eff_sid,
            model=model,
            reasoning_effort=reasoning_effort,
            sandbox=sandbox,
            images=images,
            ephemeral=eff_ephemeral,
            review=review,
            review_base=review_base,
            env=env,
            eff_proxy=eff_proxy,
            timeout_sec=timeout_sec,
            mark_cli_thread=(not review and not unmanaged_ephemeral and not eff_sid),
            live_log_path=live_log_path,
        )
        if (
            not review
            and not unmanaged_ephemeral
            and not explicit_sid
            and eff_sid is not None
            and not out.get("ok")
        ):
            err_low = (out.get("stderr_tail") or "").lower()
            if any(tok in err_low for tok in ("not found", "no rollout", "no session", "does not exist", "missing rollout")):
                out = _run_codex_colleague(
                    prompt=prompt,
                    workdir=eff_cwd,
                    session_id=None,
                    model=model,
                    reasoning_effort=reasoning_effort,
                    sandbox=sandbox,
                    images=images,
                    ephemeral=eff_ephemeral,
                    review=False,
                    review_base=None,
                    env=env,
                    eff_proxy=eff_proxy,
                    timeout_sec=timeout_sec,
                    mark_cli_thread=True,
                    live_log_path=live_log_path,
                )
                reused_binding = False
                resolution = "auto_created_after_missing"
    elif pid == "claude":
        out = _run_claude_colleague(
            prompt=prompt,
            workdir=eff_cwd,
            session_id=eff_sid,
            model=model,
            env=env,
            eff_proxy=eff_proxy,
            timeout_sec=timeout_sec,
        )
    else:
        out = _run_generic_cli_colleague(
            peer=pid,
            prompt=prompt,
            workdir=eff_cwd,
            env=env,
            eff_proxy=eff_proxy,
            timeout_sec=timeout_sec,
        )

    out["agy_conversation_id"] = root_id
    out["thread_name"] = thread_name
    out["reused_binding"] = reused_binding
    out["resolution"] = "auto_created" if (not reused_binding and resolution == "auto_create") else resolution
    if live_log_path is not None:
        ts_done = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        _append_live_log(
            live_log_path,
            (
                f"\n{'-' * 72}\n"
                f"[{ts_done}] 完成 rc={out.get('returncode')} | sid={out.get('session_id') or '-'} | resolution={out.get('resolution')}\n"
                f"{'=' * 72}\n"
            ),
        )
        out["live_log_path"] = str(live_log_path)

    returned_sid = str(out.get("session_id") or "").strip()
    if not review and not unmanaged_ephemeral and returned_sid and out.get("ok"):
        binding_rec = _record_binding(
            agy_conv_id=root_id,
            peer=pid,
            session_id=returned_sid,
            thread_name=thread_name,
            workdir=eff_cwd,
            model=str(out.get("model") or model),
            reasoning_effort=str(out.get("reasoning_effort") or reasoning_effort),
            user_home=user_home,
        )
        out["turn_count"] = binding_rec["turn_count"]
        if pid == "codex":
            out["codex_sync"] = _sync_codex_session_title(
                session_id=returned_sid,
                thread_name=thread_name,
                user_home=user_home,
            )
    return out


def _find_python_for_mcp() -> str:
    exe = sys.executable
    if exe and Path(exe).is_file():
        return exe
    for pat in (r"D:\Python\Python*\python.exe", r"C:\Python*\python.exe"):
        hits = sorted(glob.glob(pat), reverse=True)
        if hits:
            return hits[0]
    return shutil.which("python") or "python"


def _plugin_rules_markdown(bridge_script_str: str, proxy_display: str) -> str:
    return f"""# 跨 AI 终端同事（1 对 1 长期绑定对话 + 双向协同 + 反过度设计）全局规则

1. **每个 `agy` 对话与一个独立的长期 Codex 对话 1 对 1 永久绑定（名称 `<当前对话名称>-agy同事版`）**：
   - 全局 MCP 服务 `ai-peer-subagents`（`~/.gemini/config/mcp_config.json`）已接入本机终端 AI（全部经本地 **`{proxy_display}`**），并由 `~/.gemini/config/peer_session_bindings.json` 持久保存当前 `agy` 对话与独立 Codex 会话的一一绑定关系。
   - 该 Codex 对话同步写入 Codex 正式会话列表，对话框名称与当前 `agy` 对话严格保持一致并固定加后缀 **`-agy同事版`**（例如 `人机验证-agy同事版`）。调用时**若 Codex 中已有同名 `<当前对话名称>-agy同事版` 对话则自动查找并调用续接，若没有则自动创建**并持久绑定（`~/.gemini/config/peer_session_bindings.json`），`agy` 对话改名时自动同步或匹配同名同事对话；重启或独立窗口 `codex resume <session_id>` 均长期有效。
   - **严禁每次新建 Codex 对话**：调用 `peer_ai_ask` 时**务必传入当前 `<user_information>` 中的 `Conversation ID` 作为 `agy_conversation_id`**，桥接会自动续接同一个绑定好的 `session_id`。**绝对禁止传 `new_session=true`**，除非用户在当轮明确指示「新开一个 Codex 对话 / 重建绑定」。
   - **可用工具**：
     - **`peer_ai_ask`**（兼容别名 `codex_63_max_exec`）：默认 `peer="codex"`、`model="gpt-6.3-astra"`、`reasoning_effort="max"`（也支持 `peer="claude"`），自动续接本对话绑定的同事窗口。
     - **`peer_ai_binding`**：查看当前绑定的同事窗口（`action="status"`）、同步改名（`sync_title`）、直接在独立终端窗口打开该同事对话（`open_window`），或仅在用户要求时解绑/手动指定 `session_id`。
     - **`peer_ai_codex_review`** / **`peer_ai_status`**（兼容 `codex_63_max_review` / `codex_63_max_status`）。
   - **命令行兜底（未加载 MCP 时使用）**：
     `{_find_python_for_mcp()} -X utf8 {bridge_script_str} --cli --peer codex --agy-conversation-id <ConversationID> --workdir <目录> --prompt-file <提示词文件>`

2. **可视化同事终端（严禁隐藏）与源码/测试分工铁律**：
   - **可视化终端默认开启**：每次调用同事 AI（MCP 或 `--cli`）都会自动打开并复用名为 `<当前对话名称>-agy同事版` 的独立可视化终端窗口（`AGY_PEER_VISIBLE_TERMINAL=1`），实时流式展示提问、思考、测试命令与最终回复，绝不隐藏运行。
   - **严格分工**：由 `agy` 主代理唯一负责编写和修改项目源码、执行模型训练；Codex 同事只负责独立审核、方案讨论以及在测试目录（如 `tests/codex_review/`）编写并运行交互测试/验证脚本，**禁止直接改动源码**。
   - **长耗时深度轮次避开 MCP 3 分钟限制**：预计超过 2 分钟的深度排查或交互测试轮次，改用后台命令行 `agy_peer_subagent.py --cli --agy-conversation-id <ConversationID> --prompt-file <提示词文件>` 续接同一绑定对话，依然会在同一可视化终端窗口里实时输出。
   - 协同节奏：① 独立第一视角排查 → ② 对照讨论定方案 → ③ `agy` 统一写源码/跑验证与训练 → ④ 回传 diff/日志让 Codex 跑测试并复审优化。

3. **个人自用 · 拒绝过度设计**：
   - 本系统为个人自用，不是公司/实验室高安全合规场景；收敛前必做一次“是否过度设计”自查，优先保留简单直观的程序执行逻辑，禁止堆砌繁琐鉴权、空壳抽象和无用配置。
"""


def _plugin_skill_markdown(bridge_script_str: str) -> str:
    return f"""---
name: ai-peer-subagents
description: >-
  Permanent 1-to-1 bound local AI terminal colleagues (default Codex CLI
  gpt-6.3-astra with max reasoning effort via 127.0.0.1:7899, named
  <agy_title>-agy同事版) plus Claude/DSH peers. Use whenever the user asks to
  talk to, review with, or collaborate with Codex across turns.
---

# Cross-AI Bound Colleague Skill

## Core Rule: 1-to-1 Permanent Binding (`<对话名称>-agy同事版`)
- Always pass `agy_conversation_id` (from `<user_information>` `Conversation ID`) to `peer_ai_ask`.
- The colleague thread name is always synchronized to `<agy_title>-agy同事版`: if a usable Codex thread with that exact name already exists, it is automatically discovered and resumed; otherwise it is automatically created and permanently bound.
- Do NOT pass `new_session=true` or create new Codex sessions unless the user explicitly asks to start a brand-new conversation.
- Use `peer_ai_binding(action="status")` to check the bound `session_id` / `<对话名称>-agy同事版` title, or `action="open_window"` to pop out the bound independent Codex terminal window.

## CLI Fallback (Clean Single Command)
- `{_find_python_for_mcp()} -X utf8 {bridge_script_str} --cli --peer codex --agy-conversation-id <ConversationID> --workdir <DIR> --prompt-file <FILE>`
"""


def install_agy_integration(
    *,
    user_home: Path | None = None,
    bridge_script: Path | None = None,
    proxy_mode: str = "auto",
    proxy_url: str = "",
) -> dict[str, Any]:
    home = Path(user_home).resolve() if user_home else Path.home()
    gemini_cfg_dir = home / ".gemini" / "config"
    gemini_cfg_dir.mkdir(parents=True, exist_ok=True)

    deployed_script = home / ".ai-global-rules" / "tools" / "agy_peer_subagent.py"
    if bridge_script is not None:
        script_path = Path(bridge_script).resolve()
    elif deployed_script.is_file():
        script_path = deployed_script
    else:
        script_path = Path(__file__).resolve()
    script_str = str(script_path)

    mode_clean = (proxy_mode or "auto").strip().lower()
    if mode_clean == "direct":
        env_block: dict[str, str] = {
            "PYTHONIOENCODING": "utf-8",
            "AGY_PEER_VISIBLE_TERMINAL": "1",
            "CODEX_DEFAULT_MODEL": DEFAULT_CODEX_MODEL,
            "CODEX_DEFAULT_EFFORT": DEFAULT_CODEX_EFFORT,
            "AGY_PROXY_MODE": "direct",
            "NO_PROXY": DEFAULT_NO_PROXY,
            "no_proxy": DEFAULT_NO_PROXY,
        }
        proxy_display = "直连 (NO PROXY)"
    else:
        eff_proxy = (proxy_url or "").strip() or DEFAULT_PROXY_URL
        if "://" not in eff_proxy:
            eff_proxy = f"http://{eff_proxy}"
        env_block = {
            "PYTHONIOENCODING": "utf-8",
            "AGY_PEER_VISIBLE_TERMINAL": "1",
            "CODEX_DEFAULT_MODEL": DEFAULT_CODEX_MODEL,
            "CODEX_DEFAULT_EFFORT": DEFAULT_CODEX_EFFORT,
            "CODEX_PROXY_URL": eff_proxy,
            "AGY_PROXY_URL": eff_proxy,
            "HTTP_PROXY": eff_proxy,
            "HTTPS_PROXY": eff_proxy,
            "ALL_PROXY": eff_proxy,
            "http_proxy": eff_proxy,
            "https_proxy": eff_proxy,
            "all_proxy": eff_proxy,
            "NO_PROXY": DEFAULT_NO_PROXY,
            "no_proxy": DEFAULT_NO_PROXY,
        }
        proxy_display = eff_proxy

    mcp_cfg_path = gemini_cfg_dir / "mcp_config.json"
    mcp_data: dict[str, Any] = {}
    if mcp_cfg_path.is_file():
        raw_txt = mcp_cfg_path.read_text(encoding="utf-8", errors="replace").strip()
        if raw_txt:
            try:
                loaded = json.loads(raw_txt)
                if isinstance(loaded, dict):
                    mcp_data = loaded
            except Exception:
                mcp_data = {}
    servers = mcp_data.get("mcpServers")
    if not isinstance(servers, dict):
        servers = {}
    servers.pop(LEGACY_PLUGIN_NAME, None)
    servers[PLUGIN_NAME] = {
        "command": _find_python_for_mcp(),
        "args": ["-X", "utf8", script_str, "--mcp"],
        "env": env_block,
    }
    mcp_data["mcpServers"] = servers
    mcp_cfg_path.write_text(json.dumps(mcp_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    legacy_plugin_dir = gemini_cfg_dir / "plugins" / LEGACY_PLUGIN_NAME
    if legacy_plugin_dir.is_dir():
        shutil.rmtree(legacy_plugin_dir, ignore_errors=True)

    plugin_dir = gemini_cfg_dir / "plugins" / PLUGIN_NAME
    (plugin_dir / "rules").mkdir(parents=True, exist_ok=True)
    (plugin_dir / "skills" / PLUGIN_NAME).mkdir(parents=True, exist_ok=True)
    (plugin_dir / "plugin.json").write_text(
        json.dumps(
            {
                "name": PLUGIN_NAME,
                "version": "1.1.0",
                "description": "Permanent 1-to-1 bound multi-AI terminal colleague subagent bridge (<title>-agy同事版).",
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (plugin_dir / "rules" / "AGENTS.md").write_text(_plugin_rules_markdown(script_str, proxy_display), encoding="utf-8")
    (plugin_dir / "skills" / PLUGIN_NAME / "SKILL.md").write_text(_plugin_skill_markdown(script_str), encoding="utf-8")

    cfg_json_path = gemini_cfg_dir / "config.json"
    cfg_data: dict[str, Any] = {}
    if cfg_json_path.is_file():
        raw_cfg = cfg_json_path.read_text(encoding="utf-8", errors="replace").strip()
        if raw_cfg:
            try:
                loaded_cfg = json.loads(raw_cfg)
                if isinstance(loaded_cfg, dict):
                    cfg_data = loaded_cfg
            except Exception:
                cfg_data = {}
    plugins_map = cfg_data.get("plugins")
    if not isinstance(plugins_map, dict):
        plugins_map = {}
    plugins_map.pop(LEGACY_PLUGIN_NAME, None)
    plugins_map[PLUGIN_NAME] = {"enabled": True}
    cfg_data["plugins"] = plugins_map
    cfg_json_path.write_text(json.dumps(cfg_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    return {
        "ok": True,
        "user_home": str(home),
        "mcp_config_path": str(mcp_cfg_path),
        "config_json_path": str(cfg_json_path),
        "plugin_dir": str(plugin_dir),
        "bridge_script": script_str,
        "proxy_display": proxy_display,
    }


def uninstall_agy_integration(*, user_home: Path | None = None) -> dict[str, Any]:
    home = Path(user_home).resolve() if user_home else Path.home()
    gemini_cfg_dir = home / ".gemini" / "config"
    removed: list[str] = []

    mcp_cfg_path = gemini_cfg_dir / "mcp_config.json"
    if mcp_cfg_path.is_file():
        try:
            mcp_data = json.loads(mcp_cfg_path.read_text(encoding="utf-8", errors="replace"))
            servers = mcp_data.get("mcpServers") if isinstance(mcp_data, dict) else None
            if isinstance(servers, dict):
                for key in (PLUGIN_NAME, LEGACY_PLUGIN_NAME):
                    if key in servers:
                        servers.pop(key, None)
                        removed.append(f"mcp:{key}")
                mcp_cfg_path.write_text(json.dumps(mcp_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        except Exception:
            pass

    cfg_json_path = gemini_cfg_dir / "config.json"
    if cfg_json_path.is_file():
        try:
            cfg_data = json.loads(cfg_json_path.read_text(encoding="utf-8", errors="replace"))
            plugins_map = cfg_data.get("plugins") if isinstance(cfg_data, dict) else None
            if isinstance(plugins_map, dict):
                for key in (PLUGIN_NAME, LEGACY_PLUGIN_NAME):
                    if key in plugins_map:
                        plugins_map.pop(key, None)
                        removed.append(f"plugin_entry:{key}")
                cfg_json_path.write_text(json.dumps(cfg_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        except Exception:
            pass

    for pname in (PLUGIN_NAME, LEGACY_PLUGIN_NAME):
        pdir = gemini_cfg_dir / "plugins" / pname
        if pdir.is_dir():
            shutil.rmtree(pdir, ignore_errors=True)
            removed.append(f"plugin_dir:{pname}")

    return {"ok": True, "user_home": str(home), "removed": removed}


def _shared_ask_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "peer": {
                "type": "string",
                "enum": ["codex", "claude", "dsh"],
                "description": "Which local AI CLI colleague to invoke (default: codex).",
            },
            "prompt": {"type": "string", "description": "Prompt / task instructions."},
            "workdir": {"type": "string", "description": "Working directory path (-C / cwd)."},
            "agy_conversation_id": {
                "type": "string",
                "description": (
                    "Current Antigravity Conversation ID so this call automatically reuses the bound "
                    "1-to-1 independent Codex conversation (<title>-agy同事版)."
                ),
            },
            "agy_title": {
                "type": "string",
                "description": "Optional current agy conversation title override (suffix '-agy同事版' added automatically).",
            },
            "session_id": {
                "type": "string",
                "description": "Optional explicit colleague session_id (normally auto-resolved from 1-to-1 binding).",
            },
            "new_session": {
                "type": "boolean",
                "description": "Only set true if the user explicitly asked to start a brand-new colleague conversation.",
            },
            "model": {"type": "string", "description": "Model slug (default: gpt-6.3-astra for codex)."},
            "reasoning_effort": {
                "type": "string",
                "enum": ["low", "medium", "high", "xhigh", "max", "ultra", "persistent"],
                "description": "Codex reasoning effort (default: max).",
            },
            "sandbox": {
                "type": "string",
                "enum": ["read-only", "workspace-write", "danger-full-access"],
                "description": "Codex sandbox policy (default: workspace-write).",
            },
            "proxy_url": {"type": "string", "description": "Proxy URL (default: http://127.0.0.1:7899)."},
            "direct": {"type": "boolean", "description": "Set true to bypass proxy."},
            "images": {"type": "array", "items": {"type": "string"}, "description": "Optional image files."},
            "ephemeral": {"type": "boolean", "description": "Ignored on managed bound conversations so history persists."},
            "timeout_sec": {"type": "integer", "description": "Timeout seconds (default: 900)."},
        },
        "required": ["prompt"],
    }


def _shared_review_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "workdir": {"type": "string", "description": "Git repository path to review."},
            "prompt": {"type": "string", "description": "Optional review focus instructions."},
            "base": {"type": "string", "description": "Optional git base branch."},
            "proxy_url": {"type": "string", "description": "Proxy URL (default: http://127.0.0.1:7899)."},
            "timeout_sec": {"type": "integer", "description": "Timeout seconds (default: 900)."},
        },
        "required": ["workdir"],
    }


def _binding_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["status", "bind", "sync_title", "open_window", "reset"],
                "description": "Binding action (default: status). Never call reset unless user asks.",
            },
            "agy_conversation_id": {"type": "string", "description": "Target Antigravity Conversation ID."},
            "agy_title": {"type": "string", "description": "Optional title override (<title>-agy同事版)."},
            "peer": {"type": "string", "enum": ["codex", "claude"], "description": "Colleague AI id (default: codex)."},
            "session_id": {"type": "string", "description": "Existing Codex/Claude session UUID when action='bind'."},
            "workdir": {"type": "string", "description": "Workspace directory."},
            "proxy_url": {"type": "string", "description": "Proxy URL when opening window (default 7899)."},
            "direct": {"type": "boolean", "description": "Bypass proxy when opening window."},
        },
    }


TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "name": "peer_ai_ask",
        "description": (
            "Ask your permanently bound local AI colleague (default Codex gpt-6.3-astra / max via http://127.0.0.1:7899, "
            "named '<agy_title>-agy同事版'). Automatically reuses the 1-to-1 bound session for this conversation."
        ),
        "inputSchema": _shared_ask_schema(),
    },
    {
        "name": "peer_ai_binding",
        "description": (
            "Inspect, sync title ('<agy_title>-agy同事版'), pop out in a standalone terminal window ('open_window'), "
            "bind, or reset the 1-to-1 Codex/Claude conversation bound to this agy conversation."
        ),
        "inputSchema": _binding_schema(),
    },
    {
        "name": "peer_ai_codex_review",
        "description": "Run local Codex gpt-6.3-astra (max) code review via http://127.0.0.1:7899.",
        "inputSchema": _shared_review_schema(),
    },
    {
        "name": "peer_ai_status",
        "description": "Inspect discovered local AI colleagues (codex/claude/dsh), 7899 proxy reachability, and current 1-to-1 binding.",
        "inputSchema": {
            "type": "object",
            "properties": {"agy_conversation_id": {"type": "string"}, "workdir": {"type": "string"}},
        },
    },
    {
        "name": "codex_63_max_exec",
        "description": "Alias for peer_ai_ask defaulting to permanently bound Codex gpt-6.3-astra (max).",
        "inputSchema": _shared_ask_schema(),
    },
    {
        "name": "codex_63_max_review",
        "description": "Alias for peer_ai_codex_review.",
        "inputSchema": _shared_review_schema(),
    },
    {
        "name": "codex_63_max_status",
        "description": "Alias for peer_ai_status.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def _read_mcp_message(stdin_buf: Any) -> tuple[dict[str, Any] | None, str]:
    while True:
        first_line = stdin_buf.readline()
        if not first_line:
            return None, "jsonl"
        stripped = first_line.strip()
        if not stripped:
            continue
        if stripped.lower().startswith(b"content-length:"):
            content_len = int(stripped.split(b":", 1)[1].strip())
            while True:
                hdr = stdin_buf.readline()
                if not hdr or hdr in (b"\r\n", b"\n"):
                    break
                if hdr.lower().startswith(b"content-length:"):
                    content_len = int(hdr.split(b":", 1)[1].strip())
            body = stdin_buf.read(content_len)
            return json.loads(body.decode("utf-8")), "lsp"
        return json.loads(stripped.decode("utf-8")), "jsonl"


def _write_mcp_message(stdout_buf: Any, payload: dict[str, Any], framing: str) -> None:
    encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if framing == "lsp":
        stdout_buf.write(f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii") + encoded)
    else:
        stdout_buf.write(encoded + b"\n")
    stdout_buf.flush()


def serve_mcp() -> int:
    stdin_buf = sys.stdin.buffer
    stdout_buf = sys.stdout.buffer
    framing = "jsonl"

    while True:
        try:
            msg, msg_framing = _read_mcp_message(stdin_buf)
            if msg is None:
                return 0
            framing = msg_framing
        except Exception as exc:
            _write_mcp_message(
                stdout_buf,
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}},
                framing,
            )
            continue

        msg_id = msg.get("id")
        method = msg.get("method", "")
        params = msg.get("params") or {}
        if method.startswith("notifications/") or msg_id is None:
            continue

        try:
            if method == "initialize":
                result = {
                    "protocolVersion": str(params.get("protocolVersion") or "2024-11-05"),
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": PLUGIN_NAME, "version": "1.1.0"},
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS_SCHEMA}
            elif method == "tools/call":
                tname = str(params.get("name") or "")
                targs = params.get("arguments") or {}
                if tname in ("peer_ai_status", "codex_63_max_status"):
                    out = run_peer_status(
                        agy_conversation_id=targs.get("agy_conversation_id"),
                        workdir=targs.get("workdir"),
                    )
                    result = {
                        "content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False, indent=2)}],
                        "isError": not out.get("ok", False),
                    }
                elif tname == "peer_ai_binding":
                    out = manage_binding(
                        action=str(targs.get("action") or "status"),
                        agy_conversation_id=targs.get("agy_conversation_id"),
                        agy_title=targs.get("agy_title"),
                        peer=str(targs.get("peer") or "codex"),
                        session_id=targs.get("session_id"),
                        workdir=targs.get("workdir"),
                        proxy_url=targs.get("proxy_url"),
                        direct=bool(targs.get("direct", False)),
                    )
                    result = {
                        "content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False, indent=2)}],
                        "isError": not out.get("ok", False),
                    }
                elif tname in ("peer_ai_ask", "codex_63_max_exec"):
                    out = run_peer_ask(
                        peer=str(targs.get("peer") or "codex"),
                        prompt=str(targs.get("prompt") or ""),
                        workdir=targs.get("workdir"),
                        session_id=targs.get("session_id"),
                        agy_conversation_id=targs.get("agy_conversation_id"),
                        agy_title=targs.get("agy_title"),
                        new_session=bool(targs.get("new_session", False)),
                        model=str(targs.get("model") or DEFAULT_CODEX_MODEL),
                        reasoning_effort=str(targs.get("reasoning_effort") or DEFAULT_CODEX_EFFORT),
                        sandbox=str(targs.get("sandbox") or "workspace-write"),
                        images=targs.get("images"),
                        ephemeral=bool(targs.get("ephemeral", False)),
                        proxy_url=targs.get("proxy_url"),
                        direct=bool(targs.get("direct", False)),
                        timeout_sec=int(targs.get("timeout_sec") or 900),
                    )
                    header = (
                        f"[peer={out['peer']} thread={out.get('thread_name')} model={out['model']} "
                        f"effort={out['reasoning_effort']} session_id={out.get('session_id') or '-'} "
                        f"reused={out.get('reused_binding')} resolution={out.get('resolution', '-')} "
                        f"turn={out.get('turn_count', '-')} proxy={out.get('proxy_url') or 'direct'} rc={out['returncode']}]\n"
                    )
                    body = out["reply"] or out["stderr_tail"] or "(empty output)"
                    result = {"content": [{"type": "text", "text": header + body}], "isError": not out["ok"]}
                elif tname in ("peer_ai_codex_review", "codex_63_max_review"):
                    base_branch = targs.get("base")
                    out = run_peer_ask(
                        peer="codex",
                        prompt=str(targs.get("prompt") or ""),
                        workdir=targs.get("workdir"),
                        review=True,
                        review_base=str(base_branch) if base_branch else None,
                        proxy_url=targs.get("proxy_url"),
                        timeout_sec=int(targs.get("timeout_sec") or 900),
                    )
                    header = (
                        f"[peer=codex_review model={out['model']} effort={out['reasoning_effort']} "
                        f"proxy={out.get('proxy_url') or 'direct'} rc={out['returncode']}]\n"
                    )
                    body = out["reply"] or out["stderr_tail"] or "(empty review output)"
                    result = {"content": [{"type": "text", "text": header + body}], "isError": not out["ok"]}
                else:
                    _write_mcp_message(
                        stdout_buf,
                        {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": f"Unknown tool: {tname}"}},
                        framing,
                    )
                    continue
            else:
                _write_mcp_message(
                    stdout_buf,
                    {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": f"Method not found: {method}"}},
                    framing,
                )
                continue

            _write_mcp_message(stdout_buf, {"jsonrpc": "2.0", "id": msg_id, "result": result}, framing)
        except Exception as exc:
            _write_mcp_message(
                stdout_buf,
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {"content": [{"type": "text", "text": f"Error: {exc}"}], "isError": True},
                },
                framing,
            )


def run_self_test() -> int:
    assert format_colleague_thread_name("人机验证") == "人机验证-agy同事版"
    assert format_colleague_thread_name("人机验证-agy同事版") == "人机验证-agy同事版"

    with tempfile.TemporaryDirectory(prefix="agy_peer_test_") as td:
        fake_home = Path(td)
        res_in = install_agy_integration(
            user_home=fake_home,
            bridge_script=Path(__file__).resolve(),
            proxy_mode="custom",
            proxy_url=DEFAULT_PROXY_URL,
        )
        mcp_json = json.loads(Path(res_in["mcp_config_path"]).read_text(encoding="utf-8"))
        cfg_json = json.loads(Path(res_in["config_json_path"]).read_text(encoding="utf-8"))
        assert PLUGIN_NAME in mcp_json["mcpServers"]
        assert LEGACY_PLUGIN_NAME not in mcp_json["mcpServers"]
        assert mcp_json["mcpServers"][PLUGIN_NAME]["env"]["HTTP_PROXY"] == DEFAULT_PROXY_URL
        assert cfg_json["plugins"][PLUGIN_NAME]["enabled"] is True
        rules_txt = (Path(res_in["plugin_dir"]) / "rules" / "AGENTS.md").read_text(encoding="utf-8")
        assert "-agy同事版" in rules_txt
        assert (Path(res_in["plugin_dir"]) / "skills" / PLUGIN_NAME / "SKILL.md").is_file()

        # Verify 1-to-1 binding persistence & title sync survive --uninstall-agy
        b_res = manage_binding(
            action="bind",
            agy_conversation_id="conv-test-1234",
            agy_title="测试任务",
            peer="codex",
            session_id="00000000-0000-7000-8000-000000000001",
            workdir=td,
            user_home=fake_home,
        )
        assert b_res["binding"]["thread_name"] == "测试任务-agy同事版"
        assert b_res["sync"]["index_updated"] is True
        st_b = get_binding_status(agy_conversation_id="conv-test-1234", agy_title="测试任务", user_home=fake_home)
        assert st_b["bound"] is True and st_b["binding"]["session_id"] == "00000000-0000-7000-8000-000000000001"

        # Verify auto-discovery by <title>-agy同事版 even without an entry in peer_session_bindings.json
        rollout_dir = fake_home / ".codex" / "sessions" / "2026" / "12" / "17"
        rollout_dir.mkdir(parents=True, exist_ok=True)
        existing_sid = "00000000-0000-7000-8000-000000000099"
        existing_rollout = rollout_dir / f"rollout-test-{existing_sid}.jsonl"
        existing_rollout.write_text('{"type":"session_meta"}\n', encoding="utf-8")
        idx_file = fake_home / ".codex" / "session_index.jsonl"
        with idx_file.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps({"id": existing_sid, "thread_name": "已有项目-agy同事版", "updated_at": "2026-12-17T00:00:00Z"}, ensure_ascii=False) + "\n")
        st_auto = get_binding_status(agy_conversation_id="brand-new-conv", agy_title="已有项目", user_home=fake_home)
        assert st_auto["bound"] is True
        assert st_auto["resolution"] == "matched_existing_by_name"
        assert st_auto["binding"]["session_id"] == existing_sid

        existing_rollout.unlink()
        assert _codex_session_usable(existing_sid, user_home=fake_home) is False
        st_missing = get_binding_status(agy_conversation_id="brand-new-conv", agy_title="已有项目", user_home=fake_home)
        assert st_missing["bound"] is False
        assert st_missing["resolution"] == "auto_create"

        res_out = uninstall_agy_integration(user_home=fake_home)
        assert not Path(res_in["plugin_dir"]).exists()
        assert _bindings_file_path(fake_home).is_file(), "Bindings must survive uninstall!"
        mcp_after = json.loads(Path(res_in["mcp_config_path"]).read_text(encoding="utf-8"))
        assert PLUGIN_NAME not in mcp_after["mcpServers"]
        assert "mcp:" + PLUGIN_NAME in res_out["removed"]

    proc = subprocess.Popen(
        [sys.executable, "-X", "utf8", str(Path(__file__).resolve()), "--mcp"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert proc.stdin is not None and proc.stdout is not None
    msgs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "peer_ai_status", "arguments": {}}},
    ]
    out_bytes, err_bytes = proc.communicate(
        input="".join(json.dumps(m) + "\n" for m in msgs).encode("utf-8"),
        timeout=30,
    )
    assert proc.returncode == 0, err_bytes.decode("utf-8", errors="replace")
    replies = [json.loads(line) for line in out_bytes.decode("utf-8").splitlines() if line.strip()]
    assert len(replies) == 3
    names = [t["name"] for t in replies[1]["result"]["tools"]]
    for req_tool in ("peer_ai_ask", "peer_ai_binding", "peer_ai_codex_review", "peer_ai_status"):
        assert req_tool in names, f"Missing {req_tool} in {names}"
    print("SELFTEST PASS")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="1-to-1 bound multi-AI terminal colleague bridge for Antigravity (agy).")
    parser.add_argument("--mcp", action="store_true", help="Run as stdio MCP server.")
    parser.add_argument("--cli", action="store_true", help="Run one-shot colleague query (uses bound session by default).")
    parser.add_argument("--status", action="store_true", help="Inspect available peer AIs, proxy, and current binding.")
    parser.add_argument("--binding-info", action="store_true", help="Print 1-to-1 binding for current agy conversation.")
    parser.add_argument("--bind-session", default=None, help="Bind current agy conversation to explicit session_id.")
    parser.add_argument("--open-window", action="store_true", help="Open bound colleague session in standalone terminal.")
    parser.add_argument("--sync-title", action="store_true", help="Sync bound Codex thread_name to <agy_title>-agy同事版.")
    parser.add_argument("--install-agy", action="store_true", help="Configure global agy MCP + plugin.")
    parser.add_argument("--uninstall-agy", action="store_true", help="Remove managed global agy MCP + plugin.")
    parser.add_argument("--self-test", action="store_true", help="Run built-in isolated self-test.")
    parser.add_argument("--user-home", default=None, help="Target user home directory.")
    parser.add_argument("--proxy-mode", default="auto", help="Proxy mode for --install-agy (auto/custom/direct).")
    parser.add_argument("--proxy-url", default="", help="Proxy URL for --install-agy.")
    parser.add_argument("--peer", default="codex", help="Peer AI id (codex, claude, dsh).")
    parser.add_argument("--agy-conversation-id", default=None, help="Explicit Antigravity Conversation ID.")
    parser.add_argument("--agy-title", default=None, help="Explicit Antigravity conversation title.")
    parser.add_argument("--session-id", default=None, help="Explicit colleague session_id override.")
    parser.add_argument("--new-session", action="store_true", help="Create a brand-new bound colleague session.")
    parser.add_argument("--unmanaged-ephemeral", action="store_true", help="Do not read/save 1-to-1 binding.")
    parser.add_argument("--review", action="store_true", help="Run codex exec review.")
    parser.add_argument("--workdir", default=None, help="Working directory.")
    parser.add_argument("--prompt", default="", help="Prompt text.")
    parser.add_argument("--prompt-file", default=None, help="UTF-8 prompt file.")
    parser.add_argument("--model", default=DEFAULT_CODEX_MODEL, help="Model slug.")
    parser.add_argument("--effort", default=DEFAULT_CODEX_EFFORT, help="Codex reasoning effort.")
    parser.add_argument("--sandbox", default="workspace-write", help="Sandbox mode.")
    parser.add_argument("--proxy", default=None, help="Proxy URL override (default http://127.0.0.1:7899).")
    parser.add_argument("--direct", action="store_true", help="Disable proxy for this call.")
    parser.add_argument("--image", action="append", default=[], help="Image file paths.")
    parser.add_argument("--ephemeral", action="store_true", help="Pass --ephemeral (only with --unmanaged-ephemeral).")
    parser.add_argument("--base", default=None, help="Base branch for --review.")
    parser.add_argument("--watch-window", action="store_true", help="Run visible live colleague terminal viewer.")
    parser.add_argument("--log-file", default=None, help="Live log file path for --watch-window.")
    parser.add_argument("--pid-file", default=None, help="PID file path for --watch-window.")
    parser.add_argument("--title", default="agy同事版", help="Window title for --watch-window.")
    parser.add_argument("--no-window", action="store_true", help="Disable visible live colleague terminal for this call.")
    parser.add_argument("--timeout-sec", type=int, default=900, help="Subprocess timeout seconds.")
    parser.add_argument("--json", action="store_true", help="JSON output.")
    args = parser.parse_args()

    uh = Path(args.user_home) if args.user_home else None
    if args.watch_window:
        return run_watch_window(
            log_file=args.log_file or str(_live_logs_dir() / "default.log"),
            pid_file=args.pid_file or str(_live_logs_dir() / "default.pid"),
            title=args.title,
            session_id=args.session_id,
            workdir=args.workdir,
            model=args.model,
            effort=args.effort,
            proxy=args.proxy or DEFAULT_PROXY_URL,
        )
    if args.mcp:
        return serve_mcp()
    if args.self_test:
        return run_self_test()
    if args.install_agy:
        print(
            json.dumps(
                install_agy_integration(user_home=uh, proxy_mode=args.proxy_mode, proxy_url=args.proxy_url),
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    if args.uninstall_agy:
        print(json.dumps(uninstall_agy_integration(user_home=uh), ensure_ascii=False, indent=2))
        return 0
    if args.binding_info:
        print(
            json.dumps(
                get_binding_status(
                    agy_conversation_id=args.agy_conversation_id,
                    agy_title=args.agy_title,
                    peer=args.peer,
                    workdir=args.workdir,
                    user_home=uh,
                ),
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    if args.bind_session:
        print(
            json.dumps(
                manage_binding(
                    action="bind",
                    agy_conversation_id=args.agy_conversation_id,
                    agy_title=args.agy_title,
                    peer=args.peer,
                    session_id=args.bind_session,
                    workdir=args.workdir,
                    user_home=uh,
                ),
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    if args.sync_title:
        print(
            json.dumps(
                manage_binding(
                    action="sync_title",
                    agy_conversation_id=args.agy_conversation_id,
                    agy_title=args.agy_title,
                    peer=args.peer,
                    workdir=args.workdir,
                    user_home=uh,
                ),
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    if args.open_window:
        print(
            json.dumps(
                manage_binding(
                    action="open_window",
                    agy_conversation_id=args.agy_conversation_id,
                    agy_title=args.agy_title,
                    peer=args.peer,
                    workdir=args.workdir,
                    proxy_url=args.proxy,
                    direct=args.direct,
                    user_home=uh,
                ),
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    if args.status:
        print(
            json.dumps(
                run_peer_status(
                    proxy_url=args.proxy,
                    direct=args.direct,
                    agy_conversation_id=args.agy_conversation_id,
                    agy_title=args.agy_title,
                    workdir=args.workdir,
                ),
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    eff_prompt = args.prompt
    if args.prompt_file:
        eff_prompt = Path(args.prompt_file).read_text(encoding="utf-8", errors="replace")

    out = run_peer_ask(
        peer=args.peer,
        prompt=eff_prompt,
        workdir=args.workdir,
        session_id=args.session_id,
        agy_conversation_id=args.agy_conversation_id,
        agy_title=args.agy_title,
        new_session=args.new_session,
        unmanaged_ephemeral=args.unmanaged_ephemeral,
        model=args.model,
        reasoning_effort=args.effort,
        sandbox=args.sandbox,
        images=args.image,
        ephemeral=args.ephemeral,
        review=args.review,
        review_base=args.base,
        proxy_url=args.proxy,
        direct=args.direct,
        timeout_sec=args.timeout_sec,
        visible_terminal=not args.no_window,
        user_home=uh,
    )
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(
            f"[peer={out['peer']} thread={out.get('thread_name')} model={out['model']} "
            f"effort={out['reasoning_effort']} session_id={out.get('session_id') or '-'} "
            f"reused={out.get('reused_binding')} turn={out.get('turn_count', '-')} "
            f"proxy={out.get('proxy_url') or 'direct'} rc={out['returncode']}]"
        )
        if out["reply"]:
            print(out["reply"])
        elif out["stderr_tail"]:
            print(out["stderr_tail"], file=sys.stderr)
    return 0 if out["ok"] else int(out["returncode"] or 1)


if __name__ == "__main__":
    raise SystemExit(main())
