"""Loopback-only web interface for the local migration engine."""
import json
import re
import secrets
import threading
from time import monotonic
from copy import deepcopy
import webbrowser
from io import BytesIO
from zipfile import ZipFile, ZIP_DEFLATED
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import cloud, core, credentials, shadowbot_cli

PAGE = Path(__file__).with_name("web.html")
SKILL = PAGE.parent.parent / "skills" / "yingdao-to-python"
SKILL_FILES = ("SKILL.md", "agents/openai.yaml", "scripts/inspect_flow.py",
               "scripts/flow_graph.py", "examples/flow_context.py",
               "scripts/translate.py", "examples/data_ops.py",
               "scripts/dependencies.py", "examples/excel_ops.py",
               "scripts/coverage_report.py", "scripts/standalone.py",
               "examples/local_table.py",
               "examples/browser_ops.py",
               "scripts/web_locators.py", "scripts/repair_locators.py", "examples/web_runtime.py",
               "scripts/audit.py", "examples/feishu.py",
               "examples/local_queue.py", "examples/network.py",
               "scripts/check_output.py", "examples/browser.py", "examples/data.py")


def skill_zip():
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        for name in SKILL_FILES:
            archive.write(SKILL / name, f"{SKILL.name}/{name}")
    return buffer.getvalue()


TOKEN = secrets.token_urlsafe()
lock = threading.Lock()
apps = {}
manual = set()
history = []


def register(app):
    path = app.path.resolve()
    key = str(path)
    apps[key] = path
    return dict(key=key, name=app.name, account=app.user_id, uuid=app.app_id,
                flows=app.flow_count, extensions=app.extension_count,
                flag="加密" if app.encrypt_bot else "Release" if app.is_release else "",
                modified=datetime.fromtimestamp((path / "xbot_robot/package.json").stat().st_mtime)
                .strftime("%Y-%m-%d %H:%M"))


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


# A provider may only report a verified application in the destination account.
cloud_provider = cloud.configured_provider()
plans = {}


def validate_selection(data, *, preview=False):
    users = data.get("users")
    if not isinstance(users, list) or (not users and not preview) or len(set(users)) != len(users):
        raise ValueError("请选择不重复的目标账号")
    source = apps.get(data.get("src"))
    if not source or not source.is_dir():
        raise ValueError("找不到源应用，请重新扫描")
    info = core.load_app_info("", source)
    if not info or info.encrypt_bot or info.is_release:
        raise ValueError("请选择未加密的开发版应用")
    book = account_book()
    if any(user not in book for user in users):
        raise ValueError("接收人列表已变化，请刷新后重新选择")
    errors = core.validate_app(source, source.name)
    report = core.analyze_extensions(source)
    dependencies = dict(extensions=report.declared_all, pip=report.pip_requirements,
                        selectors=sorted(report.selector_dependencies),
                        magic=report.magic_modules, ipaas=report.ipaas_deps,
                        flow_params=cloud.startup_flow_parameters(source),
                        signed=any((source / 'xbot_robot' / name).is_file()
                                   for name in ('package.sigstore', 'package.sig')))
    warnings = []
    if dependencies["ipaas"]:
        warnings.append("检测到 iPaaS 连接器。企业连接凭据不会随流程包授权给个人账号，需核对个人端可用性。")
    if dependencies["selectors"] and not (source / 'xbot_selectors').is_dir():
        warnings.append("流程包将缺少 xbot_selectors 目录。需确认个人账号能够访问对应元素库。")
    elif dependencies["selectors"]:
        warnings.append("元素库将随流程包复制到个人账号，目标端仍需确认元素和凭据可用。")
    if dependencies["extensions"]:
        warnings.append("xbot_extensions 不随流程包上传；目标客户端会按依赖清单安装或核对扩展。社区版/基础账号不能使用高级或自定义指令集，相关应用会被服务端拒绝。")
    try:
        source_manifest = core.read_package(source / 'xbot_robot' / 'package.json')
    except (OSError, ValueError):
        source_manifest = {}
    if isinstance(source_manifest, dict) and source_manifest.get('robot_type') == 'activity':
        warnings.append("源对象是自定义指令集而非普通应用；社区版/基础账号不能使用高级指令集，迁移可能被拒绝。")
    if dependencies["signed"] and not (source / 'xbot_robot' / 'package.sigstore').is_file():
        warnings.append("检测到旧式 package.sig 签名；当前只支持 package.sigstore 本地重签。")
    readiness = {}
    checker = getattr(cloud_provider, "readiness", None)
    if callable(checker):
        for user in users:
            try:
                ready, note = checker(user)
            except Exception:
                ready, note = True, ""
            readiness[user] = dict(ready=bool(ready), message=str(note))
            if not ready:
                warnings.append(f"接收人 {user}：{note}")
    available = cloud_provider is not None and all(
        state["ready"] for state in readiness.values())
    return dict(name=info.name, flows=info.flow_count, extensions=info.extension_count,
                warnings=warnings, sourceId=source.name, readiness=readiness,
                errors=errors, dependencies=dependencies, available=available)


