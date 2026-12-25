"""Built-in ShadowBot cloud client for personal-account app copies.

The HTTP sequence was recovered from Xbot Deployer 2.0.1.20260207:
OAuth login, read-only account check, two signed upload slots, app creation,
development-time activation, and account-scoped verification.  This module
contains no target URLs supplied by the browser and never stores tokens.
"""
import base64
import json
import os
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from http.client import HTTPException, HTTPSConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote, urlencode, urlsplit
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from . import credentials, signing, transfer
from .errors import PublicError

AUTH_URL = "https://api.yingdao.com/oauth/token"
API_BASE = "https://api.winrobot360.com"
INFO_URL = API_BASE + "/api/rpa/user/v1/info"
LIST_URL = API_BASE + "/api/client/app/develop/list"
DETAIL_URL = API_BASE + "/api/client/app/develop/app/detail?appId="
CREATE_URL = API_BASE + "/api/client/app/develop/create"
ASSIGN_URL = API_BASE + "/api/client/app/file/assignUploadUrl"
TIME_URL = API_BASE + "/api/client/app/developInfo/developTime/save"
API_HOSTS = frozenset({"api.yingdao.com", "api.winrobot360.com"})
MAX_RESPONSE = 8 * 1024 * 1024
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"

# Keep deployment-specific authorization outside source control.
CLIENT_AUTHORIZATION = os.getenv("YD_CLIENT_AUTHORIZATION", "").strip()
if not CLIENT_AUTHORIZATION:
    try:
        CLIENT_AUTHORIZATION = (Path.home() / ".yd-license" / "client-authorization").read_text(encoding="utf8").strip()
    except FileNotFoundError:
        pass

PUBLIC_KEY_B64 = (
    "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQCte0XfPY9GUpQ3ZasH1kVbDhRwyRAq"
    "WSeyxj290OqFHtyiZ+5SQjrEr79mk0hcZqV03fb5oYf385E3gopSERIKxVQyGoloNeDg"
    "yLu7rHHWMPo8KPDpUBlpRpHlGMgBNzJZ2BI6p7LvGAhCoA7XRuetyTlAW6EbSXBpSu1s"
    "NGBhkQIDAQAB"
)


def _der_tlv(data, offset):
    if offset >= len(data):
        raise ValueError("public key is truncated")
    tag = data[offset]
    offset += 1
    if offset >= len(data):
        raise ValueError("public key is truncated")
    length = data[offset]
    offset += 1
    if length & 0x80:
        count = length & 0x7f
        if not count or count > 4 or offset + count > len(data):
            raise ValueError("public key length is invalid")
        length = int.from_bytes(data[offset:offset + count], "big")
        offset += count
    end = offset + length
    if end > len(data):
        raise ValueError("public key is truncated")
    return tag, data[offset:end], end


def rsa_public_numbers(b64=PUBLIC_KEY_B64):
    """Read (modulus, exponent) from the DER SubjectPublicKeyInfo."""
    der = base64.b64decode(b64, validate=True)
    tag, outer, end = _der_tlv(der, 0)
    if tag != 0x30 or end != len(der):
        raise ValueError("public key is not a sequence")
    tag, _, offset = _der_tlv(outer, 0)
    if tag != 0x30:
        raise ValueError("public key algorithm is missing")
    tag, bits, offset = _der_tlv(outer, offset)
    if tag != 0x03 or not bits or bits[0] != 0:
        raise ValueError("public key bit string is invalid")
    tag, rsa_key, _ = _der_tlv(bits[1:], 0)
    if tag != 0x30:
        raise ValueError("RSA public key is missing")
    tag, modulus, offset = _der_tlv(rsa_key, 0)
    if tag != 0x02:
        raise ValueError("RSA modulus is missing")
    tag, exponent, _ = _der_tlv(rsa_key, offset)
    if tag != 0x02:
        raise ValueError("RSA exponent is missing")
    n = int.from_bytes(modulus, "big")
    e = int.from_bytes(exponent, "big")
    if n.bit_length() < 1024 or e < 3:
        raise ValueError("RSA public key is too weak")
    return n, e


def encrypt_password(password, public_key_b64=PUBLIC_KEY_B64):
    """Return an RSAES-PKCS1-v1_5 encrypted password, base64 encoded."""
    message = password.encode("utf-8")
    modulus, exponent = rsa_public_numbers(public_key_b64)
    size = (modulus.bit_length() + 7) // 8
    if len(message) > size - 11:
        raise PublicError("密码过长，无法使用影刀登录协议")
    padding = bytearray()
    while len(padding) < size - len(message) - 3:
        for value in os.urandom(size - len(message) - 3 - len(padding)):
            if value:
                padding.append(value)
    encoded = b"\x00\x02" + bytes(padding) + b"\x00" + message
    cipher = pow(int.from_bytes(encoded, "big"), exponent, modulus)
    return base64.b64encode(cipher.to_bytes(size, "big")).decode("ascii")


