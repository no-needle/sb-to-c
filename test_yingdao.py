"""Offline tests for the built-in ShadowBot cloud client.

No live account, password, token, upload, or app creation is used here.
"""
import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs
from zipfile import ZipFile

from sb_migrate import cloud, credentials, yingdao
from sb_migrate.errors import PublicError


def make_app(root, with_selectors=True):
    root = Path(root)
    robot = root / "xbot_robot"
    robot.mkdir(parents=True)
    manifest = {
        "uuid": root.name,
        "name": "企业原件",
        "startup": "main",
        "flows": [{"name": "main", "filename": "main"}],
        "internaldependencies": ["activity_demo==1.0.0"],
        "external_dependencies": ["requests==2.31.0"],
        "ipaasDependencies": [],
    }
    (robot / "package.json").write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf8")
    (robot / "main.py").write_text("pass", encoding="utf8")
    dev = robot / ".dev"
    dev.mkdir()
    (dev / "main.flow.json").write_text(json.dumps({
        "name": "main",
        "parameters": [{
            "name": "input", "direction": "in", "type": "str",
            "value": "示例", "description": "输入", "kind": "text",
            "ignored": "not sent",
        }],
    }, ensure_ascii=False), encoding="utf8")
    if with_selectors:
        selector = root / "xbot_selectors" / "element_aaa"
        selector.mkdir(parents=True)
        (selector / "items.xml").write_text("<items/>", encoding="utf8")
        (root / "xbot_selectors" / "requirements.txt").write_text("", encoding="utf8")
    return root


class RsaTest(unittest.TestCase):
    def test_public_key(self):
        modulus, exponent = yingdao.rsa_public_numbers()
        self.assertEqual(modulus.bit_length(), 1024)
        self.assertEqual(exponent, 65537)

    def test_pkcs1_v1_5_block(self):
        modulus, exponent = yingdao.rsa_public_numbers()
        with patch.object(yingdao.os, "urandom", side_effect=lambda n: b"\x01" * n):
            encoded = yingdao.encrypt_password("test")
        size = 128
        expected_plain = b"\x00\x02" + b"\x01" * (size - len(b"test") - 3) + b"\x00test"
        expected_cipher = pow(int.from_bytes(expected_plain, "big"), exponent, modulus)
        self.assertEqual(encoded, base64.b64encode(
            expected_cipher.to_bytes(size, "big")).decode("ascii"))

    def test_password_too_long(self):
        with self.assertRaises(PublicError):
            yingdao.encrypt_password("a" * 118)


@patch.object(yingdao, "CLIENT_AUTHORIZATION", "Basic test-only")
class OAuthTest(unittest.TestCase):
    def test_login_form(self):
        seen = {}

        def fake(method, url, body=None, headers=None, timeout=20):
            seen.update(method=method, url=url, body=body, headers=headers)
            return 200, json.dumps({"access_token": "token-for-test"}).encode()

        with patch.object(yingdao, "encrypt_password", return_value="CIPHER"), \
                patch.object(yingdao, "_https_request", side_effect=fake):
            self.assertEqual(yingdao.oauth_token("alice", "secret"), "token-for-test")
        form = parse_qs(seen["body"].decode())
        self.assertEqual(form["username"], ["alice"])
        self.assertEqual(form["password"], ["CIPHER"])
        self.assertEqual(form["grant_type"], ["password"])
        self.assertNotIn("secret", seen["body"].decode())
        self.assertEqual(seen["url"], "https://api.yingdao.com/oauth/token")
        self.assertEqual(seen["headers"]["Authorization"], yingdao.CLIENT_AUTHORIZATION)
        self.assertEqual(seen["headers"]["Content-Type"], "application/x-www-form-urlencoded")

    def test_login_error_has_no_secret(self):
        with patch.object(yingdao, "encrypt_password", return_value="CIPHER"), \
                patch.object(yingdao, "_https_request",
                             return_value=(400, json.dumps({"msg": "账号或密码错误"}).encode())):
            with self.assertRaises(PublicError) as caught:
                yingdao.oauth_token("alice", "secret")
        self.assertIn("账号或密码错误", str(caught.exception))
        self.assertNotIn("secret", str(caught.exception))
        self.assertNotIn("CIPHER", str(caught.exception))

    def test_login_requires_token(self):
        with patch.object(yingdao, "encrypt_password", return_value="CIPHER"), \
                patch.object(yingdao, "_https_request", return_value=(200, b"{}")):
            with self.assertRaises(PublicError):
                yingdao.oauth_token("alice", "secret")

    def test_advanced_instruction_error_is_actionable(self):
        error = yingdao._failure(200, {"msg": "社区版或基础账号不能使用高级指令集"})
        self.assertIn("创业版", str(error))
        self.assertIn("移除", str(error))


