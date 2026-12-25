"""Regression checks for diagnostic export redaction and the prediction kernel's input guard."""

import asyncio
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from web import WebInterface


class DebugRedactionTests(unittest.TestCase):
    """Diagnostics must not carry secrets, and invalid SoC must not reach the native kernel."""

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
        from log_secrets import LogRedaction
        from userinterface import UserInterface
        import yaml

        class DebugInterface(UserInterface, LogRedaction):
            """UserInterface with the log redaction cache PredBat inherits through hass.Hass."""

        with tempfile.TemporaryDirectory() as root:
            instance = DebugInterface.__new__(DebugInterface)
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
        # Unchanged containers come back as themselves; a change late in one keeps the entries before it
        pattern = compile_log_secret_pattern({"DUMMY_SECRET_9876": "dummy"})
        clean = {"a": [1.0, 2.0], "b": ("x",)}
        self.assertIs(redact_debug_value(clean, pattern), clean)
        self.assertEqual(redact_debug_value({"a": 1, "b": "DUMMY_SECRET_9876"}, pattern), {"a": 1, "b": "<dummy>"})
        self.assertEqual(redact_debug_value((1, 2, "DUMMY_SECRET_9876"), pattern), (1, 2, "<dummy>"))

    def test_yaml_dump_path_redacted(self):
        """Keys the direct writer hands to yaml.dump (a cycle, a non-plain object) are redacted by DebugYamlDumper."""
        from io import StringIO

        from userinterface import dump_debug_yaml
        from utils import compile_log_secret_pattern

        secret = "DUMMY_TOKEN_ABC123"
        cyclic = {"note": "token " + secret}
        cyclic["self"] = cyclic
        debug = {"cyclic": cyclic, "with_object": {"when": datetime(2026, 1, 1, tzinfo=timezone.utc), "note": secret + " in text"}, "account": 12345678}
        stream = StringIO()
        dump_debug_yaml(debug, stream, compile_log_secret_pattern({secret: "token", "12345678": "account"}))
        text = stream.getvalue()
        self.assertNotIn(secret, text)
        self.assertNotIn("12345678", text)
        self.assertIn("<token>", text)
        self.assertIn("<account>", text)
        # Without the scalar override the yaml.dump keys would keep the secret
        with patch("userinterface.DebugYamlDumper.represent_scalar", lambda self, tag, value, style=None: super(type(self), self).represent_scalar(tag, value, style)):
            stream = StringIO()
            dump_debug_yaml({"cyclic": cyclic}, stream, compile_log_secret_pattern({secret: "token"}))
            self.assertIn(secret, stream.getvalue())

    def test_all_digit_secret_redacted(self):
        """An all-digit credential stored as an int is redacted, while floats are left alone by design."""
        from userinterface import redact_debug_value
        from utils import compile_log_secret_pattern

        pattern = compile_log_secret_pattern({"12345678": "account"})
        self.assertEqual(redact_debug_value({"meter": 12345678, "rate": 12345678.0, "flag": True}, pattern), {"meter": "<account>", "rate": 12345678.0, "flag": True})

    def test_short_numeric_secret_keeps_other_numbers(self):
        """A number or date that only contains a short secret keeps its type, on both write paths."""
        from io import StringIO

        import yaml

        from userinterface import dump_debug_yaml
        from utils import compile_log_secret_pattern

        pattern = compile_log_secret_pattern({"1024": "pin"})
        plain = {"minutes": 10240, "offset": -1024, "pin": 1024, "note": "pin 1024", "series": {1024: 1.5}}
        masked = {"minutes": 10240, "offset": -1024, "pin": "<pin>", "note": "pin <pin>", "series": {1024: 1.5}}
        # A datetime sends the whole key through yaml.dump
        when = datetime(1024, 1, 1, tzinfo=timezone.utc)
        stream = StringIO()
        dump_debug_yaml({"direct": plain, "dumped": {**plain, "when": when, "rate": 10240.5}}, stream, pattern)
        loaded = yaml.safe_load(stream.getvalue())
        self.assertEqual(loaded["direct"], masked)
        dumped = loaded["dumped"]
        self.assertEqual((dumped["minutes"], dumped["offset"], dumped["pin"], dumped["note"]), (10240, -1024, "<pin>", "pin <pin>"))
        self.assertEqual((dumped["when"], dumped["rate"]), (when, 10240.5))

    def test_native_context_rejects_invalid_soc(self):
        """Non-finite sensor values must fall back before a native pointer is constructed."""
        import prediction_kernel

        for soc, capacity in ((float("nan"), 10), (float("inf"), 10), (2, float("nan")), (2, float("-inf"))):
            prediction = SimpleNamespace(log=lambda *args: None, soc_kw=soc, soc_max=capacity)
            with patch("prediction_kernel.load_kernel", return_value=MagicMock()) as loader:
                self.assertEqual(prediction_kernel.create_kernel_context(prediction), 0)
                loader.return_value.pk_create_context.assert_not_called()


def run_debug_redaction_tests(my_predbat):
    """Run the diagnostic redaction suite through Predbat's test registry."""
    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(DebugRedactionTests))
    return not result.wasSuccessful()