def _message(payload):
    if not isinstance(payload, dict):
        return ""
    value = (payload.get("msg") or payload.get("message")
             or payload.get("error_description") or payload.get("error") or "")
    if not isinstance(value, str):
        value = str(value)
    value = " ".join(value.split())
    return value[:160]


def _json(raw):
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None


def _https_request(method, url, body=None, headers=None, timeout=20):
    parts = urlsplit(url)
    if (parts.scheme != "https" or parts.hostname not in API_HOSTS
            or parts.port not in (None, 443) or parts.username or parts.password
            or parts.fragment or not parts.path.startswith("/")):
        raise PublicError("云端服务地址不受支持")
    request_headers = {
        "Accept": "application/json, text/plain, */*",
        "User-Agent": USER_AGENT,
    }
    request_headers.update(headers or {})
    conn = HTTPSConnection(parts.hostname, timeout=timeout)
    try:
        conn.request(method, parts.path + ("?" + parts.query if parts.query else ""),
                     body=body, headers=request_headers)
        with conn.getresponse() as response:
            status = response.status
            raw = response.read(MAX_RESPONSE + 1)
    except (OSError, HTTPException):
        raise PublicError("无法连接影刀云端服务，请检查网络或客户端协议版本") from None
    finally:
        conn.close()
    if len(raw) > MAX_RESPONSE:
        raise PublicError("影刀云端响应过大，已停止处理")
    return status, raw


def _failure(status, payload):
    message = _message(payload)
    if "高级指令集" in message:
        return PublicError(
            "目标账号为社区版或基础账号，不能使用高级或自定义指令集。"
            "请升级到有该权益的个人/创业版账号，或从源应用移除相关指令后再迁移。")
    if status in (401, 403):
        base = "影刀登录状态无效或已过期"
    elif status == 404:
        base = "影刀云端接口不存在，客户端协议可能已升级"
    elif status == 429:
        base = "影刀云端请求过于频繁"
    elif status >= 500:
        base = "影刀云端服务暂时不可用"
    else:
        base = "影刀云端请求失败"
    return PublicError(base + (f"：{message}" if message else ""))


def oauth_token(username, password):
    if not CLIENT_AUTHORIZATION:
        raise PublicError("服务器未配置 YD_CLIENT_AUTHORIZATION")
    if not username or not password:
        raise PublicError("目标账号或密码为空")
    body = urlencode({
        "crypt": "metal",
        "grant_type": "password",
        "scope": "all",
        "username": username.strip(),
        "password": encrypt_password(password),
    }).encode("ascii")
    status, raw = _https_request("POST", AUTH_URL, body, {
        "Authorization": CLIENT_AUTHORIZATION,
        "Content-Type": "application/x-www-form-urlencoded",
    }, timeout=20)
    payload = _json(raw)
    if status != 200:
        raise _failure(status, payload)
    token = payload.get("access_token") if isinstance(payload, dict) else None
    if not isinstance(token, str) or not token or len(token) > 4096:
        raise PublicError("影刀登录失败，请检查账号和密码")
    return token


def _api_call(method, url, token, payload=None, request_id=None, timeout=20):
    headers = {"Authorization": "bearer " + token,
               "Content-Type": "application/json; charset=utf-8"}
    if request_id:
        headers["Xybot-Client-RequestId"] = request_id
    body = None
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf8")
    status, raw = _https_request(method, url, body, headers, timeout=timeout)
    response = _json(raw)
    if status != 200:
        raise _failure(status, response)
    if not isinstance(response, dict) or not (
            response.get("code") == 200 or response.get("success") is True):
        raise _failure(status, response)
    return response.get("data")


def fetch_identity(token):
    data = _api_call("GET", INFO_URL, token, timeout=20)
    if not isinstance(data, dict):
        raise PublicError("影刀没有返回账号信息，无法确认目标身份")
    return data


