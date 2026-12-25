"""Client integration tests. No live accounts or external network required."""
import json
from http.client import HTTPSConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import ssl
import subprocess
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

from sb_migrate import cloud, shadowbot_cli as cli, transfer, web


class LoginTest(unittest.TestCase):
    @patch.object(cli, '_run')
    def test_client_session(self, run):
        run.side_effect = [
            {'items': [{'name': 'demo', 'hasSavedPassword': True}]},
            {}, {'username': 'demo'}]
        self.assertTrue(cli.login_remembered('demo')['verified'])
        self.assertEqual(run.call_args_list[1].args, (
            'auth', 'login', '--username', 'demo', '--login-timeout', '60s'))

    @patch.object(cli, '_run')
    def test_login_requires_saved_identity(self, run):
        run.return_value = {'items': [{'name': 'demo', 'hasSavedPassword': False}]}
        with self.assertRaises(ValueError):
            cli.login_remembered('demo')
        run.assert_called_once_with('auth', 'account', 'list')

    @patch.object(cli, '_run')
    def test_mismatch(self, run):
        for data in ({'username': 'other'}, {'nickname': 'demo'}, {}):
            run.return_value = data
            with self.assertRaises(ValueError):
                cli.current_matches('demo')

    @patch.object(web, 'account_book', return_value={'demo': ''})
    @patch.object(cli, 'login_remembered')
    def test_require_confirmation(self, login, book):
        for data in ({'user': 'demo'}, {'user': 'other', 'confirmed': True}):
            with self.assertRaises(ValueError):
                web.dispatch('/login-remembered', data)
        login.assert_not_called()


class UploadTest(unittest.TestCase):
    def test_invalid_destination(self):
        for url in ('http://localhost/a', 'https://other/a', 'https://a@localhost/a',
                    'https://localhost:9443/a', 'https://localhost/a#fragment'):
            with self.assertRaises(ValueError):
                transfer.put_file(transfer.UploadTicket(url), None, {'localhost'})

    def test_dynamic_upload_destination(self):
        for url in ('http://example.com/a', 'https://localhost/a',
                    'https://127.0.0.1/a', 'https://[::1]/a',
                    'https://a@example.com/a', 'https://example.com:8443/a',
                    'https://example.com/a#fragment'):
            with self.assertRaises(ValueError):
                transfer.put_url(url, None)

    def test_https(self):
        openssl = Path(r'C:\Program Files\Git\usr\bin\openssl.exe')
        if not openssl.exists():
            self.skipTest('Git for Windows OpenSSL unavailable')
        received = []
        statuses = iter([200, 200, 307, 500])

        class Sink(BaseHTTPRequestHandler):
            def do_PUT(self):
                received.append((self.path, self.rfile.read(int(self.headers['Content-Length']))))
                self.send_response(next(statuses))
                self.send_header('Location', '/should-not-follow')
                self.end_headers()

            def log_message(self, *args):
                pass

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            key, cert = root / 'key.pem', root / 'cert.pem'
            subprocess.run([str(openssl), 'req', '-x509', '-newkey', 'rsa:2048',
                            '-nodes', '-days', '1', '-subj', '/CN=localhost',
                            '-addext', 'subjectAltName=DNS:localhost',
                            '-keyout', str(key), '-out', str(cert)],
                           check=True, capture_output=True)
            server_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            server_tls.load_cert_chain(cert, key)
            client_tls = ssl.create_default_context(cafile=str(cert))
            server = HTTPServer(('127.0.0.1', 0), Sink)
            server.socket = server_tls.wrap_socket(server.socket, server_side=True)
            Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)

            def connect(host, timeout):
                return HTTPSConnection(host, server.server_port, timeout=timeout, context=client_tls)

            robot = root / 'xbot_robot'
            robot.mkdir()
            (robot / 'main.py').write_text('pass')
            (robot / 'package.json').write_text(json.dumps({'name': 'sample'}))
            with patch.object(transfer, 'HTTPSConnection', connect), cloud.prepare(root) as files:
                for file, expected in ((files.robot, True), (files.package, True),
                                       (files.robot, False), (files.package, False)):
                    path = '/' + file.name + '?test=local'
                    ticket = transfer.UploadTicket('https://localhost' + path)
                    self.assertEqual(transfer.put_file(ticket, file, {'localhost'}), expected)
                    self.assertEqual(received[-1], (path, file.read_bytes()))
                self.assertEqual(len(received), 4)
