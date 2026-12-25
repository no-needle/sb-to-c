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

# 运行应用不需要这些目录；复制/删除时常触发权限或路径问题
SKIP_DIR_NAMES = frozenset({
    "__pycache__",
    ".git",
    ".svn",
    ".hg",
    ".claude",
    ".idea",
    ".vscode",
})

DEFAULT_USERS_ROOT = Path.home() / "AppData" / "Local" / "ShadowBot" / "users"
COPY_DIRS = ("xbot_robot", "xbot_extensions", "copilot")
SHADOWBOT_PROCESS_NAMES = {
    "ShadowBot.Shell",
    "ShadowBot.Bridge",
    "ShadowBot.UIAutomation.Provider",
    "ShadowBot",
    "WinRobot",
}
UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)

LogFn = Callable[[str], None]


def _noop_log(msg: str) -> None:
    pass


def dep_name(spec: str) -> str:
    """activity_xxx==1.2.3 -> activity_xxx"""
    return str(spec).split("==", 1)[0].strip()


@dataclass
class ExtensionReport:
    """应用扩展/自定义指令依赖分析。"""

    folders: List[str] = field(default_factory=list)
    declared_direct: List[str] = field(default_factory=list)
    selector_dependencies: List[str] = field(default_factory=list)
    missing_selectors: List[str] = field(default_factory=list)
    declared_all: List[str] = field(default_factory=list)
    missing_folders: List[str] = field(default_factory=list)
    extra_folders: List[str] = field(default_factory=list)
    pip_requirements: List[str] = field(default_factory=list)
    magic_modules: List[str] = field(default_factory=list)
    ipaas_deps: List[str] = field(default_factory=list)
    extension_names: dict = field(default_factory=dict)  # code -> display name

    @property
    def folder_count(self) -> int:
        return len(self.folders)

    @property
    def ok(self) -> bool:
        return not self.missing_folders and not self.missing_selectors


@dataclass
class AppInfo:
    user_id: str
    app_id: str
    name: str
    path: Path
    encrypt_bot: bool = False
    package_version: Optional[int] = None
    flow_count: int = 0
    version: str = "1"
    authority: str = ""
    is_release: bool = False
    extension_count: int = 0
    magic_count: int = 0
    pip_dep_count: int = 0

    @property
    def label(self) -> str:
        flag = " [已加密]" if self.encrypt_bot else ""
        rel = " [Release]" if self.is_release else ""
        ext = f" [扩展{self.extension_count}]" if self.extension_count else ""
        return f"{self.name} ({self.app_id[:8]}…){flag}{rel}{ext}"

    @property
    def short_id(self) -> str:
        return self.app_id[:8] + "…" if len(self.app_id) > 8 else self.app_id


@dataclass
class UserInfo:
    user_id: str
    path: Path
    apps: List[AppInfo] = field(default_factory=list)

    @property
    def kind_hint(self) -> str:
        if self.user_id.isdigit():
            return "疑似企业"
        if UUID_RE.match(self.user_id):
            return "疑似个人"
        return "未知"

    @property
    def label(self) -> str:
        return f"{self.user_id}  [{self.kind_hint}]  应用数={len(self.apps)}"


@dataclass
class MigrateResult:
    ok: bool
    message: str
    backup_path: Optional[Path] = None
    target_path: Optional[Path] = None


def default_users_root() -> Path:
    return DEFAULT_USERS_ROOT


def read_package(package_path: Path) -> dict:
    with package_path.open("r", encoding="utf-8") as f:
        return json.load(f)


def write_package(package_path: Path, data: dict) -> None:
    with package_path.open("w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")


def normalize_app_dir(path: Path) -> Path:
    """若误选到 xbot_robot 子目录，自动回退到应用根目录。"""
    path = Path(path)
    if path.name == "xbot_robot" and (path.parent / "xbot_robot").exists():
        return path.parent
    if (path / "xbot_robot" / "package.json").is_file():
        return path
    if (path / "package.json").is_file() and path.name == "xbot_robot":
        return path.parent
    return path


