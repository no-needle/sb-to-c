"""Local inventory and upload transport. Migration runs on the server."""
import json
import re
import secrets
import threading
import time
from datetime import datetime
from http.client import HTTPConnection, HTTPSConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from sb_migrate import catalog as core, credentials

from . import packaging

PAGE = Path(__file__).resolve().parent.parent / "sb_migrate/web.html"
TOKEN = secrets.token_urlsafe()
lock = threading.Lock()
apps = {}
manual = set()
history = []
plans = {}
LIC = None
SERVER = ""


def configure(lic, server):
    global LIC, SERVER
    LIC = lic
    SERVER = str(server).rstrip("/")
    plans.clear()


def register(app):
    path = app.path.resolve()
    key = str(path)
    apps[key] = path
    return dict(key=key, name=app.name, account=app.user_id, uuid=app.app_id,
                flows=app.flow_count, extensions=app.extension_count,
                flag="加密" if app.encrypt_bot else "Release" if app.is_release else "",
                modified=datetime.fromtimestamp(
                    (path / "xbot_robot/package.json").stat().st_mtime
                ).strftime("%Y-%m-%d %H:%M"))


def inventory():
    items = {}
    for user in core.scan_users():
        for app in user.apps:
            if not re.search(r"_backup_\d{14}(?:\d{6})?$", app.app_id):
                items[app.path.resolve()] = register(app)
    for path in manual - items.keys():
        app = core.load_app_info("手动添加", path)
        if app:
            items[path] = register(app)
    return sorted(items.values(), key=lambda x: x["modified"], reverse=True)


def _license_headers():
    if LIC is None:
        raise ValueError("授权服务尚未初始化")
    token = credentials.load(LIC.slot)
    if not token:
        raise ValueError("本机授权令牌不可用，请重新验证授权")
    return {"x-device": LIC.device, "Authorization": "Bearer " + token}


def _connection(timeout):
    parts = urlsplit(SERVER)
    if parts.scheme == "https" and parts.hostname:
        return HTTPSConnection(parts.hostname, parts.port, timeout=timeout)
    if parts.scheme == "http" and parts.hostname in ("127.0.0.1", "localhost"):
        return HTTPConnection(parts.hostname, parts.port, timeout=timeout)
    raise ValueError("迁移中枢地址无效或不安全")