def identity_matches(identity, user):
    wanted = str(user).strip().casefold()
    if not wanted:
        return False
    for key in ("userAccount", "userEmail", "userUuid"):
        value = identity.get(key)
        if isinstance(value, str) and value.strip().casefold() == wanted:
            return True
    wanted_digits = "".join(ch for ch in wanted if ch.isdigit())
    phone = identity.get("userPhone")
    if isinstance(phone, str):
        phone_digits = "".join(ch for ch in phone if ch.isdigit())
        if len(wanted_digits) >= 7 and wanted_digits == phone_digits:
            return True
    return False


def is_personal_identity(identity):
    grade = identity.get("rpaUserGrade")
    return isinstance(grade, str) and grade.strip().casefold() in ("free", "personal")


@dataclass
class _Uploaded:
    bot: bool = False
    package: bool = False
    package_md5: str = ""


class YingdaoProvider:
    """Account authorization and migration session factory."""

    def __init__(self):
        self.supports_signed_copy = signing.available()

    def readiness(self, user):
        try:
            if credentials.has(user):
                return True, "已保存云端授权密码，提交时核对个人版身份"
        except OSError:
            return False, "无法读取 Windows 凭据管理器"
        return False, "未保存云端授权密码，请在账号管理编辑并填写密码"

    @contextmanager
    def authorize(self, user):
        password = None
        try:
            password = credentials.load(user)
        except OSError:
            raise PublicError("无法读取 Windows 凭据管理器中的目标账号密码") from None
        if not password:
            raise PublicError("目标账号未保存云端授权密码，请在账号管理编辑并填写密码")
        token = oauth_token(user, password)
        password = None
        identity = fetch_identity(token)
        if not identity_matches(identity, user):
            raise PublicError("目标账号身份核对失败，登录账号与云端返回的账号不一致")
        session = YingdaoSession(token, user, identity)
        try:
            yield session
        finally:
            session.close()


