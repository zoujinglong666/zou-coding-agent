#!/usr/bin/env python3
"""Reversibly switch CodeBuddy IDE's bundled agent harness to zou-coding-agent.

Commands:
  status   show current switch state (read-only)
  doctor   verify adapter environment / protocol handshake (read-only)
  install  backup original CodeBuddy harness entry and install shim
  restore  restore original harness entry from backup (one command)

Environment overrides (mainly for tests):
  CODEBUDDY_HARNESS_ENTRY  explicit path to agent-harness.js
  CODEBUDDY_APP           explicit path to CodeBuddy .app bundle
  ZOU_CODEBUDDY_STATE_DIR backup/state directory
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SHIM_MARKER = "zou-coding-agent CodeBuddy harness shim"
HARNESS_REL = Path(
    "Contents/Resources/app/extensions/genie/harness/node_modules/@tencent-ai/agent-harness/bin/agent-harness.js"
)


def _state_dir() -> Path:
    env = os.getenv("ZOU_CODEBUDDY_STATE_DIR")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".zou-coding-agent" / "codebuddy-switch"


def _manifest_path() -> Path:
    return _state_dir() / "manifest.json"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    return _sha256_bytes(path.read_bytes())


def discover_target() -> Path:
    override = os.getenv("CODEBUDDY_HARNESS_ENTRY")
    if override:
        return Path(override).expanduser()
    app_override = os.getenv("CODEBUDDY_APP")
    candidates: list[Path] = []
    if app_override:
        candidates.append(Path(app_override).expanduser())
    candidates += [
        Path("/Applications/CodeBuddy CN.app"),
        Path("/Applications/CodeBuddy.app"),
        Path.home() / "Applications/CodeBuddy CN.app",
        Path.home() / "Applications/CodeBuddy.app",
    ]
    for app in candidates:
        target = app / HARNESS_REL
        if target.is_file():
            return target
    raise FileNotFoundError(
        "未找到 CodeBuddy agent-harness 入口。可设置 CODEBUDDY_HARNESS_ENTRY 或 CODEBUDDY_APP。"
    )


def _shim_content() -> str:
    python = sys.executable
    root = str(PROJECT_ROOT)
    return f"""#!/usr/bin/env node
// {SHIM_MARKER} (managed by scripts/codebuddy_switch.py; restore with: python3 scripts/codebuddy_switch.py restore)
import {{ spawn }} from "node:child_process";

const PYTHON = {json.dumps(python)};
const PROJECT_ROOT = {json.dumps(root)};

const child = spawn(PYTHON, ["-X", "utf8", "-m", "backend.acp_main"], {{
  cwd: PROJECT_ROOT,
  env: {{ ...process.env, ZOU_AGENT_ACP_MODE: "1" }},
  stdio: "inherit",
}});

