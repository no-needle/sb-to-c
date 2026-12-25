from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, List, Optional, Sequence, Set

from .catalog import (DEFAULT_USERS_ROOT,COPY_DIRS,SHADOWBOT_PROCESS_NAMES,UUID_RE,SKIP_DIR_NAMES,LogFn,_noop_log,dep_name,ExtensionReport,AppInfo,UserInfo,MigrateResult,default_users_root,read_package,write_package,normalize_app_dir,analyze_extensions,load_app_info,describe_app,scan_users)

def find_running_shadowbot() -> List[str]:
    """返回正在运行的影刀相关进程名。"""
    running: List[str] = []
    try:
        completed = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "Get-Process | Select-Object -ExpandProperty ProcessName",
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        names = {line.strip() for line in completed.stdout.splitlines() if line.strip()}
    except (OSError, subprocess.SubprocessError):
        return running

    for name in sorted(names):
        if name in SHADOWBOT_PROCESS_NAMES or name.startswith("ShadowBot"):
            running.append(name)
    return running


def ensure_closed(force: bool = False, log: LogFn = _noop_log) -> None:
    running = find_running_shadowbot()
    if not running:
        return
    msg = "检测到影刀进程仍在运行: " + ", ".join(running)
    if not force:
        raise RuntimeError(msg + "。请先完全退出影刀后再迁移。")
    log(msg + "（已选择强制继续）")


def _win_long_path(path: Path) -> str:
    """Windows 长路径前缀，突破 MAX_PATH=260 限制。"""
    resolved = str(Path(path).resolve())
    if os.name != "nt":
        return resolved
    if resolved.startswith("\\\\?\\"):
        return resolved
    if resolved.startswith("\\\\"):
        return "\\\\?\\UNC\\" + resolved[2:]
    return "\\\\?\\" + resolved


def _clear_readonly(path: Path) -> None:
    try:
        if path.exists():
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    except OSError:
        pass


def _rmtree_onerror(func, path, _exc_info) -> None:
    """处理只读/.git 等导致的删除失败。"""
    try:
        _clear_readonly(Path(path))
        func(path)
    except OSError:
        pass


def _rmtree(path: Path) -> None:
    if not path.exists():
        return
    target = _win_long_path(path) if os.name == "nt" else str(path)
    try:
        shutil.rmtree(target, onerror=_rmtree_onerror)
    except OSError:
        # 最后手段：用 cmd rd，忽略个别拒绝访问的文件
        if os.name == "nt":
            subprocess.run(
                ["cmd", "/c", "rd", "/s", "/q", str(path)],
                check=False,
                capture_output=True,
            )
        if path.exists():
            raise


def _ignore_junk(_dir: str, names: List[str]) -> Set[str]:
    ignored: Set[str] = set()
    for name in names:
        if name in SKIP_DIR_NAMES or name.endswith(".pyc") or name.endswith(".pyo"):
            ignored.add(name)
    return ignored


def _cleanup_skip_dirs(root: Path, log: LogFn) -> None:
    """尽力删除目标中残留的 .git 等目录（不参与运行）。"""
    if not root.is_dir():
        return
    for dirpath, dirnames, _filenames in os.walk(root, topdown=True):
        for name in list(dirnames):
            if name not in SKIP_DIR_NAMES:
                continue
            target = Path(dirpath) / name
            log(f"清理残留目录: {target}")
            try:
                _rmtree(target)
            except OSError as exc:
                log(f"警告: 无法删除 {target}: {exc}（可忽略，不影响运行）")
            dirnames.remove(name)


def _replace_dir(
    src: Path,
    dst: Path,
    log: LogFn,
    *,
    skip_pycache: bool = False,
) -> None:
    del skip_pycache  # 兼容旧参数；一律跳过垃圾目录
    log(f"复制 {src.name} → {dst}")

    # 扩展目录优先 robocopy：可排除 .git，减少「拒绝访问」
    if os.name == "nt":
        ok = _robocopy_tree(
            src,
            dst,
            log,
            extra_exclude_dirs=sorted(SKIP_DIR_NAMES - {"__pycache__"}),
            label=src.name,
            purge=True,
        )
        if ok:
            _cleanup_skip_dirs(dst, log)
            return
        log("robocopy 复制失败，改用长路径 copytree…")

    if dst.exists():
        log(f"删除目标旧目录: {dst.name}")
        try:
            _rmtree(dst)
        except OSError as exc:
            log(f"警告: 整目录删除失败，改为覆盖复制: {exc}")
            _cleanup_skip_dirs(dst, log)
    if os.name == "nt":
        # dirs_exist_ok 用于目标删不干净时继续写入
        shutil.copytree(
            _win_long_path(src),
            _win_long_path(dst),
            ignore=_ignore_junk,
            dirs_exist_ok=True,
        )
    else:
        shutil.copytree(src, dst, ignore=_ignore_junk, dirs_exist_ok=True)
    _cleanup_skip_dirs(dst, log)


