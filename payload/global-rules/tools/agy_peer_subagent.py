from __future__ import annotations

import argparse
import glob
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

DEFAULT_CODEX_MODEL = os.environ.get("CODEX_DEFAULT_MODEL", "gpt-6.3-astra")
DEFAULT_CODEX_EFFORT = os.environ.get("CODEX_DEFAULT_EFFORT", "max")
DEFAULT_PROXY_URL = "http://127.0.0.1:7899"
DEFAULT_NO_PROXY = "localhost,127.0.0.1,::1"
PLUGIN_NAME = "ai-peer-subagents"
LEGACY_PLUGIN_NAME = "codex-63-max"
SESSION_ID_RE = re.compile(r"session id:\s*([0-9a-fA-F-]{8,64})")


def _codex_config_path() -> Path:
    return Path.home() / ".codex" / "config.toml"


def _ai_tools_config_path(user_home: Path | None = None) -> Path:
    base = user_home or Path.home()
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


def run_peer_status(proxy_url: str | None = None, direct: bool = False) -> dict[str, Any]:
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

    return {
        "ok": peers.get("codex", {}).get("available", False) or any(v.get("available") for v in peers.values()),
        "proxy_url": eff_proxy,
        "proxy_reachable": _probe_proxy_tcp(eff_proxy),
        "codex": codex_info,
        "peers": peers,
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
            # `codex exec resume` keeps conversation context; run with cwd=eff_cwd.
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
            if sandbox == "danger-full-access":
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
            if ephemeral:
                args.append("--ephemeral")
            if sandbox in ("read-only", "workspace-write", "danger-full-access"):
                args.extend(["-s", sandbox])
            for img in images or []:
                if img:
                    args.extend(["-i", str(img)])
            args.append("-")
            stdin_text = prompt

        proc = subprocess.run(
            _build_subprocess_cmd(exe, args),
            cwd=eff_cwd,
            env=env,
            input=stdin_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(30, int(timeout_sec)),
        )

        reply = out_msg_path.read_text(encoding="utf-8", errors="replace").strip() if out_msg_path.is_file() else ""
        if not reply:
            reply = (proc.stdout or "").strip()

        combined_meta = (proc.stderr or "") + "\n" + (proc.stdout or "")
        m_sid = SESSION_ID_RE.search(combined_meta)
        returned_sid = m_sid.group(1) if m_sid else (session_id.strip() if session_id else None)

        return {
            "ok": proc.returncode == 0,
            "returncode": proc.returncode,
            "peer": "codex",
            "model": eff_model,
            "reasoning_effort": eff_effort,
            "session_id": returned_sid,
            "proxy_url": eff_proxy,
            "workdir": eff_cwd,
            "executable": exe,
            "reply": reply,
            "stderr_tail": (proc.stderr or "")[-2000:].strip(),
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
) -> dict[str, Any]:
    env, eff_proxy = _build_subprocess_env(proxy_url=proxy_url, direct=direct)
    pid = (peer or "codex").strip().lower()
    if pid == "codex" or review:
        return _run_codex_colleague(
            prompt=prompt,
            workdir=workdir,
            session_id=session_id,
            model=model,
            reasoning_effort=reasoning_effort,
            sandbox=sandbox,
            images=images,
            ephemeral=ephemeral,
            review=review,
            review_base=review_base,
            env=env,
            eff_proxy=eff_proxy,
            timeout_sec=timeout_sec,
        )
    if pid == "claude":
        return _run_claude_colleague(
            prompt=prompt,
            workdir=workdir,
            session_id=session_id,
            model=model,
            env=env,
            eff_proxy=eff_proxy,
            timeout_sec=timeout_sec,
        )
    return _run_generic_cli_colleague(
        peer=pid,
        prompt=prompt,
        workdir=workdir,
        env=env,
        eff_proxy=eff_proxy,
        timeout_sec=timeout_sec,
    )


def _find_python_for_mcp() -> str:
    exe = sys.executable
    if exe and Path(exe).is_file():
        return exe
    for pat in (
        r"D:\Python\Python*\python.exe",
        r"C:\Python*\python.exe",
    ):
        hits = sorted(glob.glob(pat), reverse=True)
        if hits:
            return hits[0]
    return shutil.which("python") or "python"


def _plugin_rules_markdown(bridge_script_str: str, proxy_display: str) -> str:
    return f"""# 跨 AI 终端同事联动与反过度设计全局规则（全局生效）

1. **可用终端 AI 同事（全部经过本地 `{proxy_display}`）**：
   - 全局 MCP 服务 `ai-peer-subagents`（配置于 `~/.gemini/config/mcp_config.json`）已接入本机终端 AI：
     - **`peer_ai_ask`**（兼容别名 `codex_63_max_exec`）：调用同事 AI，默认 **`peer="codex"`、`model="gpt-6.3-astra"`、`reasoning_effort="max"`**（也支持 `peer="claude"` 等），并**返回 `session_id`**；后续传回同一个 `session_id` 可延续该同事的上下文记忆做多轮讨论。
     - **`peer_ai_codex_review`**（兼容别名 `codex_63_max_review`）：让 Codex `6.3 max` 独立审查当前改动。
     - **`peer_ai_status`**（兼容别名 `codex_63_max_status`）：查看当前已接入的终端 AI 同事与 `{proxy_display}` 连通状态。
   - **未加载 MCP 的会话兜底命令**（严禁使用未加引号的 Shell 管道/分号操作符）：
     `{_find_python_for_mcp()} -X utf8 {bridge_script_str} --cli --peer codex --workdir <工作目录> --prompt-file <提示词文件>`（续接上一轮可加 `--session-id <session_id>`）。

2. **双向同事级协同与交替审查工作流**（用户要求联合排查、重构、训练分析或优化时按此执行）：
   1. **独立第一视角排查**：不给同事塞预设答案，直接把目标模块/训练/问题背景交给 Codex `6.3 max`（`peer_ai_ask`）按它自己的思路拆解排查，记录返回的 `session_id`。
   2. **对照讨论定方案**：把你自己的代码阅读发现与同事结论对照，用同一个 `session_id` 追问分歧，形成简单直接的联合方案。
   3. **统一编排执行**：由主代理动手改代码、跑验证脚本与模型训练，避免两头同时写同一个文件造成冲突。
   4. **实跑回传再复审**：把修改摘要、真实测试/训练日志传回同一 `session_id`（或 `peer_ai_codex_review`），若有漏点继续交替打磨。

3. **个人自用 · 拒绝过度设计**：
   - 收尾前务必一起审视“是否过度设计”：本项目为个人使用，不是公司/实验室高安全合规场景，**优先保留最简单直观的程序执行逻辑**，禁止堆砌繁琐权限层、空壳抽象、无用配置或过度防御校验。
"""


def _plugin_skill_markdown(bridge_script_str: str) -> str:
    return f"""---
name: ai-peer-subagents
description: >-
  Delegate analysis, training diagnostics, independent second-opinion reviews,
  and multi-turn discussions to local terminal AI colleagues (default Codex CLI
  gpt-6.3-astra with max reasoning effort via 127.0.0.1:7899, plus Claude CLI
  / ai-tools.json peers). Use when the user asks to work with Codex, run
  cross-AI review, or collaborate with another local AI CLI.
---

# Cross-AI Terminal Colleague Skill

## Primary Tools (MCP)
- `peer_ai_status`: Inspect available local AI peers (`codex`, `claude`, `dsh`) and proxy reachability.
- `peer_ai_ask`: Ask a peer AI (`peer="codex"`, `model="gpt-6.3-astra"`, `reasoning_effort="max"`). Save returned `session_id` to continue the same colleague thread cleanly across inspection -> discussion -> post-edit review.
- `peer_ai_codex_review`: Run `codex exec review` on a workspace.

## CLI Fallback (Single Clean Command)
- Write long prompts via `write_file` to a temporary UTF-8 file first, then run:
  `{_find_python_for_mcp()} -X utf8 {bridge_script_str} --cli --peer codex --workdir <DIR> --prompt-file <FILE>`
- Pass `--session-id <UUID>` to resume the previous Codex colleague turn.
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

    # Prefer the deployed global-rules path inside user_home if it exists; else this script.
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

    # 1) Update mcp_config.json (preserving other MCP servers, deduplicating legacy codex-63-max)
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

    # 2) Write global plugin bundle under ~/.gemini/config/plugins/ai-peer-subagents/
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
                "version": "1.0.0",
                "description": "Global multi-AI terminal colleague subagent bridge (Codex 6.3 max / Claude / DSH).",
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (plugin_dir / "rules" / "AGENTS.md").write_text(
        _plugin_rules_markdown(script_str, proxy_display),
        encoding="utf-8",
    )
    (plugin_dir / "skills" / PLUGIN_NAME / "SKILL.md").write_text(
        _plugin_skill_markdown(script_str),
        encoding="utf-8",
    )

    # 3) Enable plugin in ~/.gemini/config/config.json (preserving existing keys/plugins)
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
            "session_id": {
                "type": "string",
                "description": "Optional previous colleague session_id to continue the same conversation.",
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
            "ephemeral": {"type": "boolean", "description": "Skip persisting Codex rollout session."},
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


TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "name": "peer_ai_ask",
        "description": (
            "Ask a local terminal AI colleague (default Codex gpt-6.3-astra / max via http://127.0.0.1:7899, "
            "or Claude / DSH) to inspect, diagnose, review, or discuss. Returns session_id for multi-turn continuity."
        ),
        "inputSchema": _shared_ask_schema(),
    },
    {
        "name": "peer_ai_codex_review",
        "description": "Run local Codex gpt-6.3-astra (max) code review via http://127.0.0.1:7899.",
        "inputSchema": _shared_review_schema(),
    },
    {
        "name": "peer_ai_status",
        "description": "Inspect discovered local AI colleagues (codex/claude/dsh) and 7899 proxy status.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    # Backward-compatible aliases so prompts referencing old tool names also work seamlessly.
    {
        "name": "codex_63_max_exec",
        "description": "Alias for peer_ai_ask defaulting to local Codex gpt-6.3-astra (max).",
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
                    "serverInfo": {"name": PLUGIN_NAME, "version": "1.0.0"},
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS_SCHEMA}
            elif method == "tools/call":
                tname = str(params.get("name") or "")
                targs = params.get("arguments") or {}
                if tname in ("peer_ai_status", "codex_63_max_status"):
                    out = run_peer_status()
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
                        f"[peer={out['peer']} model={out['model']} effort={out['reasoning_effort']} "
                        f"session_id={out.get('session_id') or '-'} proxy={out.get('proxy_url') or 'direct'} "
                        f"rc={out['returncode']}]\n"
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
        assert (Path(res_in["plugin_dir"]) / "rules" / "AGENTS.md").is_file()
        assert (Path(res_in["plugin_dir"]) / "skills" / PLUGIN_NAME / "SKILL.md").is_file()

        res_out = uninstall_agy_integration(user_home=fake_home)
        assert not Path(res_in["plugin_dir"]).exists()
        mcp_after = json.loads(Path(res_in["mcp_config_path"]).read_text(encoding="utf-8"))
        assert PLUGIN_NAME not in mcp_after["mcpServers"]
        assert "mcp:" + PLUGIN_NAME in res_out["removed"]

    # Subprocess MCP handshake check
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
    assert "peer_ai_ask" in names and "peer_ai_status" in names
    print("SELFTEST PASS")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Multi-AI terminal colleague subagent bridge for Antigravity (agy).")
    parser.add_argument("--mcp", action="store_true", help="Run as stdio MCP server.")
    parser.add_argument("--cli", action="store_true", help="Run one-shot CLI query.")
    parser.add_argument("--status", action="store_true", help="Inspect available peer AIs and 7899 proxy status.")
    parser.add_argument("--install-agy", action="store_true", help="Configure global agy MCP + plugin.")
    parser.add_argument("--uninstall-agy", action="store_true", help="Remove managed global agy MCP + plugin.")
    parser.add_argument("--self-test", action="store_true", help="Run built-in isolated self-test.")
    parser.add_argument("--user-home", default=None, help="Target user home directory for --install-agy/--uninstall-agy.")
    parser.add_argument("--proxy-mode", default="auto", help="Proxy mode for --install-agy (auto/custom/direct).")
    parser.add_argument("--proxy-url", default="", help="Proxy URL for --install-agy.")
    parser.add_argument("--peer", default="codex", help="Peer AI id (codex, claude, dsh).")
    parser.add_argument("--session-id", default=None, help="Resume existing colleague session_id.")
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
    parser.add_argument("--ephemeral", action="store_true", help="Pass --ephemeral to codex.")
    parser.add_argument("--base", default=None, help="Base branch for --review.")
    parser.add_argument("--timeout-sec", type=int, default=900, help="Subprocess timeout seconds.")
    parser.add_argument("--json", action="store_true", help="JSON output.")
    args = parser.parse_args()

    if args.mcp:
        return serve_mcp()
    if args.self_test:
        return run_self_test()
    if args.install_agy:
        res = install_agy_integration(
            user_home=Path(args.user_home) if args.user_home else None,
            proxy_mode=args.proxy_mode,
            proxy_url=args.proxy_url,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.uninstall_agy:
        res = uninstall_agy_integration(user_home=Path(args.user_home) if args.user_home else None)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.status:
        print(json.dumps(run_peer_status(proxy_url=args.proxy, direct=args.direct), ensure_ascii=False, indent=2))
        return 0

    eff_prompt = args.prompt
    if args.prompt_file:
        eff_prompt = Path(args.prompt_file).read_text(encoding="utf-8", errors="replace")

    out = run_peer_ask(
        peer=args.peer,
        prompt=eff_prompt,
        workdir=args.workdir,
        session_id=args.session_id,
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
    )
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(
            f"[peer={out['peer']} model={out['model']} effort={out['reasoning_effort']} "
            f"session_id={out.get('session_id') or '-'} proxy={out.get('proxy_url') or 'direct'} "
            f"rc={out['returncode']}]"
        )
        if out["reply"]:
            print(out["reply"])
        elif out["stderr_tail"]:
            print(out["stderr_tail"], file=sys.stderr)
    return 0 if out["ok"] else int(out["returncode"] or 1)


if __name__ == "__main__":
    raise SystemExit(main())
