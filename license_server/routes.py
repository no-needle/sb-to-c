"""Only an active device can reserve and consume a migration plan."""

import hashlib, json, re, secrets, time, threading
from tempfile import TemporaryFile
from fastapi import Request, HTTPException
from starlette.concurrency import run_in_threadpool
from sb_migrate import cloud, core, credentials
from .migration import execute, Invalid, LIMIT


def mount(app, db, rate, provider):
    with db() as q:
        q(
            "CREATE TABLE IF NOT EXISTS recipients(card TEXT REFERENCES cards(id), account TEXT, PRIMARY KEY(card,account))"
        )
        q(
            "CREATE TABLE IF NOT EXISTS recipient_notes(card TEXT REFERENCES cards(id), account TEXT, note TEXT NOT NULL DEFAULT '', PRIMARY KEY(card,account))"
        )
        q(
            "CREATE TABLE IF NOT EXISTS reservations(id TEXT PRIMARY KEY, owner TEXT, expires BIGINT, body TEXT)"
        )
        q("""CREATE TABLE IF NOT EXISTS desktop_usage(
            id TEXT PRIMARY KEY, card TEXT REFERENCES cards(id), reserved INT,
            used INT, created BIGINT)""")
    jobs = threading.BoundedSemaphore(2)

    def check_balance(q, owner, count):
        credit = q("SELECT c.card,c.remaining FROM credits c JOIN bindings b ON c.card=b.card JOIN profiles p ON p.card=c.card WHERE b.token=?", owner).fetchone()
        if credit and credit["remaining"] < count:
            raise HTTPException(409, "迁移次数不足，每个请求需要一次。邀请好友注册可增加次数。")
        return credit

    def card_for(req):
        device = req.headers.get("x-device", "")
        token = req.headers.get("authorization", "")
        if not token.startswith("Bearer ") or not device:
            raise HTTPException(401, "需要设备授权")
        owner = hashlib.sha256(token[7:].encode()).hexdigest()
        with db() as q:
            row = q(
                "SELECT c.id FROM cards c JOIN trial_users u ON c.id=u.card JOIN bindings b ON b.card=c.id WHERE b.token=? AND b.device=? AND c.active=1 AND (c.expiry=0 OR c.expiry>?)",
                owner,
                device,
                int(time.time()),
            ).fetchone()
            if not row:
                raise HTTPException(403, "授权失效或已解绑")
            return row["id"], owner, device

    @app.post("/migration/usage")
    def desktop_usage(req: Request, d: dict):
        import os
        if os.getenv("NLING_EXECUTION") != "desktop":
            raise HTTPException(404)
        rate(req, 60)
        cid, owner, _ = card_for(req)
        job = d.get("id")
        if not isinstance(job,str) or not re.fullmatch("[a-f0-9]{32}",job):
            raise HTTPException(400,"任务编号无效")
        with db() as q:
            if "used" in d:
                # Older clients report completion. The request has already been charged.
                return {"ok":True}
            if q("SELECT 1 FROM desktop_usage WHERE id=?",job).fetchone():
                raise HTTPException(409,"任务已登记，请勿重复提交")
            debit_request(q,owner,job)
            q("INSERT INTO desktop_usage VALUES(?,?,1,1,?)",job,cid,int(time.time()))
        return {"ok":True}

    def debit_request(q,owner,job):
        credit = check_balance(q,owner,1)
        if credit:
            q("UPDATE credits SET remaining=remaining-1 WHERE card=?",credit["card"])
            q("INSERT INTO credit_log VALUES(?,?,?,?,?,?)",job,credit["card"],
              time.time_ns()//1000000,"迁移请求",-1,"")

    def authorize(req):
        cid, owner, _ = card_for(req)
        with db() as q:
            accounts = [
                r["account"]
                for r in q(
                    "SELECT account FROM recipients WHERE card=? ORDER BY account",
                    cid,
                )
            ]
            return owner, accounts

    def notes_for(cid):
        with db() as q:
            rows = q(
                "SELECT r.account, COALESCE(n.note,'') AS note FROM recipients r "
                "LEFT JOIN recipient_notes n ON n.card=r.card AND n.account=r.account "
                "WHERE r.card=? ORDER BY r.account",
                cid,
            )
            return {row["account"]: row["note"] for row in rows}

    @app.post("/migration/options")
    def options(req: Request):
        rate(req, 60)
        cid, _, _ = card_for(req)
        notes = notes_for(cid)
        checker = getattr(provider, "readiness", None)
        ready = {}
        for u in notes:
            try:
                ok, note = checker(u) if callable(checker) else (True, "")
            except Exception:
                ok, note = False, "无法读取服务器凭据管理器"
            ready[u] = dict(
                ready=bool(ok),
                message="" if ok else "服务器尚未配置该接收人的影刀密码，请在账号管理或授权中心设置",
            )
        return dict(accounts=notes, enabled=provider is not None, ready=ready)

    @app.post("/migration/recipients")
    def recipients(req: Request, d: dict):
        rate(req, 30)
        cid, _, device = card_for(req)
        op = d.get("op")
        if op not in ("add", "edit", "delete"):
            raise HTTPException(400, "未知账号操作")
        user = d.get("user")
        if not isinstance(user, str) or not re.fullmatch(r"[\w+.@-]{1,128}", user.strip()):
            raise HTTPException(400, "请填写一个账号 ID、手机号或邮箱")
        user = user.strip()
        password = d.get("password", "") or ""
        if not isinstance(password, str):
            raise HTTPException(400, "密码格式无效")
        note = d.get("note", "") or ""
        if not isinstance(note, str) or len(note) > 80 or (note and not note.isprintable()):
            raise HTTPException(400, "备注请使用不超过 80 个可打印字符")
        note = note.strip()

        def check_password():
            if (not password.strip() or "\0" in password
                    or len(password.encode("utf-16le")) > 2560):
                raise HTTPException(400, "密码为空、过长或含无效字符")

        now = int(time.time())
        if op == "add":
            with db() as q:
                if q("SELECT 1 FROM recipients WHERE card=? AND account=?", cid, user).fetchone():
                    raise HTTPException(409, "该账号已添加")
                count = q("SELECT count(*) AS n FROM recipients WHERE card=?", cid).fetchone()["n"]
                if count >= 30:
                    raise HTTPException(409, "接收人最多 30 个")
                check_password()
                q("INSERT INTO recipients VALUES(?,?)", cid, user)
                q(
                    "INSERT INTO recipient_notes VALUES(?,?,?) "
                    "ON CONFLICT(card,account) DO UPDATE SET note=excluded.note",
                    cid, user, note,
                )
                try:
                    credentials.save(user, password)
                except Exception:
                    raise HTTPException(500, "服务器凭据管理器写入失败，请检查服务运行账号和权限") from None
                q("INSERT INTO events VALUES(?,?,?,?,?)", cid, device, "client_recipient_add", now, "client")
        elif op == "edit":
            with db() as q:
                if not q("SELECT 1 FROM recipients WHERE card=? AND account=?", cid, user).fetchone():
                    raise HTTPException(404, "账号不存在，请刷新")
                if password.strip():
                    check_password()
                    try:
                        credentials.save(user, password)
                    except Exception:
                        raise HTTPException(500, "服务器凭据管理器写入失败，请检查服务运行账号和权限") from None
                q(
                    "INSERT INTO recipient_notes VALUES(?,?,?) "
                    "ON CONFLICT(card,account) DO UPDATE SET note=excluded.note",
                    cid, user, note,
                )
                q("INSERT INTO events VALUES(?,?,?,?,?)", cid, device, "client_recipient_edit", now, "client")
        else:
            with db() as q:
                if not q("SELECT 1 FROM recipients WHERE card=? AND account=?", cid, user).fetchone():
                    raise HTTPException(404, "账号不存在，请刷新")
                q("DELETE FROM recipients WHERE card=? AND account=?", cid, user)
                q("DELETE FROM recipient_notes WHERE card=? AND account=?", cid, user)
                if not q("SELECT 1 FROM recipients WHERE account=? LIMIT 1", user).fetchone():
                    try:
                        credentials.remove(user)
                    except Exception:
                        raise HTTPException(500, "服务器凭据管理器删除失败，请检查服务运行账号和权限") from None
                q("INSERT INTO events VALUES(?,?,?,?,?)", cid, device, "client_recipient_delete", now, "client")
        return notes_for(cid)

    @app.post("/migration/plan")
    def plan(req: Request, d: dict):
        rate(req, 30)
        owner, accounts = authorize(req)
        users = d.get("users")
        name = d.get("name")
        source = d.get("source")
        fingerprint = d.get("sha256")
        if not (
            isinstance(users, list)
            and 1 <= len(users) <= 30
            and all(u in accounts for u in users)
            and len(set(users)) == len(users)
        ):
            raise HTTPException(403, "请选择已获授权的接收人，单次最多 30 个")
        if not (
            isinstance(name, str)
            and 0 < len(name) <= 250
            and isinstance(source, str)
            and core.UUID_RE.fullmatch(source)
            and isinstance(fingerprint, str)
            and re.fullmatch("[0-9a-f]{64}", fingerprint)
        ):
            raise HTTPException(400, "应用或摘要无效")
        if provider is None:
            raise HTTPException(409, "服务器未启用迁移服务")
        if d.get("signed") and not getattr(provider, "supports_signed_copy", False):
            raise HTTPException(409, "服务器未安装签名运行时")
        checker = getattr(provider, "readiness", None)
        missing = []
        for user in users:
            try:
                ok = checker(user)[0] if callable(checker) else True
            except Exception:
                ok = False
            if not ok:
                missing.append(user)
        if missing:
            raise HTTPException(
                409, "接收人授权尚未配置，请先在账号管理设置服务器端影刀密码：" + "、".join(missing[:3]))
        destination = cloud.destination_name(name)
        targets = cloud.targets(users, destination)
        for t in targets:
            t.update(
                sourceId=source,
                destinationType="personal",
                status="提交时由服务器核对个人账号",
            )
        body = dict(name=name, source=source, targets=targets, sha256=fingerprint)
        key = secrets.token_urlsafe(32)
        now = int(time.time())
        with db() as q:
            check_balance(q, owner, 1)
            q("DELETE FROM reservations WHERE expires<=? OR owner=?", now, owner)
            q(
                "INSERT INTO reservations VALUES(?,?,?,?)",
                key,
                owner,
                now + 600,
                json.dumps(body),
            )
        return dict(plan=key, destination=destination, targets=targets)

    @app.post("/migration/submit")
    async def submit(req: Request):
        rate(req, 10)
        owner, _ = await run_in_threadpool(authorize, req)
        key = req.headers.get("x-plan", "")
        if not jobs.acquire(False):
            raise HTTPException(429, "服务器繁忙，请稍后再试")
        try:
            with db() as q:
                row = q(
                    "SELECT body FROM reservations WHERE id=? AND owner=? AND expires>?",
                    key,
                    owner,
                    int(time.time()),
                ).fetchone()
                if not row:
                    raise HTTPException(409, "提交计划不存在或已过期，请重新检查")
                q("DELETE FROM reservations WHERE id=?", key)
            plan = json.loads(row["body"])

            def allowed(user):
                try:
                    return user in authorize(req)[1]
                except HTTPException:
                    return False

            with TemporaryFile() as stream:
                digest = hashlib.sha256()
                async for block in req.stream():
                    if stream.tell() + len(block) > LIMIT:
                        raise HTTPException(413, "上传超过 100 MiB")
                    digest.update(block)
                    await run_in_threadpool(stream.write, block)
                if digest.hexdigest() != plan["sha256"]:
                    raise HTTPException(400, "上传内容与确认时不一致")
                if not all(allowed(t["user"]) for t in plan["targets"]):
                    raise HTTPException(403, "授权发生变化，请重新检查")
                with db() as q:
                    debit_request(q,owner,secrets.token_hex(16))
                try:
                    return await run_in_threadpool(execute,stream,plan,provider,allowed)
                except Invalid as exc:
                    raise HTTPException(400, str(exc)) from None
                except Exception:
                    raise HTTPException(
                        400, "文件或服务器处理异常，请检查应用及远端结果"
                    ) from None
        finally:
            jobs.release()