def _robocopy_tree(
    src: Path,
    dst: Path,
    log: LogFn,
    *,
    extra_exclude_dirs: Optional[Sequence[str]] = None,
    label: str = "目录",
    purge: bool = False,
) -> bool:
    """用 robocopy 复制目录树：支持长路径，默认跳过 __pycache__ / .git 等。"""
    dst.mkdir(parents=True, exist_ok=True)
    exclude_dirs = sorted(SKIP_DIR_NAMES)
    if extra_exclude_dirs:
        for name in extra_exclude_dirs:
            if name not in exclude_dirs:
                exclude_dirs.append(name)
    cmd = [
        "robocopy",
        str(src),
        str(dst),
        "/E",
        "/XD",
        *exclude_dirs,
        "/XF",
        "*.pyc",
        "*.pyo",
        "/R:2",
        "/W:1",
        "/NFL",
        "/NDL",
        "/NJH",
        "/NJS",
        "/nc",
        "/ns",
        "/np",
    ]
    # /PURGE：目标有、源没有的也删掉（实现“替换”效果，且可不先整目录 rmtree）
    if purge:
        cmd.extend(["/PURGE", "/IS", "/IT", "/IM"])  # 同大小、同时间的文件内容也可能不同
    log(f"使用 robocopy 复制{label}（跳过 .git/__pycache__ 等，支持长路径）…")
    completed = subprocess.run(cmd, capture_output=True, text=True, check=False)
    # robocopy: 0-7 表示成功（有复制/有跳过等）
    if completed.returncode <= 7:
        log(f"robocopy 完成，退出码={completed.returncode}")
        return True
    log(f"robocopy 失败，退出码={completed.returncode}")
    if completed.stdout:
        log(completed.stdout[-500:])
    if completed.stderr:
        log(completed.stderr[-500:])
    return False


def backup_app(app_path: Path, log: LogFn = _noop_log) -> Path:
    """备份目标应用。默认排除 venv，避免 backup_ 后缀把路径撑破 260 限制。"""
    stamp = datetime.now().strftime("%Y%m%d%H%M%S%f")
    backup = app_path.with_name(f"{app_path.name}_backup_{stamp}")
    log(f"备份目标应用到: {backup}")
    log("备份将排除 venv / __pycache__（可用源应用重新迁移 Python 库）")

    if os.name == "nt":
        ok = _robocopy_tree(
            app_path,
            backup,
            log,
            extra_exclude_dirs=["venv"],
            label="备份",
        )
        if ok:
            return backup
        log("robocopy 备份失败，改用长路径 copytree…")

    def ignore(directory: str, names: List[str]) -> Set[str]:
        ignored = _ignore_junk(directory, names)
        # 仅在应用根目录跳过 venv
        try:
            if Path(directory).resolve() == Path(app_path).resolve() and "venv" in names:
                ignored.add("venv")
        except OSError:
            if "venv" in names:
                ignored.add("venv")
        return ignored

    if os.name == "nt":
        shutil.copytree(_win_long_path(app_path), _win_long_path(backup), ignore=ignore)
    else:
        shutil.copytree(app_path, backup, ignore=ignore)
    return backup


def _robocopy_venv(src: Path, dst: Path, log: LogFn) -> bool:
    return _robocopy_tree(src, dst, log, label="venv", purge=True)


def find_user_db(app_path: Path) -> Optional[Path]:
    """由应用目录定位 users/<id>/user.db3。"""
    app_path = normalize_app_dir(Path(app_path))
    # .../users/<uid>/apps/<appid>
    try:
        users_dir = app_path.parent.parent
        db = users_dir / "user.db3"
        if db.is_file():
            return db
    except Exception:  # noqa: BLE001
        return None
    return None


