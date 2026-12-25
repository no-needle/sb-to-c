"""Read-only preparation and per-recipient cloud submission sequence."""
from contextlib import contextmanager
from datetime import datetime
from uuid import uuid4
import re
import json
import os
from importlib.metadata import entry_points
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo
import shutil

from .errors import PublicError
from .transfer import put_file


def configured_provider():
    """Select the built-in Yingdao client or one installed SDK adapter.

    SB_MIGRATE_PROVIDER=none disables cloud writes. A custom entry point name
    keeps the existing extension route; HTTP requests can never choose code.
    """
    name = os.environ.get("SB_MIGRATE_PROVIDER", "").strip()
    if name.lower() in ("none", "off", "disabled"):
        return None
    if not name or name.lower() in ("yingdao", "default"):
        from .yingdao import YingdaoProvider

        return YingdaoProvider()
    providers = list(entry_points(group="sb_migrate.providers", name=name))
    if len(providers) != 1:
        raise RuntimeError("未找到唯一匹配的影刀授权适配器，请检查 SB_MIGRATE_PROVIDER")
    adapter = providers[0].load()()
    if not callable(getattr(adapter, "authorize", None)):
        raise RuntimeError("适配器缺少账号授权方法")
    return adapter


def digest(path):
    h = sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


@dataclass(frozen=True)
class Payload:
    robot: Path
    package: Path
    count: int

    def summary(self):
        return dict(files=self.count, robotBytes=self.robot.stat().st_size,
                    packageBytes=self.package.stat().st_size,
                    robotHash=digest(self.robot), packageHash=digest(self.package))

    def fingerprint(self):
        """Hash package content, not ZIP timestamps or other container metadata."""
        content = sha256()
        with ZipFile(self.robot) as archive:
            for name in sorted(archive.namelist()):
                content.update(name.encode("utf8"))
                content.update(b"\0")
                content.update(sha256(archive.read(name)).digest())
        return dict(files=self.count, contentHash=content.hexdigest(),
                    packageHash=digest(self.package))


def _raise(error):
    raise error


SKIP_PACKAGE_DIRS = frozenset({
    '.git', '.svn', '.hg', '.claude', '.idea', '.vscode',
    '__pycache__', '.pytest_cache', 'venv', 'venv310',
})


