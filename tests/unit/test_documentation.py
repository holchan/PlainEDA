"""Exercise live HTTP serving and occupied-port behavior."""

import errno
import functools
import http.server
import os
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from plaineda.documentation import LocalServer, _create_server, serve_manual
from tests.support import temporary_directory


@contextmanager
def running(server):
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        if thread.is_alive():
            raise RuntimeError("The owned documentation server did not stop")


class DocumentationTests(unittest.TestCase):
    """Keep the manual reachable when another local server already exists."""

    def setUp(self):
        self.client = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def read(self, url):
        with self.client.open(url, timeout=5) as response:
            self.assertEqual(response.status, 200)
            return response.read()

    def test_occupied_port_preserves_first_server_and_serves_second_site(self):
        with temporary_directory() as root:
            first = root / "old"
            site = root / "manual"
            page = site / "plaineda/index.html"
            page.parent.mkdir(parents=True)
            (site / "index.html").write_text("plaineda/index.html", encoding="utf-8")
            page.write_text("PlainEDA manual", encoding="utf-8")
            (site / "site.css").write_text("body {}", encoding="utf-8")
            # HTTPServer uses SO_REUSEADDR, reproducing the old Windows listener.
            old = http.server.HTTPServer(
                ("127.0.0.1", 0),
                functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(first)),
            )
            with running(old) as old_url:
                with self.assertRaises(urllib.error.HTTPError) as missing:
                    self.client.open(old_url, timeout=5)
                self.assertEqual(missing.exception.code, 404)
                missing.exception.close()
                first.mkdir()
                (first / "existing.txt").write_text("old server", encoding="utf-8")
                replacement = _create_server(site, old.server_address[1])
                self.assertNotEqual(replacement.server_address[1], old.server_address[1])
                self.assertEqual(replacement.server_address[0], "127.0.0.1")
                with running(replacement) as url:
                    self.assertEqual(self.read(url), b"plaineda/index.html")
                    self.assertEqual(self.read(url + "plaineda/index.html"), b"PlainEDA manual")
                    self.assertEqual(self.read(url + "site.css"), b"body {}")
                    self.assertEqual(self.read(old_url + "existing.txt"), b"old server")

    def test_invalid_port_is_rejected_before_binding(self):
        for port in (-1, 65536):
            with self.subTest(port=port), patch("plaineda.documentation.LocalServer") as server:
                with self.assertRaisesRegex(ValueError, "Port"):
                    _create_server(Path("manual"), port)
                server.assert_not_called()

    def test_unrelated_bind_errors_are_not_hidden(self):
        failure = OSError(errno.EIO, "unrelated failure")
        with patch("plaineda.documentation.LocalServer", side_effect=failure) as server:
            with self.assertRaises(OSError) as caught:
                _create_server(Path("manual"), 8765)
            self.assertIs(caught.exception, failure)
            self.assertEqual(server.call_count, 1)

    @unittest.skipUnless(os.name == "nt", "Windows socket reservation")
    def test_windows_reserved_port_chooses_another_port(self):
        failure = OSError(0, "reserved", None, 10013)
        with patch("plaineda.documentation.LocalServer", side_effect=[failure, "server"]) as make:
            self.assertEqual(_create_server(Path("manual"), 8765), "server")
            self.assertEqual(make.call_args.args[0], ("127.0.0.1", 0))

    def test_browser_uses_the_bound_port(self):
        with temporary_directory() as site:
            server = _create_server(site, 0)
            port = server.server_address[1]
            with (
                patch("plaineda.documentation._create_server", return_value=server),
                patch.object(LocalServer, "serve_forever"),
                patch("plaineda.documentation.webbrowser.open") as browser,
            ):
                serve_manual(site, 8765)
            browser.assert_called_once_with(f"http://127.0.0.1:{port}/")
