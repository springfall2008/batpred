"""Regression checks for web listener configuration and file/HTML trust boundaries."""

import asyncio
import base64
import html
import json
import os
import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timezone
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
                    self.assertEqual(response.body, b"inside")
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
        stub = SimpleNamespace(get_state_wrapper=lambda **kwargs: payload)
        rendered = WebInterface.render_type(stub, "load_today", "sensor.example")
        self.assertNotIn(payload, rendered)
        self.assertIn(html.escape(payload), rendered)
        self.assertIn('href="./entity?entity_id=sensor.example"', rendered)

    def test_masked_yaml_parse_error(self):
        """Malformed configuration must not quote credentials in a masked attachment."""
        original = os.getcwd()
        with tempfile.TemporaryDirectory() as root:
            try:
                os.chdir(root)
                Path("apps.yaml").write_text('pred_bat:\n  ha_key: "DUMMY_PASSWORD_123456\n')
                handler = WebInterface.__new__(WebInterface)
                handler.log = lambda *args: None
                response = asyncio.run(handler.html_debug_apps(SimpleNamespace(query={})))
                self.assertEqual(response.status, 200)
                self.assertNotIn(b"DUMMY_PASSWORD_123456", response.body)
                self.assertIn(b"could not parse", response.body)
            finally:
                os.chdir(original)

    def test_debug_denylist(self):
        """Both stored and downloaded diagnostics scrub sensitive values under ordinary keys."""
        from userinterface import UserInterface
        import yaml

        with tempfile.TemporaryDirectory() as root:
            instance = UserInterface.__new__(UserInterface)
            instance.now_utc = datetime(2026, 10, 24, tzinfo=timezone.utc)
            instance.config_root = root
            instance.config_root_p = root
            instance.args = {"redact_strings": ["DUMMY_PRIVATE_METER_123456"]}
            instance.sensor_note = "DUMMY_PRIVATE_METER_123456"
            instance.inverters = []
            instance.CONFIG_ITEMS = []
            instance.components = None
            instance.log = lambda *args: None
            instance.manual_all_times = []
            text = instance.create_debug_yaml(write_file=False)
            instance.create_debug_yaml(write_file=True)
            saved = next((Path(root) / "debug").glob("*.yaml")).read_text()
            for value in (text, saved):
                self.assertNotIn("DUMMY_PRIVATE_METER_123456", value)
                self.assertIn("sensor_note", yaml.unsafe_load(value))
            self.assertEqual(text, saved)
            from utils import compile_log_secret_pattern
            from userinterface import dump_debug_yaml
            from io import StringIO

            for secret in ("private\nmultiline", 'private "quoted" value', "private " * 30, "true"):
                section = StringIO()
                dump_debug_yaml({"sensor_note": "prefix " + secret + " suffix", "unrelated": True}, section, compile_log_secret_pattern({secret: "dummy"}))
                loaded = yaml.safe_load(section.getvalue())
                self.assertEqual(loaded["sensor_note"], "prefix <dummy> suffix")
                self.assertEqual(loaded["unrelated"], "<dummy>" if secret == "true" else True)

    def test_native_context_rejects_invalid_soc(self):
        """Non-finite sensor values must fall back before a native pointer is constructed."""
        import prediction_kernel

        for soc, capacity in ((float("nan"), 10), (float("inf"), 10), (2, float("nan")), (2, float("-inf"))):
            prediction = SimpleNamespace(log=lambda *args: None, soc_kw=soc, soc_max=capacity)
            with patch("prediction_kernel.load_kernel", return_value=MagicMock()) as loader:
                self.assertEqual(prediction_kernel.create_kernel_context(prediction), 0)
                loader.return_value.pk_create_context.assert_not_called()

    def _entity_web(self, username="", password=""):
        """A WebInterface holding one Predbat entity, one entity Predbat reads and one it never touches."""
        web_iface = object.__new__(WebInterface)
        web_iface.web_username = username
        web_iface.web_password = password
        web_iface.log = lambda *args: None
        # camera.door sits in the HA read cache, as a trusted chart view leaves it, which must not make it visible
        web_iface.base = SimpleNamespace(
            dashboard_index=["predbat.status"], dashboard_index_app={}, arg_entity_ids={"sensor.inverter_soc", "switch.inverter_charge"}, ha_interface=SimpleNamespace(db_mirror_list={"sensor.inverter_soc": True, "camera.door": True})
        )
        states = {
            "predbat.status": {"state": "Demand", "attributes": {}},
            "sensor.inverter_soc": {"state": "50", "attributes": {}},
            "switch.inverter_charge": {"state": "off", "attributes": {}},
            "camera.door": {"state": "idle", "attributes": {"access_token": "secret"}},
        }
        web_iface.get_state_wrapper = lambda *args, **kwargs: states
        web_iface.set_state_wrapper = MagicMock()
        web_iface.base.call_service_wrapper = MagicMock(return_value=True)
        return web_iface

    def test_entity_reads_limited_without_login(self):
        """Without a login /api/state only shows Predbat's own and used entities; a login or HA ingress sees everything."""
        web_iface = self._entity_web()
        response = asyncio.run(web_iface.html_api_get_state(SimpleNamespace(query={}, headers={}, remote="192.168.1.20")))
        self.assertEqual(sorted(json.loads(response.text)), ["predbat.status", "sensor.inverter_soc", "switch.inverter_charge"])
        response = asyncio.run(web_iface.html_component_entities(SimpleNamespace(query={"filter": "."}, headers={}, remote="192.168.1.20")))
        self.assertEqual([entity["entity_id"] for entity in json.loads(response.text)["entities"]], ["predbat.status", "sensor.inverter_soc", "switch.inverter_charge"])
        response = asyncio.run(web_iface.html_component_entities(SimpleNamespace(query={"filter": "."}, headers={}, remote="172.30.32.2")))
        self.assertIn("camera.door", [entity["entity_id"] for entity in json.loads(response.text)["entities"]])
        response = asyncio.run(web_iface.html_api_get_state(SimpleNamespace(query={"entity_id": "camera.door"}, headers={}, remote="192.168.1.20")))
        self.assertEqual(json.loads(response.text), {})
        response = asyncio.run(web_iface.html_api_get_state(SimpleNamespace(query={}, headers={}, remote="172.30.32.2")))
        self.assertIn("camera.door", json.loads(response.text))
        web_iface = self._entity_web("user", "pass")
        login = {"Authorization": "Basic " + base64.b64encode(b"user:pass").decode()}
        response = asyncio.run(web_iface.html_api_get_state(SimpleNamespace(query={}, headers=login, remote="192.168.1.20")))
        self.assertIn("camera.door", json.loads(response.text))
        response = asyncio.run(web_iface.html_api_get_state(SimpleNamespace(query={}, headers={}, remote="192.168.1.20")))
        self.assertNotIn("camera.door", json.loads(response.text))

    def test_entity_writes_limited_without_login(self):
        """Without a login, service calls and state writes only reach Predbat's own and used entities."""
        web_iface = self._entity_web()

        def post(handler, body):
            """Send body to handler from a LAN address with no login."""
            return asyncio.run(handler(SimpleNamespace(json=AsyncMock(return_value=body), headers={}, remote="192.168.1.20")))

        for body in (
            {"service": "lock/unlock", "data": {"entity_id": "lock.front_door"}},
            {"service": "notify/mobile", "data": {"message": "hi"}},
            {"service": "switch/turn_on", "data": {"entity_id": ["predbat.status", "camera.door"]}},
            {"service": "notify/mobile", "data": {"entity_id": "sensor.inverter_soc", "message": "hi"}},
            {"service": "switch/turn_on", "data": {"entity_id": "sensor.inverter_soc"}},
        ):
            self.assertEqual(post(web_iface.html_api_post_service, body).status, 403, body)
        web_iface.base.call_service_wrapper.assert_not_called()
        self.assertEqual(post(web_iface.html_api_post_service, {"service": "switch.turn_on", "data": {"entity_id": "switch.inverter_charge"}}).status, 200)
        web_iface.base.call_service_wrapper.assert_called_once()
        self.assertEqual(post(web_iface.html_api_post_state, {"entity_id": "camera.door", "state": "x"}).status, 403)
        self.assertEqual(post(web_iface.html_api_post_state, {"entity_id": "predbat.status", "state": "x"}).status, 200)
        web_iface.set_state_wrapper.assert_called_once()

    def test_entity_page_writes_limited_without_login(self):
        """POST /entity, the entity page's own write route, has the same boundary as /api/service."""
        web_iface = self._entity_web()
        web_iface.base.dashboard_values = {}
        web_iface.set_state_external = AsyncMock()

        def post(entity_id):
            """Send an entity page form from a LAN address with no login."""
            return asyncio.run(web_iface.html_entity_post(SimpleNamespace(post=AsyncMock(return_value={"entity_id": entity_id, "value": "on"}), headers={}, remote="192.168.1.20")))

        self.assertEqual(post("switch.front_door").status, 403)
        web_iface.set_state_external.assert_not_called()
        from aiohttp import web

        with self.assertRaises(web.HTTPFound):
            post("sensor.inverter_soc")
        web_iface.set_state_external.assert_called_once()

    def test_arg_entities_recorded(self):
        """resolve_arg records the entities apps.yaml points Predbat at, which is the boundary entity_visible uses."""
        base = SimpleNamespace(arg_entity_ids=set(), args={}, get_state_wrapper=lambda entity_id=None, **kwargs: "50", log=lambda *args: None)
        from userinterface import UserInterface

        self.assertEqual(UserInterface.resolve_arg(base, "soc_percent", "Sensor.Inverter_SOC"), "50")
        UserInterface.resolve_arg(base, "battery_power", "sensor.battery$power")
        UserInterface.resolve_arg(base, "soc_max", "sensor.capacity", indirect=False)
        self.assertEqual(base.arg_entity_ids, {"sensor.inverter_soc", "sensor.battery"})

    def test_redact_debug_value_cycle(self):
        """A value that holds itself is redacted without recursing for ever."""
        from utils import compile_log_secret_pattern
        from userinterface import redact_debug_value

        value = {"note": "key DUMMY_SECRET_9876"}
        value["self"] = value
        value["list"] = [value]
        redacted = redact_debug_value(value, compile_log_secret_pattern({"DUMMY_SECRET_9876": "dummy"}))
        self.assertEqual(redacted["note"], "key <dummy>")
        self.assertIs(redacted["self"], value)

    def test_cross_site_writes_refused(self):
        """A browser change sent from another site is refused; same-origin pages and non-browser clients pass."""
        web_iface = self._entity_web()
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
