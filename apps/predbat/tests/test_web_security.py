"""Regression checks for web listener configuration and file/HTML trust boundaries."""

import asyncio
import html
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from web import WebInterface


class WebSecurityTests(unittest.TestCase):
    """Exercise the actual handlers using local files and a fake listener."""

    def test_file_containment(self):
        """Allow in-root files while rejecting sibling prefixes and escaping symlinks."""
        original = os.getcwd()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "root"
            sibling = Path(directory) / "root-other"
            root.mkdir()
            sibling.mkdir()
            (root / "inside.txt").write_text("inside")
            (sibling / "outside.txt").write_text("outside")
            (root / "escape").symlink_to(sibling, target_is_directory=True)
            (root / "alias.txt").symlink_to(root / "inside.txt")
            stub = SimpleNamespace(get_header=lambda *args, **kwargs: "", log=lambda *args: None)
            try:
                os.chdir(root)
                for name in ("inside.txt", "alias.txt"):
                    response = asyncio.run(WebInterface.html_download_file(stub, SimpleNamespace(query={"file": name})))
                    self.assertEqual(response.status, 200)
                    # The route streams the resolved file; FileResponse keeps its path only in _path
                    self.assertEqual(Path(response._path).read_bytes(), b"inside")
                for query in (
                    {"path": "../root-other", "file": "outside.txt"},
                    {"file": "../root-other/outside.txt"},
                    {"path": "escape", "file": "outside.txt"},
                    {"file": "escape/outside.txt"},
                    {"file": str(sibling / "outside.txt")},
                ):
                    response = asyncio.run(WebInterface.html_download_file(stub, SimpleNamespace(query=query)))
                    self.assertEqual(response.status, 403, query)
                    response = asyncio.run(WebInterface.html_browse(stub, SimpleNamespace(query=query)))
                    self.assertNotIn('<pre class="code-content">outside</pre>', response.text, query)
                response = asyncio.run(WebInterface.html_browse(stub, SimpleNamespace(query={})))
                self.assertNotIn(">escape</a>", response.text)
                self.assertNotIn(" escape</a>", response.text)
            finally:
                os.chdir(original)

    def test_bind_address(self):
        """Pass the default or configured interface to the listener without opening a socket."""
        for address in (None, "127.0.0.1", "192.168.1.10"):
            stub = MagicMock()
            stub.web_port = 5052
            stub.get_web_ui.return_value = "legacy"
            stub.get_arg.side_effect = lambda key, default, indirect: address if address is not None else default
            stub.base.plugin_system = None
            stub.registered_endpoints = []
            stub.api_stop = True
            stub.annual_page.job.cancel = AsyncMock()
            runner = SimpleNamespace(setup=AsyncMock(), cleanup=AsyncMock())
            site = SimpleNamespace(start=AsyncMock())
            with patch("web.web.Application"), patch("web.web.AppRunner", return_value=runner), patch("web.web.TCPSite", return_value=site) as listener:
                asyncio.run(WebInterface.start(stub))
                listener.assert_called_once_with(runner, address or "0.0.0.0", 5052)
                site.start.assert_awaited_once()

    def test_entity_html(self):
        """Entity state and unit markup remain text in the Apps editor."""
        payload = '<img src=x onerror="bad()">'
        web_interface = WebInterface.__new__(WebInterface)
        web_interface.get_state_wrapper = lambda **kwargs: payload
        rendered = web_interface.render_type("load_today", "sensor.example")
        self.assertNotIn(payload, rendered)
        self.assertIn(html.escape(payload), rendered)
        self.assertIn('href="./entity?entity_id=sensor.example"', rendered)

    def test_cross_site_writes_refused(self):
        """A browser change sent from another site is refused; same-origin pages and non-browser clients pass."""
        web_iface = object.__new__(WebInterface)
        handler = AsyncMock(return_value="handled")
        for method, site, expected in (("POST", "cross-site", 403), ("POST", "same-site", 403), ("PUT", "cross-site", 403), ("DELETE", "cross-site", 403)):
            response = asyncio.run(web_iface.cross_site_middleware(SimpleNamespace(method=method, headers={"Sec-Fetch-Site": site}), handler))
            self.assertEqual(response.status, expected, (method, site))
        handler.assert_not_called()
        for method, headers in (("POST", {"Sec-Fetch-Site": "same-origin"}), ("POST", {"Sec-Fetch-Site": "none"}), ("POST", {}), ("GET", {"Sec-Fetch-Site": "cross-site"})):
            self.assertEqual(asyncio.run(web_iface.cross_site_middleware(SimpleNamespace(method=method, headers=headers), handler)), "handled", (method, headers))


def run_web_security_tests(my_predbat):
    """Run the small web security regression suite through Predbat's test registry."""
    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(WebSecurityTests))
    return not result.wasSuccessful()
