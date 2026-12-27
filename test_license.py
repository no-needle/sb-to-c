import hashlib, json, tempfile, unittest, secrets
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from license_server.server import initialize, create, DAY
import license_server.server as server
from desktop import packaging


class FakeProvider:
    supports_signed_copy = False

    def __init__(self):
        self.ready = set()

    def readiness(self, user):
        return (user in self.ready, "")


def make_upload_archive():
    with tempfile.TemporaryDirectory() as temp:
        app_id = "00000000-0000-4000-8000-000000000099"
        root = Path(temp) / "app"
        robot = root / "xbot_robot"
        (robot / ".dev").mkdir(parents=True)
        manifest = {
            "uuid": app_id, "name": "测试应用", "startup": "main",
            "robot_type": "app", "encrypt_bot": False,
            "flows": [{"name": "main", "filename": "main"}],
            "internaldependencies": [], "selectordependencies": [],
            "external_dependencies": [], "ipaasDependencies": [],
        }
        (robot / "package.json").write_text(
            json.dumps(manifest, ensure_ascii=False), encoding="utf8")
        (robot / "main.py").write_text("pass", encoding="utf8")
        (robot / ".dev" / "main.flow.json").write_text("{}", encoding="utf8")
        stream, summary = packaging.build_archive(root, app_id)
        try:
            data = stream.read()
        finally:
            stream.close()
        return data, app_id, manifest["name"]


class LicenseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        initialize(root)
        self.public = Ed25519PublicKey.from_public_bytes(
            bytes.fromhex((root / "public").read_text())
        )
        self.provider = FakeProvider()
        self.client = self.enterContext(
            TestClient(create(root, provider_factory=lambda: self.provider))
        )
        r = self.client.post("/login", json={"password": (root / "admin").read_text()})
        self.client.headers["X-Admin"] = r.json()["session"]

    def signup(self, json):
        email = json["name"].lower()+"@example.com"
        if not hasattr(self,"mailbox"):
            self.mailbox={}
        if email not in self.mailbox:
            with patch("license_server.mailer.send_code") as send:
                response=self.client.post("/trial/send-code",json={"email":email})
                self.assertEqual(response.status_code,200)
                self.mailbox[email]=send.call_args.args[-1]
        code=self.mailbox[email]
        return self.client.post("/trial/register",json=dict(json,email=email,email_code=code))

    def test_email_codes(self):
        data=dict(name="tester",password="example-password",email="user@example.org")
        def send():
            return self.client.post("/trial/send-code", json={"email":data["email"]})
        def register(code):
            return self.client.post("/trial/register",json=dict(data,email_code=code))
        self.assertEqual(register("").status_code,400)
        with patch("license_server.mailer.send_code",side_effect=OSError()):
            self.assertEqual(send().status_code,503)
        with patch("license_server.mailer.send_code") as sender:
            self.assertEqual(send().status_code,200)
            code=sender.call_args.args[-1]
            self.assertEqual(send().status_code,429)
        self.assertEqual(register(str((int(code)+1)%1000000).zfill(6)).status_code,400)
        self.assertEqual(self.manage("list")["cards"],[])
        self.assertEqual(register(code).status_code,200)
        self.assertEqual(self.manage("list")["cards"][0]["email"],data["email"])
        data["name"]="tester2"
        self.assertEqual(register(code).status_code,409)

    def manage(self, op, **kw):
        r = self.client.post("/manage", json=dict(op=op, **kw))
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_signed_upload_proxy(self):
        def send(data, **headers):
            return self.client.post("/manage/publish", content=data,headers={"Content-Type":"application/octet-stream", **headers})
        self.assertEqual(send(b"x", **{"X-Admin":"invalid"}).status_code,401)
        self.assertEqual(send(b"x"*4194305).status_code,413)
        with patch("license_server.market.operations",return_value={"sha":"ok"}) as call:
            self.assertEqual(send(b"x"*20000).status_code,200)
            call.assert_called_once_with("publish",b"x"*20000)

    def register_account(self, days):
        account = dict(name="test_account", password="local-test-password")
        self.assertEqual(self.signup( json=account).status_code, 200)
        cid = self.manage("list")["cards"][0]["id"]
        if days:
            self.manage("expiry", id=cid, expiry=int(__import__("time").time())+days*DAY)
        return account, cid

    def verify(self, status=200, device="a" * 64, **kw):
        n = secrets.token_hex(16)
        r = self.client.post("/verify", json=dict(device=device, nonce=n, **kw))
        self.assertEqual(r.status_code, status, r.text)
        if status == 200:
            data = r.json()
            self.public.verify(bytes.fromhex(data["signature"]), data["body"].encode())
            body = json.loads(data["body"])
            self.assertEqual(body["nonce"], n)
            return body

    def test_lifecycle(self):
        account, cid = self.register_account(30)
        info = self.verify(**account)
        token = info["token"]
        self.assertAlmostEqual(info["expiry"], info["now"] + 30 * DAY, delta=10)
        self.verify(403, device="b" * 64, **account)
        self.verify(403, device="b" * 64, token=token)
        self.manage("extend", id=cid, days=3)
        self.assertEqual(self.verify(token=token)["expiry"], info["expiry"] + 3 * DAY)
        self.manage("toggle", id=cid)
        self.verify(403, token=token)
        self.manage("toggle", id=cid)
        self.manage("unbind", id=cid, device="a" * 64)
        self.verify(403, token=token)
        self.verify(**account, device="b" * 64)

    def test_forever(self):
        account, cid = self.register_account(0)
        self.assertEqual(self.verify(**account)["expiry"], 0)
        self.manage("expiry", id=cid, expiry=10)
        self.verify(403, **account)
        self.manage("expiry", id=cid, expiry=0)
        self.verify(**account)

    def test_access(self):
        self.manage("logout")
        self.assertEqual(
            self.client.post("/manage", json={"op": "list"}).status_code, 401
        )
        self.verify(403, key="invalid")

    @patch.dict("os.environ", NLING_EXECUTION="desktop")
    def test_desktop_usage(self):
        account, cid = self.register_account(0)
        headers = self.activate(account)
        def submit(**data):
            return self.client.post("/migration/usage", json=data, headers=headers).status_code
        job = dict(id="b"*32,count=100)
        self.assertEqual(submit(**job), 200)
        self.assertEqual(submit(id="a"*32,count=1), 409)
        self.assertEqual(submit(**job,used=0), 200)
        self.assertEqual(submit(**job,used=0), 200)
        self.assertEqual(self.manage("list")["cards"][0]["remaining"],0)

    def test_company_invites_and_followup(self):
        user = dict(name="team01", password="company-demo-pass",kind="company",company="测试公司",
                    industry="零售",size="11–50人",person="测试",role="经理",contact="010-12345678",
                    need="处理重复工作",intent="预约产品演示",consent=True,allow_contact=True)
        def register(**kw):
            return self.signup(json=user|kw)
        self.assertEqual(register(consent=False).status_code,400)
        self.assertIn(self.client.get("/account/server").status_code,(401,403))
        self.assertIn(self.client.get("/account/executor").status_code,(401,403))
        first=register().json()
        # 临时下载目录模拟官网只读挂载，未发布时不能返回空包。
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "enling-lite.zip"
            with patch.dict("os.environ", {"NLING_EXECUTOR_FILE": str(file)}):
                self.assertEqual(self.client.get("/account/executor").status_code,404)
                file.write_bytes(b"example")
                info = self.client.get("/account/executor/info").json()
                response = self.client.get("/account/executor")
                self.assertEqual(info["sha256"],hashlib.sha256(response.content).hexdigest())
                self.assertEqual(response.content,b"example")
                self.assertFalse(info["installer"])
                installer = file.with_name("Enling-Setup.exe")
                installer.write_bytes(b"offline-installer")
                with patch.dict("os.environ", {"NLING_SERVER_FILE": str(installer)}):
                    info = self.client.get("/account/server/info").json()
                    response = self.client.get("/account/server")
                    self.assertEqual(info["sha256"], hashlib.sha256(response.content).hexdigest())
                    self.assertIn("Enling-Server-Setup.exe", response.headers["content-disposition"])
                    self.assertEqual(response.content,b"offline-installer")
                with patch.dict("os.environ", {"NLING_EXECUTOR_FILE": str(installer)}):
                    info = self.client.get("/account/executor/info").json()
                    self.assertTrue(info["installer"])
                    response = self.client.get("/account/executor")
                    self.assertIn("Enling-Setup.exe",response.headers["content-disposition"])
                    self.assertEqual(response.content,b"offline-installer")
                    self.assertEqual(info["sha256"],hashlib.sha256(response.content).hexdigest())
                self.assertIn("no-store",response.headers["cache-control"])
        self.assertEqual(self.client.get("/account/apps").json(),[])
        cid=self.manage("list")["cards"][0]["id"]
        package=b"sample"
        sha=hashlib.sha256(package).hexdigest()
        with patch.dict("os.environ", {"NLING_MARKET_ACCOUNTS":json.dumps({cid:"x"*32})}), patch("license_server.market.fetch") as fetch:
            fetch.return_value=json.dumps([dict(name="测试",id="plugin_demo",version="1.0.0",sha=sha)]).encode()
            self.assertEqual(self.client.get("/account/apps").json()[0]["sha"],sha)
            fetch.return_value=package
            self.assertEqual(self.client.get("/account/apps/"+sha).content, package)
            self.assertEqual(self.client.get("/account/apps/"+"0"*64).status_code,502)
        self.assertEqual(self.client.get("/account/apps/"+sha).status_code,403)
        self.assertEqual(first["remaining"],10)
        second=register(name="team02",invite=first["invite"]).json()
        self.assertEqual(second["remaining"],10)
        self.assertEqual(register(name="team02",invite=first["invite"]).status_code,409)
        self.assertEqual(register(kind="personal",name="solo01",invite=first["invite"]).json()["remaining"],1)
        cards={c["hint"]:c for c in self.manage("list")["cards"]}
        self.assertEqual(cards["team01"]["remaining"],21)
        self.assertEqual(cards["team02"]["inviter"],"team01")
        self.assertEqual(cards["solo01"]["info"],{})
        self.manage("followup",id=cards["team02"]["id"],stage="有意向",note="预约")
        self.assertTrue(any(c["followup"]=="预约" for c in self.manage("list")["cards"]))
        self.assertNotIn("contact",first)

    def test_transfer_and_company_reward(self):
        user=dict(name="user1",password="test-pass-123")
        invite=self.signup(json=user).json()["invite"]
        company=dict(user,name="team1",invite=invite,kind="company",company="示范企业",
                     industry="零售",size="11–50人",person="测试",role="负责人",contact="13800138000",
                     need="优化库存管理",intent="仅体验工具",consent=True)
        self.assertEqual(self.signup(json=dict(company,contact="x@example.com")).status_code,400)
        self.assertEqual(self.signup(json=company).json()["remaining"],10)
        self.assertEqual(self.client.post("/trial/login",json=user).json()["remaining"],11)
        data=dict(recipient="team1",amount=4,ticket="a"*32,password=user["password"])
        def transfer(**kw):
            return self.client.post("/account/transfer",json=data|kw).status_code
        self.assertEqual(transfer(amount=12),409)
        self.assertEqual(transfer(password="bad-password"),403)
        self.assertEqual(transfer(recipient="user1"),400)
        self.assertEqual(transfer(),200)
        self.assertEqual(transfer(),409)
        self.assertEqual(self.client.post("/account/me",json={}).json()["remaining"],7)
        self.assertEqual(self.client.post("/trial/login",json=company).json()["remaining"],14)
        self.assertEqual(self.client.post("/account/me",json={}).json()["history"][0]["delta"],4)
        self.client.post("/account/logout",json={})
        self.assertEqual(self.client.post("/account/me",json={}).status_code,401)

    def test_trial_registration(self):
        user = dict(name="Example_1", password="local-test-password")
        r = self.signup( json=user)
        self.assertEqual(r.status_code, 200, r.text)
        issued = r.json()
        self.assertEqual(issued["remaining"], 1)
        user["name"] = "example_1"
        self.assertEqual(
            self.signup( json=user).status_code, 409
        )
        self.assertEqual(
            self.client.post(
                "/trial/login", json={**user, "password": "wrong-password"}
            ).status_code,
            403,
        )
        info = self.client.post("/trial/login", json=user).json()
        self.assertNotIn("code", info)
        self.assertEqual(info["expiry"], issued["expiry"])
        cards = self.manage("list")["cards"]
        self.assertEqual(len(cards), 1)
        self.assertNotIn(user["password"], str(cards))
        self.assertEqual(self.verify(**user)["expiry"], info["expiry"])
        self.verify(403, **user, device="d" * 64)
        other = self.signup( json={**user, "name": "second", "invite": issued["invite"]}
        ).json()
        self.assertEqual(other["remaining"], 1)
        self.assertEqual(self.client.post("/trial/login", json=user).json()["remaining"], 2)
        self.verify(403, name="second",password=user["password"])
        self.manage("expiry", id=cards[0]["id"], expiry=1)
        self.verify(403, **user)
        self.assertEqual(
            self.client.post("/trial/login", json=user).json()["expiry"], 1
        )

    def activate(self, account):
        info = self.verify(**account)
        return {"x-device": "a" * 64, "Authorization": "Bearer " + info["token"]}

    def test_migration_plan_and_submit(self):
        account = dict(name="migration",password="local-test-secret")
        self.signup( json=account)
        cid = self.manage("list")["cards"][0]["id"]
        self.manage("recipients", id=cid, accounts=["alice"])
        self.provider.ready = {"alice"}
        headers = self.activate(account)
        options = self.client.post("/migration/options", json={}, headers=headers)
        self.assertEqual(options.status_code, 200, options.text)
        self.assertEqual(options.json()["accounts"], {"alice": ""})
        self.assertTrue(options.json()["ready"]["alice"]["ready"])
        data, source, name = make_upload_archive()
        digest = hashlib.sha256(data).hexdigest()
        plan = self.client.post("/migration/plan", json={
            "users": ["alice"], "name": name, "source": source,
            "sha256": digest, "signed": False,
        }, headers=headers)
        self.assertEqual(plan.status_code, 200, plan.text)
        planned = plan.json()
        self.assertEqual(planned["targets"][0]["user"], "alice")
        self.assertEqual(planned["targets"][0]["sourceId"], source)
        upload_headers = dict(headers)
        upload_headers.update({"Content-Type": "application/zip", "x-plan": planned["plan"]})
        with patch("license_server.migration.cloud.deliver",
                   return_value={"ok": True, "message": "done"}) as deliver:
            result = self.client.post("/migration/submit", content=data,
                                      headers=upload_headers)
        self.assertEqual(result.status_code, 200, result.text)
        rows = result.json()
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["ok"])
        self.assertEqual(rows[0]["user"], "alice")
        self.assertEqual(rows[0]["name"], planned["targets"][0]["name"])
        deliver.assert_called_once()
        self.assertEqual(self.client.post("/trial/login", json=account).json()["remaining"], 0)
        self.assertEqual(self.client.post("/migration/plan", json=dict(users=["alice"],
            name=name, source=source, sha256=digest), headers=headers).status_code, 409)

    def test_migration_requires_server_credentials(self):
        account, cid = self.register_account(30)
        self.manage("recipients", id=cid, accounts=["alice"])
        self.provider.ready = set()
        headers = self.activate(account)
        options = self.client.post("/migration/options", json={}, headers=headers)
        self.assertEqual(options.status_code, 200, options.text)
        self.assertFalse(options.json()["ready"]["alice"]["ready"])
        data, source, name = make_upload_archive()
        plan = self.client.post("/migration/plan", json={
            "users": ["alice"], "name": name, "source": source,
            "sha256": hashlib.sha256(data).hexdigest(), "signed": False,
        }, headers=headers)
        self.assertEqual(plan.status_code, 409, plan.text)
        self.assertIn("接收人授权尚未配置", plan.json()["detail"])

    def test_device_manages_recipients_on_server(self):
        account, cid = self.register_account(30)
        self.provider.ready = set()
        headers = self.activate(account)
        with patch.object(server.credentials, "save") as save, \
                patch.object(server.credentials, "remove") as remove:
            result = self.client.post("/migration/recipients", headers=headers, json={
                "op": "add", "user": "alice", "password": "secret-password", "note": "测试组",
            })
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json(), {"alice": "测试组"})
            save.assert_called_once_with("alice", "secret-password")
            options = self.client.post("/migration/options", json={}, headers=headers)
            self.assertEqual(options.status_code, 200, options.text)
            self.assertEqual(options.json()["accounts"], {"alice": "测试组"})
            self.assertFalse(options.json()["ready"]["alice"]["ready"])
            self.provider.ready = {"alice"}
            options = self.client.post("/migration/options", json={}, headers=headers)
            self.assertTrue(options.json()["ready"]["alice"]["ready"])
            save.reset_mock()
            result = self.client.post("/migration/recipients", headers=headers, json={
                "op": "edit", "user": "alice", "password": "new-password", "note": "新备注",
            })
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json(), {"alice": "新备注"})
            save.assert_called_once_with("alice", "new-password")
            data, source, name = make_upload_archive()
            plan = self.client.post("/migration/plan", json={
                "users": ["alice"], "name": name, "source": source,
                "sha256": hashlib.sha256(data).hexdigest(), "signed": False,
            }, headers=headers)
            self.assertEqual(plan.status_code, 200, plan.text)
            result = self.client.post("/migration/recipients", headers=headers, json={
                "op": "delete", "user": "alice",
            })
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json(), {})
            remove.assert_called_once_with("alice")

    def test_admin_recipient_credentials_use_server_credential_store(self):
        account, cid = self.register_account(30)
        self.provider.ready = {"alice"}
        with patch.object(server.credentials, "save") as save, \
                patch.object(server.credentials, "remove") as remove:
            added = self.manage("recipient_add", id=cid, account="alice",
                                password="secret-password")
            self.assertIn("alice", added["accounts"])
            save.assert_called_once_with("alice", "secret-password")
            save.reset_mock()
            self.manage("recipient_password", id=cid, account="alice",
                        password="new-secret-password")
            save.assert_called_once_with("alice", "new-secret-password")
            removed = self.manage("recipient_remove", id=cid, account="alice")
            self.assertNotIn("alice", removed["accounts"])
            remove.assert_called_once_with("alice")

    def test_skill_download_stays_on_server(self):
        import os
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "yingdao-to-python.zip"
            path.write_bytes(b"skill-zip")
            with patch.dict(os.environ, YD_SKILL=str(path)):
                result = self.client.get("/yingdao-to-python.zip")
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.content, b"skill-zip")

    def test_inquiry(self):
        data = dict(kind="预约演示", need="核对每月报表", contact="demo@example.org", consent=True)
        for invalid in (dict(consent=False), dict(contact="wrong"), dict(need=" ")):
            self.assertEqual(self.client.post("/inquiry", json=data | invalid).status_code, 400)
        self.assertTrue(self.client.post("/inquiry", json=data).json()["ok"])
        self.assertEqual(self.client.post("/manage", json={"op": "inquiries"},
                                         headers={"X-Admin": ""}).status_code, 401)
        item, = self.manage("inquiries")["items"]
        self.assertEqual(item["need"], data["need"])
        self.manage("delete_inquiry", id=item["id"])
        self.assertFalse(self.manage("inquiries")["items"])

    def test_marketing_pages(self):
        for path in ("/", "/product", "/solutions", "/service", "/about", "/privacy"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.text.count("<h1>"), 1)
                self.assertIn('href="/brand.css"', response.text)
                self.assertIn('href="/signin"', response.text)
                self.assertNotIn("{{content}}", response.text)
        self.assertIn("text/css", self.client.get("/brand.css").headers["content-type"])

    def test_homepage(self):
        import os

        page = self.client.get("/")
        for term in ("企业级智能自动化与任务调度平台", "本地化部署", "AI 辅助开发", "优先调用接口"):
            self.assertIn(term, page.text)
        self.assertIn("恩零 N⁰", page.text)
        self.assertIn("把时间留给创造", page.text)
        overview = page.text.split("const cases=")[0]
        for example in ("飞书", "上架"):
            self.assertNotIn(example, overview)
        self.assertNotIn("taskhub", page.text.lower())
        self.assertIn("应用迁移助手", page.text)
        self.assertNotIn("影刀", page.text)
        self.assertNotIn("skill", page.text.lower())
        self.assertNotIn("yingdao-to-python", page.text.lower())
        self.assertIn("style-src 'self'", page.headers["content-security-policy"])
        self.assertIn("text/css", self.client.get("/site.css").headers["content-type"])
        self.assertIn("/inquiry", page.text)
        self.assertIn("/tools", page.text)
        self.assertIn("/download", self.client.get("/tools").text)
        self.assertNotIn("__TOKEN__", page.text)
        self.assertIn("管理员登录", self.client.get("/admin").text)
        for route in ["/scan", "/preflight", "/submit", "/recipient"]:
            self.assertEqual(self.client.post(route, json={}).status_code, 404)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "test.exe"
            with patch.dict(os.environ, YD_DOWNLOAD=str(path)):
                self.assertEqual(self.client.get("/download").status_code, 503)
                path.write_bytes(b"test")
                self.assertEqual(self.client.get("/download").content, b"test")