def mark_app_unsynced(
    app_path: Path,
    *,
    app_name: Optional[str] = None,
    log: LogFn = _noop_log,
) -> bool:
    """把目标应用在 user.db3 标成未同步，避免联网后被云端空白版覆盖。

    影刀以 isSynchronized=1 视为已与云端一致，登录时会直接拉云端。
    设为 0 后，打开时通常会提示冲突，需选择「以本地为准」并保存。
    """
    import sqlite3

    app_path = normalize_app_dir(Path(app_path))
    db_path = find_user_db(app_path)
    if not db_path:
        log("警告: 未找到 user.db3，无法标记未同步状态")
        return False

    app_uuid = app_path.name
    if app_name is None:
        try:
            app_name = str(
                read_package(app_path / "xbot_robot" / "package.json").get("name")
                or app_uuid
            )
        except (OSError, json.JSONDecodeError):
            app_name = app_uuid

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    # developTimestamp 使用毫秒；在原值基础上加大，提高本地“更新”权重
    bump = int(datetime.now().timestamp() * 1000)

    try:
        con = sqlite3.connect(str(db_path))
        cur = con.cursor()
        row = cur.execute(
            "SELECT developTimestamp, isSynchronized, name FROM developmentsync_apps_v2 WHERE uuid=?",
            (app_uuid,),
        ).fetchone()
        if not row:
            log(f"警告: user.db3 中无应用记录 {app_uuid}，跳过未同步标记")
            con.close()
            return False

        old_ts = int(row[0] or 0)
        new_ts = max(old_ts + 1, bump)
        cur.execute(
            """
            UPDATE developmentsync_apps_v2
            SET isSynchronized=0,
                developTimestamp=?,
                modifyTime=?,
                name=?,
                isRecycleBin=0,
                recycleTime=NULL
            WHERE uuid=?
            """,
            (new_ts, now_str, app_name, app_uuid),
        )
        # 兼容旧表（若有数据）
        try:
            cur.execute(
                """
                UPDATE development_apps
                SET isSynchronized=0,
                    developTimestamp=?,
                    modifyTime=?,
                    name=?
                WHERE uuid=?
                """,
                (new_ts, now_str, app_name, app_uuid),
            )
        except sqlite3.Error:
            pass
        con.commit()
        con.close()
        log(
            f"已标记未同步: {app_uuid} (isSynchronized 1→0, developTimestamp {old_ts}→{new_ts})"
        )
        log("联网打开若提示冲突，请选择「以本地数据为准」，然后立刻保存")
        return True
    except sqlite3.Error as exc:
        log(f"警告: 写入 user.db3 失败: {exc}")
        return False


def invalidate_package_signature(robot_dir: Path, log: LogFn = _noop_log) -> None:
    """修改 package.json 后必须去掉旧签名，否则影刀会提示「应用文件已损坏」。"""
    robot_dir = Path(robot_dir)
    removed = []
    for name in ("package.sigstore", "package.sig"):
        path = robot_dir / name
        if path.is_file():
            path.unlink()
            removed.append(name)
    if removed:
        log("已删除旧签名文件（避免影刀校验失败）: " + ", ".join(removed))
    else:
        log("未发现 package.sigstore，跳过签名清理")


def rewrite_package_identity(
    package_path: Path,
    uuid: str,
    name: Optional[str] = None,
    log: LogFn = _noop_log,
) -> dict:
    data = read_package(package_path)
    old_uuid = data.get("uuid")
    old_name = data.get("name")
    data["uuid"] = uuid
    if name is not None and name.strip():
        data["name"] = name.strip()
    write_package(package_path, data)
    log(f"改写 package.json: uuid {old_uuid} → {uuid}")
    if name is not None and name.strip() and name.strip() != old_name:
        log(f"改写 package.json: name {old_name} → {name.strip()}")
    invalidate_package_signature(package_path.parent, log=log)
    return data


def _dir_file_count(path: Path, *, exclude_skip_dirs: bool = True) -> int:
    """统计目录文件数；默认忽略 .git / __pycache__ 等不参与运行的内容。"""
    if not path.is_dir():
        return 0
    count = 0
    for p in path.rglob("*"):
        if not p.is_file():
            continue
        if exclude_skip_dirs and any(part in SKIP_DIR_NAMES for part in p.parts):
            continue
        count += 1
    return count