class IdentityTest(unittest.TestCase):
    def test_matches_supported_identifiers(self):
        identity = {"userAccount": "alice", "userPhone": "13800000000",
                    "userEmail": "Alice@Example.com", "userUuid": "123456"}
        for value in ("alice", "ALICE", "13800000000", "alice@example.com", "123456"):
            self.assertTrue(yingdao.identity_matches(identity, value), value)
        self.assertFalse(yingdao.identity_matches(identity, "someone-else"))
        self.assertFalse(yingdao.identity_matches(identity, ""))

    def test_personal_grade_only(self):
        self.assertTrue(yingdao.is_personal_identity({"rpaUserGrade": "free"}))
        self.assertTrue(yingdao.is_personal_identity({"rpaUserGrade": "personal"}))
        self.assertFalse(yingdao.is_personal_identity({"rpaUserGrade": "enterprise"}))
        self.assertFalse(yingdao.is_personal_identity({}))

    def test_readiness(self):
        provider = yingdao.YingdaoProvider()
        with patch.object(credentials, "has", return_value=False):
            ready, note = provider.readiness("alice")
        self.assertFalse(ready)
        self.assertIn("未保存", note)
        with patch.object(credentials, "has", return_value=True):
            ready, note = provider.readiness("alice")
        self.assertTrue(ready)
        self.assertIn("个人版", note)