def analyze_extensions(app_dir: Path) -> ExtensionReport:
    """递归分析应用内扩展指令、魔法指令与 pip 依赖。"""
    app_dir = normalize_app_dir(app_dir)
    report = ExtensionReport()
    ext_root = app_dir / "xbot_extensions"
    robot = app_dir / "xbot_robot"
    main_pkg_path = robot / "package.json"

    if ext_root.is_dir():
        report.folders = sorted(
            p.name for p in ext_root.iterdir() if p.is_dir() and not p.name.startswith(".")
        )

    declared: set[str] = set()
    pip_specs: set[str] = set()
    ipaas: set[str] = set()
    ext_names: dict = {}

    def absorb_pkg(data: dict, *, is_root: bool = False) -> None:
        for key in ("internaldependencies", "internalautodependencies", "selectordependencies"):
            for item in data.get(key) or []:
                name = dep_name(str(item))
                if name:
                    if key == "selectordependencies":
                        if str(item) not in report.selector_dependencies:
                            report.selector_dependencies.append(str(item))
                        continue
                    declared.add(name)
                    if is_root and key == "internaldependencies":
                        report.declared_direct.append(str(item))
        for item in data.get("external_dependencies") or []:
            spec = str(item).strip()
            if spec and not spec.startswith("#"):
                pip_specs.add(spec)
        for item in data.get("ipaasDependencies") or []:
            spec = str(item).strip()
            if spec:
                ipaas.add(spec)
        code = data.get("activity_code")
        name = data.get("name")
        if code and name:
            ext_names[str(code)] = str(name)

    if main_pkg_path.is_file():
        try:
            absorb_pkg(read_package(main_pkg_path), is_root=True)
        except (OSError, json.JSONDecodeError):
            pass

    # 扩展自身的 package.json（含嵌套依赖，如自定义指令依赖其它指令）
    if ext_root.is_dir():
        for pkg in ext_root.glob("*/package.json"):
            try:
                absorb_pkg(read_package(pkg))
            except (OSError, json.JSONDecodeError):
                continue

    magic_dir = robot / "magic_activities"
    if magic_dir.is_dir():
        report.magic_modules = sorted(
            p.name for p in magic_dir.glob("*.py") if p.name != "__init__.py"
        )
    # 可视化编辑器里也可能有一份
    magic_dev = robot / ".dev" / "magic_activities"
    if magic_dev.is_dir():
        for p in magic_dev.glob("*.py"):
            if p.name != "__init__.py" and p.name not in report.magic_modules:
                report.magic_modules.append(p.name)
        report.magic_modules.sort()

    selector_root = app_dir / "xbot_selectors"
    if report.selector_dependencies:
        required = {dep_name(item) for item in report.selector_dependencies}
        present = set()
        if selector_root.is_dir() and not selector_root.is_symlink() and not selector_root.is_junction():
            for folder in selector_root.iterdir():
                if folder.name not in required or folder.is_symlink() or folder.is_junction():
                    continue
                if folder.is_dir() and any(
                    xml.is_file() and not xml.is_symlink() and xml.stat().st_size
                    for xml in folder.glob("*.xml")
                ):
                    present.add(folder.name)
        report.missing_selectors = sorted(required - present)

    report.declared_all = sorted(declared)
    report.missing_folders = sorted(name for name in declared if name not in report.folders)
    report.extra_folders = sorted(name for name in report.folders if name not in declared)
    report.pip_requirements = sorted(pip_specs)
    report.ipaas_deps = sorted(ipaas)
    report.extension_names = ext_names
    # 去重 direct 并保持顺序
    seen = set()
    direct_unique = []
    for item in report.declared_direct:
        n = dep_name(item)
        if n not in seen:
            seen.add(n)
            direct_unique.append(item)
    report.declared_direct = direct_unique
    return report