def validate_extensions_migrated(source: Path, target: Path) -> List[str]:
    """校验扩展指令、魔法指令是否完整迁移。"""
    errors: List[str] = []
    warnings: List[str] = []
    src_ext = analyze_extensions(source)
    dst_ext = analyze_extensions(target)

    if dst_ext.missing_selectors:
        errors.append("目标缺少元素库 XML: " + ", ".join(dst_ext.missing_selectors))
    src_folders = set(src_ext.folders)
    dst_folders = set(dst_ext.folders)
    missing = sorted(src_folders - dst_folders)
    if missing:
        errors.append("扩展目录未完整复制: " + ", ".join(missing))

    # 源声明的依赖在目标中必须存在
    still_missing = sorted(name for name in src_ext.declared_all if name not in dst_folders)
    if still_missing:
        errors.append("目标缺少声明的扩展依赖: " + ", ".join(still_missing))

    # 逐个扩展：必须有 package.json；有效文件数允许因跳过 .git/缓存而略少
    for name in sorted(src_folders & dst_folders):
        src_dir = source / "xbot_extensions" / name
        dst_dir = target / "xbot_extensions" / name
        if not (dst_dir / "package.json").is_file():
            errors.append(f"扩展 {name} 缺少 package.json")
            continue
        src_count = _dir_file_count(src_dir)
        dst_count = _dir_file_count(dst_dir)
        if dst_count == 0:
            errors.append(f"扩展 {name} 目标目录为空")
        elif dst_count < max(1, int(src_count * 0.85)):
            # 有效文件明显偏少才判失败（预留拷贝遗漏）
            errors.append(
                f"扩展 {name} 有效文件明显偏少: 源={src_count} 目标={dst_count}"
            )
        elif dst_count != src_count:
            warnings.append(
                f"扩展 {name} 有效文件数差异(可忽略): 源={src_count} 目标={dst_count}"
            )

    # requirements.txt
    src_req = source / "xbot_extensions" / "requirements.txt"
    dst_req = target / "xbot_extensions" / "requirements.txt"
    if src_req.is_file() and not dst_req.is_file():
        errors.append("缺少 xbot_extensions/requirements.txt")

    # magic_activities
    for rel in ("xbot_robot/magic_activities", "xbot_robot/.dev/magic_activities"):
        src_magic = source / rel
        if not src_magic.is_dir():
            continue
        dst_magic = target / rel
        if not dst_magic.is_dir():
            errors.append(f"缺少魔法指令目录: {rel}")
            continue
        src_files = {p.name for p in src_magic.glob("*.py")}
        dst_files = {p.name for p in dst_magic.glob("*.py")}
        miss = sorted(src_files - dst_files)
        if miss:
            errors.append(f"{rel} 缺少文件: " + ", ".join(miss))

    # 警告不阻断，但留给调用方日志；这里仅返回错误
    _ = warnings
    return errors


def validate_app(
    app_path: Path,
    expected_uuid: str,
    *,
    source_for_ext: Optional[Path] = None,
) -> List[str]:
    errors: List[str] = []
    robot = app_path / "xbot_robot"
    pkg = robot / "package.json"
    if not robot.is_dir():
        errors.append("缺少 xbot_robot 目录")
        return errors
    if not pkg.is_file():
        errors.append("缺少 package.json")
        return errors
    try:
        data = read_package(pkg)
    except (OSError, json.JSONDecodeError) as exc:
        errors.append(f"package.json 无法解析: {exc}")
        return errors
    if data.get("uuid") != expected_uuid:
        errors.append(
            f"uuid 不匹配: package={data.get('uuid')} expected={expected_uuid}"
        )
    if data.get("encrypt_bot"):
        errors.append("应用标记为加密(encrypt_bot=true)，个人侧可能无法编辑")
    flows = data.get("flows") or []
    if not flows:
        errors.append("flows 为空，可能未复制成功")
    dev = robot / ".dev"
    has_main = any(robot.glob("main.py*")) or any(robot.glob("main.pybx"))
    has_flow_json = (dev.is_dir() and any(dev.glob("*.flow.json"))) or any(
        robot.glob("*.flow.json")
    )
    if not has_main and not has_flow_json:
        errors.append("未找到 main 流程或 .flow.json 文件")

    if source_for_ext is not None:
        errors.extend(validate_extensions_migrated(source_for_ext, app_path))
    else:
        local = analyze_extensions(app_path)
        if local.missing_selectors:
            errors.append("xbot_selectors 缺少元素库 XML: " + ", ".join(local.missing_selectors))
        if local.missing_folders:
            errors.append(
                "xbot_extensions 缺少声明依赖: " + ", ".join(local.missing_folders)
            )
    return errors


