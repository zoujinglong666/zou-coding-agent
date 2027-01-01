from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "codebuddy_switch.py"


def _run(args, env, timeout=30):
    return subprocess.run(
        [sys.executable, "-X", "utf8", str(SCRIPT), *args],
        cwd=ROOT,
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def test_install_status_doctor_restore_roundtrip(tmp_path):
    target = tmp_path / "agent-harness.js"
    original = "#!/usr/bin/env node\n// fake original codebuddy harness\nexport default 'original';\n"
    target.write_text(original, encoding="utf-8")
    os.chmod(target, 0o755)
    env = {
        "CODEBUDDY_HARNESS_ENTRY": str(target),
        "ZOU_CODEBUDDY_STATE_DIR": str(tmp_path / "state"),
    }

    res = _run(["status"], env)
    assert res.returncode == 0
    assert "original/other" in res.stdout
    assert "state: no-manifest" in res.stdout

    res = _run(["doctor"], env, timeout=40)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "doctor: OK" in res.stdout
    assert "acp_handshake: ok" in res.stdout

    res = _run(["install"], env)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "已切换为 zou-coding-agent harness" in res.stdout
    installed = target.read_text(encoding="utf-8")
    assert "zou-coding-agent CodeBuddy harness shim" in installed
    assert "backend.acp_main" in installed
    assert stat.S_IMODE(target.stat().st_mode) == 0o755
    manifest = json.loads((tmp_path / "state" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["state"] == "installed"
    assert Path(manifest["backup_path"]).is_file()

    res = _run(["status"], env)
    assert "target_mode: shim" in res.stdout
    assert "state: installed" in res.stdout

    res = _run(["install"], env)
    assert res.returncode == 0
    assert "已经安装过" in res.stdout
    assert target.read_text(encoding="utf-8") == installed

    res = _run(["restore"], env)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "已还原原始 CodeBuddy harness" in res.stdout
    assert target.read_text(encoding="utf-8") == original
    assert stat.S_IMODE(target.stat().st_mode) == 0o755
    manifest = json.loads((tmp_path / "state" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["state"] == "restored"

    res = _run(["restore"], env)
    assert res.returncode == 0
    assert "已经还原过" in res.stdout

    res = _run(["status"], env)
    assert "target_mode: original/other" in res.stdout
    assert "state: restored" in res.stdout


def test_restore_without_manifest_is_noop(tmp_path):
    target = tmp_path / "agent-harness.js"
    target.write_text("original\n", encoding="utf-8")
    env = {
        "CODEBUDDY_HARNESS_ENTRY": str(target),
        "ZOU_CODEBUDDY_STATE_DIR": str(tmp_path / "state"),
    }
    res = _run(["restore"], env)
    assert res.returncode == 0
    assert "没有需要还原" in res.stdout
    assert target.read_text(encoding="utf-8") == "original\n"


def test_restore_detects_corrupted_backup(tmp_path):
    target = tmp_path / "agent-harness.js"
    target.write_text("original\n", encoding="utf-8")
    env = {
        "CODEBUDDY_HARNESS_ENTRY": str(target),
        "ZOU_CODEBUDDY_STATE_DIR": str(tmp_path / "state"),
    }
    assert _run(["install"], env).returncode == 0
    manifest_path = tmp_path / "state" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    Path(manifest["backup_path"]).write_text("tampered", encoding="utf-8")
    res = _run(["restore"], env)
    assert res.returncode == 1
    assert "校验失败" in res.stdout or "校验失败" in res.stderr
    assert "harness shim" in target.read_text(encoding="utf-8")
