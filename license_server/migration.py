"""Migration input validation and server-side execution. No client-selected destinations or executable paths."""

import json, ntpath, re, stat, struct
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZIP_STORED
from sb_migrate import core, cloud, signing

LIMIT = 100 * 1024**2


class Invalid(Exception):
    pass


def unpack(stream, root, source_id):
    if not core.UUID_RE.fullmatch(source_id):
        raise Invalid("应用编号无效")
    size = stream.seek(0, 2)
    if size < 22 or size > LIMIT:
        raise Invalid("上传大小不符合要求")
    stream.seek(-22, 2)
    magic, disk, start, n, count, length, offset, comment = struct.unpack(
        "<4s4H2IH", stream.read(22)
    )
    if (
        magic != b"PK\x05\x06"
        or disk
        or start
        or n != count
        or comment
        or count > 5000
        or length > 4 * 1024**2
        or offset + length + 22 != size
    ):
        raise Invalid("应用归档目录异常")
    source = root / source_id
    seen = set()
    total = 0
    with ZipFile(stream) as z:
        if len(z.filelist) != count:
            raise Invalid("文件数不一致")
        for entry in z.infolist():
            name = entry.orig_filename
            parts = name.split("/")
            if (
                len(name) > 650
                or not 2 <= len(parts) <= 32
                or name != entry.filename
                or name.casefold() in seen
                or any(
                    not p
                    or p[-1] in ". "
                    or len(p) > 180
                    or ntpath.isreserved(p)
                    or re.search(r'[\\:<>?"*|\x00-\x1f]|~\d', p)
                    or p.lower() in cloud.SKIP_PACKAGE_DIRS
                    for p in parts
                )
                or parts[0] not in ("xbot_robot", "xbot_selectors", "xbot_extensions")
                or parts[0] == "xbot_extensions"
                and (len(parts) != 3 or parts[-1] != "package.json")
                or entry.compress_type != ZIP_STORED
                or entry.flag_bits & 1
                or stat.S_IFMT(entry.external_attr >> 16) not in (0, stat.S_IFREG)
            ):
                raise Invalid("不支持的文件名、目录或归档格式")
            seen.add(name.casefold())
            total += entry.file_size
            if (
                total > LIMIT
                or entry.file_size
                > (8 if name.lower().endswith(".json") else 64) * 1024**2
            ):
                raise Invalid("文件过大")
            path = source.joinpath(*parts)
            if not path.resolve().is_relative_to(source):
                raise Invalid("无效路径")
            path.parent.mkdir(parents=True, exist_ok=True)
            with z.open(entry) as src, path.open("xb") as out:
                while block := src.read(131072):
                    out.write(block)
    robot = source / "xbot_robot"
    pkg = core.read_package(robot / "package.json")
    if (
        not isinstance(pkg, dict)
        or pkg.get("uuid") != source_id
        or pkg.get("encrypt_bot")
        or not isinstance(pkg.get("flows"), list)
    ):
        raise Invalid("需要未加密的开发版应用")
    for name in [pkg.get("startup"), *(f.get("filename") for f in pkg["flows"])]:
        if name and (
            not isinstance(name, str)
            or ntpath.isreserved(name)
            or re.search(r"[:/\\]", name)
        ):
            raise Invalid("非法流程路径")
    if core.validate_app(source, source_id):
        raise Invalid("应用或依赖校验失败")
    if (robot / "package.sig").exists():
        raise Invalid("不支持旧版签名")
    return source


def execute(stream, plan, provider, allowed):
    with TemporaryDirectory(prefix="yd-job-") as tmp:
        source = unpack(stream, Path(tmp), plan["source"])
        info = core.load_app_info("", source)
        if not info or info.name != plan["name"] or info.is_release:
            raise Invalid("应用信息已变化")
        report = core.analyze_extensions(source)
        with cloud.prepare(source) as payload:
            _, signed = cloud.inspect_payload(payload)
            if signed:
                if getattr(provider, "supports_signed_copy", False) is not True:
                    raise Invalid("服务器缺少签名运行时")
                if not signing.check_sigstore(source):
                    raise Invalid("源签名校验失败")
            deps = dict(
                extensions=report.declared_all,
                pip=report.pip_requirements,
                selectors=sorted(report.selector_dependencies),
                magic=report.magic_modules,
                ipaas=report.ipaas_deps,
                flow_params=cloud.startup_flow_parameters(source),
                signed=signed,
            )
            results = []
            for target in plan["targets"]:
                user = target["user"]
                ok = False
                message = "授权已撤销，未提交"
                if allowed(user):
                    try:
                        record = cloud.deliver(
                            provider, payload, dict(target), deepcopy(deps)
                        )
                        ok = record.get("ok") is True
                        message = (
                            "已回查个人应用副本"
                            if ok
                            else "未确认成功，请核实目标账号后再重试"
                        )
                    except Exception:
                        message = "处理异常，请先核实远端状态"
                results.append(
                    dict(
                        user=user,
                        ok=ok,
                        message=message,
                        appId=target["appId"],
                        requestId=target["requestId"],
                        name=target["name"],
                        time=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    )
                )
            return results