def write_pip_requirements_sidecar(
    app_dir: Path, specs: Sequence[str], log: LogFn = _noop_log
) -> Optional[Path]:
    """额外写出纯 pip 依赖清单，不覆盖影刀原有 requirements.txt。"""
    if not specs:
        return None
    path = app_dir / "xbot_extensions" / "requirements.pip.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    content = (
        "# pip packages collected from app + extension external_dependencies\n"
        + "\n".join(specs)
        + "\n"
    )
    path.write_text(content, encoding="utf-8")
    log(f"已写入 pip 依赖清单: {path} ({len(specs)} 项)")
    return path


def migrate_venv(source: Path, target: Path, log: LogFn = _noop_log) -> None:
    """迁移 Python 虚拟环境，保证扩展的 external_dependencies 可用。

    个人账号目录 UUID 更长，直接 copytree 易触发 Windows MAX_PATH(260) 导致 WinError 3。
    策略：优先 robocopy（跳过可再生的 __pycache__）→ 长路径 copytree 兜底。
    """
    src_venv = source / "venv"
    if not src_venv.is_dir():
        log("源应用无 venv，跳过 Python 环境迁移")
        return
    dst_venv = target / "venv"
    log("正在迁移 venv（扩展 Python 依赖，可能较慢）…")

    ok = False
    if os.name == "nt":
        try:
            ok = _robocopy_venv(src_venv, dst_venv, log)
        except OSError as exc:
            log(f"robocopy 异常: {exc}")

    if not ok:
        log("改用长路径 copytree（仍跳过 __pycache__）…")
        _replace_dir(src_venv, dst_venv, log, skip_pycache=True)

    cfg = dst_venv / "pyvenv.cfg"
    if cfg.is_file():
        log(f"保留 venv 配置: {cfg}")
    else:
        log("警告: 迁移后未找到 pyvenv.cfg，请确认 venv 是否完整")