def preflight(data):
    check = validate_selection(data, preview=True)
    check["destination"] = cloud.destination_name(check["name"])
    check["targets"] = cloud.targets(data["users"], check["destination"])
    for target in check["targets"]:
        target.update(sourceId=check["sourceId"], destinationType="personal")
    if not check["errors"]:
        with cloud.prepare(apps[data["src"]]) as payload:
            check["payload"] = payload.summary()
            check["fingerprint"] = payload.fingerprint()
            _, signed = cloud.inspect_payload(payload)
            if signed != check["dependencies"]["signed"]:
                raise ValueError("源签名状态已变化，请重新检查")
            for target in check["targets"]:
                if signed:
                    target["status"] = "需使用影刀官方运行时重签临时副本"
                else:
                    with cloud.personal_copy(payload, target):
                        target["status"] = "副本清单试生成通过"
            if signed and not (
                    apps[data["src"]] / 'xbot_robot' / 'package.sigstore').is_file():
                check["available"] = False
                check["warnings"].append("检测到旧式 package.sig 签名；当前只支持 package.sigstore 本地重签，未提交。")
            elif signed and getattr(cloud_provider, "supports_signed_copy", False) is not True:
                check["available"] = False
                check["warnings"].append("此应用需要在本地重签临时副本，但未找到可用的影刀运行时签名工具。")
        for target in check["targets"]:
            state = check.get("readiness", {}).get(target["user"])
            if state and not state["ready"]:
                target["status"] = state["message"]
    if check["available"] and check["targets"] and not check["errors"]:
        now = monotonic()
        for key in list(plans):
            if plans[key]["expires"] <= now:
                del plans[key]
        while len(plans) >= 32:
            del plans[next(iter(plans))]
        token = secrets.token_urlsafe()
        plans[token] = dict(expires=now + 600, source=data["src"],
                            users=list(data["users"]), check=deepcopy(check))
        check["plan"] = token
    return check


