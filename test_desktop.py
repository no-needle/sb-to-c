"""Offline tests for the client packaging and upload bridge."""
import io
import json
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZIP_STORED, ZipFile

from desktop import bridge, packaging
from license_server import migration

TEST_UUID = "00000000-0000-4000-8000-000000000077"


def make_app(root):
    root = Path(root)
    robot = root / "xbot_robot"
    (robot / ".dev").mkdir(parents=True)
    manifest = {
        "uuid": TEST_UUID, "name": "测试应用", "startup": "main",
        "robot_type": "app", "encrypt_bot": False,
        "flows": [{"name": "main", "filename": "main"}],
        "internaldependencies": [], "selectordependencies": [],
        "external_dependencies": [], "ipaasDependencies": [],
    }
    (robot / "package.json").write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf8")
    (robot / "main.py").write_text("pass", encoding="utf8")
    (robot / ".dev" / "main.flow.json").write_text("{}", encoding="utf8")
    extra = root / "xbot_extensions" / "extra"
    extra.mkdir(parents=True)
    (extra / "package.json").write_text("{}", encoding="utf8")
    (extra / "code.py").write_text("pass", encoding="utf8")
    return root


class PackagingTests(unittest.TestCase):
    def test_archive_is_uncompressed_deterministic_and_server_readable(self):
        with tempfile.TemporaryDirectory() as temp:
            app = make_app(Path(temp) / "app")
            first, one = packaging.build_archive(app, TEST_UUID)
            second, two = packaging.build_archive(app, TEST_UUID)
            try:
                data = first.read()
                self.assertEqual(data, second.read())
                self.assertEqual(one["sha256"], two["sha256"])
                self.assertEqual(one["files"], 4)
                self.assertEqual(one["files"], two["files"])
                self.assertEqual(len(data), one["archiveBytes"])
            finally:
                first.close()
                second.close()
            with ZipFile(io.BytesIO(data)) as archive:
                names = archive.namelist()
                self.assertNotIn("xbot_extensions/extra/code.py", names)
                self.assertIn("xbot_extensions/extra/package.json", names)
                self.assertIn("xbot_robot/package.json", names)
                for info in archive.infolist():
                    self.assertEqual(info.compress_type, ZIP_STORED)
                    self.assertFalse(info.is_dir())
            server_root = Path(temp) / "server"
            source = migration.unpack(io.BytesIO(data), server_root, TEST_UUID)
            self.assertTrue((source / "xbot_robot" / "package.json").is_file())
            self.assertTrue((source / "xbot_extensions" / "extra" / "package.json").is_file())


class BridgeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = make_app(Path(tmp.name) / "app")
        self.key = str(self.app.resolve())
        self.old_apps = dict(bridge.apps)
        self.old_plans = dict(bridge.plans)
        self.old_history = list(bridge.history)
        bridge.apps.clear()
        bridge.apps[self.key] = self.app
        bridge.plans.clear()
        bridge.history.clear()
        self.addCleanup(self.restore)

    def restore(self):
        bridge.apps.clear()
        bridge.apps.update(self.old_apps)
        bridge.plans.clear()
        bridge.plans.update(self.old_plans)
        bridge.history[:] = self.old_history

    def plan_result(self):
        return {
            "plan": "plan-1",
            "destination": "测试应用_云迁_接收于2026年01月01日 00时00分00秒",
            "targets": [{
                "user": "alice", "name": "测试应用_云迁", "appId": "dest-id",
                "requestId": "request-id", "sourceId": TEST_UUID,
                "destinationType": "personal", "status": "提交时由服务器核对个人账号",
            }],
        }

    def test_desktop_batch_charges_once(self):
        from sb_migrate import web, yingdao
        sources = [f"app{i}" for i in range(45)]
        def preview(data):
            web.plans[data["src"]] = dict(source=data["src"], users=data["users"],
                                           check={"name":data["src"]})
            return {"plan": data["src"]}
        def submit(data):
            web.plans.pop(data["plan"])
            return [dict(name=data["src"],ok=True)]
        with patch.object(web,"preflight",side_effect=preview), patch.object(web,"submit",side_effect=submit), \
                patch.object(bridge,"_server_post") as post, patch.object(yingdao,"CLIENT_AUTHORIZATION","test"):
            batch=bridge.desktop_dispatch("/preflight",dict(sources=sources,users=["alice","bob"]))
            post.assert_not_called()
            payload=dict(plan=batch["plan"],confirmed=True)
            rows=bridge.desktop_dispatch("/submit",payload)
            self.assertEqual([row["name"] for row in rows],sources)
            with self.assertRaises(ValueError):
                bridge.desktop_dispatch("/submit",payload)
            post.assert_called_once()
            self.assertEqual(post.call_args.args[0],"/migration/usage")

    def test_preflight_and_submit_upload_the_same_archive(self):
        stream, summary = packaging.build_archive(self.app, TEST_UUID)
        stream.close()
        with patch.object(bridge, "_server_post", return_value=self.plan_result()) as post, \
                patch.object(bridge, "_server_upload", return_value=[
                    {"user": "alice", "ok": True, "message": "已回查个人应用副本"}]) as upload:
            check = bridge.preflight({"src": self.key, "users": ["alice"]})
            self.assertTrue(check["available"], check["errors"])
            self.assertEqual(check["plan"], "plan-1")
            self.assertEqual(check["destination"], self.plan_result()["destination"])
            self.assertEqual(check["payload"]["files"], 4)
            self.assertEqual(check["targets"][0]["user"], "alice")
            call = post.call_args
            self.assertEqual(call.args[0], "/migration/plan")
            self.assertEqual(call.args[1]["sha256"], summary["sha256"])
            self.assertEqual(call.args[1]["source"], TEST_UUID)
            self.assertFalse(call.args[1]["signed"])
            rows = bridge.submit({"src": self.key, "users": ["alice"],
                                  "plan": "plan-1", "confirmed": True})
            self.assertEqual(rows[0]["user"], "alice")
            self.assertEqual(upload.call_args.args[0], "/migration/submit")
            self.assertEqual(upload.call_args.args[2], "plan-1")
            self.assertEqual(bridge.history[0]["user"], "alice")

    def test_submit_detects_changed_source(self):
        with patch.object(bridge, "_server_post", return_value=self.plan_result()):
            check = bridge.preflight({"src": self.key, "users": ["alice"]})
        self.assertTrue(check["available"], check["errors"])
        (self.app / "xbot_robot" / "main.py").write_text("changed", encoding="utf8")
        with patch.object(bridge, "_server_upload") as upload:
            with self.assertRaisesRegex(ValueError, "源文件在检查后发生变化"):
                bridge.submit({"src": self.key, "users": ["alice"],
                               "plan": "plan-1", "confirmed": True})
            upload.assert_not_called()

    def test_scan_uses_server_accounts_and_marks_missing_server_password(self):
        options = {
            "accounts": {"alice": "", "bob": ""}, "enabled": True,
            "ready": {
                "alice": {"ready": True, "message": ""},
                "bob": {"ready": False, "message": "服务器尚未配置接收人的影刀密码，请在授权中心设置"},
            },
        }
        with patch.object(bridge, "_server_post", return_value=options), \
                patch.object(bridge, "inventory", return_value=[]), \
                patch.object(bridge, "SERVER", "https://central.example"):
            result = bridge.dispatch("/scan", {})
        self.assertEqual(result["mode"], "server")
        self.assertNotIn("skillUrl", result)
        self.assertTrue(result["cloudReady"])
        self.assertTrue(result["credentialStore"])
        self.assertEqual(result["accounts"]["alice"], "")
        self.assertIn("尚未配置", result["accounts"]["bob"])

    def test_recipient_changes_go_to_server_and_clear_plans(self):
        bridge.plans["stale"] = {"expires": time.monotonic() + 600}
        with patch.object(bridge, "_server_post", return_value={"alice": "测试组"}) as post:
            result = bridge.dispatch("/recipient", {
                "op": "add", "user": "alice", "password": "secret",
                "note": "测试组", "remembered": True,
            })
        self.assertEqual(result, {"alice": "测试组"})
        post.assert_called_once_with("/migration/recipients", {
            "op": "add", "user": "alice", "password": "secret", "note": "测试组",
        })
        self.assertEqual(bridge.plans, {})

    def test_transport_headers_and_raw_upload(self):
        records = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                records.append({
                    "path": self.path,
                    "headers": {key.lower(): value for key, value in self.headers.items()},
                    "body": body,
                })
                payload = b'{"ok": true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}"
        lic = SimpleNamespace(device="a" * 64, slot="license:test")
        with patch.object(bridge, "SERVER", url), \
                patch.object(bridge, "LIC", lic), \
                patch.object(bridge.credentials, "load", return_value="device-token"):
            bridge._server_post("/migration/options", {"probe": 1})
            stream = io.BytesIO(b"zip-bytes")
            bridge._server_upload("/migration/submit", stream, "plan-x")
        self.assertEqual(records[0]["path"], "/migration/options")
        self.assertEqual(records[0]["headers"]["x-device"], "a" * 64)
        self.assertEqual(records[0]["headers"]["authorization"], "Bearer device-token")
        self.assertEqual(records[1]["headers"]["content-type"], "application/zip")
        self.assertEqual(records[1]["headers"]["x-plan"], "plan-x")
        self.assertEqual(records[1]["body"], b"zip-bytes")


if __name__ == "__main__":
    unittest.main()