def migrate_app(
    source: Path,
    target: Path,
    target_name: Optional[str] = None,
    *,
    keep_source_name: bool = False,
    force_if_running: bool = False,
    skip_backup: bool = False,
    copy_venv: bool = True,
    log: LogFn = _noop_log,
) -> MigrateResult:
    source = normalize_app_dir(Path(source))
    target = normalize_app_dir(Path(target))

    if not source.is_dir():
        return MigrateResult(False, f"源应用目录不存在: {source}")
    if not (source / "xbot_robot" / "package.json").is_file():
        return MigrateResult(False, f"源目录不是有效影刀应用: {source}")
    if not target.is_dir():
        return MigrateResult(False, f"目标应用目录不存在: {target}")
    if source.resolve() == target.resolve():
        return MigrateResult(False, "源与目标不能是同一目录")

    target_uuid = target.name
    if not UUID_RE.match(target_uuid) and not target_uuid:
        return MigrateResult(False, f"无法从目标目录名得到 uuid: {target}")

    try:
        ensure_closed(force=force_if_running, log=log)
    except RuntimeError as exc:
        return MigrateResult(False, str(exc))

    src_pkg = read_package(source / "xbot_robot" / "package.json")
    if src_pkg.get("encrypt_bot"):
        log("警告: 源应用 encrypt_bot=true，迁移后可能无法在个人账号编辑")

    src_ext = analyze_extensions(source)
    log(
        f"源扩展分析: 目录={src_ext.folder_count}, 声明依赖={len(src_ext.declared_all)}, "
        f"魔法指令={len(src_ext.magic_modules)}, pip={len(src_ext.pip_requirements)}"
    )
    if src_ext.missing_folders:
        log("警告: 源应用本身缺少扩展目录: " + ", ".join(src_ext.missing_folders))
    if src_ext.ipaas_deps:
        log(
            "提示: 含 iPaaS 连接器依赖，个人账号需具备相应连接器权限: "
            + ", ".join(src_ext.ipaas_deps)
        )
    for code in src_ext.folders:
        title = src_ext.extension_names.get(code, "")
        log(f"  扩展: {code}" + (f" ({title})" if title else ""))
    for mod in src_ext.magic_modules:
        log(f"  魔法指令: {mod}")

    if keep_source_name:
        final_name = str(src_pkg.get("name") or target_uuid)
    elif target_name is not None:
        final_name = target_name
    else:
        try:
            final_name = str(
                read_package(target / "xbot_robot" / "package.json").get("name")
                or src_pkg.get("name")
                or target_uuid
            )
        except (OSError, json.JSONDecodeError):
            final_name = str(src_pkg.get("name") or target_uuid)

    backup_path = None
    try:
        if not skip_backup:
            try:
                backup_path = backup_app(target, log=log)
            except OSError as exc:
                log(f"警告: 备份失败（不中断迁移）: {exc}")
                log("可勾选「跳过备份」后重试，或手动复制目标目录后再迁移")
                backup_path = None

        for dirname in COPY_DIRS:
            src_dir = source / dirname
            if not src_dir.is_dir():
                log(f"跳过不存在的目录: {dirname}")
                continue
            _replace_dir(src_dir, target / dirname, log)
            if dirname == "xbot_extensions":
                log(
                    f"已复制扩展目录 {len(list((target / dirname).iterdir()))} 项 "
                    f"(含自定义指令与传递依赖)"
                )

        venv_ok = False
        if copy_venv:
            try:
                migrate_venv(source, target, log=log)
                venv_ok = (target / "venv" / "pyvenv.cfg").is_file()
            except OSError as exc:
                # 路径过长等不应阻断扩展指令主体迁移
                log(f"警告: venv 迁移失败: {exc}")
                log(
                    "扩展指令已复制。可在影刀打开应用自动装依赖，"
                    "或关闭「迁移 venv」仅迁核心后手动处理。"
                )
                venv_ok = False
        else:
            log("已跳过 venv；若扩展缺库，请在影刀中打开应用触发依赖安装，或重新勾选迁移 venv")

        # 额外写出纯 pip 清单（保留影刀原 requirements.txt 不动）
        write_pip_requirements_sidecar(target, src_ext.pip_requirements, log=log)

        pkg_path = target / "xbot_robot" / "package.json"
        rewrite_package_identity(pkg_path, target_uuid, final_name, log=log)

        errors = validate_app(target, target_uuid, source_for_ext=source)
        if errors:
            return MigrateResult(
                False,
                "迁移后校验失败:\n- " + "\n- ".join(errors),
                backup_path=backup_path,
                target_path=target,
            )

        dst_ext = analyze_extensions(target)
        flow_count = len(read_package(pkg_path).get("flows") or [])
        synced_ok = mark_app_unsynced(target, app_name=final_name, log=log)

        return MigrateResult(
            True,
            (
                f"迁移成功:「{final_name}」→ {target_uuid}\n"
                f"流程数: {flow_count}\n"
                f"扩展指令: {dst_ext.folder_count} 个目录 / "
                f"声明依赖 {len(dst_ext.declared_all)} 项\n"
                f"魔法指令: {len(dst_ext.magic_modules)}  |  pip依赖: {len(dst_ext.pip_requirements)}\n"
                f"venv: {'已迁移' if venv_ok else ('失败/未迁移（不影响扩展指令文件）' if copy_venv else '已跳过')}\n"
                f"云同步标记: {'已设为未同步' if synced_ok else '未能写入 user.db3'}\n"
                f"\n联网后保留本地完整版的步骤：\n"
                f"1. 打开影刀个人账号中的该应用\n"
                f"2. 若弹出冲突/云端备份提示：选择「以本地为准」或点「否」\n"
                f"3. 确认能看到全部流程后，立刻点「保存」上传到云端\n"
                f"4. 保存成功后再换设备/重开，才不会被空白云端覆盖"
            ),
            backup_path=backup_path,
            target_path=target,
        )
    except Exception as exc:  # noqa: BLE001 - surface to UI
        return MigrateResult(
            False,
            f"迁移失败: {exc}",
            backup_path=backup_path,
            target_path=target,
        )


def format_users_report(users: Sequence[UserInfo]) -> str:
    lines: List[str] = []
    for user in users:
        lines.append(user.label)
        if not user.apps:
            lines.append("  (无应用)")
            continue
        for app in user.apps:
            lines.append(
                f"  - {app.name} | {app.app_id} | flows={app.flow_count}"
                f"{' | encrypted' if app.encrypt_bot else ''}"
            )
    return "\n".join(lines)


def open_in_explorer(path: Path) -> None:
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(str(path))
    subprocess.run(["explorer", str(path)], check=False)


def is_valid_app_dir(path: Path) -> bool:
    path = normalize_app_dir(path)
    return (path / "xbot_robot" / "package.json").is_file()
