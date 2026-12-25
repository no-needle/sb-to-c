from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__
from .core import (
    default_users_root,
    find_running_shadowbot,
    format_users_report,
    migrate_app,
    scan_users,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sb-migrate",
        description="影刀应用迁移助手：企业/个人账号本地应用迁移",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--users-root",
        type=Path,
        default=None,
        help="ShadowBot users 目录，默认 %%LOCALAPPDATA%%\\ShadowBot\\users",
    )

    sub = parser.add_subparsers(dest="command")

    sub.add_parser("list", help="列出本地账号与应用")
    sub.add_parser("check", help="检查影刀是否在运行")
    sub.add_parser("gui", help="打开图形界面（默认）")

    p_mig = sub.add_parser("migrate", help="命令行执行迁移")
    p_mig.add_argument("--src", required=True, type=Path, help="源应用目录")
    p_mig.add_argument("--dst", required=True, type=Path, help="目标应用目录")
    p_mig.add_argument("--name", default=None, help="目标应用显示名")
    p_mig.add_argument("--keep-source-name", action="store_true", help="使用源应用名称")
    p_mig.add_argument("--force", action="store_true", help="影刀运行中仍继续")
    p_mig.add_argument("--skip-backup", action="store_true", help="跳过目标备份")
    p_mig.add_argument(
        "--no-venv",
        action="store_true",
        help="不迁移 venv（默认会迁移，以确保扩展 Python 依赖完整）",
    )
    return parser


def cmd_list(users_root: Path | None) -> int:
    root = users_root or default_users_root()
    print(f"扫描: {root}")
    users = scan_users(root)
    if not users:
        print("未找到任何用户目录。")
        return 1
    print(format_users_report(users))
    return 0


def cmd_check() -> int:
    running = find_running_shadowbot()
    if not running:
        print("未检测到影刀进程，可以迁移。")
        return 0
    print("影刀仍在运行:")
    for name in running:
        print(f"  - {name}")
    print("请先完全退出影刀。")
    return 1


def cmd_migrate(args: argparse.Namespace) -> int:
    def log(msg: str) -> None:
        print(msg)

    result = migrate_app(
        args.src,
        args.dst,
        target_name=args.name,
        keep_source_name=args.keep_source_name,
        force_if_running=args.force,
        skip_backup=args.skip_backup,
        copy_venv=not args.no_venv,
        log=log,
    )
    print(result.message)
    if result.backup_path:
        print(f"备份路径: {result.backup_path}")
    return 0 if result.ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    # 无子命令时默认打开 GUI
    command = args.command or "gui"

    if command == "list":
        return cmd_list(args.users_root)
    if command == "check":
        return cmd_check()
    if command == "migrate":
        return cmd_migrate(args)
    if command == "gui":
        from .gui import run_gui

        run_gui(users_root=args.users_root)
        return 0

    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
