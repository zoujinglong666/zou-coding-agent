#!/usr/bin/env python3
"""Install / uninstall the `zou-agent` CLI by linking bin/zou-agent into a PATH dir."""

from __future__ import annotations

import argparse
import os
import stat
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LAUNCHER = ROOT / "bin" / "zou-agent"


def _bin_dir(value: str | None) -> Path:
    if value:
        return Path(value).expanduser()
    env = os.getenv("ZOU_AGENT_INSTALL_DIR")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".local" / "bin"


def install(bin_dir: Path) -> int:
    launcher = LAUNCHER
    if not launcher.is_file():
        print(f"找不到启动器: {launcher}")
        return 1
    os.chmod(launcher, stat.S_IMODE(launcher.stat().st_mode) | 0o755)
    bin_dir.mkdir(parents=True, exist_ok=True)
    dest = bin_dir / "zou-agent"
    if dest.exists() or dest.is_symlink():
        dest.unlink()
    dest.symlink_to(launcher)
    print(f"已安装 CLI: {dest} -> {launcher}")
    path_entries = os.environ.get("PATH", "").split(os.pathsep)
    if str(bin_dir) not in path_entries:
        print(f"注意：{bin_dir} 不在 PATH 中，请加入 PATH 后重新打开终端。")
    print("使用示例：")
    print("  cd /path/to/your-project")
    print("  zou-agent \"修复 calculator.divide 的除零问题并跑通测试\"")
    print("  zou-agent          # 交互模式")
    print("  zou-agent -y \"...\" # 自动批准需要确认的命令（谨慎）")
    return 0


def uninstall(bin_dir: Path) -> int:
    dest = bin_dir / "zou-agent"
    if not (dest.exists() or dest.is_symlink()):
        print(f"未找到已安装的 CLI: {dest}")
        return 0
    try:
        target = dest.resolve()
    except OSError:
        target = None
    if target is not None and target != LAUNCHER:
        print(f"{dest} 不是本仓库安装的链接（指向 {target}），未删除。")
        return 1
    dest.unlink()
    print(f"已卸载 CLI: {dest}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Install or uninstall the zou-agent CLI")
    parser.add_argument("--bin-dir", default=None, help="安装目录（默认 ~/.local/bin）")
    parser.add_argument("--uninstall", action="store_true", help="卸载 CLI")
    args = parser.parse_args(argv)
    bin_dir = _bin_dir(args.bin_dir)
    if args.uninstall:
        return uninstall(bin_dir)
    return install(bin_dir)


if __name__ == "__main__":
    raise SystemExit(main())