class ProviderFlowTest(unittest.TestCase):
    def session(self, identity):
        return yingdao.YingdaoSession("test-token", "alice", identity)

    def test_no_upload_for_non_personal_target(self):
        with tempfile.TemporaryDirectory() as temp:
            source = make_app(Path(temp) / "enterprise")
            target = cloud.targets(["alice"], "个人副本")[0]
            target.update(sourceId=source.name, destinationType="personal")
            identity = {"userAccount": "alice", "rpaUserPhone": "13800000000",
                        "rpaUserGrade": "enterprise"}
            with cloud.prepare(source) as payload, \
                    patch.object(credentials, "load", return_value="password"), \
                    patch.object(yingdao, "oauth_token", return_value="test-token"), \
                    patch.object(yingdao, "fetch_identity", return_value=identity), \
                    patch.object(yingdao.YingdaoSession, "upload") as upload:
                result = cloud.deliver(yingdao.YingdaoProvider(), payload, target,
                                       {"signed": False})
            self.assertFalse(result["ok"])
            self.assertIn("未确认目标为个人账号", result["message"])
            upload.assert_not_called()

    def test_identity_mismatch_stops_before_delivery(self):
        with tempfile.TemporaryDirectory() as temp:
            source = make_app(Path(temp) / "enterprise")
            target = cloud.targets(["alice"], "个人副本")[0]
            target.update(sourceId=source.name, destinationType="personal")
            identity = {"userAccount": "bob", "rpaUserGrade": "free"}
            with cloud.prepare(source) as payload, \
                    patch.object(credentials, "load", return_value="password"), \
                    patch.object(yingdao, "oauth_token", return_value="test-token"), \
                    patch.object(yingdao, "fetch_identity", return_value=identity), \
                    patch.object(yingdao.YingdaoSession, "upload") as upload:
                result = cloud.deliver(yingdao.YingdaoProvider(), payload, target,
                                       {"signed": False})
            self.assertFalse(result["ok"])
            self.assertIn("身份核对失败", result["message"])
            upload.assert_not_called()

    def test_missing_password_is_reported(self):
        with patch.object(credentials, "load", return_value=None):
            with self.assertRaises(PublicError) as caught:
                with yingdao.YingdaoProvider().authorize("alice"):
                    pass
        self.assertIn("未保存云端授权密码", str(caught.exception))

    def test_upload_create_and_verify_payload(self):
        calls = []
        create_payloads = []
        uploaded = []

        def fake_api(method, url, token, payload=None, request_id=None, timeout=20):
            self.assertEqual(token, "test-token")
            calls.append(dict(method=method, url=url, payload=payload,
                              request_id=request_id))
            if url == yingdao.ASSIGN_URL:
                if payload["isBot"]:
                    return {"uploadUrl": "https://storage.example/bot", "fileKeyMd5": "bot-key"}
                return {"uploadUrl": "https://storage.example/package", "fileKeyMd5": "package-key"}
            if url == yingdao.CREATE_URL:
                create_payloads.append(payload)
                return {"appId": payload["appId"]}
            if url == yingdao.TIME_URL:
                return {}
            if url.startswith(yingdao.DETAIL_URL):
                return {"appId": create_payloads[0]["appId"],
                        "appName": create_payloads[0]["appPackage"]["name"]}
            if url == yingdao.LIST_URL:
                return []
            raise AssertionError(url)

        def fake_put(url, path):
            uploaded.append((url, path.name, path.read_bytes()))
            return True

        with tempfile.TemporaryDirectory() as temp:
            source = make_app(Path(temp) / "enterprise")
            target = cloud.targets(["alice"], "个人副本")[0]
            target.update(sourceId=source.name, destinationType="personal")
            identity = {"userAccount": "alice", "userUuid": "123",
                        "rpaUserGrade": "free"}
            provider = yingdao.YingdaoProvider()
            with cloud.prepare(source) as payload, \
                    patch.object(credentials, "load", return_value="password"), \
                    patch.object(yingdao, "oauth_token", return_value="test-token"), \
                    patch.object(yingdao, "fetch_identity", return_value=identity), \
                    patch.object(yingdao, "_api_call", side_effect=fake_api), \
                    patch.object(yingdao.transfer, "put_url", side_effect=fake_put), \
                    patch.object(credentials, "has", return_value=True):
                with provider.authorize("alice") as session:
                    self.assertTrue(session.account_matches("alice"))
                    self.assertTrue(session.is_personal_account())
                    manifest, signed = cloud.inspect_payload(payload)
                    self.assertFalse(signed)
                    with cloud.personal_copy(payload, target) as staged:
                        staged_manifest, _ = cloud.inspect_payload(staged)
                        self.assertTrue(session.prepare_import(
                            target,
                            dict(signed=False, manifest=staged_manifest,
                                 flow_params=cloud.startup_flow_parameters(source)),
                            staged.summary()))
                        self.assertTrue(session.upload(staged.robot))
                        self.assertTrue(session.upload(staged.package))
                        self.assertEqual(session.create(), target["appId"])
                        self.assertTrue(session.verify("alice", target["appId"], target["name"]))
        self.assertEqual([item[1] for item in uploaded], ["xbot_robot.zip", "package.json"])
        self.assertEqual([call["payload"]["isBot"] for call in calls
                          if call["url"] == yingdao.ASSIGN_URL], [True, False])
        self.assertEqual(len(create_payloads), 1)
        packet = create_payloads[0]
        package = packet["appPackage"]
        self.assertEqual(packet["appId"], target["appId"])
        self.assertEqual(packet["packageMd5"], "package-key")
        self.assertEqual(packet["elementLibraryStatus"], 1)
        self.assertEqual(packet["groupId"], "")
        self.assertEqual(package["name"], target["name"])
        self.assertEqual(package["appType"], "app")
        self.assertEqual(package["elementLibraryCodes"], ["element_aaa"])
        self.assertEqual(package["internalDependencies"], ["activity_demo==1.0.0"])
        self.assertEqual(package["externalDependencies"], ["requests==2.31.0"])
        self.assertEqual([item["name"] for item in package["appFlowParamList"]], ["input"])
        self.assertNotIn("ignored", package["appFlowParamList"][0])
        self.assertNotIn("flows", package)
        self.assertNotIn("flow_groups", package)
        self.assertEqual(package["statistics"]["flowCount"], 1)
        create_call = next(call for call in calls if call["url"] == yingdao.CREATE_URL)
        self.assertEqual(create_call["request_id"], target["requestId"])
        self.assertTrue(all(call["request_id"] for call in calls
                            if call["url"] in (yingdao.ASSIGN_URL, yingdao.CREATE_URL)))

    def test_signed_copy_is_re_signed_before_upload(self):
        with tempfile.TemporaryDirectory() as temp:
            source = make_app(Path(temp) / "enterprise")
            (source / "xbot_robot" / "package.sigstore").write_text(
                "source-signature", encoding="utf8")
            target = cloud.targets(["alice"], "个人副本")[0]
            target.update(sourceId=source.name, destinationType="personal")
            identity = {"userAccount": "alice", "rpaUserGrade": "free"}
            signed_roots = []

            def fake_sign(app_root):
                root = Path(app_root)
                self.assertTrue((root / "xbot_robot" / "package.sigstore").is_file())
                self.assertTrue((root / "xbot_selectors" / "element_aaa" / "items.xml").is_file())
                signed_roots.append(root)
                (root / "xbot_robot" / "package.sigstore").write_text(
                    "regenerated-signature", encoding="utf8")
                return True

            with cloud.prepare(source) as payload, \
                    patch.object(credentials, "load", return_value="password"), \
                    patch.object(yingdao, "oauth_token", return_value="test-token"), \
                    patch.object(yingdao, "fetch_identity", return_value=identity), \
                    patch.object(yingdao.signing, "regenerate_sigstore",
                                 side_effect=fake_sign):
                self.assertTrue(cloud.inspect_payload(payload)[1])
                with yingdao.YingdaoProvider().authorize("alice") as session:
                    with cloud.personal_copy(payload, target, session) as staged:
                        actual, still_signed = cloud.inspect_payload(staged)
                        self.assertTrue(still_signed)
                        self.assertEqual(actual["uuid"], target["appId"])
                        self.assertEqual(actual["name"], target["name"])
                        with ZipFile(staged.robot) as archive:
                            self.assertEqual(
                                json.loads(archive.read("package.json")),
                                json.loads(staged.package.read_text(encoding="utf8")))
                            self.assertEqual(archive.read("package.sigstore"),
                                             b"regenerated-signature")
                            self.assertIn("xbot_selectors/element_aaa/items.xml",
                                          archive.namelist())
                        self.assertTrue(session.prepare_import(
                            target,
                            {"signed": True, "manifest": actual,
                             "flow_params": cloud.startup_flow_parameters(source)},
                            staged.summary()))
            self.assertEqual(len(signed_roots), 1)
            self.assertEqual(
                (source / "xbot_robot" / "package.sigstore").read_text(encoding="utf8"),
                "source-signature")


if __name__ == "__main__":
    unittest.main()
