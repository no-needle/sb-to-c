"""Run with python -m unittest test_web on Windows."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from sb_migrate import web


class WebTest(unittest.TestCase):
    def test_copy_and_backup(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(web.apps, clear=True):
            paths = {}
            for name, content in [('src', 'A'), ('dst', 'B')]:
                path = Path(temp) / name
                robot = path / 'xbot_robot'
                robot.mkdir(parents=True)
                web.core.write_package(robot / 'package.json',
                                       dict(uuid=name, name=name, flows=[dict(name='main')]))
                main = robot / 'main.py'
                main.write_text(content)
                os.utime(main, (1700000000, 1700000000))
                paths[name] = web.register(web.core.load_app_info('', path))['key']
            data = dict(**paths, keep=True, venv=False)
            with patch.object(web.core, 'find_running_shadowbot', return_value=[]):
                result = web.core.migrate_app(Path(paths['src']), Path(paths['dst']),
                                              keep_source_name=True, copy_venv=False)
            self.assertTrue(result.ok, result.message)
            robot = Path(paths['dst']) / 'xbot_robot'
            self.assertEqual((robot / 'main.py').read_text(), 'A')
            self.assertEqual((result.backup_path / 'xbot_robot/main.py').read_text(), 'B')
            pkg = web.core.read_package(robot / 'package.json')
            self.assertEqual((pkg['uuid'], pkg['name']), ('dst', 'src'))

    @patch.object(web.credentials, 'save')
    @patch.object(web.credentials, 'remove')
    def test_account_book(self, remove, save):
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            web, 'ACCOUNT_FILE', Path(tmp) / 'accounts.json'
        ):
            data = dict(op='add', user='alice', note='A')
            with self.assertRaises(ValueError):
                web.dispatch('/recipient', data)
            web.dispatch('/recipient', dict(data, password='dummy-test'))
            with self.assertRaises(ValueError):
                web.dispatch('/recipient', data)
            web.dispatch('/recipient', dict(data, op='edit', note='B'))
            self.assertEqual(web.account_book(), {'alice': 'B'})
            web.dispatch('/recipient', dict(data, op='delete'))
            self.assertEqual(web.account_book(), {})
            save.assert_called_once_with('alice', 'dummy-test')
            remove.assert_called_once_with('alice')

    def test_cloud_only(self):
        from unittest.mock import MagicMock
        with tempfile.TemporaryDirectory() as tmp, patch.dict(web.apps, clear=True), \
                patch.object(web, 'history', []), patch.object(web, 'account_book',
                return_value={'first': '', 'second': ''}):
            path = Path(tmp) / 'demo'
            robot = path / 'xbot_robot'
            robot.mkdir(parents=True)
            web.core.write_package(robot / 'package.json',
                                   dict(uuid='demo', name='demo', flows=[dict(name='main')]))
            (robot / 'main.py').write_text('pass')
            key = web.register(web.core.load_app_info('', path))['key']
            data = dict(src=key, users=['first', 'second'], confirmed=True)
            for route in ('/migrate', '/deployer-open', '/deployer-check', '/submit'):
                with self.assertRaises(ValueError):
                    web.dispatch(route, data)
            self.assertFalse(web.history)
            with patch.object(web, 'cloud_provider', None):
                self.assertFalse(web.dispatch('/preflight', data)['available'])
            provider = MagicMock()
            session = provider.authorize.return_value.__enter__.return_value
            session.upload.side_effect = [TimeoutError(), True, True]
            session.verify.return_value = True
            session.account_matches.return_value = True
            session.is_personal_account.return_value = True
            session.prepare_import.return_value = True
            with patch.object(web, 'cloud_provider', provider):
                check = web.preflight(data)
                remote_id = check['targets'][1]['appId']
                session.create.return_value = remote_id
                data['plan'] = check['plan']
                rows = web.dispatch('/submit', data)
                with self.assertRaises(ValueError):
                    web.submit(data)
                self.assertNotEqual(rows[0]['requestId'], rows[1]['requestId'])
                self.assertEqual([r['ok'] for r in rows], [False, True])
                session.create.assert_called_once()
                session.verify.assert_called_once_with('second', remote_id, check['destination'])
                self.assertEqual([c.args[0].name for c in session.upload.call_args_list],
                                 ['xbot_robot.zip', 'xbot_robot.zip', 'package.json'])
                self.assertFalse(session.upload.call_args.args[0].exists())
                data['plan'] = web.preflight(data)['plan']
                with self.assertRaises(ValueError):
                    web.submit(dict(data, users=['second']))
                data['plan'] = web.preflight(data)['plan']
                (robot / 'main.py').write_text('changed')
                with self.assertRaises(ValueError):
                    web.submit(data)
                self.assertEqual(provider.authorize.call_count, 2)

    def test_recipient_identity_and_failed_verification(self):
        from unittest.mock import MagicMock
        provider, payload = MagicMock(), MagicMock()
        session = provider.authorize.return_value.__enter__.return_value
        target = web.cloud.targets(['test'], 'demo')[0]
        session.account_matches.return_value = False
        self.assertFalse(web.cloud.deliver(provider, payload, target, {})['ok'])
        session.upload.assert_not_called()
        session.account_matches.return_value = True
        session.is_personal_account.return_value = False
        self.assertFalse(web.cloud.deliver(provider, payload, target, {})['ok'])
        session.upload.assert_not_called()
        session.is_personal_account.return_value = True
        session.prepare_import.return_value = True
        session.upload.return_value = True
        session.create.return_value = 'remote'
        import contextlib
        stage = patch.object(web.cloud, 'personal_copy',
                             side_effect=lambda *args: contextlib.nullcontext(payload))
        stage.start()
        self.addCleanup(stage.stop)
        target['sourceId'] = 'remote'
        session.verify.return_value = True
        self.assertFalse(web.cloud.deliver(provider, payload, target, {})['ok'])
        session.verify.assert_not_called()
        target['sourceId'] = 'source'
        session.create.return_value = target['appId']
        session.verify.return_value = False
        self.assertFalse(web.cloud.deliver(provider, payload, target, {})['ok'])
        session.verify.assert_called_once()

    def test_destination_name_and_signed_source(self):
        from datetime import datetime
        from zipfile import ZipFile
        stamp = datetime(2026, 12, 24, 11, 30, 40)
        dest = web.cloud.destination_name('测试_云迁_接收于2026年01月01日 00时00分00秒', stamp)
        self.assertEqual(dest, '测试_云迁_接收于2026年12月24日 11时30分40秒')
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            robot = path / 'xbot_robot'
            robot.mkdir()
            (robot / 'package.json').write_bytes(b'{"name":"demo"}')
            (robot / 'package.sigstore').write_bytes(b'test-signature')
            (robot / 'main.py').write_text('pass')
            with web.cloud.prepare(path) as payload:
                with ZipFile(payload.robot) as files:
                    self.assertEqual(files.read('package.sigstore'), b'test-signature')
                self.assertEqual(payload.package.read_bytes(), b'{"name":"demo"}')
            self.assertFalse(payload.robot.exists())
            self.assertEqual((robot / 'package.json').read_bytes(), b'{"name":"demo"}')

    def test_enterprise_selector_is_not_an_extension(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'demo'
            robot = path / 'xbot_robot'
            ext = path / 'xbot_extensions' / 'ext'
            selector = path / 'xbot_selectors' / 'library'
            for folder in (robot, ext, selector):
                folder.mkdir(parents=True)
            (robot / 'main.py').write_text('pass')
            web.core.write_package(robot / 'package.json', dict(
                name='Demo', uuid='demo', flows=[{'name': 'main'}],
                internaldependencies=['ext==1']))
            web.core.write_package(ext / 'package.json', dict(
                selectordependencies=['library==2'], ipaasDependencies=['connector']))
            report = web.core.analyze_extensions(path)
            self.assertEqual(report.declared_all, ['ext'])
            self.assertEqual(report.missing_folders, [])
            self.assertEqual(report.missing_selectors, ['library'])
            self.assertFalse(report.ok)
            (selector / 'items.xml').write_text('<items/>')
            self.assertEqual(web.core.validate_app(path, 'demo'), [])
            with patch.dict(web.apps, {'demo': path}), patch.object(web, 'account_book', return_value={}):
                check = web.preflight({'src': 'demo', 'users': []})
            self.assertEqual(check['dependencies']['selectors'], ['library==2'])
            self.assertEqual(check['dependencies']['ipaas'], ['connector'])
            self.assertEqual(len(check['warnings']), 3)

    def test_isolated_personal_manifests(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / 'enterprise'
            root = source / 'xbot_robot'
            root.mkdir(parents=True)
            original = dict(uuid=source.name, name='企业原件', flows=[{'name': 'main'}],
                            internaldependencies=['one==1'], description='说明')
            web.core.write_package(root / 'package.json', original)
            (root / 'main.py').write_text('pass')
            targets = web.cloud.targets(['a', 'b'], '个人副本')
            with web.cloud.prepare(source) as payload:
                summary = payload.summary()
                for target in targets:
                    target['sourceId'] = source.name
                    with web.cloud.personal_copy(payload, target) as copy:
                        self.assertEqual(web.core.read_package(copy.package),
                                         dict(original, name='个人副本', uuid=target['appId']))
                        self.assertNotEqual(copy.robot, payload.robot)
                        self.assertNotEqual(target['appId'], target['requestId'])
                    self.assertFalse(copy.package.exists())
                    self.assertEqual(payload.summary(), summary)
                self.assertNotEqual(targets[0]['appId'], targets[1]['appId'])
            self.assertEqual(web.core.read_package(root / 'package.json'), original)

    def test_cloud_package_includes_manifest_selectors_and_flow_params(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "enterprise"
            root = source / "xbot_robot"
            root.mkdir(parents=True)
            web.core.write_package(root / "package.json", dict(
                uuid=source.name, name="企业原件", startup="main",
                flows=[{"name": "main", "filename": "main"}],
                internaldependencies=["activity_demo==1"],
                external_dependencies=["requests==2"]))
            (root / "main.py").write_text("pass")
            dev = root / ".dev"
            dev.mkdir()
            (dev / "main.flow.json").write_text(json.dumps({
                "name": "main",
                "parameters": [{"name": "p", "direction": "in", "type": "str",
                                "value": "v"}],
            }))
            selector = source / "xbot_selectors" / "element_aaa"
            selector.mkdir(parents=True)
            (selector / "items.xml").write_text("<items/>")
            with web.cloud.prepare(source) as payload:
                with ZipFile(payload.robot) as archive:
                    names = set(archive.namelist())
                    self.assertIn("package.json", names)
                    self.assertIn("xbot_selectors/element_aaa/items.xml", names)
                    self.assertIn(".dev/main.flow.json", names)
                    inside = json.loads(archive.read("package.json"))
                    self.assertEqual(inside["selectordependencies"], ["element_aaa"])
                manifest, signed = web.cloud.inspect_payload(payload)
                self.assertFalse(signed)
                self.assertEqual(manifest["selectordependencies"], ["element_aaa"])
                self.assertEqual(web.cloud.startup_flow_parameters(source)[0]["name"], "p")
                target = web.cloud.targets(["alice"], "个人副本")[0]
                target["sourceId"] = source.name
                with web.cloud.personal_copy(payload, target) as copy:
                    with ZipFile(copy.robot) as archive:
                        inside = json.loads(archive.read("package.json"))
                        self.assertIn("xbot_selectors/element_aaa/items.xml",
                                      archive.namelist())
                    outside = web.core.read_package(copy.package)
                    self.assertEqual(inside, outside)
                    self.assertEqual(inside["uuid"], target["appId"])
                    self.assertEqual(inside["name"], target["name"])

    def test_content_fingerprint_ignores_mtime_and_detects_content(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "demo"
            root = source / "xbot_robot"
            root.mkdir(parents=True)
            web.core.write_package(root / "package.json", dict(
                uuid=source.name, name="demo", flows=[dict(name="main")]))
            main = root / "main.py"
            main.write_text("pass")
            with web.cloud.prepare(source) as payload:
                first = payload.fingerprint()
            stamp = 1700000000
            os.utime(main, (stamp, stamp))
            with web.cloud.prepare(source) as payload:
                second = payload.fingerprint()
            self.assertEqual(first, second)
            main.write_text("changed")
            with web.cloud.prepare(source) as payload:
                third = payload.fingerprint()
            self.assertNotEqual(first, third)

    def test_preflight_reports_missing_cloud_password(self):
        from sb_migrate.yingdao import YingdaoProvider
        with tempfile.TemporaryDirectory() as temp, patch.dict(web.apps, clear=True), \
                patch.object(web, 'plans', {}), \
                patch.object(web, 'account_book', return_value={'alice': ''}):
            path = Path(temp) / "demo"
            robot = path / "xbot_robot"
            robot.mkdir(parents=True)
            web.core.write_package(robot / "package.json", dict(
                uuid="demo", name="demo", flows=[dict(name="main")]))
            (robot / "main.py").write_text("pass")
            key = web.register(web.core.load_app_info("", path))["key"]
            with patch.object(web, 'cloud_provider', YingdaoProvider()), \
                    patch('sb_migrate.yingdao.credentials.has', return_value=False):
                check = web.preflight({'src': key, 'users': ['alice']})
            self.assertFalse(check["available"])
            self.assertTrue(any("未保存云端授权密码" in warning
                                for warning in check["warnings"]))
            self.assertEqual(check["targets"][0]["status"],
                             "未保存云端授权密码，请在账号管理编辑并填写密码")
            self.assertNotIn("plan", check)

    def test_no_upload_for_unconfirmed_signature(self):
        from unittest.mock import MagicMock
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'xbot_robot'
            root.mkdir()
            web.core.write_package(root / 'package.json',
                                   dict(name='source', uuid='src', flows=[{'name': 'main'}]))
            (root / 'package.sigstore').write_text('test-only')
            (root / 'main.py').write_text('pass')
            target = web.cloud.targets(['alice'], 'copy')[0]
            target['sourceId'] = 'src'
            provider = MagicMock()
            session = provider.authorize.return_value.__enter__.return_value
            session.account_matches.return_value = session.is_personal_account.return_value = True
            session.prepare_signed_copy.return_value = True
            with web.cloud.prepare(Path(temp)) as payload:
                report = web.cloud.deliver(provider, payload, target, {'signed': True})
            self.assertFalse(report['ok'])
            session.upload.assert_not_called()
            session.create.assert_not_called()
            self.assertEqual((root / 'package.sigstore').read_text(), 'test-only')
