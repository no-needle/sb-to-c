"""Device-bound licenses. One process per instance for rate limiting and admin sessions."""

import hashlib, json, secrets, time, os, sqlite3, threading
import re, base64
from cryptography.fernet import Fernet, InvalidToken
from pathlib import Path
from contextlib import contextmanager
from sb_migrate import credentials
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import FileResponse
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(os.getenv("YD_LICENSE_HOME") or Path.home() / ".yd-license")
DAY = 86400


def digest(x):
    return hashlib.sha256(x.encode()).hexdigest()


def reject(message, status=400):
    raise HTTPException(status, message)


def initialize(root):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    key = Ed25519PrivateKey.generate()
    with (root / "private").open("xb") as f:
        f.write(key.private_bytes_raw())
    (root / "public").write_text(key.public_key().public_bytes_raw().hex())
    (root / "admin").write_text(secrets.token_urlsafe(32))


def create(root=ROOT, dsn=None, *, provider_factory=None):
    from license_server.routes import mount, LIMIT
    from sb_migrate import cloud
    provider=(provider_factory or cloud.configured_provider)()
    key = Ed25519PrivateKey.from_private_bytes((root / "private").read_bytes())
    secret = (root / "admin").read_text().strip()
    if len(secret) < 24:
        raise ValueError("管理员令牌过短")
    sessions = {}
    attempts = {}
    guard = threading.Lock()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @contextmanager
    def db():
        if dsn:
            import psycopg
            from psycopg.rows import dict_row

            conn = psycopg.connect(dsn, row_factory=dict_row)
        else:
            conn = sqlite3.connect(root / "licenses.db", timeout=10)
            conn.row_factory = sqlite3.Row
        try:
            with conn:
                if dsn:
                    conn.execute("SELECT pg_advisory_xact_lock(452198)")
                else:
                    conn.execute("BEGIN IMMEDIATE")
                yield lambda sql, *a: conn.execute(
                    sql.replace("?", "%s") if dsn else sql, a
                )
        finally:
            conn.close()

    def ready_states(users):
        checker = getattr(provider, "readiness", None)
        states = {}
        for user in users:
            try:
                ready, note = checker(user) if callable(checker) else (True, "")
            except Exception:
                ready, note = False, "无法读取服务器凭据管理器"
            states[user] = dict(ready=bool(ready), message=str(note or ""))
        return states

    with db() as q:
        q(
            "CREATE TABLE IF NOT EXISTS cards(id TEXT PRIMARY KEY, hash TEXT UNIQUE, hint TEXT, note TEXT, days INT, expiry BIGINT, deadline BIGINT, seats INT, active INT, created BIGINT, first_use BIGINT, features TEXT)"
        )
        q(
            "CREATE TABLE IF NOT EXISTS bindings(card TEXT, device TEXT, token TEXT UNIQUE, seen BIGINT, PRIMARY KEY(card,device))"
        )
        q(
            "CREATE TABLE IF NOT EXISTS events(card TEXT, device TEXT, action TEXT, stamp BIGINT, version TEXT)"
        )
        q("CREATE INDEX IF NOT EXISTS by_card ON events(card,stamp)")
        q(
            "CREATE TABLE IF NOT EXISTS trial_users(name TEXT PRIMARY KEY, salt TEXT, encrypted TEXT, card TEXT UNIQUE REFERENCES cards(id))"
        )
        q(
            "CREATE TABLE IF NOT EXISTS trial_devices(device TEXT PRIMARY KEY, card TEXT REFERENCES cards(id))"
        )

    @app.middleware("http")
    async def protect(req, call_next):
        from fastapi.responses import Response

        if req.method == "POST":
            upload=req.url.path=="/migration/submit"
            n = req.headers.get("content-length", "")
            if (
                not n.isdigit()
                or len(n) > 9
                or int(n) > (LIMIT if upload else 16384)
                or req.headers.get("transfer-encoding")
            ):
                return Response(status_code=413)
            if req.headers.get("content-type","").split(";")[0] != ("application/zip" if upload else "application/json"):
                return Response(status_code=415)
        res = await call_next(req)
        res.headers.update(
            {
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'self'; script-src 'unsafe-inline';style-src 'unsafe-inline'; frame-ancestors 'none';base-uri 'none'",
            }
        )
        return res

    def rate(req, limit):
        now = int(time.time()) // 60
        addr = (req.client.host, req.url.path, now)
        with guard:
            for k in list(attempts):
                if k[-1] != now:
                    del attempts[k]
            attempts[addr] = attempts.get(addr, 0) + 1
            if attempts[addr] > limit:
                reject("请求过多，请稍后再试", 429)

    mount(app,db,rate,provider)

    @app.get("/yingdao-to-python.zip")
    def skill():
        path=Path(os.getenv("YD_SKILL") or Path(__file__).resolve().parent.parent/"dist"/"yingdao-to-python.zip")
        if not path.is_file():reject("Skill 暂未发布",503)
        return FileResponse(path,filename="yingdao-to-python.zip",media_type="application/zip")

    @app.get("/")
    def index():
        return FileResponse(Path(__file__).with_name("home.html"))

    @app.get("/download")
    def download():
        exe = Path(
            os.getenv("YD_DOWNLOAD")
            or Path(__file__).resolve().parent.parent / "dist" / "影刀迁移助手.exe"
        )
        if not exe.is_file():
            reject("安装包暂未发布，请联系管理员", 503)
        return FileResponse(
            exe, filename="影刀迁移助手.exe", media_type="application/octet-stream"
        )

    slots = threading.BoundedSemaphore(2)

    @app.post("/trial/register")
    @app.post("/trial/login")
    def trial(req: Request, data: dict):
        rate(req, 5 if req.url.path.endswith("register") else 12)
        name = data.get("name")
        pw = data.get("password")
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[a-zA-Z0-9_]{4,32}", name.strip())
            or not isinstance(pw, str)
            or not 10 <= len(pw) <= 128
        ):
            reject("账号需为 4–32 位字母、数字或下划线，密码需为 10–128 位")
        name = name.strip().lower()
        signup = req.url.path.endswith("register")
        with db() as q:
            row = q("SELECT * FROM trial_users WHERE name=?", name).fetchone()
        salt = secrets.token_hex(16) if signup or not row else row["salt"]
        with slots:
            k = hashlib.scrypt(
                pw.encode(),
                salt=bytes.fromhex(salt),
                n=32768,
                r=8,
                p=3,
                dklen=32,
                maxmem=67108864,
            )
        vault = Fernet(base64.urlsafe_b64encode(k))
        now = int(time.time())
        with db() as q:
            if signup:
                if q("SELECT 1 FROM trial_users WHERE name=?", name).fetchone():
                    reject("账号已注册，请登录查看原授权码", 409)
                cid = secrets.token_hex(12)
                code = "YD-" + secrets.token_hex(16).upper()
                q(
                    "INSERT INTO cards VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    cid,
                    digest(code),
                    code[:9],
                    "注册试用 · " + name,
                    7,
                    now + 7 * DAY,
                    0,
                    1,
                    1,
                    now,
                    0,
                    "migration",
                )
                q(
                    "INSERT INTO trial_users VALUES(?,?,?,?)",
                    name,
                    salt,
                    vault.encrypt(code.encode()).decode(),
                    cid,
                )
                q(
                    "INSERT INTO events VALUES(?,?,?,?,?)",
                    cid,
                    "",
                    "register",
                    now,
                    "web",
                )
            else:
                try:
                    if not row:
                        raise InvalidToken
                    code = vault.decrypt(row["encrypted"].encode()).decode()
                    cid = row["card"]
                except InvalidToken:
                    reject("账号或密码错误", 403)
            c = q("SELECT expiry,active FROM cards WHERE id=?", cid).fetchone()
            return dict(
                name=name,
                code=code,
                expiry=c["expiry"],
                active=bool(c["active"]),
                now=now,
            )

    @app.get("/admin")
    def admin():
        return FileResponse(Path(__file__).with_name("admin.html"))

    @app.post("/login")
    def login(req: Request, data: dict):
        rate(req, 8)
        if not secrets.compare_digest(
            str(data.get("password")).encode(), secret.encode()
        ):
            reject("登录失败", 403)
        if os.getenv("YD_TOTP"):
            import pyotp

            if not pyotp.TOTP(os.environ["YD_TOTP"]).verify(str(data.get("otp", ""))):
                reject("登录失败", 403)
        session = secrets.token_urlsafe(32)
        with guard:
            for s in list(sessions):
                if sessions[s] <= time.time():
                    del sessions[s]
            sessions[session] = time.time() + 3600
        return {"session": session}

    def number(d, k, low=0, high=36500):
        v = d.get(k, 0)
        if type(v) != int or not low <= v <= high:
            reject("参数错误 " + k)
        return v

    @app.post("/manage")
    def manage(req: Request, d: dict):
        token = req.headers.get("x-admin", "")
        now = int(time.time())
        if sessions.get(token, 0) <= now:
            reject("请重新登录", 401)
        op = d.get("op")
        if op == "logout":
            sessions.pop(token, None)
            return {}
        with db() as q:
            if op == "list":
                cards = [
                    dict(r)
                    for r in q(
                        "SELECT id,hint,note,days,expiry,deadline,seats,active,created,first_use,features FROM cards ORDER BY created DESC"
                    )
                ]
                devices = {}
                for r in q("SELECT card,device,seen FROM bindings"):
                    devices.setdefault(r["card"], []).append(dict(r))
                for c in cards:
                    c["devices"] = devices.get(c["id"], [])
                return dict(cards=cards, now=now)
            if op == "issue":
                days = number(d, "days")
                seats = number(d, "seats", 1, 1000)
                deadline = number(d, "deadline", 0, 32503680000)
                expiry = number(d, "expiry", 0, 32503680000)
                if days and d.get("immediate"):
                    expiry = now + days * DAY
                if (expiry and expiry <= now) or (deadline and deadline <= now):
                    reject("日期必须晚于现在")
                keys = []
                for _ in range(number(d, "count", 1, 500)):
                    code = "YD-" + secrets.token_hex(16).upper()
                    q(
                        "INSERT INTO cards VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                        secrets.token_hex(12),
                        digest(code),
                        code[:9],
                        str(d.get("note", ""))[:120],
                        days,
                        expiry,
                        deadline,
                        seats,
                        1,
                        now,
                        0,
                        "migration",
                    )
                    keys.append(code)
                return dict(keys=keys)
            cid = str(d.get("id"))
            c = q("SELECT * FROM cards WHERE id=?", cid).fetchone()
            if not c:
                reject("密钥不存在")
            device = str(d.get("device", ""))
            def admin_account(value):
                if not isinstance(value, str) or not re.fullmatch(r"[\w+.@-]{1,128}", value):
                    reject("接收人账号格式无效")
                return value
            def admin_password(value):
                if (not isinstance(value, str) or not value.strip() or "\0" in value
                        or len(value.encode("utf-16le")) > 2560):
                    reject("密码为空、过长或含无效字符")
                return value
            if op == "recipients":
                if "accounts" in d:
                    users=d["accounts"]
                    if not isinstance(users,list) or len(users)>30 or not all(isinstance(u,str) and re.fullmatch(r'[\w+.@-]{1,128}',u) for u in users):
                        reject("接收人格式无效或超过 30 个")
                    q("DELETE FROM recipients WHERE card=?",cid)
                    for user in set(users):
                        q("INSERT INTO recipients VALUES(?,?)",cid,user)
                    q("INSERT INTO events VALUES(?,?,?,?,?)",cid,"","recipients",now,"admin")
                users = [r["account"] for r in q("SELECT account FROM recipients WHERE card=? ORDER BY account", cid)]
                return dict(accounts=users, ready=ready_states(users))
            if op == "recipient_add":
                account = admin_account(d.get("account"))
                password = admin_password(d.get("password"))
                existing = [r["account"] for r in q("SELECT account FROM recipients WHERE card=?", cid)]
                if account not in existing:
                    if len(existing) >= 30:
                        reject("接收人最多 30 个")
                    q("INSERT INTO recipients VALUES(?,?)", cid, account)
                try:
                    credentials.save(account, password)
                except Exception:
                    reject("服务器凭据管理器写入失败，请检查服务运行账号和权限", 500)
                q("INSERT INTO events VALUES(?,?,?,?,?)", cid, "", "recipient_add", now, "admin")
                users = [r["account"] for r in q("SELECT account FROM recipients WHERE card=? ORDER BY account", cid)]
                return dict(accounts=users, ready=ready_states(users))
            if op == "recipient_password":
                account = admin_account(d.get("account"))
                password = admin_password(d.get("password"))
                if not q("SELECT 1 FROM recipients WHERE card=? AND account=?", cid, account).fetchone():
                    reject("该账号不是当前密钥的接收人")
                try:
                    credentials.save(account, password)
                except Exception:
                    reject("服务器凭据管理器写入失败，请检查服务运行账号和权限", 500)
                q("INSERT INTO events VALUES(?,?,?,?,?)", cid, "", "recipient_password", now, "admin")
                users = [r["account"] for r in q("SELECT account FROM recipients WHERE card=? ORDER BY account", cid)]
                return dict(accounts=users, ready=ready_states(users))
            if op == "recipient_remove":
                account = admin_account(d.get("account"))
                if not q("SELECT 1 FROM recipients WHERE card=? AND account=?", cid, account).fetchone():
                    reject("该账号不是当前密钥的接收人")
                q("DELETE FROM recipients WHERE card=? AND account=?", cid, account)
                if not q("SELECT 1 FROM recipients WHERE account=? LIMIT 1", account).fetchone():
                    try:
                        credentials.remove(account)
                    except Exception:
                        reject("服务器凭据管理器删除失败，请检查服务运行账号和权限", 500)
                q("INSERT INTO events VALUES(?,?,?,?,?)", cid, "", "recipient_remove", now, "admin")
                users = [r["account"] for r in q("SELECT account FROM recipients WHERE card=? ORDER BY account", cid)]
                return dict(accounts=users, ready=ready_states(users))
            if op == "log":
                return dict(
                    events=[
                        dict(r)
                        for r in q(
                            "SELECT * FROM events WHERE card=? ORDER BY stamp DESC LIMIT 100",
                            cid,
                        )
                    ]
                )
            if op == "toggle":
                q("UPDATE cards SET active=1-active WHERE id=?", cid)
            elif op == "unbind":
                q("DELETE FROM bindings WHERE card=? AND device=?", cid, device)
            elif op == "seats":
                seats = number(d, "seats", 1, 1000)
                if seats < len(
                    q("SELECT device FROM bindings WHERE card=?", cid).fetchall()
                ):
                    reject("请先解绑多余设备")
                q("UPDATE cards SET seats=? WHERE id=?", seats, cid)
            elif op == "extend":
                n = number(d, "days", 1)
                if c["expiry"]:
                    q(
                        "UPDATE cards SET expiry=? WHERE id=?",
                        max(now, c["expiry"]) + n * DAY,
                        cid,
                    )
                elif c["days"]:
                    q("UPDATE cards SET days=days+? WHERE id=?", n, cid)
                else:
                    reject("永久授权无需续期")
            elif op == "expiry":
                expiry = number(d, "expiry", 0, 32503680000)
                q("UPDATE cards SET days=0,expiry=? WHERE id=?", expiry, cid)
            else:
                reject("未知操作")
            q("INSERT INTO events VALUES(?,?,?,?,?)", cid, device, op, now, "admin")
            return {}

    @app.post("/verify")
    def verify(req: Request, d: dict):
        rate(req, 180)
        device = str(d.get("device", ""))
        nonce = str(d.get("nonce", ""))
        if len(device) != 64 or not 16 <= len(nonce) <= 128:
            reject("设备或请求无效")
        code = str(d.get("key", "")).strip().upper()
        now = int(time.time())
        with db() as q:
            if code:
                c = q("SELECT * FROM cards WHERE hash=?", digest(code)).fetchone()
            else:
                c = q(
                    "SELECT cards.* FROM cards JOIN bindings ON cards.id=bindings.card WHERE token=? AND device=?",
                    digest(str(d.get("token", ""))),
                    device,
                ).fetchone()
            if not c:
                reject("密钥无效或设备已解绑", 403)
            cid = c["id"]
            if not c["active"]:
                reject("授权已禁用", 403)
            if not c["first_use"] and c["deadline"] and c["deadline"] <= now:
                reject("已超过激活截止日期", 403)
            expiry = c["expiry"] or (now + c["days"] * DAY if c["days"] else 0)
            if expiry and expiry <= now:
                reject("授权已到期", 403)
            result = dict(
                device=device,
                nonce=nonce,
                now=now,
                expiry=expiry,
                first=c["first_use"] or now,
                hint=c["hint"],
                lease=min(now + 1800, expiry or now + 1800),
            )
            if code:
                devices = [
                    r["device"]
                    for r in q("SELECT device FROM bindings WHERE card=?", cid)
                ]
                if device not in devices and len(devices) >= c["seats"]:
                    reject("已达到设备上限，请联系管理员解绑", 403)
                if q("SELECT 1 FROM trial_users WHERE card=?", cid).fetchone():
                    prior = q(
                        "SELECT card FROM trial_devices WHERE device=?", device
                    ).fetchone()
                    if prior and prior["card"] != cid:
                        reject(
                            "该设备已使用过其他试用码，请使用原账号或联系管理员", 403
                        )
                    if not prior:
                        q("INSERT INTO trial_devices VALUES(?,?)", device, cid)
                result["token"] = secrets.token_urlsafe(32)
                q("DELETE FROM bindings WHERE card=? AND device=?", cid, device)
                q(
                    "INSERT INTO bindings VALUES(?,?,?,?)",
                    cid,
                    device,
                    digest(result["token"]),
                    now,
                )
                q(
                    "UPDATE cards SET first_use=?,expiry=? WHERE id=?",
                    result["first"],
                    expiry,
                    cid,
                )
            else:
                q(
                    "UPDATE bindings SET seen=? WHERE card=? AND device=?",
                    now,
                    cid,
                    device,
                )
            q(
                "INSERT INTO events VALUES(?,?,?,?,?)",
                cid,
                device,
                "activate" if code else "verify",
                now,
                str(d.get("version", ""))[:30],
            )
            result.update(
                used=len(q("SELECT device FROM bindings WHERE card=?", cid).fetchall()),
                seats=c["seats"],
            )
            body = json.dumps(result, sort_keys=True)
            return dict(body=body, signature=key.sign(body.encode()).hex())

    return app


if __name__ == "__main__":
    import sys, uvicorn

    if "init" in sys.argv:
        initialize(ROOT)
        print(ROOT)
    else:
        uvicorn.run(
            create(ROOT, os.getenv("DATABASE_URL")),
            host=os.getenv("YD_BIND", "127.0.0.1"),
            port=8171,
            access_log=False,
            proxy_headers=bool(os.getenv("YD_PROXY")),
            forwarded_allow_ips=os.getenv("YD_PROXY", "127.0.0.1"),
        )
