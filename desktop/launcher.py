import json, secrets, time, hashlib, winreg, threading
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import urlsplit
from http.client import HTTPConnection, HTTPSConnection, HTTPException
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from sb_migrate import credentials
from desktop import bridge as web
from build_config import SERVER, PUBLIC


class License:
    def __init__(self):
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Cryptography",
            0,
            winreg.KEY_READ | winreg.KEY_WOW64_64KEY,
        ) as k:
            machine = winreg.QueryValueEx(k, "MachineGuid")[0]
        self.device = hashlib.sha256(("yd-migration:" + machine).encode()).hexdigest()
        self.slot = "license:" + PUBLIC
        self.key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(PUBLIC))
        self.lock = threading.Lock()
        self.until = self.refresh = 0
        self.info = {}
        self.message = "请使用官网账号登录"
        self.check(True)

    def request(self, data):
        url = urlsplit(SERVER)
        if url.scheme == "https":
            conn = HTTPSConnection(url.hostname, url.port, timeout=7)
        elif url.hostname == "127.0.0.1" and url.scheme == "http":
            conn = HTTPConnection(url.hostname, url.port, timeout=7)
        else:
            raise ValueError()
        try:
            conn.request(
                "POST",
                "/verify",
                json.dumps(data),
                {"Content-Type": "application/json"},
            )
            r = conn.getresponse()
            raw = r.read(16384)
            if r.status >= 500 or r.status == 429:
                raise ConnectionError()
            result = json.loads(raw)
            if r.status >= 400:
                raise PermissionError(str(result.get("detail", "未授权")))
            self.key.verify(bytes.fromhex(result["signature"]), result["body"].encode())
            info = json.loads(result["body"])
            if info["nonce"] != data["nonce"] or info["device"] != self.device:
                raise ValueError()
            return info
        finally:
            conn.close()

    def check(self, force=False, account=None):
        with self.lock:
            start = time.monotonic()
            if not force and start < min(self.refresh, self.until):
                return True
            try:
                data = dict(
                    device=self.device, nonce=secrets.token_hex(24), version="1.0"
                )
                if account:
                    data.update(name=account["name"], password=account["password"])
                else:
                    data["token"] = credentials.load(self.slot)
                    if not data["token"]:
                        return False
                info = self.request(data)
                if account:
                    credentials.save(self.slot, info.pop("token"))
                self.until = start + min(1800, info["lease"] - info["now"])
                self.refresh = start + 600
                self.info = info
                self.message = "授权正常"
            except PermissionError as e:
                self.message = str(e)
                self.until = 0
            except (OSError, HTTPException):
                self.message = "授权服务或本机凭据不可用"
                if account:
                    return False
                self.refresh = start + 60
            except Exception:
                self.message = "无法验证授权响应"
                self.until = 0
            return time.monotonic() < self.until


lic = None
bootstrap = secrets.token_urlsafe(32)
window_session = secrets.token_urlsafe(32)


class Desktop(web.Handler):
    def in_window(self):
        cookies = SimpleCookie()
        cookies.load(self.headers.get("Cookie", ""))
        field = cookies.get("yd" + str(self.server.server_port))
        return field and field.value == window_session

    def log_message(self, *args):
        pass

    def do_GET(self):
        global bootstrap
        if not self.valid_host():
            return self.send_error(404)
        if bootstrap and self.path == "/open/" + bootstrap:
            bootstrap = None
            self.send_response(302)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Set-Cookie",
                f"yd{self.server.server_port}={window_session}; HttpOnly; SameSite=Strict; Path=/",
            )
            self.send_header("Location", "/")
            self.end_headers()
            return
        if not self.in_window():
            return self.send_error(403)
        if self.path == "/":
            if lic.check():
                html = web.PAGE.read_text(encoding="utf8").replace(
                    "本地服务已连接", '<button id="licStatus">已授权</button>'
                )
            else:
                html = '<html lang="zh"><head><meta charset="utf-8"><title>影刀迁移助手</title></head><body></html>'
            addon = Path(__file__).with_name("license.html").read_text(encoding="utf8")
            return self.send_body(
                html.replace("</html>", addon + "</html>")
                .replace("__TOKEN__", web.TOKEN)
                .encode(),
                "text/html",
            )
        if not lic.check():
            return self.send_error(403)
        return self.send_error(404)

    def do_POST(self):
        if (
            not self.valid_host()
            or not self.in_window()
            or self.headers.get("X-Session") != web.TOKEN
        ):
            return self.send_error(403)
        if self.path == "/license":
            n = int(self.headers.get("Content-Length", 0))
            if not 0 < n <= 4096:
                return self.send_error(400)
            d = json.loads(self.rfile.read(n))
            account = d if "name" in d and "password" in d else None
            ok = lic.check(bool(account or d.get("force")), account)
            result = dict(
                ok=ok,
                message=lic.message,
                device=lic.device[:16].upper(),
                site=SERVER,
                info=lic.info if ok else {},
            )
            return self.send_body(json.dumps(result).encode(), "application/json")
        if not lic.check(self.path == "/submit"):
            return self.send_body(
                json.dumps(dict(error=lic.message)).encode(), "application/json"
            )
        self.desktop_action()


if __name__ == "__main__":
    import webview

    lic = License()
    web.configure(lic, SERVER)
    server = web.ThreadingHTTPServer(("127.0.0.1", 0), Desktop)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    webview.settings["ALLOW_DOWNLOADS"] = True
    webview.create_window(
        "影刀迁移助手",
        f"http://127.0.0.1:{server.server_port}/open/{bootstrap}",
        width=1280,
        height=850,
        min_size=(900, 640),
    )
    webview.start(gui="edgechromium")
    server.shutdown()