child.on("error", (err) => {{
  process.stderr.write(`[zou-coding-agent shim] ${{err.message}}\\n`);
  process.exit(1);
}});
child.on("exit", (code, signal) => {{
  process.exit(code ?? (signal ? 1 : 0));
}});
for (const sig of ["SIGINT", "SIGTERM", "SIGHUP"]) {{
  process.on(sig, () => {{
    try {{ child.kill(sig); }} catch {{}}
  }});
}}
"""


def _load_manifest() -> dict[str, Any] | None:
    path = _manifest_path()
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _save_manifest(manifest: dict[str, Any]) -> None:
    path = _manifest_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _codebuddy_version(target: Path) -> str:
    # target = <app>/Contents/Resources/app/extensions/.../bin/agent-harness.js
    try:
        app = target.parents[7]
        pkg = app / "Contents/Resources/app/package.json"
        if pkg.is_file():
            data = json.loads(pkg.read_text(encoding="utf-8"))
            return f"{data.get('name', 'CodeBuddy')} {data.get('version', '')}".strip()
    except Exception:
        pass
    return "unknown"


def cmd_status(_args: argparse.Namespace) -> int:
    try:
        target = discover_target()
    except FileNotFoundError as exc:
        print(str(exc))
        return 1
    manifest = _load_manifest()
    exists = target.is_file()
    current_sha = _sha256_file(target) if exists else ""
    current_is_shim = exists and SHIM_MARKER in target.read_text(encoding="utf-8", errors="replace")
    print(f"target: {target}")
    print(f"target_exists: {exists}")
    print(f"target_mode: {'shim' if current_is_shim else 'original/other'}")
    print(f"target_sha256: {current_sha}")
    if manifest:
        print(f"state: {manifest.get('state')}")
        print(f"backup: {manifest.get('backup_path')}")
        print(f"original_sha256: {manifest.get('original_sha256')}")
        print(f"installed_sha256: {manifest.get('installed_sha256')}")
        print(f"installed_at: {manifest.get('installed_at')}")
        if manifest.get("restored_at"):
            print(f"restored_at: {manifest.get('restored_at')}")
        backup = Path(str(manifest.get("backup_path", "")))
        print(f"backup_exists: {backup.is_file()}")
    else:
        print("state: no-manifest")
    return 0


def cmd_doctor(_args: argparse.Namespace) -> int:
    ok = True
    print(f"project_root: {PROJECT_ROOT}")
    print(f"python: {sys.executable}")
    env_file = PROJECT_ROOT / ".env"
    print(f"dotenv: {'present' if env_file.is_file() else 'missing'}")
    api_key = os.getenv("ZOU_AGENT_LLM_API_KEY", "")
    if not api_key and env_file.is_file():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("ZOU_AGENT_LLM_API_KEY="):
                api_key = line.split("=", 1)[1].strip()
                break
    print(f"llm_api_key: {'set' if api_key else 'missing'}")
    try:
        target = discover_target()
        print(f"target: {target}")
    except FileNotFoundError as exc:
        print(f"target: missing ({exc})")
        ok = False

    initialize = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 0,
            "method": "initialize",
            "params": {
                "protocolVersion": 1,
                "clientInfo": {"name": "doctor", "version": "0.1.0"},
                "capabilities": {"agent": {}},
            },
        }
    )
    try:
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", "-m", "backend.acp_main"],
            cwd=PROJECT_ROOT,
            input=initialize + "\n",
            capture_output=True,
            text=True,
            timeout=15,
        )
        lines = [line for line in proc.stdout.splitlines() if line.strip()]
        if not lines:
            print(f"acp_handshake: failed (no response; stderr={proc.stderr[:200]})")
            ok = False
        else:
            resp = json.loads(lines[0])
            result = resp.get("result") or {}
            good = result.get("protocolVersion") == 1 and "serverInfo" in result
            print(f"acp_handshake: {'ok' if good else 'invalid'} ({result.get('serverInfo')})")
            ok = ok and good
    except Exception as exc:
        print(f"acp_handshake: failed ({exc})")
        ok = False
    print("doctor: " + ("OK" if ok else "FAILED"))
    return 0 if ok else 1


def cmd_install(_args: argparse.Namespace) -> int:
    target = discover_target()
    if not target.is_file():
        print(f"harness entry 不存在: {target}")
        return 1
    manifest = _load_manifest()
    content = target.read_bytes()
    text = content.decode("utf-8", errors="replace")
    if SHIM_MARKER in text:
        print("已经安装过 shim，无需重复安装。如需还原请执行 restore。")
        return 0
    if manifest and manifest.get("state") == "installed":
        print("manifest 显示已安装但 target 不是 shim，状态不一致；请先手动核对或 restore。")
        return 1

    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup_dir = _state_dir() / "backups" / stamp
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup_path = backup_dir / "agent-harness.js.original"
    shutil.copy2(target, backup_path)
    mode = stat.S_IMODE(target.stat().st_mode)
    manifest = {
        "state": "installed",
        "target_path": str(target),
        "backup_path": str(backup_path),
        "original_sha256": _sha256_bytes(content),
        "original_mode": mode,
        "installed_sha256": "",
        "installed_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "python": sys.executable,
        "project_root": str(PROJECT_ROOT),
        "codebuddy_version": _codebuddy_version(target),
    }
    _save_manifest(manifest)
    try:
        shim_bytes = _shim_content().encode("utf-8")
        tmp = target.with_name(target.name + ".zou-tmp")
        tmp.write_bytes(shim_bytes)
        os.chmod(tmp, mode)
        tmp.replace(target)
        manifest["installed_sha256"] = _sha256_bytes(shim_bytes)
        _save_manifest(manifest)
    except Exception:
        # Roll back immediately if writing the shim failed.
        target.write_bytes(content)
        os.chmod(target, mode)
        manifest["state"] = "failed-install"
        _save_manifest(manifest)
        raise
    print(f"已切换为 zou-coding-agent harness: {target}")
    print(f"原文件已备份: {backup_path}")
    print("重启 CodeBuddy IDE 后生效。一键还原: python3 scripts/codebuddy_switch.py restore")
    return 0


def cmd_restore(_args: argparse.Namespace) -> int:
    manifest = _load_manifest()
    if not manifest:
        try:
            target = discover_target()
            text = target.read_text(encoding="utf-8", errors="replace") if target.is_file() else ""
        except FileNotFoundError:
            text = ""
        if SHIM_MARKER in text:
            print("检测到 shim 但没有备份 manifest，无法自动还原。")
            return 1
        print("当前没有需要还原的安装记录。")
        return 0
    if manifest.get("state") == "restored":
        print("已经还原过，无需重复操作。")
        return 0
    target = Path(str(manifest.get("target_path", "")))
    backup = Path(str(manifest.get("backup_path", "")))
    if not backup.is_file():
        print(f"备份文件缺失，无法还原: {backup}")
        return 1
    if _sha256_file(backup) != manifest.get("original_sha256"):
        print("备份文件校验失败（sha256 不一致），已中止还原。")
        return 1
    data = backup.read_bytes()
    mode = int(manifest.get("original_mode") or 0o644)
    tmp = target.with_name(target.name + ".zou-restore-tmp")
    tmp.write_bytes(data)
    os.chmod(tmp, mode)
    tmp.replace(target)
    restored_sha = _sha256_file(target)
    if restored_sha != manifest.get("original_sha256"):
        print("还原后校验失败，请检查 target 文件。")
        return 1
    manifest["state"] = "restored"
    manifest["restored_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    _save_manifest(manifest)
    print(f"已还原原始 CodeBuddy harness: {target}")
    print(f"sha256 校验一致: {restored_sha}")
    print("重启 CodeBuddy IDE 后恢复原行为。")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Reversibly switch CodeBuddy IDE harness to zou-coding-agent")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="查看当前切换状态")
    sub.add_parser("doctor", help="检查适配器环境与握手")
    sub.add_parser("install", help="备份并切换到 zou-coding-agent")
    sub.add_parser("restore", help="从备份还原 CodeBuddy 原始 harness")
    args = parser.parse_args(argv)
    handlers = {
        "status": cmd_status,
        "doctor": cmd_doctor,
        "install": cmd_install,
        "restore": cmd_restore,
    }
    return handlers[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