def load_app_info(user_id: str, app_dir: Path) -> Optional[AppInfo]:
    app_dir = normalize_app_dir(app_dir)
    pkg = app_dir / "xbot_robot" / "package.json"
    if not pkg.is_file():
        return None
    try:
        data = read_package(pkg)
    except (OSError, json.JSONDecodeError):
        return None
    flows = data.get("flows") or []
    app_id = app_dir.name
    ext = analyze_extensions(app_dir)
    return AppInfo(
        user_id=user_id,
        app_id=app_id,
        name=str(data.get("name") or app_id),
        path=app_dir,
        encrypt_bot=bool(data.get("encrypt_bot")),
        package_version=data.get("package_version"),
        flow_count=len(flows) if isinstance(flows, list) else 0,
        version=str(data.get("version") or "1"),
        authority=str(data.get("authority") or ""),
        is_release=app_id.endswith("_Release"),
        extension_count=ext.folder_count,
        magic_count=len(ext.magic_modules),
        pip_dep_count=len(ext.pip_requirements),
    )


def describe_app(app: AppInfo) -> str:
    pkg_path = app.path / "xbot_robot" / "package.json"
    try:
        data = read_package(pkg_path)
    except (OSError, json.JSONDecodeError) as exc:
        return f"无法读取 package.json: {exc}"

    flow_names = []
    for flow in data.get("flows") or []:
        if isinstance(flow, dict):
            flow_names.append(str(flow.get("name") or flow.get("filename") or "?"))

    ext = analyze_extensions(app.path)
    lines = [
        f"名称: {app.name}",
        f"UUID: {app.app_id}",
        f"账号: {app.user_id}",
        f"路径: {app.path}",
        f"版本: {app.version}  |  package_version: {app.package_version}",
        f"权限: {app.authority or '-'}  |  加密: {'是' if app.encrypt_bot else '否'}",
        f"流程数: {app.flow_count}",
        f"扩展指令目录: {ext.folder_count}  |  声明依赖: {len(ext.declared_all)}",
        f"自定义魔法指令: {len(ext.magic_modules)}  |  pip依赖: {len(ext.pip_requirements)}",
        "",
        "流程列表:",
    ]
    if flow_names:
        lines.extend(f"  - {n}" for n in flow_names)
    else:
        lines.append("  (无)")

    lines.append("")
    lines.append("扩展/自定义指令:")
    if ext.folders:
        for code in ext.folders:
            title = ext.extension_names.get(code, "")
            mark = ""
            if code in ext.missing_folders:
                mark = " [缺失]"
            elif code in ext.extra_folders:
                mark = " [传递依赖]"
            suffix = f" — {title}" if title else ""
            lines.append(f"  - {code}{suffix}{mark}")
    else:
        lines.append("  (无)")

    if ext.missing_folders:
        lines.append("")
        lines.append("警告: 以下声明依赖在 xbot_extensions 中不存在:")
        lines.extend(f"  - {n}" for n in ext.missing_folders)

    if ext.selector_dependencies:
        lines.extend(["", "元素库 (xbot_selectors):"])
        for item in sorted(ext.selector_dependencies):
            mark = " [缺少 XML]" if dep_name(item) in ext.missing_selectors else ""
            lines.append(f"  - {item}{mark}")

    if ext.magic_modules:
        lines.append("")
        lines.append("魔法指令(magic_activities):")
        lines.extend(f"  - {n}" for n in ext.magic_modules)

    if ext.pip_requirements:
        lines.append("")
        lines.append("Python 依赖(external_dependencies):")
        lines.extend(f"  - {n}" for n in ext.pip_requirements)

    if ext.ipaas_deps:
        lines.append("")
        lines.append("iPaaS 连接器(需账号侧可用，无法纯本地复制):")
        lines.extend(f"  - {n}" for n in ext.ipaas_deps)

    return "\n".join(lines)


def scan_users(users_root: Optional[Path] = None) -> List[UserInfo]:
    root = Path(users_root or DEFAULT_USERS_ROOT)
    if not root.is_dir():
        return []

    users: List[UserInfo] = []
    for child in sorted(root.iterdir(), key=lambda p: p.name.lower()):
        if not child.is_dir() or child.name in {"Assistant"}:
            continue
        apps_dir = child / "apps"
        apps: List[AppInfo] = []
        if apps_dir.is_dir():
            for app_dir in sorted(apps_dir.iterdir(), key=lambda p: p.name.lower()):
                if not app_dir.is_dir():
                    continue
                info = load_app_info(child.name, app_dir)
                if info:
                    apps.append(info)
        users.append(UserInfo(user_id=child.name, path=child, apps=apps))
    return users


