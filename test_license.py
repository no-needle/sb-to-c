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

    def manage(self, op, **kw):
        r = self.client.post("/manage", json=dict(op=op, **kw))
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def issue(self, days):
        key = self.manage("issue", count=1, seats=1, days=days)["keys"][0]
        c = self.manage("list")["cards"][0]
        self.assertNotIn(key, str(c))
        return key, c["id"]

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
        key, cid = self.issue(30)
        info = self.verify(key=key)
        token = info["token"]
        self.assertEqual(info["expiry"], info["now"] + 30 * DAY)
        self.verify(403, device="b" * 64, key=key)
        self.verify(403, device="b" * 64, token=token)
        self.manage("extend", id=cid, days=3)
        self.assertEqual(self.verify(token=token)["expiry"], info["expiry"] + 3 * DAY)
        self.manage("toggle", id=cid)
        self.verify(403, token=token)
        self.manage("toggle", id=cid)
        self.manage("unbind", id=cid, device="a" * 64)
        self.verify(403, token=token)
        self.verify(key=key, device="b" * 64)

    def test_forever(self):
        key, cid = self.issue(0)
        self.assertEqual(self.verify(key=key)["expiry"], 0)
        self.manage("expiry", id=cid, expiry=10)
        self.verify(403, key=key)
        self.manage("expiry", id=cid, expiry=0)
        self.verify(key=key)

    def test_access(self):
        self.manage("logout")
        self.assertEqual(
            self.client.post("/manage", json={"op": "list"}).status_code, 401
        )
        self.verify(403, key="invalid")

    def test_trial_registration(self):
        user = dict(name="Example_1", password="local-test-password")
        r = self.client.post("/trial/register", json=user)
        self.assertEqual(r.status_code, 200, r.text)
        issued = r.json()
        self.assertEqual(issued["expiry"] - issued["now"], 7 * DAY)
        user["name"] = "example_1"
        self.assertEqual(
            self.client.post("/trial/register", json=user).status_code, 409
        )
        self.assertEqual(
            self.client.post(
                "/trial/login", json={**user, "password": "wrong-password"}
            ).status_code,
            403,
        )
        info = self.client.post("/trial/login", json=user).json()
        self.assertEqual(info["code"], issued["code"])
        self.assertEqual(info["expiry"], issued["expiry"])
        cards = self.manage("list")["cards"]
        self.assertEqual(len(cards), 1)
        self.assertNotIn(info["code"], str(cards))
        self.assertEqual(self.verify(key=info["code"])["expiry"], info["expiry"])
        self.verify(403, key=info["code"], device="d" * 64)
        other = self.client.post(
            "/trial/register", json={**user, "name": "second"}
        ).json()
        self.verify(403, key=other["code"])
        self.manage("expiry", id=cards[0]["id"], expiry=1)
        self.verify(403, key=info["code"])
        self.assertEqual(
            self.client.post("/trial/login", json=user).json()["expiry"], 1
        )

    def activate(self, key):
        info = self.verify(key=key)
        return {"x-device": "a" * 64, "Authorization": "Bearer " + info["token"]}

    def test_migration_plan_and_submit(self):
        key, cid = self.issue(30)
        self.manage("recipients", id=cid, accounts=["alice"])
        self.provider.ready = {"alice"}
        headers = self.activate(key)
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

    def test_migration_requires_server_credentials(self):
        key, cid = self.issue(30)
        self.manage("recipients", id=cid, accounts=["alice"])
        self.provider.ready = set()
        headers = self.activate(key)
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
        key, cid = self.issue(30)
        self.provider.ready = set()
        headers = self.activate(key)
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
        key, cid = self.issue(30)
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

    def test_homepage(self):
        import os

        page = self.client.get("/")
        self.assertIn("/download", page.text)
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
