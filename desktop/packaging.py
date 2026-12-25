"""Build the ZIP the server accepts. No migration code runs in the client."""
import hashlib
import json
import ntpath
import os
import re
import shutil
import stat
from pathlib import Path
from tempfile import TemporaryFile
from zipfile import ZIP_STORED, ZipFile, ZipInfo

SKIP_PACKAGE_DIRS = frozenset({
    ".git", ".svn", ".hg", ".claude", ".idea", ".vscode",
    "__pycache__", ".pytest_cache", "venv", "venv310",
})
LIMIT = 100 * 1024**2
MAX_FILES = 5000
MAX_JSON = 8 * 1024**2
MAX_OTHER = 64 * 1024**2
_BAD = re.compile(r'[\\:<>?"*|\x00-\x1f]|~\d')


class PackagingError(ValueError):
    pass


def _link(path):
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def _part_ok(part):
    return (
        bool(part)
        and part[-1] not in ". "
        and len(part) <= 180
        and not ntpath.isreserved(part)
        and not _BAD.search(part)
        and part.lower() not in SKIP_PACKAGE_DIRS
    )


def _walk_files(root):
    if not root.is_dir():
        return
    if _link(root):
        raise PackagingError("应用目录包含链接，未生成提交归档")
    for current, dirs, files in os.walk(root, onerror=_raise, followlinks=False):
        current_path = Path(current)
        dirs[:] = sorted(name for name in dirs
                         if name.lower() not in SKIP_PACKAGE_DIRS)
        for name in list(dirs) + list(files):
            if _link(current_path / name):
                raise PackagingError("应用目录包含链接，未生成提交归档")
        for name in sorted(files):
            if name.lower() in SKIP_PACKAGE_DIRS:
                raise PackagingError("源应用包含服务器不接受的路径名: " + name)
            path = current_path / name
            if path.suffix.lower() in (".pyc", ".pyo"):
                continue
            yield path


def _raise(error):
    raise error


def _archive_name(root_name, path, root):
    relative = path.relative_to(root)
    parts = [root_name, *relative.parts]
    name = "/".join(parts)
    if len(name) > 650 or not 2 <= len(parts) <= 32 or not all(_part_ok(p) for p in parts):
        raise PackagingError("源应用包含服务器不接受的路径: " + name[:300])
    return name


def _check_entry(name, size, count):
    if count > MAX_FILES:
        raise PackagingError("服务器归档文件数超过上限")
    if size > (MAX_JSON if name.lower().endswith(".json") else MAX_OTHER):
        raise PackagingError("文件过大: " + name)
    return size


def _entry_paths(source, source_id):
    robot = source / "xbot_robot"
    package = robot / "package.json"
    if not package.is_file():
        raise PackagingError("应用缺少 xbot_robot/package.json")
    try:
        manifest = json.loads(package.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        raise PackagingError("package.json 无法读取") from None
    if not isinstance(manifest, dict) or manifest.get("uuid") != source_id:
        raise PackagingError("应用清单 UUID 与提交编号不一致")
    entries = []
    robot_bytes = 0
    package_bytes = package.stat().st_size
    for path in _walk_files(robot):
        name = _archive_name("xbot_robot", path, robot)
        entries.append((name, path))
        robot_bytes += path.stat().st_size
    selectors = source / "xbot_selectors"
    if selectors.is_dir():
        for path in _walk_files(selectors):
            entries.append((_archive_name("xbot_selectors", path, selectors), path))
    extensions = source / "xbot_extensions"
    if extensions.is_dir():
        for folder in sorted(extensions.iterdir(), key=lambda p: p.name):
            if not folder.is_dir():
                continue
            if _link(folder):
                raise PackagingError("扩展目录包含链接，未生成提交归档")
            manifest = folder / "package.json"
            if not manifest.is_file():
                continue
            name = "xbot_extensions/" + folder.name + "/package.json"
            if not _part_ok(folder.name) or len(name) > 650:
                raise PackagingError("扩展目录名不符合服务器要求: " + folder.name)
            entries.append((name, manifest))
    entries.sort(key=lambda item: item[0].casefold())
    seen = set()
    for name, path in entries:
        if name.casefold() in seen:
            raise PackagingError("归档包含重复路径: " + name)
        seen.add(name.casefold())
        _check_entry(name, path.stat().st_size, len(seen))
    return entries, robot_bytes, package_bytes


def build_archive(source, source_id):
    """Return (open TemporaryFile, summary). Caller closes the file."""
    source = Path(source)
    entries, robot_bytes, package_bytes = _entry_paths(source, source_id)
    total = sum(path.stat().st_size for _, path in entries)
    if total > LIMIT:
        raise PackagingError("服务器上传归档超过 100 MiB")
    output = TemporaryFile(prefix="yd-upload-")
    try:
        with ZipFile(output, "w", ZIP_STORED) as archive:
            for name, path in entries:
                info = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                info.compress_type = ZIP_STORED
                info.create_system = 3
                info.external_attr = (stat.S_IFREG | 0o600) << 16
                with path.open("rb") as source_file, archive.open(info, "w") as target:
                    shutil.copyfileobj(source_file, target, 1024 * 1024)
        output.seek(0)
        digest = hashlib.sha256()
        size = 0
        for block in iter(lambda: output.read(1024 * 1024), b""):
            digest.update(block)
            size += len(block)
        output.seek(0)
    except Exception:
        output.close()
        raise
    summary = dict(
        files=len(entries),
        archiveBytes=size,
        robotBytes=robot_bytes,
        packageBytes=package_bytes,
        sha256=digest.hexdigest(),
    )
    return output, summary