@contextmanager
def prepare(source):
    """Build a candidate cloud payload without modifying the source app."""
    root = source / 'xbot_robot'
    if root.is_symlink() or root.is_junction():
        raise ValueError('源应用目录不能是链接')
    selectors = source / 'xbot_selectors'
    if selectors.is_symlink() or selectors.is_junction():
        raise ValueError('元素库目录不能是链接')
    with TemporaryDirectory(prefix='sb-migrate-') as tmp:
        robot = Path(tmp) / 'xbot_robot.zip'
        package = Path(tmp) / 'package.json'
        count = 0
        flow_files = 0
        with ZipFile(robot, 'w', ZIP_DEFLATED, strict_timestamps=False) as archive:
            for folder, dirs, files in root.walk(on_error=_raise):
                dirs[:] = sorted(set(dirs) - SKIP_PACKAGE_DIRS)
                for name in dirs + files:
                    path = folder / name
                    if path.is_symlink() or path.is_junction():
                        raise ValueError('源应用包含链接，请先检查 ' + str(path.relative_to(root)))
                for name in sorted(files):
                    path = folder / name
                    if path == root / 'package.json':
                        shutil.copyfile(path, package)
                    elif path.suffix not in ('.pyc', '.pyo'):
                        archive.write(path, path.relative_to(root).as_posix())
                        count += 1
                        flow_files += 1
            if selectors.is_dir():
                for folder, dirs, files in selectors.walk(on_error=_raise):
                    dirs[:] = sorted(set(dirs) - SKIP_PACKAGE_DIRS)
                    for name in dirs + files:
                        path = folder / name
                        if path.is_symlink() or path.is_junction():
                            raise ValueError('元素库包含链接，请先检查 ' + str(path.relative_to(selectors)))
                    for name in sorted(files):
                        path = folder / name
                        if path.suffix in ('.pyc', '.pyo'):
                            continue
                        name_in_zip = Path('xbot_selectors') / path.relative_to(selectors)
                        archive.write(path, name_in_zip.as_posix())
                        count += 1
        if not package.is_file() or not flow_files:
            raise ValueError('缺少应用清单或流程文件')
        try:
            manifest = json.loads(package.read_text(encoding='utf-8-sig'))
        except (OSError, json.JSONDecodeError):
            raise ValueError('应用清单格式无效') from None
        if not isinstance(manifest, dict):
            raise ValueError('应用清单格式无效')
        if selectors.is_dir():
            codes = sorted({p.name for p in selectors.iterdir()
                            if p.is_dir() and p.name.startswith('element_')})
            declared = {str(item) for item in manifest.get('selectordependencies') or []}
            merged = sorted(declared | set(codes))
            if merged != sorted(manifest.get('selectordependencies') or []):
                manifest = dict(manifest, selectordependencies=merged)
                package.write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                                   encoding='utf8')
        with ZipFile(robot, 'a', ZIP_DEFLATED, strict_timestamps=False) as archive:
            info = ZipInfo('package.json', date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = ZIP_DEFLATED
            archive.writestr(info, package.read_bytes())
        count += 1
        with ZipFile(robot) as archive:
            if archive.testzip() is not None:
                raise ValueError('流程归档校验失败')
        yield Payload(robot, package, count)


def destination_name(source_name, when=None):
    """Avoid stacking timestamps when a delivered copy is distributed again."""
    base = re.sub(r'_云迁_接收于\d{4}年\d{2}月\d{2}日 \d{2}时\d{2}分\d{2}秒$', '', source_name)
    return base + (when or datetime.now()).strftime('_云迁_接收于%Y年%m月%d日 %H时%M分%S秒')


def targets(users, name):
    return [dict(user=user, name=name, appId=str(uuid4()), requestId=str(uuid4()))
            for user in users]


def _manifest(path):
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or not data.get("flows"):
        raise ValueError("应用清单缺少流程")
    return data


def startup_flow_parameters(source):
    """Read startup input parameters from plaintext .dev flow files.

    Encrypted flow definitions are not decompiled by this project, so they
    produce an empty list. The application itself is still migrated.
    """
    package = source / 'xbot_robot' / 'package.json'
    try:
        manifest = _manifest(package)
    except (OSError, ValueError, json.JSONDecodeError):
        return []
    startup = str(manifest.get('startup') or 'main')
    names = [startup + '.flow.json']
    for flow in manifest.get('flows') or []:
        if isinstance(flow, dict) and flow.get('name') == startup:
            filename = flow.get('filename')
            if isinstance(filename, str) and filename:
                names.append(filename if filename.endswith('.flow.json')
                             else filename + '.flow.json')
    dev = package.parent / '.dev'
    for name in dict.fromkeys(names):
        path = dev / name
        if not path.is_file() or path.is_symlink():
            continue
        try:
            raw = path.read_bytes()
            if not raw.lstrip().startswith(b'{'):
                return []
            data = json.loads(raw.decode('utf-8-sig'))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return []
        parameters = data.get('parameters') if isinstance(data, dict) else None
        if not isinstance(parameters, list):
            return []
        fields = ('name', 'direction', 'type', 'value', 'description', 'kind')
        return [{key: item[key] for key in fields if key in item}
                for item in parameters if isinstance(item, dict)]
    return []


def _replace_zip_manifest(path, manifest):
    """Rewrite only package.json inside a staged copy of the package."""
    payload = json.dumps(manifest, ensure_ascii=False, indent=2).encode('utf8')
    temporary = path.with_name(path.name + '.tmp')
    try:
        with ZipFile(path) as source, ZipFile(
                temporary, 'w', ZIP_DEFLATED, strict_timestamps=False) as target:
            found = False
            for info in source.infolist():
                if info.filename == 'package.json':
                    target.writestr('package.json', payload)
                    found = True
                else:
                    target.writestr(info, source.read(info.filename))
            if not found:
                target.writestr('package.json', payload)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def inspect_payload(payload):
    manifest = _manifest(payload.package)
    with ZipFile(payload.robot) as archive:
        names = archive.namelist()
        if len(names) != len(set(names)) or archive.testzip() is not None:
            raise ValueError("流程包条目重复或损坏")
        if "package.json" in names and json.loads(archive.read("package.json")) != manifest:
            raise ValueError("流程包内外的应用清单不一致")
        signed = any(name.lower() in {"package.sig", "package.sigstore"} for name in names)
    return manifest, signed


@contextmanager
def personal_copy(payload, target, session=None):
    """Stage one recipient at a time. Do not rewrite signed input or its signature."""
    manifest, signed = inspect_payload(payload)
    source_id = str(manifest.get("uuid", "")).casefold()
    if not source_id or source_id != target["sourceId"].casefold():
        raise ValueError("源应用标识与检查结果不一致")
    if target["appId"].casefold() == source_id:
        raise ValueError("个人副本需要新的应用标识")
    with TemporaryDirectory(prefix="sb-recipient-") as folder:
        root = Path(folder)
        package, robot = root / "package.json", root / "xbot_robot.zip"
        shutil.copyfile(payload.package, package)
        shutil.copyfile(payload.robot, robot)
        staged = Payload(robot, package, payload.count)
        if signed:
            sign_copy = getattr(session, "prepare_signed_copy", None)
            if not callable(sign_copy) or sign_copy(staged, dict(target)) is not True:
                raise ValueError("签名应用需要平台授权生成个人副本")
        else:
            copy = dict(manifest, uuid=target["appId"], name=target["name"])
            package.write_text(json.dumps(copy, ensure_ascii=False, indent=2), encoding="utf8")
            _replace_zip_manifest(robot, copy)
        actual, still_signed = inspect_payload(staged)
        if signed and not still_signed:
            raise ValueError("平台未返回签名副本")
        if actual.get("uuid") != target["appId"] or actual.get("name") != target["name"]:
            raise ValueError("目标清单与已确认的应用标识或名称不匹配")
        if actual["flows"] != manifest["flows"]:
            raise ValueError("目标流程声明与源应用不一致")
        yield staged


def deliver(provider, payload, target, dependencies):
    user = target['user']
    stage = '目标账号授权'
    try:
        with provider.authorize(user) as session:
            stage = '核对目标账号'
            if session.account_matches(user) is not True:
                raise ValueError(stage)
            stage = '核对个人账号类型'
            if session.is_personal_account() is not True:
                return dict(ok=False, message='未确认目标为个人账号，已跳过，未上传应用')
            stage = '生成个人应用副本'
            prepared = dict(dependencies)
            if isinstance(payload, Payload):
                manifest, _ = inspect_payload(payload)
                prepared["manifest"] = dict(manifest, uuid=target["appId"], name=target["name"])
            with personal_copy(payload, target, session) as staged:
                stage = '准备目标应用'
                if session.prepare_import(dict(target), prepared, staged.summary()) is not True:
                    raise ValueError(stage)
                for stage, file in [('流程上传', staged.robot), ('清单上传', staged.package)]:
                    if callable(getattr(type(session), 'upload_ticket', None)):
                        ticket = session.upload_ticket(file.name)
                        uploaded = put_file(ticket, file, set(provider.upload_hosts))
                    else:
                        uploaded = session.upload(file)
                    if uploaded is not True:
                        raise ValueError(stage)
                stage = '创建应用'
                remote_id = session.create()
                if not isinstance(remote_id, str) or remote_id.casefold() != target['appId'].casefold():
                    return dict(ok=False, message='创建结果与个人副本编号不一致，请核实目标账号')
            stage = '目标账号回查'
            if session.verify(user, remote_id, target['name']) is not True:
                raise ValueError(stage)
        return dict(ok=True, message='已在目标账号验证应用 ' + remote_id)
    except Exception as exc:
        if stage == '生成个人应用副本':
            return dict(ok=False, message='未能生成有效的个人副本，请核对平台签名支持和清单，未上传')
        if isinstance(exc, PublicError):
            return dict(ok=False, message=str(exc))
        # SDK exceptions can include signed URLs and account information.
        return dict(ok=False, message=stage + '未确认，请核实目标账号后再决定是否重试')