class YingdaoSession:
    """One authorized target-account migration, with uploads and app creation."""

    def __init__(self, token, user, identity):
        self._token = token
        self._user = user.strip()
        self._identity = dict(identity)
        self._target = None
        self._manifest = None
        self._flow_params = []
        self._uploaded = _Uploaded()
        self._created = False

    def close(self):
        self._token = ""
        self._identity = {}
        self._uploaded = _Uploaded()

    def account_matches(self, user):
        return (str(user).strip().casefold() == self._user.casefold()
                and identity_matches(self._identity, user))

    def is_personal_account(self):
        return is_personal_identity(self._identity)

    def prepare_import(self, target, dependencies, summary):
        if not isinstance(target, dict) or not isinstance(dependencies, dict):
            raise PublicError("迁移目标信息无效")
        app_id = target.get("appId")
        name = target.get("name")
        source_id = target.get("sourceId")
        if not isinstance(app_id, str) or not isinstance(name, str) or not name.strip():
            raise PublicError("迁移目标缺少应用名称或编号")
        if not isinstance(source_id, str) or not source_id or source_id.casefold() == app_id.casefold():
            raise PublicError("个人副本必须使用不同的应用编号")
        if target.get("destinationType", "personal") != "personal":
            raise PublicError("目标类型不是个人应用")
        manifest = dependencies.get("manifest")
        if not isinstance(manifest, dict) or not manifest.get("flows"):
            raise PublicError("个人副本缺少可核对的应用清单")
        if str(manifest.get("uuid", "")).casefold() != app_id.casefold():
            raise PublicError("个人副本清单的应用编号与目标不一致")
        if manifest.get("name") != name:
            raise PublicError("个人副本清单的应用名称与目标不一致")
        params = dependencies.get("flow_params") or []
        if not isinstance(params, list):
            params = []
        fields = ("name", "direction", "type", "value", "description", "kind")
        self._flow_params = [{key: item[key] for key in fields if key in item}
                             for item in params if isinstance(item, dict)]
        self._target = dict(target)
        self._manifest = dict(manifest)
        self._uploaded = _Uploaded()
        self._created = False
        return True

    def prepare_signed_copy(self, staged, target):
        """Rewrite and re-sign a temporary copy with the official local runtime."""
        app_id = target.get("appId")
        name = target.get("name")
        if not isinstance(app_id, str) or not app_id or not isinstance(name, str) or not name:
            raise PublicError("签名副本缺少目标名称或编号")
        package_path = Path(staged.package)
        robot_path = Path(staged.robot)
        try:
            manifest = json.loads(package_path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            raise PublicError("签名副本的应用清单无法读取") from None
        if not isinstance(manifest, dict) or not manifest.get("flows"):
            raise PublicError("签名副本的应用清单缺少流程")
        copy = dict(manifest, uuid=app_id, name=name)
        with TemporaryDirectory(prefix="sb-sign-") as folder:
            package_root = Path(folder)
            robot_root = package_root / "xbot_robot"
            selector_root = package_root / "xbot_selectors"
            robot_root.mkdir()
            try:
                with ZipFile(robot_path) as archive:
                    names = archive.namelist()
                    if len(names) != len(set(names)) or archive.testzip() is not None:
                        raise PublicError("签名副本归档损坏或条目重复")
                    for info in archive.infolist():
                        relative = Path(info.filename)
                        if relative.is_absolute() or ".." in relative.parts:
                            raise PublicError("签名副本归档包含非法路径")
                        if relative.parts and relative.parts[0] == "xbot_selectors":
                            archive.extract(info, package_root)
                        else:
                            archive.extract(info, robot_root)
            except PublicError:
                raise
            except Exception:
                raise PublicError("签名副本归档无法展开") from None
            if not (robot_root / "package.sigstore").is_file():
                raise PublicError("签名副本缺少 package.sigstore")
            (robot_root / "package.json").write_text(
                json.dumps(copy, ensure_ascii=False, indent=2), encoding="utf8")
            signing.regenerate_sigstore(package_root)
            package_path.write_text(
                json.dumps(copy, ensure_ascii=False, indent=2), encoding="utf8")
            replacement = robot_path.with_name(robot_path.name + ".signed")
            try:
                with ZipFile(replacement, "w", ZIP_DEFLATED,
                             strict_timestamps=False) as archive:
                    for path in sorted(robot_root.rglob("*")):
                        if path.is_symlink():
                            raise PublicError("签名副本包含链接")
                        if path.is_file():
                            archive.write(path, path.relative_to(robot_root).as_posix())
                    if selector_root.is_dir():
                        for path in sorted(selector_root.rglob("*")):
                            if path.is_symlink():
                                raise PublicError("签名副本包含链接")
                            if path.is_file():
                                name_in_zip = Path("xbot_selectors") / path.relative_to(selector_root)
                                archive.write(path, name_in_zip.as_posix())
                replacement.replace(robot_path)
            finally:
                replacement.unlink(missing_ok=True)
        return True

    def _assign_upload(self, is_bot):
        app_id = self._target["appId"]
        payload = {
            "appId": app_id,
            "appType": "app",
            "version": 1,
            "isBot": True if is_bot else False,
        }
        data = _api_call("POST", ASSIGN_URL, self._token, payload, str(uuid4()))
        if not isinstance(data, dict):
            raise PublicError("分配云存储资源失败，响应体缺少数据")
        url = data.get("uploadUrl")
        file_key = data.get("fileKeyMd5")
        if not isinstance(url, str) or not url:
            raise PublicError("分配云存储资源失败，响应体缺少上传地址")
        if not is_bot and (not isinstance(file_key, str) or not file_key):
            raise PublicError("分配云存储资源失败，响应体缺少清单摘要")
        return url, file_key if isinstance(file_key, str) else ""

    def upload(self, path):
        if not self._target:
            raise PublicError("尚未准备迁移目标")
        path = Path(path)
        if not path.is_file():
            raise PublicError("待上传文件不存在")
        is_bot = path.name != "package.json"
        if is_bot and self._uploaded.bot:
            return True
        if not is_bot and self._uploaded.package:
            return True
        upload_url, file_key = self._assign_upload(is_bot)
        try:
            accepted = transfer.put_url(upload_url, path)
        except ValueError:
            raise PublicError("云端上传地址不受支持，未继续上传") from None
        except (OSError, HTTPException):
            raise PublicError("上传到云端失败，请检查网络后重试") from None
        if not accepted:
            raise PublicError("云端未接受上传的文件，请稍后重试")
        if is_bot:
            self._uploaded.bot = True
        else:
            self._uploaded.package = True
            self._uploaded.package_md5 = file_key
        return True

    def _app_package(self):
        manifest = self._manifest
        flows = manifest.get("flows") or []
        statistics = manifest.get("statistics")
        if not isinstance(statistics, dict):
            statistics = {}
        flow_count = len(flows) if isinstance(flows, list) and flows else 1
        block_count = statistics.get("blockCount", 1)
        magic_count = statistics.get("magicBlockCount", 0)
        line_count = statistics.get("sourceLineCount", 0)

        def number(value, fallback=0):
            return value if isinstance(value, (int, float)) and not isinstance(value, bool) else fallback

        block_count = number(block_count, 1)
        magic_count = number(magic_count, 0)
        line_count = number(line_count, 0)
        codes = []
        for item in manifest.get("selectordependencies") or []:
            code = str(item).split("==", 1)[0].strip()
            if code.startswith("element_") and code not in codes:
                codes.append(code)
        element_status = 1 if codes else 0
        override = os.environ.get("SB_MIGRATE_ELEMENT_STATUS", "").strip()
        if override in ("0", "1"):
            element_status = int(override)
        custom = manifest.get("customItems")
        if not isinstance(custom, dict):
            custom = {}

        def text(value):
            return value if isinstance(value, str) else ""

        package = {
            "activities": [],
            "appFlowParamList": list(self._flow_params),
            "appIcon": text(manifest.get("icon")),
            "appType": "app",
            "blockCount": block_count,
            "flowCount": flow_count,
            "magicBlockCount": magic_count,
            "sourceLineCount": line_count,
            "customItems": {
                "gifUrl": text(custom.get("gifUrl")),
                "imageName": text(custom.get("imageName")),
                "imageUrl": text(custom.get("imageUrl")),
                "uiaType": text(custom.get("uiaType")) or "PC",
                "videoUrl": text(custom.get("videoUrl")),
            },
            "description": text(manifest.get("description")),
            "elementLibraryCodes": codes,
            "enableViewSource": "false",
            "externalDependencies": list(manifest.get("external_dependencies") or []),
            "instruction": text(manifest.get("instruction")),
            "internalDependencies": list(manifest.get("internaldependencies") or []),
            "internalautodependencies": list(manifest.get("internalautodependencies") or []),
            "ipaasDependencies": list(manifest.get("ipaasDependencies") or []),
            "name": manifest.get("name") or self._target["name"],
            "packageCode": text(manifest.get("package_code") or manifest.get("activity_code")),
            "statistics": {
                "blockCount": block_count,
                "flowCount": flow_count,
                "magicBlockCount": magic_count,
                "sourceLineCount": line_count,
            },
            "uiTags": text(manifest.get("tags")),
            "uiaType": text(manifest.get("uia_type")) or "PC",
            "videoUrl": "",
        }
        return package, element_status

    def _save_develop_time(self):
        now = datetime.now()
        payload = {
            "appId": self._target["appId"],
            "startTime": (now - timedelta(minutes=2)).strftime("%Y-%m-%d %H:%M:%S"),
            "endTime": now.strftime("%Y-%m-%d %H:%M:%S"),
        }
        try:
            _api_call("POST", TIME_URL, self._token, payload, timeout=10)
        except (PublicError, OSError, HTTPException):
            pass

    def create(self):
        if not self._target or not self._manifest:
            raise PublicError("尚未准备迁移目标")
        if not self._uploaded.bot or not self._uploaded.package or not self._uploaded.package_md5:
            raise PublicError("流程包或清单尚未上传完成")
        package, element_status = self._app_package()
        payload = {
            "appId": self._target["appId"],
            "appPackage": package,
            "elementLibraryStatus": element_status,
            "groupId": "",
            "packageMd5": self._uploaded.package_md5,
        }
        request_id = self._target.get("requestId")
        if not isinstance(request_id, str) or not request_id:
            request_id = str(uuid4())
        _api_call("POST", CREATE_URL, self._token, payload, request_id, timeout=30)
        self._created = True
        self._save_develop_time()
        return self._target["appId"]

    def _detail_matches(self, app_id, name):
        url = DETAIL_URL + quote(app_id, safe="") + "&checkAppRecycle=True"
        data = _api_call("GET", url, self._token, timeout=20)
        return (isinstance(data, dict) and data.get("appId") == app_id
                and data.get("appName") == name)

    def _list_matches(self, app_id, name):
        payload = {
            "pageDTO": {"page": "1", "size": "1000"},
            "groupId": None,
            "name": "",
            "pageType": "1",
            "sortBy": "4",
        }
        data = _api_call("POST", LIST_URL, self._token, payload, timeout=20)
        if isinstance(data, dict):
            data = data.get("list") or data.get("records") or []
        return any(isinstance(item, dict) and item.get("appId") == app_id
                   and item.get("appName") == name for item in (data or []))

    def verify(self, user, remote_id, name):
        if not self._target or remote_id != self._target["appId"]:
            return False
        if name != self._target["name"] or not self.account_matches(user):
            return False
        for attempt in range(5):
            try:
                if self._detail_matches(app_id=remote_id, name=name):
                    return True
                if self._list_matches(app_id=remote_id, name=name):
                    return True
            except PublicError:
                pass
            if attempt < 4:
                time.sleep(1)
        return False