def _server_error(status, raw):
    try:
        data = json.loads(raw.decode("utf8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        data = {}
    detail = data.get("detail") if isinstance(data, dict) else None
    if isinstance(detail, list):
        detail = "；".join(str(item) for item in detail)
    if detail:
        return str(detail)
    if status in (401, 403):
        return "迁移中枢授权失效或接收人未获授权，请重新检查"
    if status == 429:
        return "迁移中枢繁忙，请稍后再试"
    if status >= 500:
        return "迁移中枢暂时不可用，请稍后再试"
    return f"迁移中枢返回 HTTP {status}"


def _server_post(path, data, timeout=30):
    headers = _license_headers()
    headers["Content-Type"] = "application/json"
    body = json.dumps(data, ensure_ascii=False).encode("utf8")
    headers["Content-Length"] = str(len(body))
    connection = _connection(timeout)
    try:
        connection.request("POST", path, body=body, headers=headers)
        response = connection.getresponse()
        raw = response.read(2 * 1024 * 1024 + 1)
        status = response.status
    except (OSError, HTTPException):
        raise ValueError("无法连接迁移中枢，请检查网络和服务器地址") from None
    finally:
        connection.close()
    if len(raw) > 2 * 1024 * 1024:
        raise ValueError("迁移中枢响应过大")
    if status >= 400:
        raise ValueError(_server_error(status, raw))
    try:
        return json.loads(raw.decode("utf8")) if raw else {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError("迁移中枢返回格式无效") from None


def _server_upload(path, stream, plan, timeout=900):
    headers = _license_headers()
    headers.update({
        "Content-Type": "application/zip",
        "x-plan": plan,
    })
    stream.seek(0, 2)
    size = stream.tell()
    stream.seek(0)
    headers["Content-Length"] = str(size)
    connection = _connection(timeout)
    try:
        connection.request("POST", path, body=stream, headers=headers)
        response = connection.getresponse()
        raw = response.read(4 * 1024 * 1024 + 1)
        status = response.status
    except (OSError, HTTPException):
        raise ValueError("无法连接迁移中枢，请检查网络和服务器地址") from None
    finally:
        connection.close()
    if len(raw) > 4 * 1024 * 1024:
        raise ValueError("迁移中枢响应过大")
    if status >= 400:
        raise ValueError(_server_error(status, raw))
    try:
        return json.loads(raw.decode("utf8")) if raw else None
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError("迁移中枢返回格式无效") from None


def _source_data(data):
    src = data.get("src")
    source = apps.get(src)
    if not source or not source.is_dir():
        raise ValueError("找不到源应用，请重新扫描")
    info = core.load_app_info("", source)
    if not info:
        raise ValueError("源应用信息无法读取")
    manifest = core.read_package(source / "xbot_robot" / "package.json")
    if not isinstance(manifest, dict):
        raise ValueError("源应用 package.json 格式无效")
    source_id = manifest.get("uuid")
    if not isinstance(source_id, str) or not core.UUID_RE.fullmatch(source_id):
        raise ValueError("源应用缺少有效的 UUID")
    return source, info, manifest, source_id


def _user_list(data):
    users = data.get("users")
    if (not isinstance(users, list) or not users or len(users) > 30
            or len(set(users)) != len(users)
            or not all(isinstance(user, str) and user for user in users)):
        raise ValueError("请选择不重复的接收账号，单次最多 30 个")
    return users


def _validate_source(source, source_id, manifest, report):
    errors = []
    robot = source / "xbot_robot"
    if not robot.is_dir():
        errors.append("缺少 xbot_robot 目录")
        return errors
    package = robot / "package.json"
    if not package.is_file():
        errors.append("缺少 package.json")
        return errors
    if manifest.get("uuid") != source_id:
        errors.append("package.json 的 UUID 与提交编号不一致")
    if manifest.get("encrypt_bot"):
        errors.append("加密应用不能迁移到个人账号")
    flows = manifest.get("flows")
    if not isinstance(flows, list) or not flows:
        errors.append("package.json 的 flows 为空")
    dev = robot / ".dev"
    has_main = any(robot.glob("main.py*")) or any(robot.glob("main.pybx"))
    has_flow = ((dev.is_dir() and any(dev.glob("*.flow.json")))
                or any(robot.glob("*.flow.json")))
    if not has_main and not has_flow:
        errors.append("未找到主流程或 .flow.json 文件")
    if report.missing_selectors:
        errors.append("xbot_selectors 缺少元素库 XML: " + ", ".join(report.missing_selectors))
    if report.missing_folders:
        errors.append("xbot_extensions 缺少声明依赖: " + ", ".join(report.missing_folders))
    for name in report.declared_all:
        if not (source / "xbot_extensions" / name / "package.json").is_file():
            errors.append("xbot_extensions 缺少扩展清单: " + name)
    return errors


def _local_check(data, users):
    source, info, manifest, source_id = _source_data(data)
    errors = []
    warnings = []
    if info.encrypt_bot or info.is_release:
        errors.append("请选择未加密的开发版应用")
    report = core.analyze_extensions(source)
    errors.extend(_validate_source(source, source_id, manifest, report))
    signed = any((source / "xbot_robot" / name).is_file()
                 for name in ("package.sigstore", "package.sig"))
    if (source / "xbot_robot" / "package.sig").is_file():
        errors.append("检测到旧式 package.sig 签名；迁移中枢只支持 package.sigstore")
    dependencies = dict(
        extensions=report.declared_all,
        pip=report.pip_requirements,
        selectors=sorted(report.selector_dependencies),
        magic=report.magic_modules,
        ipaas=report.ipaas_deps,
        signed=signed,
    )
    if dependencies["ipaas"]:
        warnings.append(
            "检测到 iPaaS 连接器。企业连接凭据不会随流程包授权给个人账号，需核对个人端可用性。")
    if dependencies["selectors"]:
        warnings.append("元素库会随流程包复制到个人账号，目标端仍需确认元素和凭据可用。")
    if dependencies["extensions"]:
        warnings.append(
            "xbot_extensions 的代码不会上传，只提交各扩展的 package.json 供中枢校验。"
            "目标客户端会按依赖清单安装或核对扩展。社区版/基础账号不能使用高级或自定义指令集，"
            "相关应用会被服务端拒绝。")
    if isinstance(manifest, dict) and manifest.get("robot_type") == "activity":
        warnings.append(
            "源对象是自定义指令集而非普通应用；社区版/基础账号不能使用高级指令集，"
            "迁移可能被拒绝。")
    payload = None
    summary = None
    if not errors:
        stream = None
        try:
            stream, summary = packaging.build_archive(source, source_id)
        except (packaging.PackagingError, OSError) as exc:
            errors.append(str(exc))
        finally:
            if stream is not None:
                stream.close()
        if summary:
            payload = dict(
                files=summary["files"],
                archiveBytes=summary["archiveBytes"],
                robotBytes=summary["robotBytes"],
                packageBytes=summary["packageBytes"],
                sha256=summary["sha256"],
            )
    placeholder = [dict(user=user, appId="", status="服务器尚未生成提交计划")
                   for user in users]
    check = dict(
        name=info.name, flows=info.flow_count, extensions=info.extension_count,
        warnings=warnings, sourceId=source_id, errors=errors,
        dependencies=dependencies, available=False, payload=payload,
        destination="", targets=placeholder, plan=None,
    )
    if errors or not summary:
        return check
    result = _server_post("/migration/plan", {
        "users": users,
        "name": info.name,
        "source": source_id,
        "sha256": summary["sha256"],
        "signed": bool(signed),
    })
    plan = result.get("plan") if isinstance(result, dict) else None
    targets = result.get("targets") if isinstance(result, dict) else None
    destination = result.get("destination") if isinstance(result, dict) else None
    if not isinstance(plan, str) or not plan or not isinstance(targets, list):
        check["errors"].append("迁移中枢返回的提交计划无效")
        return check
    now = time.monotonic()
    for key in list(plans):
        if plans[key]["expires"] <= now:
            del plans[key]
    while len(plans) >= 32:
        del plans[next(iter(plans))]
    plans[plan] = dict(
        expires=now + 590, src=data["src"], users=list(users),
        source=source_id, sha256=summary["sha256"],
    )
    check.update(
        plan=plan, destination=str(destination or ""),
        targets=targets, available=True,
    )
    return check


def preflight(data):
    users = _user_list(data)
    try:
        return _local_check(data, users)
    except ValueError:
        raise


def submit(data):
    if data.get("confirmed") is not True:
        raise ValueError("请先确认迁移")
    plan = plans.pop(data.get("plan"), None)
    if not plan or plan["expires"] <= time.monotonic():
        raise ValueError("确认已过期或使用过，请重新检查")
    if plan["src"] != data.get("src") or plan["users"] != data.get("users"):
        raise ValueError("源应用或接收人已变化，请重新检查")
    source, info, manifest, source_id = _source_data(data)
    if source_id != plan["source"]:
        raise ValueError("源应用已变化，请重新检查")
    try:
        stream, summary = packaging.build_archive(source, source_id)
    except (packaging.PackagingError, OSError) as exc:
        raise ValueError(str(exc)) from None
    try:
        if summary["sha256"] != plan["sha256"]:
            raise ValueError("源文件在检查后发生变化，请重新检查")
        rows = _server_upload("/migration/submit", stream, data.get("plan"))
    finally:
        stream.close()
    if not isinstance(rows, list):
        raise ValueError("迁移中枢返回格式无效")
    history[:] = list(reversed(rows))[:50] + history[:max(0, 50 - len(rows))]
    return rows


batch_plans = {}


def desktop_dispatch(action, data):
    from sb_migrate import web as local
    if action == "/scan":
        return dict(local.dispatch(action,data),mode="desktop")
    if action == "/recipient":
        batch_plans.clear()
    if action == "/preflight":
        batch_plans.clear()
        sources = data.get("sources") or [data.get("src")]
        if not isinstance(sources,list) or len(set(sources)) != len(sources):
            raise ValueError("请选择不重复的应用")
        checks, planned = [], []
        for src in sources:
            check = local.preflight(dict(data,src=src))
            checks.append(check)
            if check.get("plan"):
                planned.append(local.plans.pop(check["plan"]))
        token = None
        if planned and len(planned)==len(checks):
            token = secrets.token_urlsafe()
            batch_plans[token] = (time.monotonic()+600,planned)
        return dict(checks=checks,plan=token)
    if action != "/submit":
        return local.dispatch(action, data)
    if data.get("confirmed") is not True:
        raise ValueError("请先确认迁移")
    expires, planned = batch_plans.pop(data.get("plan"),(0,[]))
    if not planned or expires <= time.monotonic():
        raise ValueError("批次已过期或已提交，请重新检查")
    from sb_migrate import yingdao
    if not yingdao.CLIENT_AUTHORIZATION:
        raise ValueError("请先在本机配置 YD_CLIENT_AUTHORIZATION 并重启客户端，未扣次数")
    _server_post("/migration/usage",dict(id=secrets.token_hex(16)))
    rows = []
    for plan in planned:
        token = secrets.token_urlsafe()
        plan["expires"] = time.monotonic()+600
        local.plans[token] = plan
        try:
            rows.extend(local.submit(dict(src=plan["source"],users=plan["users"],
                                          plan=token,confirmed=True)))
        except Exception as exc:
            rows.append(dict(name=plan["check"]["name"],user="本机检查",ok=False,
                             message=str(exc),time=datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
        finally:
            local.plans.pop(token,None)
    return rows


def dispatch(action, data):
    if LIC is not None and getattr(LIC, "info", {}).get("desktop"):
        return desktop_dispatch(action, data)
    if not isinstance(data, dict):
        raise ValueError("请求格式无效")
    if action == "/scan":
        options = _server_post("/migration/options", {})
        account_map = options.get("accounts") if isinstance(options, dict) else {}
        if not isinstance(account_map, dict):
            account_map = {}
        ready = options.get("ready") if isinstance(options, dict) else {}
        if isinstance(ready, dict):
            for user in list(account_map):
                state = ready.get(user)
                if isinstance(state, dict) and state.get("ready") is False:
                    account_map[user] = str(
                        state.get("message") or "服务器尚未配置该接收人的影刀密码")
        return dict(
            items=inventory(), history=history, accounts=account_map,
            credentialStore=True, cloudReady=bool(
                isinstance(options, dict) and options.get("enabled") is True),
            mode="server",
        )
    if action == "/add":
        path = core.normalize_app_dir(Path(data["path"].strip().strip('"'))).resolve()
        if not path.drive or path.drive.startswith("\\") or not core.load_app_info("", path):
            raise ValueError("请选择包含 xbot_robot/package.json 的本机应用目录")
        manual.add(path)
        return dict(items=inventory(), key=str(path))
    if action == "/detail":
        return core.describe_app(core.load_app_info("", apps[data["key"]]))
    if action == "/preflight":
        return preflight(data)
    if action == "/submit":
        return submit(data)
    if action == "/recipient":
        payload = {key: data[key] for key in ("op", "user", "password", "note")
                   if key in data}
        result = _server_post("/migration/recipients", payload)
        plans.clear()
        return result
    if action in ("/remembered", "/login-remembered", "/check-session"):
        raise ValueError("中枢端迁移不使用本机影刀客户端登录；目标账号凭据由服务器保管")
    raise ValueError("未知操作")


class Handler(BaseHTTPRequestHandler):
    def send_body(self, body, mime):
        self.send_response(200)
        if mime == "application/zip":
            self.send_header("Content-Disposition", 'attachment; filename="yingdao-to-python.zip"')
            self.send_header("Content-Type", mime)
        else:
            self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def valid_host(self):
        return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

    def desktop_action(self):
        if not self.valid_host() or self.headers.get("X-Session") != TOKEN:
            return self.send_error(403)
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size <= (64*1024*1024 if self.path == "/preflight" else 32768):
                raise ValueError("请求长度无效")
            data = json.loads(self.rfile.read(size))
            if not lock.acquire(False):
                raise ValueError("正在执行其他任务，请稍后重试")
            try:
                result = dispatch(self.path, data)
            finally:
                lock.release()
        except Exception as exc:
            result = dict(error=str(exc))
        self.send_body(json.dumps(result).encode(), "application/json")
