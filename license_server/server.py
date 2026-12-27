"""Device-bound licenses. One process per instance for rate limiting and admin sessions."""

import hmac
from license_server import mailer
import hashlib, json, secrets, time, os, sqlite3, threading
import re, base64
from cryptography.fernet import Fernet, InvalidToken
from pathlib import Path
from contextlib import contextmanager
from sb_migrate import credentials
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import FileResponse, JSONResponse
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
        q("""CREATE TABLE IF NOT EXISTS inquiries(
            id TEXT PRIMARY KEY, created BIGINT, contact TEXT, need TEXT, kind TEXT
        )""")
        q("CREATE INDEX IF NOT EXISTS by_card ON events(card,stamp)")
        q(
            "CREATE TABLE IF NOT EXISTS trial_users(name TEXT PRIMARY KEY, salt TEXT, encrypted TEXT, card TEXT UNIQUE REFERENCES cards(id))"
        )
        q(
            "CREATE TABLE IF NOT EXISTS trial_devices(device TEXT PRIMARY KEY, card TEXT REFERENCES cards(id))"
        )

        q("""CREATE TABLE IF NOT EXISTS credits(
            card TEXT PRIMARY KEY REFERENCES cards(id), invite TEXT UNIQUE NOT NULL,
            invited_by TEXT REFERENCES cards(id), remaining INT NOT NULL CHECK(remaining>=0))""")

        q("""CREATE TABLE IF NOT EXISTS profiles(
            card TEXT PRIMARY KEY REFERENCES cards(id), kind TEXT NOT NULL, info TEXT NOT NULL,
            stage TEXT NOT NULL, followup TEXT NOT NULL, reward INT NOT NULL)""")

        q("""CREATE TABLE IF NOT EXISTS account_sessions(
            token TEXT PRIMARY KEY, card TEXT REFERENCES cards(id), expires BIGINT)""")
        q("""CREATE TABLE IF NOT EXISTS credit_log(
            entry TEXT PRIMARY KEY, card TEXT REFERENCES cards(id), stamp BIGINT,
            reason TEXT, delta INT, peer TEXT)""")
        q("CREATE INDEX IF NOT EXISTS credit_owner ON credit_log(card, stamp)")

        q("""CREATE TABLE IF NOT EXISTS verified_emails(
            email TEXT PRIMARY KEY, card TEXT UNIQUE REFERENCES cards(id), verified BIGINT)""")
        q("""CREATE TABLE IF NOT EXISTS signup_codes(
            email TEXT PRIMARY KEY, mac TEXT, sent BIGINT, attempts INTEGER)""")
        # Older time-based registrations predate the invitation table.
        for row in q("""SELECT u.card FROM trial_users u LEFT JOIN credits cr ON u.card=cr.card
                        WHERE cr.card IS NULL""").fetchall():
            q("INSERT INTO credits VALUES(?,?,NULL,0)",row["card"],secrets.token_urlsafe(18))

    def registration_profile(data):
        kind = data.get("kind", "personal")
        if kind == "personal":
            return kind, {}
        if kind != "company":
            reject("请选择注册类型")
        info = {}
        for field, label, limit in (
            ("company","企业名称",120), ("industry","行业",60), ("size","团队规模",20),
            ("person","联系人",40), ("role","职务",60), ("contact","联系电话",30),
            ("need","业务需求",600), ("intent","合作意向",30)
        ):
            value = data.get(field)
            if not isinstance(value, str) or not 1 <= len(value.strip()) <= limit:
                reject("请检查" + label)
            info[field] = value.strip()
        if len(info["company"]) < 2 or len(info["need"]) < 4:
            reject("请填写完整的企业名称和需求")
        if info["size"] not in ("1–10人","11–50人","51–200人","201–500人","500人以上"):
            reject("请选择团队规模")
        if info["intent"] not in ("仅体验工具","了解定制方案","预约产品演示","近期计划采购"):
            reject("请选择合作意向")
        if not re.fullmatch(r"\+?[0-9](?:[ \-]?[0-9]){6,14}", info["contact"]):
            reject("请输入有效的手机号或座机号码")
        if data.get("consent") is not True:
            reject("请确认企业资料用途")
        info["allow_contact"] = data.get("allow_contact") is True
        return kind, info

    @app.middleware("http")
    async def protect(req, call_next):
        from fastapi.responses import Response

        if req.method == "POST":
            # 分别限定各类上传的格式和长度，普通接口继续只收小型 JSON。
            media, maximum = {
                "/migration/submit": ("application/zip", LIMIT),
                "/manage/publish": ("application/octet-stream", 4194304),
            }.get(req.url.path, ("application/json", 16384))
            n = req.headers.get("content-length", "")
            if (
                not n.isdigit()
                or len(n) > 9
                or int(n) > maximum
                or req.headers.get("transfer-encoding")
            ):
                return Response(status_code=413)
            if req.headers.get("content-type","").split(";")[0] != media:
                return Response(status_code=415)
        res = await call_next(req)
        res.headers.update(
            {
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'self'; script-src 'unsafe-inline';style-src 'self' 'unsafe-inline'; frame-ancestors 'none';base-uri 'none'",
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

    pages = {
        "/": ("home", "企业 AI 智能体与自动化解决方案"),
        "/product": ("product", "产品能力与私有化部署"),
        "/solutions": ("solutions", "行业解决方案"),
        "/service": ("service", "服务交付与验收"),
        "/about": ("about", "关于恩零"),
        "/privacy": ("privacy", "网站数据与隐私说明"),
    }

    def marketing_page(req: Request):
        from fastapi.responses import HTMLResponse
        name, title = pages[req.url.path]
        root_dir = Path(__file__).parent
        template = (root_dir / "layout.html").read_text(encoding="utf8")
        content = (root_dir / (name + ".html")).read_text(encoding="utf8")
        return HTMLResponse(template.replace("{{title}}", title).replace("{{content}}", content))

    for page_path in pages:
        app.add_api_route(page_path, marketing_page, methods=["GET"])

    @app.get("/favicon.svg")
    def favicon():
        return FileResponse(Path(__file__).with_name("favicon.svg"), media_type="image/svg+xml")

    @app.get("/brand.css")
    def brand_css():
        return FileResponse(Path(__file__).with_name("brand.css"), media_type="text/css")

    @app.get("/site.css")
    def stylesheet():
        return FileResponse(Path(__file__).with_name("site.css"), media_type="text/css")

    @app.get("/tools")
    def tools_page():
        return FileResponse(Path(__file__).with_name("tools.html"))

    @app.post("/inquiry")
    def inquiry(req: Request, d: dict):
        rate(req, 5)
        kind = d.get("kind")
        if kind not in ("需求评估", "预约演示") or d.get("consent") is not True:
            reject("请选择咨询类型并确认联系方式用途")
        contact, need = d.get("contact"), d.get("need")
        if not isinstance(contact, str) or not 5 <= len(contact.strip()) <= 120:
            reject("请填写有效联系方式")
        if not isinstance(need, str) or not 4 <= len(need.strip()) <= 800:
            reject("请用 4 至 800 字描述需求")
        if not re.fullmatch(r"[^@\s]+@[^@\s]+[.][^@\s]+|[+]?[0-9][0-9 -]{5,18}[0-9]", contact.strip()):
            reject("请检查手机号或邮箱格式")
        with db() as q:
            q("INSERT INTO inquiries VALUES(?,?,?,?,?)", secrets.token_hex(12),
              int(time.time()), contact.strip(), need.strip(), kind)
        return {"ok": True}

    @app.get("/download")
    def download():
        exe = Path(
            os.getenv("YD_DOWNLOAD")
            or Path(__file__).resolve().parent.parent / "dist" / "影刀迁移助手.exe"
        )
        if not exe.is_file():
            reject("安装包暂未发布，请联系管理员", 503)
        return FileResponse(
            exe, filename="应用迁移助手.exe", media_type="application/octet-stream"
        )

    slots = threading.BoundedSemaphore(2)

    @app.get("/account")
    @app.get("/register")
    @app.get("/signin")
    def account_page():
        return FileResponse(Path(__file__).with_name("account.html"))

    def current(req, q):
        row = q("""SELECT c.id,u.name,cr.remaining,cr.invite,p.kind,c.expiry
            FROM account_sessions s JOIN cards c ON c.id=s.card
            JOIN trial_users u ON u.card=c.id LEFT JOIN credits cr ON cr.card=c.id
            LEFT JOIN profiles p ON p.card=c.id
            WHERE s.token=? AND s.expires>? AND c.active=1 AND (c.expiry=0 OR c.expiry>?)""",
            digest(req.cookies.get("nling_session","")),int(time.time()),int(time.time())).fetchone()
        if not row:
            reject("请重新登录",401)
        return row

    from license_server import market
    market.mount(app, db, current, sessions)

    @app.post("/account/me")
    def account_info(req: Request):
        with db() as q:
            user = dict(current(req,q))
            cid = user.pop("id")
            user["history"] = [dict(r) for r in q(
                "SELECT stamp,reason,delta,peer FROM credit_log WHERE card=? ORDER BY stamp DESC LIMIT 100",cid)]
            user["invited"] = q("SELECT count(*) AS n FROM credits WHERE invited_by=?",cid).fetchone()["n"]
            return user

    @app.post("/account/logout")
    def account_logout(req: Request):
        with db() as q:
            q("DELETE FROM account_sessions WHERE token=?",digest(req.cookies.get("nling_session","")))
        response=JSONResponse({"ok":True})
        response.delete_cookie("nling_session")
        return response

    @app.post("/account/transfer")
    def transfer(req: Request, data: dict):
        with db() as q:
            user = current(req,q)
        cid = trial(req,dict(name=user["name"],password=data.get("password")))
        amount = data.get("amount")
        dest = str(data.get("recipient","")).strip().lower()
        ticket = data.get("ticket")
        if type(amount) is not int or not 1 <= amount <= 2147483647 or dest == user["name"]:
            reject("请填写其他账号和正整数次数")
        if not isinstance(ticket,str) or not re.fullmatch("[a-f0-9]{32}",ticket):
            reject("转让请求编号无效")
        stamp = time.time_ns()//1000000
        with db() as q:
            if current(req,q)["id"] != cid:
                reject("请重新登录",401)
            other = q("""SELECT u.card FROM trial_users u JOIN credits cr ON cr.card=u.card
                JOIN cards c ON c.id=u.card WHERE u.name=? AND c.active=1 AND (c.expiry=0 OR c.expiry>?)""",
                dest,int(time.time())).fetchone()
            if not other:
                reject("接收账号不存在或不可用")
            entry = cid+":"+ticket
            if q("SELECT 1 FROM credit_log WHERE entry=?",entry).fetchone():
                reject("该转让已处理，请查看明细",409)
            if not q("UPDATE credits SET remaining=remaining-? WHERE card=? AND remaining>=?",amount,cid,amount).rowcount:
                reject("剩余机会不足",409)
            q("UPDATE credits SET remaining=remaining+? WHERE card=?",amount,other["card"])
            q("INSERT INTO credit_log VALUES(?,?,?,?,?,?)",entry,cid,stamp,"转出",-amount,dest)
            q("INSERT INTO credit_log VALUES(?,?,?,?,?,?)",entry+":in",other["card"],stamp,"转入",amount,user["name"])
        return {"ok":True}

    def email_mac(email, code):
        return hmac.digest(secret.encode(), f"signup:{email}:{code}".encode(), "sha256").hex()

    @app.post("/trial/send-code")
    def send_registration_code(req: Request, data: dict):
        rate(req, 5)
        email = mailer.normalize(data.get("email"))
        if not email:
            reject("请输入有效的邮箱地址")
        now = int(time.time())
        code = f"{secrets.randbelow(1000000):06d}"
        mac = email_mac(email, code)
        with db() as q:
            q("DELETE FROM signup_codes WHERE sent<=?", now-300)
            if q("SELECT 1 FROM verified_emails WHERE email=?", email).fetchone():
                reject("该邮箱已注册，请直接登录",409)
            previous = q("SELECT sent FROM signup_codes WHERE email=?",email).fetchone()
            if previous and previous["sent"] > now-60:
                reject("请在 60 秒后重新发送",429)
            q("DELETE FROM signup_codes WHERE email=?",email)
            q("INSERT INTO signup_codes VALUES(?,?,?,0)",email,mac,now)
        try:
            mailer.send_code(root,email,code)
        except Exception:
            with db() as q:
                q("DELETE FROM signup_codes WHERE email=? AND mac=?",email,mac)
            reject("邮件发送失败，请稍后重试或联系管理员",503)
        return {"ok":True}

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
        if signup:
            kind, profile = registration_profile(data)
            email = mailer.normalize(data.get("email"))
            otp = data.get("email_code")
            if not email or not isinstance(otp,str) or not re.fullmatch("[0-9]{6}",otp):
                reject("请填写邮箱和 6 位验证码")
            mac = email_mac(email,otp)
            with db() as q:
                if q("SELECT 1 FROM verified_emails WHERE email=?", email).fetchone():
                    reject("该邮箱已注册，请直接登录",409)
                verification = q("SELECT * FROM signup_codes WHERE email=?",email).fetchone()
                if not verification or verification["sent"] <= int(time.time())-300 or verification["attempts"]>=5:
                    reject("请重新获取验证码")
                valid = hmac.compare_digest(verification["mac"],mac)
                if not valid:
                    q("UPDATE signup_codes SET attempts=attempts+1 WHERE email=?",email)
            if not valid:
                reject("邮箱验证码不正确")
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
                    reject("账号已注册，请直接登录", 409)
                if not q("DELETE FROM signup_codes WHERE email=? AND mac=? AND attempts<5 AND sent>?",
                         email,mac,now-300).rowcount:
                    reject("验证码已失效，请重新获取")
                cid = secrets.token_hex(12)
                q(
                    "INSERT INTO cards VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    cid,
                    None,
                    name,
                    "按次迁移 · " + name,
                    0,
                    0,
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
                    vault.encrypt(b"account").decode(),
                    cid,
                )
                q("INSERT INTO verified_emails VALUES(?,?,?)",email,cid,now)
                inviter, reward = None, 0
                if data.get("invite"):
                    ref = q("SELECT cr.card,p.kind FROM credits cr JOIN cards ON id=cr.card LEFT JOIN profiles p ON p.card=cr.card WHERE invite=? AND active=1",
                            str(data["invite"])).fetchone()
                    if not ref:
                        reject("邀请链接无效，请检查后重试")
                    inviter = ref["card"]
                    reward = 10 if kind == "company" else 1
                    q("UPDATE credits SET remaining=remaining+? WHERE card=?", reward, inviter)
                    q("INSERT INTO credit_log VALUES(?,?,?,?,?,?)",secrets.token_hex(16),inviter,
                      time.time_ns()//1000000,"邀请企业" if reward==10 else "邀请个人",reward,"")
                q("INSERT INTO profiles VALUES(?,?,?,?,?,?)", cid, kind, json.dumps(profile,ensure_ascii=False),
                  "未跟进", "", reward)
                q("INSERT INTO credits VALUES(?,?,?,?)", cid, secrets.token_urlsafe(18),
                  inviter, 10 if kind == "company" else 1)
                q("INSERT INTO credit_log VALUES(?,?,?,?,?,?)",secrets.token_hex(16),cid,
                  time.time_ns()//1000000,"受邀注册" if inviter else "注册赠送",10 if kind=="company" else 1,"")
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
                    vault.decrypt(row["encrypted"].encode())
                    cid = row["card"]
                except InvalidToken:
                    reject("账号或密码错误", 403)
            if req.url.path in ("/verify","/account/transfer"):
                return cid
            c = q("SELECT expiry,active FROM cards WHERE id=?", cid).fetchone()
            credit = q("SELECT remaining,invite FROM credits WHERE card=?", cid).fetchone()
            token = secrets.token_urlsafe(32)
            q("DELETE FROM account_sessions WHERE expires<=?",now)
            if c["active"] and (not c["expiry"] or c["expiry"]>now):
                q("INSERT INTO account_sessions VALUES(?,?,?)",digest(token),cid,now+86400)
            response = JSONResponse(dict(
                **(dict(credit) if credit else {}),
                name=name,

                expiry=c["expiry"],
                active=bool(c["active"]),
                now=now,
            ))
            response.set_cookie("nling_session",token,httponly=True,samesite="lax",
                                secure=req.url.hostname not in ("localhost","127.0.0.1","testserver"),max_age=86400)
            return response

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
        if op in ("app_inventory","app_grant"):
            return market.manage(op,d,db)
        if op == "logout":
            sessions.pop(token, None)
            return {}
        with db() as q:
            if op == "inquiries":
                return {"items": [dict(r) for r in q(
                    "SELECT * FROM inquiries ORDER BY created DESC, id LIMIT 50")]}
            if op == "delete_inquiry":
                q("DELETE FROM inquiries WHERE id=?", str(d.get("id")))
                return {}
            if op == "followup":
                stage, note = d.get("stage"), d.get("note")
                if stage not in ("未跟进","已联系","有意向","推进中","已成交","暂无意向"):
                    reject("跟进状态无效")
                if not isinstance(note, str) or len(note)>1000:
                    reject("备注最多 1000 字")
                if not q("UPDATE profiles SET stage=?,followup=? WHERE card=? AND kind='company'",
                         stage,note.strip(),str(d.get("id"))).rowcount:
                    reject("找不到企业账号")
                return {}
            if op == "list":
                cards = [
                    dict(r)
                    for r in q(
                        """SELECT e.email,c.id,u.name AS hint,c.note,days,expiry,deadline,seats,active,created,first_use,
                                  features,remaining,p.kind,p.info,p.stage,p.followup,ref.name AS inviter,p.reward
                           FROM cards c JOIN trial_users u ON u.card=c.id
                           LEFT JOIN verified_emails e ON e.card=c.id
                           LEFT JOIN credits cr ON cr.card=c.id
                           LEFT JOIN profiles p ON p.card=c.id
                           LEFT JOIN trial_users ref ON ref.card=cr.invited_by ORDER BY created DESC"""
                    )
                ]
                devices = {}
                for r in q("SELECT card,device,seen FROM bindings"):
                    devices.setdefault(r["card"], []).append(dict(r))
                for c in cards:
                    c["info"] = json.loads(c["info"] or "{}")
                    c["kind"] = c["kind"] or "personal"
                    c["desktop"] = os.getenv("NLING_EXECUTION") == "desktop"
                    c["devices"] = devices.get(c["id"], [])
                return dict(cards=cards, now=now)
            cid = str(d.get("id"))
            c = q("SELECT * FROM cards WHERE id=?", cid).fetchone()
            if not c:
                reject("账号不存在")
            device = str(d.get("device", ""))
            if os.getenv("NLING_EXECUTION") == "desktop" and str(op).startswith("recipient"):
                reject("请在 Windows 客户端管理接收人")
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
                    reject("该账号不是当前账号的接收人")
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
                    reject("该账号不是当前账号的接收人")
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
        if "key" in d:
            reject("请使用账号密码登录", 403)
        account = trial(req, d) if "name" in d else None
        now = int(time.time())
        with db() as q:
            if account:
                c = q("SELECT * FROM cards WHERE id=?", account).fetchone()
            else:
                c = q(
                    "SELECT cards.* FROM cards JOIN trial_users u ON u.card=cards.id JOIN bindings ON cards.id=bindings.card WHERE token=? AND device=?",
                    digest(str(d.get("token", ""))),
                    device,
                ).fetchone()
            if not c:
                reject("账号无效或设备已解绑", 403)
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
            if account:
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
                            "该设备已使用过其他账号，请使用原账号或联系管理员", 403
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
                "login" if account else "verify",
                now,
                str(d.get("version", ""))[:30],
            )
            result["desktop"] = os.getenv("NLING_EXECUTION") == "desktop"
            result.update(
                used=len(q("SELECT device FROM bindings WHERE card=?", cid).fetchall()),
                seats=c["seats"],
            )
            result["name"] = q("SELECT name FROM trial_users WHERE card=?", cid).fetchone()["name"]
            credit = q("SELECT remaining,invite FROM credits WHERE card=?", cid).fetchone()
            if credit:
                result.update(dict(credit))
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