def submit(data):
    if not cloud_provider:
        raise ValueError("影刀云端写入接口未接通，未上传任何文件")
    if data.get("confirmed") is not True:
        raise ValueError("请先确认迁移")
    plan = plans.pop(data.get("plan"), None)
    if not plan or plan["expires"] <= monotonic():
        raise ValueError("确认已过期或使用过，请重新检查")
    if plan["source"] != data.get("src") or plan["users"] != data.get("users"):
        raise ValueError("源应用或接收人已变化，请重新检查")
    check = validate_selection(data)
    if check["errors"] or not check["available"] or check["dependencies"] != plan["check"]["dependencies"]:
        raise ValueError("应用或依赖检查未通过，请重新检查")
    results = []
    with cloud.prepare(apps[data["src"]]) as payload:
        if payload.fingerprint() != plan["check"]["fingerprint"]:
            raise ValueError("源文件在检查后发生变化，请重新检查")
        for target in plan["check"]["targets"]:
            record = cloud.deliver(cloud_provider, payload, target, deepcopy(check["dependencies"]))
            record.update(name=target["name"], user=target["user"], requestId=target["requestId"], appId=target["appId"],
                          time=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
            results.append(record)
            history.insert(0, record)
            del history[50:]
    return results


ACCOUNT_FILE = Path.home() / "AppData/Local/SBMigrate/accounts.json"


def account_book():
    if not ACCOUNT_FILE.exists():
        return {}
    return json.loads(ACCOUNT_FILE.read_text(encoding="utf8"))


def update_account(data):
    book = account_book()
    user = data["user"].strip()
    if not re.fullmatch(r"[\w+.@-]{1,128}", user):
        raise ValueError("请填写一个账号 ID、手机号或邮箱，不要填写密码")
    password = data.get("password", "")
    if data["op"] == "delete":
        if user not in book:
            raise ValueError("账号不存在，请刷新")
        del book[user]
    else:
        note = data["note"].strip()
        if len(note) > 80 or not note.isprintable() and note:
            raise ValueError("备注请使用不超过 80 个可打印字符")
        if data["op"] == "add" and user in book:
            raise ValueError("该账号已添加")
        if data["op"] == "edit" and user not in book:
            raise ValueError("账号已删除，请刷新")
        if data["op"] not in ("add", "edit"):
            raise ValueError("未知操作")
        from_client = data.get("remembered") is True
        if from_client and (password or user not in shadowbot_cli.remembered()):
            raise ValueError("该账号未被影刀客户端记住")
        if data["op"] == "add" and not password.strip() and not from_client:
            raise ValueError("请输入影刀密码")
        if password and (not password.strip() or "\0" in password or len(password.encode("utf-16le")) > 2560):
            raise ValueError("密码为空、过长或含无效字符")
        book[user] = note
    ACCOUNT_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = ACCOUNT_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(book, ensure_ascii=False), encoding="utf8")
    try:
        if data["op"] == "delete":
            credentials.remove(user)
        elif password:
            credentials.save(user, password)
        tmp.replace(ACCOUNT_FILE)
    finally:
        tmp.unlink(missing_ok=True)
    return book


def dispatch(action, data):
    if action == "/remembered":
        available = shadowbot_cli.remembered()
        return {"users": available}
    if action in ("/login-remembered", "/check-session"):
        user = data.get("user")
        if not user or user not in account_book():
            raise ValueError("请选择已保存的接收人")
        if action == "/check-session":
            return shadowbot_cli.current_matches(user)
        if data.get("confirmed") is not True:
            raise ValueError("登录需要确认")
        plans.clear()
        return shadowbot_cli.login_remembered(user)
    if action == "/recipient":
        updated = update_account(data)
        plans.clear()
        return updated

    if action == "/preflight":
        return preflight(data)
    if action == "/submit":
        return submit(data)
    if action == "/scan":
        return dict(items=inventory(), history=history, accounts=account_book(), credentialStore=True, cloudReady=cloud_provider is not None)
    if action == "/add":
        path = core.normalize_app_dir(Path(data["path"].strip().strip('"'))).resolve()
        if not path.drive or path.drive.startswith("\\") or not core.load_app_info("", path):
            raise ValueError("请选择包含 xbot_robot/package.json 的本机应用目录")
        manual.add(path)
        return dict(items=inventory(), key=str(path))
    if action == "/detail":
        return core.describe_app(core.load_app_info("", apps[data["key"]]))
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

    def do_GET(self):
        if not self.valid_host():
            return self.send_error(404)
        if self.path == "/yingdao-to-python.zip":
            try:
                body = skill_zip()
            except OSError:
                return self.send_error(503, "Skill unavailable")
            return self.send_body(body, "application/zip")
        if self.path != "/":
            return self.send_error(404)
        self.send_body(b'<!doctype html><meta charset="utf-8"><a href="http://127.0.0.1:8171/">Windows EXE</a> <a href="/yingdao-to-python.zip">Python Skill</a>', "text/html")

    def do_POST(self):
        self.send_error(404)

    def desktop_action(self):
        if not self.valid_host() or self.headers.get("X-Session") != TOKEN:
            return self.send_error(403)
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size <= 32768:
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


if __name__ == "__main__":
    import runpy
    runpy.run_module("license_server.server",run_name="__main__")
